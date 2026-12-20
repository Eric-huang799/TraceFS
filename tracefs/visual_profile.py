"""Choose a safe automatic visual-encoder profile for the current GPU."""
import math
import os


def available_memory():
    """Return available physical RAM on Windows, without importing torch."""
    if os.name != "nt":
        return None
    import ctypes

    # MEMORYSTATUSEX starts with two DWORDs followed by seven DWORDLONGs.
    memory = (ctypes.c_ulonglong * 8)()
    memory[0] = ctypes.sizeof(memory)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
        return 0
    return memory[2]


def choose_device(tier, cuda_available, free_bytes, available_bytes):
    if tier not in ("Development", "Lydian", "Ionian", "Dorian"):
        raise ValueError("当前档位不启用视觉模型")
    if tier == "Development":
        return "cuda" if cuda_available else "cpu"
    # The 2B checkpoint alone is almost 4 GiB in FP16. Reserve workspace for
    # activations and the driver, and never try to fit it on a full 4 GiB GPU.
    if tier != "Dorian" and cuda_available and _gib(free_bytes) >= 4.75:
        return "cuda"
    if available_bytes is not None and _gib(available_bytes) < 10:
        raise ValueError("可用显存不足或当前为 CPU 档，加载本地视觉模型需要至少 10 GiB 可用内存")
    return "cpu"


def _gib(value):
    return float(value or 0) / (1024.0 ** 3)


def batch_for_vram(total_bytes, free_bytes):
    """Return a conservative batch size derived from total and current free VRAM."""
    total = _gib(total_bytes)
    free = _gib(free_bytes)
    if total >= 24:
        batch = 32
    elif total >= 15:
        batch = 24
    elif total >= 11:
        batch = 16
    elif total >= 8:
        batch = 12
    elif total >= 6:
        batch = 8
    else:
        batch = 4
    if free < 4:
        batch = min(batch, 4)
    elif free < 6:
        batch = min(batch, 8)
    elif free < 8:
        batch = min(batch, 12)
    return max(1, int(batch))


def choose_profile(*, device, name, total_bytes, free_bytes, bf16, cpu_count,
                   budget=256, tier="Development"):
    """Build the user-visible runtime profile; never changes the image budget."""
    if tier not in ("Development", "Lydian", "Ionian", "Dorian"):
        raise ValueError("当前档位不启用视觉模型")
    cuda = device == "cuda" and tier != "Dorian"
    if cuda:
        precision = "bf16" if bf16 and tier != "Ionian" else "fp16"
        batch = batch_for_vram(total_bytes, free_bytes)
        if tier == "Ionian":
            batch = min(8, batch)
        elif tier == "Lydian" and _gib(total_bytes) >= 8 and _gib(free_bytes) >= 8:
            batch = max(16, batch)
        if tier != "Development" and _gib(free_bytes) < 1.5:
            batch = 1
    else:
        precision = "fp32"
        batch = 1
    threads = max(2, min(6, int(math.ceil((cpu_count or 4) / 2))))
    if tier != "Development":
        threads = min(threads, 2 if not cuda else 4 if tier == "Ionian" else 6)
    return {
        "mode": "auto" if tier == "Development" else tier,
        "device": "cuda" if cuda else "cpu",
        "name": name,
        "precision": precision,
        "batch": batch,
        "budget": int(budget),
        "threads": threads,
        "total_mib": round(float(total_bytes or 0) / (1024.0 ** 2), 1),
        "free_mib": round(float(free_bytes or 0) / (1024.0 ** 2), 1),
    }
