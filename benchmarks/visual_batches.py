"""Compare image ingestion batches on larger, reproducible mixed-format charts."""
from .visual import Gallery, Qwen, runtime, tick
from pathlib import Path
import json
import random
import tempfile
import time
from PIL import Image,ImageDraw


def main():
    rng=random.Random(5759)
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)/"charts"
        root.mkdir()
        for i in range(48):
            image=Image.new("RGB",(1600,1056),"white")
            draw=ImageDraw.Draw(image)
            for y in range(40,1010,80):
                draw.line((70,y,1520,y),fill="#becade",width=2)
            for color in ["#1865db","#159452","#7a2de5"]:
                draw.line([(70+x*18,rng.randint(40,990)) for x in range(81)],fill=color,width=5)
            image.save(root/(str(i)+[".jpg",".webp",".png"][i%3]))
        encoder=Qwen(runtime()[1])
        encoder.encode(frames=[image])
        rows=[]
        for batch in [6,12,24]:
            if encoder.device=="cuda":
                encoder.torch.cuda.reset_peak_memory_stats()
            gallery=Gallery(Path(tmp)/f"{batch}.db",root,encoder)
            try:
                stats=list(gallery.build(batch))
                row=stats[-1]
                assert row["encoded"]==48
                t=time.perf_counter()
                result=gallery.search(text="三条不同颜色的折线")
                rows.append(dict(batch=batch,elapsed_ms=row["elapsed"],commits=len(stats),
                                 images_per_s=round(48000/row["elapsed"],2),with_thumbnails_ms=tick(t),
                                 query_ms=result["ms"],
                                 peak_cuda_mib=round(encoder.torch.cuda.max_memory_allocated()/2**20,2)
                                 if encoder.device=="cuda" else None))
            finally:
                gallery.close()
        print(json.dumps(dict(device=encoder.label,images=48,size=[1600,1056],results=rows),indent=2))


if __name__=="__main__":
    main()
