"""Offline image/text encoder for the TraceFS visual worker. No generation or caption stage."""
import hashlib
import json
import math
import os
from pathlib import Path
import time

import numpy as np

if __package__:
    from .visual_profile import available_memory, choose_device, choose_profile
else:
    from visual_profile import available_memory, choose_device, choose_profile


def verify(root):
    checks = json.loads(Path(__file__).with_name("visual_model.json").read_text(encoding="utf8"))
    for name, expected in checks.items():
        path = Path(root) / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"缺少视觉模型文件 {name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"模型文件校验失败 {name}")


def prepare(frame, budget):
    from PIL import Image
    w, h = frame.size
    ratio = min(1., math.sqrt(budget*1024/(w*h)))
    w = max(32, round(w * ratio / 32) * 32)
    h = max(32, round(h * ratio / 32) * 32)
    return frame.resize((w, h), Image.Resampling.BICUBIC)


class Qwen:
    width = 2048

    def __init__(self, root, budget=256, progress=lambda msg: None, tier="Development"):
        start = time.perf_counter()
        if tier == "Dorian":
            choose_device(tier, False, 0, available_memory())
        progress("正在校验视觉模型")
        verify(root)
        progress("正在加载 Qwen3-VL")
        import torch
        from transformers import Qwen3VLModel, Qwen3VLProcessor
        from transformers.models.qwen3_vl.modeling_qwen3_vl import Qwen3VLPreTrainedModel
        # The safetensors keys start with "model.". Keep the official checkpoint namespace.
        class Embedding(Qwen3VLPreTrainedModel):
            _checkpoint_conversion_mapping = {}
            def __init__(self, config):
                super().__init__(config)
                self.model = Qwen3VLModel(config)
                self.post_init()
        self.torch = torch
        self.budget = budget
        cuda = tier != "Dorian" and torch.cuda.is_available()
        free = torch.cuda.mem_get_info()[0] if cuda and tier != "Development" else 0
        self.device = choose_device(tier, cuda, free, available_memory())
        if tier != "Development":
            torch.set_num_threads(2 if self.device == "cpu" else 4 if tier == "Ionian" else 6)
        self.label = torch.cuda.get_device_name() if self.device == "cuda" else "CPU"
        dtype = torch.bfloat16 if self.device == "cuda" and tier != "Ionian" and torch.cuda.is_bf16_supported() else (
            torch.float16 if self.device == "cuda" else torch.float32)
        self.processor = Qwen3VLProcessor.from_pretrained(str(root), local_files_only=True,
                                                          padding_side="right")
        wrapper, info = Embedding.from_pretrained(
            str(root), local_files_only=True, use_safetensors=True, dtype=dtype,
            attn_implementation="sdpa", output_loading_info=True)
        if info["missing_keys"] or info["unexpected_keys"] or info.get("mismatched_keys"):
            raise ValueError("视觉模型权重与运行环境不匹配")
        self.model=wrapper.model.eval().to(self.device)
        self.dtype=dtype
        total=free=0
        if self.device == "cuda":
            total=torch.cuda.get_device_properties(torch.cuda.current_device()).total_memory
            free=torch.cuda.mem_get_info()[0]
        self.profile=choose_profile(
            device=self.device, name=self.label, total_bytes=total, free_bytes=free,
            bf16=(dtype == torch.bfloat16), cpu_count=os.cpu_count(), budget=self.budget, tier=tier)
        self.batch=int(self.profile["batch"])
        self.load_ms = round((time.perf_counter()-start)*1000)

    def encode(self, frames=(), text=""):
        if not (frames or text) or (text and len(frames)>1):
            raise ValueError("请提供描述或参考图")
        if not frames or len(frames) <= 1:
            return self._encode(frames,text)
        try:
            return self._encode(frames,text)
        except RuntimeError as exc:
            if "out of memory" not in str(exc).lower():
                raise
            self.torch.cuda.empty_cache()
            self.batch=max(1,len(frames)//2)
            self.profile["batch"]=self.batch
            self.profile["oom_fallback"]=True
            middle=len(frames)//2
            first=self.encode(frames[:middle],text)
            second=self.encode(frames[middle:],text)
            return np.concatenate((first,second),axis=0)

    def _encode(self, frames=(), text=""):
        """Image inputs contain pixels and a constant instruction only. No names or paths."""
        torch = self.torch
        if not (frames or text) or (text and len(frames)>1):
            raise ValueError("请提供描述或参考图")
        dialogs=[]
        for _ in range(len(frames) or 1):
            body=[]
            if frames:
                body.append(dict(type="image"))
            if text:
                body.append(dict(type="text",text=text))
            dialogs.append([dict(role="system",content=[dict(type="text",text="Represent the user's input.")]),
                            dict(role="user",content=body)])
        with torch.inference_mode():
            prompts=self.processor.apply_chat_template(dialogs, tokenize=False, add_generation_prompt=True)
            data=self.processor(text=prompts, images=[prepare(f,self.budget) for f in frames] or None,
                                return_tensors="pt", padding=True, do_resize=False)
            inputs={k:v.to(self.device) for k,v in data.items()}
            outputs=self.model(**inputs, use_cache=False)
            mask=inputs["attention_mask"]
            last=mask.shape[1]-1-mask.flip(1).argmax(dim=1)
            v=outputs.last_hidden_state[torch.arange(len(dialogs),device=self.device),last].float()
            norm=v.norm(dim=1,keepdim=True)
            if v.shape[1]!=self.width or not (torch.isfinite(norm)&(norm>0)).all().item():
                raise ValueError("视觉向量不可用")
            return (v/norm).cpu().numpy()
