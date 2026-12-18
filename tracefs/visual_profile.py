"""Choose a safe automatic visual-encoder profile for the current GPU."""
import math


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
                   budget=256):
    """Build the user-visible runtime profile; never changes the image budget."""
    cuda = device == "cuda"
    if cuda:
        precision = "bf16" if bf16 else "fp16"
        batch = batch_for_vram(total_bytes, free_bytes)
    else:
        precision = "fp32"
        batch = 1
    threads = max(2, min(6, int(math.ceil((cpu_count or 4) / 2))))
    return {
        "mode": "auto",
        "device": "cuda" if cuda else "cpu",
        "name": name,
        "precision": precision,
        "batch": batch,
        "budget": int(budget),
        "threads": threads,
        "total_mib": round(float(total_bytes or 0) / (1024.0 ** 2), 1),
        "free_mib": round(float(free_bytes or 0) / (1024.0 ** 2), 1),
    }
