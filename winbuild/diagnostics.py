"""Opt-in packaged UI check. All sources and targets are temporary."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import traceback

from tracefs import bundled, desktop, ui_model


def require(ok, message):
    if not ok:
        raise RuntimeError(str(message))


def check_ui(folder, results):
    root = desktop.window()
    root.withdraw()
    original = desktop.HOME
    desktop.HOME = folder
    try:
        app = desktop.App(root)
        def idle():
            deadline = time.monotonic() + 30
            root.update()
            while app.busy and time.monotonic() < deadline:
                root.update()
                time.sleep(.015)
            require(not app.busy, app.status.get())

        results["tk"] = root.tk.call("info", "patchlevel")
        results["drag_drop"] = str(root.tk.call("package", "require", "tkdnd"))
        from winbuild.check_assets import generate
        app.open_demo(bundled.prepare(folder/"work"/"desktop-demo", generate(folder)))
        idle()
        require(len(app.grid.get_children()) == 3, app.status.get())
        require(app.image is not None, "thumbnail")
        results["demo_versions"] = sorted(r["label"] for r in app.results["rows"])
        require(results["demo_versions"] == ["V1","V2","W1"], results)
        copy = folder/"work"/"desktop-demo"/"restored"/"loss.png"
        app.select_file(str(copy))
        idle()
        results["runs"] = [r["run"] for r in app.hit["runs"]]
        require(results["runs"] == ["L07", "W02"], results)
        destination = folder/"恢复 副本"
        app.destination.set(str(destination))
        app.whole.set(True)
        app.preview()
        idle()
        require(app.plan and not destination.exists(), app.status.get())
        app.confirm()
        idle()
        original_bytes = {p.name:p.read_bytes() for p in copy.parent.iterdir()}
        require({p.name:p.read_bytes() for p in destination.iterdir()} == original_bytes, app.status.get())
        results["restored"] = sorted(original_bytes)
        fresh = folder/"新建库"
        ui_model.snapshot(fresh, destination, "Test")
        app.open_repo(fresh)
        idle()
        app.shortcut("loss ext:png")
        idle()
        require(app.hit and app.hit["sha256"] == desktop.store.sha256(copy), app.status.get())
        results["new_snapshot"] = app.chosen["label"]
    finally:
        root.destroy()
        desktop.HOME = original


def check_wsl(folder, distro, results):
    # Read only the deterministic packaged fixture via the distro's drive mount.
    source = folder/"samples"/"V1"
    out = subprocess.check_output(["wsl.exe", "--distribution", distro, "--cd", str(source),
                                   "--exec", "pwd"], creationflags=subprocess.CREATE_NO_WINDOW, timeout=40)
    path = out.decode("utf-8").strip()
    require(path.startswith("/") and path.endswith("/samples/V1"), "WSL sample is not mounted")
    repo = folder/"linux-library"
    result = ui_model.snapshot(repo, path, "Linux", distro)
    require(result["files"] == 3, result)
    digest = desktop.store.sha256(source/"loss.png")
    item = ui_model.details(repo, digest, live=True)["matches"][0]
    require(item["state"] == "current", item)
    dest = folder/"linux-output"
    ui_model.recover(repo, item, dest, whole=True, preview=False)
    require(all((dest/p.name).read_bytes()==p.read_bytes() for p in source.iterdir()), "WSL recovery")
    results["wsl"] = dict(distro=distro, state=item["state"], verified=3)


def run(args):
    report = bundled.profile()/"self-test.json"
    report.parent.mkdir(exist_ok=True, parents=True)
    info = dict(ok=False)
    try:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            check_ui(folder, info)
            if args:
                require(len(args)==2 and args[0]=="--wsl", "Expected --wsl DISTRO")
                check_wsl(folder, args[1], info)
        info["ok"] = True
    except Exception:
        info["error"] = traceback.format_exc()
    report.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if info["ok"] else 1
