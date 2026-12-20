"""Delay model startup until a query actually requires an uncached embedding."""
from pathlib import Path
import gc
import time
if __package__:
    from .visual_qwen import Qwen, verify
    from .vl_stage_text import StagedText
else:
    from visual_qwen import Qwen, verify
    from vl_stage_text import StagedText


class OnDemand:
    width=2048
    device="cuda"
    stage="index"
    def __init__(self,root,emit,tier="Development"):
        if tier not in ("Development","Lydian","Ionian","Dorian"):
            raise ValueError("当前档位不启用视觉模型")
        self.tier=tier
        if tier=="Dorian":
            self.device="cpu"
        self.root=Path(root)
        self.emit=emit
        self.fast=self.full=None
        self.last_visual=0

    @property
    def batch(self):
        if self.tier=="Dorian":
            return 1
        return int(getattr(self.full,"batch",12)) if self.full is not None else 12

    @property
    def profile(self):
        return getattr(self.full,"profile",{}) if self.full is not None else {}

    def preload(self):
        if self.tier not in ("Development","Lydian"):
            return
        if self.tier=="Lydian":
            import torch
            if not torch.cuda.is_available() or torch.cuda.mem_get_info()[0] < 6*1024**3:
                return
        if self.stage=="index":
            self.encode(text="图片")

    def prepare_build(self):
        """Load the full encoder before a write job so the adaptive batch is known."""
        if self.tier!="Dorian":
            self.standard()

    def release_after_use(self):
        """Retire CPU workers. Dropping tensors alone leaves allocator pages resident."""
        if self.tier=="Development" or self.device!="cpu" or self.full is None:
            return False
        self.full=None
        self.stage="index"
        return True

    def can_trim(self):
        """Whether dropping only the vision parameters is supported on this device."""
        if self.stage not in ("vision","standard") or self.full is None:
            return True
        return (self.device=="cuda"
                and next(self.full.model.parameters()).dtype==self.full.torch.bfloat16)

    def trim(self):
        """Drop only the vision parameters. Keep the decoder for follow-up requests."""
        if self.stage not in ("vision","standard"):
            return True
        if self.full is not None:
            if not self.can_trim():
                return False
            self.fast=StagedText.from_loaded(self.root,self.full,self.full_stamp,self.progress)
            self.full=None
        self.fast.discard_vision()
        gc.collect()
        self.fast.torch.cuda.empty_cache()
        self.stage="text"
        self.emit(stage="text",phase="视觉层已释放，文字可用",load_ms=0,
                  allocation_mib=round(self.fast.torch.cuda.memory_allocated()/2**20,1))
        return True

    def progress(self,name):
        descriptions={"libraries":"正在核对模型文件","verified":"正在准备分词器",
                      "tokenizer":"正在准备输入","visual tokens":"正在合并图像特征",
                      "input rows":"正在加载语言层"}
        phase=descriptions.get(name,name)
        if name.startswith("layer "):
            phase="语言层 "+name.split()[-1]+" / 28"
        self.emit(phase=phase,stage="loading")

    def ready(self,stage,start,model):
        self.stage=stage
        self.device=model.device
        profile=getattr(model,"profile",{})
        self.emit(stage=stage,device=model.label,phase="就绪",load_ms=round((time.perf_counter()-start)*1000),
                  allocation_mib=round(model.torch.cuda.memory_allocated()/2**20,1) if self.device=="cuda" else 0,
                  profile=profile,batch=profile.get("batch"),budget=profile.get("budget"),
                  precision=profile.get("precision"))

    def discard_fast(self):
        if self.fast is not None:
            torch=self.fast.torch
            self.fast=None
            self.stage="index"
            gc.collect()
            torch.cuda.empty_cache()

    def standard(self):
        if self.full is None:
            self.discard_fast()
            start=time.perf_counter()
            self.progress("正在准备批量编码器")
            try:
                self.full_stamp=StagedText.stamp_of(self.root/"model.safetensors")
                self.full=Qwen(self.root,progress=self.progress,tier=self.tier)
            except Exception:
                self.emit(stage="index",device="",phase="加载失败")
                raise
            self.ready("standard",start,self.full)
            self.last_visual=time.monotonic()
        return self.full

    def encode_batch(self,frames):
        # Preserve the tested, batched encoder for writes to the persistent index.
        model=self.standard()
        before=model.batch
        try:
            return model.encode(frames=frames)
        finally:
            if model.batch!=before:
                self.emit(profile=model.profile,batch=model.batch,budget=model.budget,
                          precision=model.profile.get("precision"))
            self.last_visual=time.monotonic()

    def encode(self,frames=(),text=""):
        try:
            return self._encode(frames,text)
        finally:
            if frames:
                self.last_visual=time.monotonic()

    def _encode(self,frames,text):
        if self.tier in ("Dorian","Ionian") or self.full is not None or len(frames)>1 or "<|" in text:
            return self.standard().encode(frames=frames,text=text)
        start=time.perf_counter()
        change=self.fast is None or (frames and self.stage=="text")
        try:
            if self.fast is None:
                if self.tier=="Lydian":
                    import torch
                    if not torch.cuda.is_available() or torch.cuda.mem_get_info()[0]<5*1024**3:
                        return self.standard().encode(frames=frames,text=text)
                self.progress("正在初始化计算库并校验模型")
                try:
                    self.fast=StagedText(self.root,verify,self.progress)
                except (ImportError,ValueError) as exc:
                    if isinstance(exc,ValueError) and "BF16 CUDA" not in str(exc):
                        raise
                    return self.standard().encode(frames=frames,text=text)
                if frames:
                    self.fast.encode(text="图片")
                    self.ready("text",start,self.fast)
                    start=time.perf_counter()
            if change and frames:
                self.progress("正在加载视觉层")
            v=self.fast.encode(frames=frames,text=text)
            if change:
                self.ready("vision" if frames else "text",start,self.fast)
            return v
        except Exception:
            self.discard_fast()
            self.emit(stage="index",device="",phase="查询失败")
            raise
