"""Standalone launcher. The worker serves its child window over anonymous pipes."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from tracefs import bundled, store, ui_model
from tracefs.workbench import Session


def run(root, home, repo, check, data=None, ai=False, visual=False):
    home.mkdir(parents=True,exist_ok=True)
    assets=None
    if check:
        from winbuild.check_assets import generate
        assets=generate(data)
    session=Session(data or home,repo,assets)
    cmd=[str(root/"TraceFS.Host.exe"),str(home)]
    if check:
        session.visual_test=visual
        from tracefs.disk import DiskIndex
        session.disks=DiskIndex(session.home,[assets])
        cmd.append("--self-test")
        if ai:
            cmd.append("--ai")
    with subprocess.Popen(cmd, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) as app:
        for line in app.stdout:
            data=session.respond(line)
            try:
                app.stdin.write(json.dumps(data,ensure_ascii=True,separators=(",",":")).encode()+b"\n")
                app.stdin.flush()
            except BrokenPipeError:
                try:
                    app.stdin.close()
                except BrokenPipeError:
                    pass
                break
        session.stopProtection()
        session.release()
        if session.visual_session:
            session.visual_session.close()
        if session.disks:
            session.disks.close()
        return app.wait()


def verify_linux(root, workspace, distro):
    folder=root/"samples"/"V1"
    path=subprocess.check_output(["wsl.exe","--distribution",distro,"--cd",str(folder),
                                  "--exec","pwd"],creationflags=subprocess.CREATE_NO_WINDOW,
                                 timeout=40).decode("utf-8").strip()
    if not path.startswith("/") or not path.endswith("/samples/V1"):
        raise RuntimeError("未找到内置样例")
    repo=workspace/"wsl-test"
    ui_model.snapshot(repo,path,"W",distro)
    result=ui_model.details(repo,store.sha256(folder/"loss.png"),live=True)
    item=result["matches"][0]
    dest=workspace/"wsl-result"
    restored=ui_model.recover(repo,item,dest,whole=True,preview=False)
    if (item["state"]!="current" or restored["verified"]!=3 or
            not all((dest/f.name).read_bytes()==f.read_bytes() for f in folder.iterdir())):
        raise RuntimeError("跨环境样例校验失败")
    return dict(distro=distro,state=item["state"],verified=3)


def verify_semantic(workspace):
    from tracefs.semantic import LocalSearch
    engine=LocalSearch(workspace/"work"/"desktop-demo"/".tracefs")
    first=engine.build()
    again=engine.build()
    hits=engine.query("绿色折线下降")["hits"]
    engine.provider.close()
    if (first["versions"],first["ready"],first["encoded"],again["encoded"],len(hits))!=(3,2,0,0,2):
        raise ValueError("独立版的本机索引、复用或查询结果不完整")
    if {r["run"] for h in hits for r in h["runs"]}!={"L07","L08","W02"}:
        raise ValueError("相同图片的关联运行缺失")
    return dict(model=first["model"],versions=3,unique=2,reused=2,hits=2,runs=3)


def verify_readers(workspace):
    """Smoke-test the packaged PDFium helper and Windows OCR without external files."""
    from PIL import Image, ImageDraw, ImageFont
    from tracefs import catalog
    from tracefs.document_search import search_documents
    import os
    directory=workspace/"reader-input"
    directory.mkdir()
    repo=workspace/"reader-test"
    img=Image.new("RGB",(1400,400),"white")
    font=ImageFont.truetype(str(Path(os.environ["WINDIR"])/"Fonts"/"msyh.ttc"),74)
    draw=ImageDraw.Draw(img)
    draw.text((40,25),"实验数据 文件搜索",font=font,fill="black")
    draw.text((40,175),"TraceFS Archive Test 2026",font=font,fill="black")
    img.save(directory/"image.png")
    img.save(directory/"scan.pdf",resolution=144)
    catalog.snapshot(repo,directory,"R")
    parts=[]
    for query in ("实验数据","archive test"):
        result=search_documents(repo,"R",query,pdf=True,ocr=True)
        parts=[r["part"] for r in result["rows"]]
        if parts!=["图片 OCR","PDF 第 1 页 · OCR"]:
            raise ValueError(f"离线 OCR 自检未通过，命中 {parts}，跳过 {result['skip_reasons']}")
    return dict(languages=["zh-CN","en"],parts=parts)


def main():
    parser=argparse.ArgumentParser()
    from tracefs.version import VERSION
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--repo")
    parser.add_argument("--protection-worker", help=argparse.SUPPRESS)
    parser.add_argument("--self-test",action="store_true")
    parser.add_argument("--ai",action="store_true",help="仅在独立自检中用样例图验证本机模型")
    parser.add_argument("--wsl")
    parser.add_argument("--visual",action="store_true",help="使用临时图片进行视觉检索自检")
    parser.add_argument("--readers",action="store_true",help="在临时样例中验证本机 PDF 和中英文识别")
    args=parser.parse_args()
    if args.protection_worker:
        from tracefs.background import worker
        return worker(args.protection_worker)
    root=Path(getattr(sys,"_MEIPASS",Path(__file__).resolve().parents[1]/"work"/"studio"/"host"))
    home=bundled.profile()
    if args.self_test:
        from tracefs.edition import current
        if not current()["visual"] and (args.visual or args.ai or args.readers):
            parser.error("当前档位不允许视觉和 OCR 测试")
        home=home/"ui-check"
        home.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=home) as temp:
            data=Path(temp)
            status=run(root,home,None,True,data,args.ai,args.visual)
            report=home/"result.json"
            if status!=0 or not report.exists():
                return 1
            details=json.loads(report.read_text(encoding="utf-8-sig"))
            if args.readers:
                try:
                    details["readers"]=verify_readers(data)
                except Exception as exc:
                    details.update(ok=False,reader_error=str(exc))
                report.write_text(json.dumps(details,indent=2),encoding="utf-8")
            if args.ai:
                try:
                    details["semantic"]=verify_semantic(data)
                except Exception as exc:
                    details.update(ok=False,ai_error=str(exc))
                report.write_text(json.dumps(details,indent=2),encoding="utf-8")
            if args.wsl:
                try:
                    details["wsl"]=verify_linux(data,data,args.wsl)
                except Exception as exc:
                    details.update(ok=False,error=str(exc))
                report.write_text(json.dumps(details,indent=2),encoding="utf-8")
            return 0 if details["ok"] else 1
    return run(root,home,args.repo,False)


if __name__=="__main__":
    from multiprocessing import freeze_support
    freeze_support()
    raise SystemExit(main())
