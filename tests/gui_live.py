"""Exercise native widgets off-screen. No changes to a real repository."""
import time
from .test_archive import Workspace


class NativeCase(Workspace):
    def test_archive_image_preview_survives_source_removal(self):
        from tracefs.desktop import App, window
        import tkinter as tk
        root = window()
        root.withdraw()
        self.addCleanup(root.destroy)
        pic = tk.PhotoImage(master=root, width=32, height=24)
        pic.put("#00aaaa", to=(0, 0, 32, 24))
        pic.write(str(self.src / "loss.png"), format="png")
        self.snap()
        (self.src/"loss.png").unlink()
        app = App(root)
        app.open_demo(self.repo)
        deadline = time.monotonic()+12
        while time.monotonic()<deadline:
            root.update()
            if not app.busy:
                break
            time.sleep(.02)
        self.assertIsNotNone(getattr(app, "image", None), app.status.get())
        self.assertEqual(app.image.width(), 32)

    def test_select_trace_preview_confirm_and_change_library(self):
        from tracefs.desktop import App, window
        self.snap("V1")
        self.cli("record", "V1", "--run", "A", "--script", "plot.py", "--output", "loss.png")
        root = window()
        root.withdraw()
        self.addCleanup(root.destroy)
        app = App(root, self.repo)
        def ready():
            deadline = time.monotonic()+15
            root.update()
            while app.busy and time.monotonic()<deadline:
                root.update()
                time.sleep(.01)
            self.assertFalse(app.busy, app.status.get())
        ready()
        app.query.set("loss ext:png")
        app.search()
        ready()
        self.assertEqual(len(app.grid.get_children()), 1)
        self.assertEqual(app.chosen["label"], "V1")
        self.assertEqual(app.hit["runs"][0]["run"], "A")
        app.select_file(str(self.src/"loss.png"))
        ready()
        app.destination.set(str(self.base/"preview"))
        app.preview()
        ready()
        self.assertTrue(app.plan)
        app.back.invoke()
        ready()
        self.assertFalse(app.plan)
        app.preview()
        ready()
        self.assertTrue(app.plan)
        app.destination.set(str(self.base/"out"))
        self.assertFalse(app.plan)
        app.preview()
        ready()
        self.assertFalse((self.base/"out").exists())
        app.confirm()
        ready()
        self.assertEqual((self.base/"out"/"loss.png").read_bytes(), b"old")
        self.assertFalse((self.base/"out"/"plot.py").exists())
        app.query.set("zzz")
        app.search()
        ready()
        self.assertIsNone(app.chosen)
        self.assertFalse(app.plan)
