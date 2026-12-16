"""Demand-loaded single-query path for the pinned BF16 TraceFS 2B checkpoint."""
from pathlib import Path
if __package__:
    from .visual_qwen import prepare
    from .vl_stage_vision import vision
else:
    from visual_qwen import prepare
    from vl_stage_vision import vision


class StagedText:
    width=2048
    def __init__(self, root, verify, on_event=lambda *args:None):
        self.root=Path(root)
        self.file=self.root/"model.safetensors"
        self.stamp=self.version()
        self.on_event=on_event
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as pool:
            checked=pool.submit(verify,self.root)
            import torch
            from tokenizers import Tokenizer
            from safetensors import safe_open
            self.on_event("libraries")
            checked.result()
        self.on_event("verified")
        self.tokenizer=Tokenizer.from_file(str(self.root/"tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        self.open=safe_open
        self.cache={}
        self.torch=torch
        self.device="cuda"
        if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
            raise ValueError("This experiment requires a BF16 CUDA device.")
        self.label=torch.cuda.get_device_name()
        self.on_event("tokenizer")

    @classmethod
    def from_loaded(cls, root, full, stamp, on_event):
        """Reuse the already verified BF16 decoder after a batch, without a second GPU copy."""
        from safetensors import safe_open
        self=cls.__new__(cls)
        self.root=Path(root)
        self.file=self.root/"model.safetensors"
        if stamp!=self.version():
            raise ValueError("模型文件已更改")
        self.stamp=stamp
        self.on_event=on_event
        self.device,self.torch,self.label=full.device,full.torch,full.label
        self.tokenizer=full.processor.tokenizer.backend_tokenizer
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        self.open=safe_open
        self.cache={"model.language_model."+name:weight.detach()
                    for name,weight in full.model.language_model.named_parameters()
                    if name.startswith("layers.") or name=="norm.weight"}
        if sum(v.numel() for v in self.cache.values())!=1409410048:
            raise ValueError("语言层权重数量异常")
        return self

    @staticmethod
    def stamp_of(path):
        st=path.stat()
        return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns

    def version(self):
        return self.stamp_of(self.file)

    def discard_vision(self):
        for key in list(self.cache):
            if key.startswith("model.visual."):
                del self.cache[key]

    def ids(self,query,n=0):
        image="<|vision_start|>"+"<|image_pad|>"*n+"<|vision_end|>" if n else ""
        prompt=("<|im_start|>system\nRepresent the user's input.<|im_end|>\n"
                "<|im_start|>user\n"+image+query+"<|im_end|>\n<|im_start|>assistant\n<|endoftext|>")
        return self.tokenizer.encode(prompt,add_special_tokens=False).ids

    def encode(self,frames=(),text=""):
        if len(frames)>1 or (not text and not frames) or len(text)>512 or "<|" in text:
            raise ValueError("This prototype supports plain text and one image.")
        if self.version()!=self.stamp:
            raise ValueError("模型文件已变化，请重新打开视觉搜图")
        if frames:
            frame=prepare(frames[0],256)
            H,W=frame.height//32,frame.width//32
        ids=self.ids(text,H*W if frames else 0)
        torch=self.torch
        prefix="model.language_model."
        fresh=not self.cache
        with torch.inference_mode(), self.open(str(self.file),framework="pt",device="cpu") as sf:
            def tensor(name,namespace=prefix):
                name=namespace+name
                if name not in self.cache:
                    tmp=sf.get_tensor(name)
                    if tmp.dtype!=torch.bfloat16:
                        raise ValueError("Unexpected checkpoint dtype")
                    self.cache[name]=tmp.to("cuda",non_blocking=True)
                return self.cache[name]
            # Only materialize the rows requested by the current prompt on the GPU.
            if frames:
                pixels,side=vision(torch,lambda k:tensor(k,"model.visual."),frame,
                                   self.on_event if fresh else lambda event:None)
            table=sf.get_tensor(prefix+"embed_tokens.weight")
            x=table.index_select(0,torch.tensor(ids,dtype=torch.long)).unsqueeze(0).to("cuda")
            if fresh: self.on_event("input rows")
            inv=1.0/(5000000.0**(torch.arange(0,128,2,dtype=torch.float32)/128))
            pos=torch.arange(len(ids),device="cuda",dtype=torch.float32)
            phase=pos[:,None]*inv.to("cuda")[None,:]
            if frames:
                start=ids.index(151655)
                stop=start+H*W
                x[0,start:stop]=pixels
                dev_inv=inv.to("cuda")
                phase[start:stop]=dev_inv*start
                pos_grid=torch.arange(H*W,device="cuda")
                for j,indices in ((1,pos_grid//W),(2,pos_grid%W)):
                    sl=slice(j,60,3)
                    phase[start:stop,sl]=(start+indices[:,None]).float()*dev_inv[sl]
                phase[stop:]=(pos[stop:]-H*W+max(H,W))[:,None]*dev_inv
            phase=torch.cat((phase,phase),dim=-1)
            c,s=phase.cos().to(x.dtype),phase.sin().to(x.dtype)
            def rotate(x):
                a,b=x.chunk(2,dim=-1)
                return c*x+s*torch.cat((-b,a),dim=-1)
            def norm(x,key):
                a=x.float()
                return tensor(key)*(a*torch.rsqrt(a.square().mean(-1,keepdim=True)+1e-6)).to(x.dtype)
            F=torch.nn.functional
            for i in range(28):
                layer=f"layers.{i}."
                def project(a,component):
                    return F.linear(a,tensor(layer+component+".weight"))
                h=norm(x,layer+"input_layernorm.weight")
                def head(name):
                    a=project(h,"self_attn."+name+"_proj").view(1,len(ids),-1,128)
                    if name!="v":
                        a=norm(a,layer+"self_attn."+name+"_norm.weight")
                    return a.transpose(1,2)
                att=F.scaled_dot_product_attention(rotate(head("q")),rotate(head("k")),head("v"),
                                                    is_causal=True,enable_gqa=True)
                x=x+project(att.transpose(1,2).contiguous().view(1,len(ids),2048),"self_attn.o_proj")
                h=norm(x,layer+"post_attention_layernorm.weight")
                gate=F.silu(project(h,"mlp.gate_proj"))
                x=x+project(gate*project(h,"mlp.up_proj"),"mlp.down_proj")
                if frames and i<3:
                    x[0,start:stop]+=side[i]
                if fresh and i in (0,7,15,23,27): self.on_event(f"layer {i+1}")
            v=norm(x,"norm.weight")[:,-1].float()
            unit=(v/v.norm(dim=-1,keepdim=True)).cpu().numpy()
            if self.version()!=self.stamp:
                raise ValueError("模型文件已变化，请重新打开视觉搜图")
            return unit
