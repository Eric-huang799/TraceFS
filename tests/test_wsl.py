"""The wire format can be tested offline. Real Ubuntu is exercised by demo_wsl.py."""
import io
import json
import subprocess
import sys
import threading

from .test_archive import Workspace, PROJECT, digest


def line(**values):
    return (json.dumps(values)+"\n").encode()


class WslCase(Workspace):
    def test_mtime_transferred_for_archived_image(self):
        from tracefs import catalog
        from tracefs.semantic import eligible
        raw=b"image"
        data=line(root="/tmp/mywork")+line(path="a.png",size=5,saved=True,mtime_ns=1773295200000000000)
        self.transfer(data+raw+line(sha256=digest(raw))+line(done=True))
        with catalog.catalog(self.repo) as db:
            self.assertEqual(dict(next(eligible(db))).get("mtime_ns"),1773295200000000000)

    def transfer(self, stream, label="linux"):
        from tracefs import wsl
        reader = io.BytesIO(stream)
        return wsl.receive(self.repo, reader, label, "wsl:Ubuntu", 1024, None, lambda: None)

    def test_receive_progress_and_cancel(self):
        from tracefs import catalog, wsl
        from tracefs.ops import OperationCancelled
        wire = (line(root="/tmp/q")
                + line(path="a", size=1, saved=True) + b"a" + line(sha256=digest(b"a"))
                + line(path="b", size=1, saved=True) + b"b" + line(sha256=digest(b"b"))
                + line(done=True))
        seen = []

        def progress(stage, message, done=0, total=0):
            seen.append(done)

        result = wsl.receive(self.repo, io.BytesIO(wire), "linux", "wsl:Ubuntu", 1024,
                             None, lambda: None, progress=progress)
        self.assertEqual(result["files"], 2)
        self.assertTrue(any(done >= 1 for done in seen))
        cancel = threading.Event()

        def stop_after_one(stage, message, done=0, total=0):
            if stage == "scan" and done >= 1:
                cancel.set()

        with self.assertRaises(OperationCancelled):
            wsl.receive(self.repo, io.BytesIO(wire), "cancelled", "wsl:Ubuntu", 1024,
                        None, lambda: None, progress=stop_after_one, cancel=cancel)
        with catalog.catalog(self.repo) as db:
            self.assertFalse(db.execute("SELECT 1 FROM snapshots WHERE label='cancelled'")
                             .fetchone())

    def test_cancel_removes_new_wsl_objects(self):
        from tracefs import store, wsl
        from tracefs.ops import OperationCancelled
        raw = b"a"
        wire = (line(root="/tmp/q") + line(path="a", size=1, saved=True) + raw
                + line(sha256=digest(raw)) + line(done=True))
        cancel = threading.Event()

        def stop_after_one(stage, message, done=0, total=0):
            if stage == "scan" and done >= 1:
                cancel.set()

        with self.assertRaises(OperationCancelled):
            wsl.receive(self.repo, io.BytesIO(wire), "cancelled", "wsl:Ubuntu", 1024,
                        None, lambda: None, progress=stop_after_one, cancel=cancel)
        self.assertFalse(store.object_path(self.repo, digest(raw)).exists())

    def test_linux_worker_with_raw_binary_and_index_only(self):
        raw = bytes(range(256))*5000 + b"\n\x1a\x00"
        (self.src / "测试.bin").write_bytes(raw)
        args = dict(root=str(self.src), limit=4, job=None, action="collect")
        p = subprocess.run([sys.executable, "-B", "-S", "-X", "utf8", "-m", "tracefs.worker"],
                           input=line(**args), cwd=PROJECT, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(digest(raw).encode(), p.stdout)
        self.assertNotIn(raw, p.stdout)
        self.assertIn(b"old", p.stdout)

    def test_case_sensitive_history_with_selective_restore_and_no_wakeup(self):
        wire = line(root="/tmp/案例")
        for name, data in (("A", b"one"), ("a", b"two"), ("图.png", b"\x00\xff\n\x1a")):
            wire += line(path=name, size=len(data), saved=True) + data + line(sha256=digest(data))
        self.transfer(wire + line(done=True))
        self.assertEqual(self.cli("trace", digest(b"one"))["matches"][0]["state"], "last_seen")
        self.assertEqual(len(self.cli("search", "env:wsl:Ubuntu")["candidates"]), 3)
        target = self.base / "out"
        self.cli("restore", "linux", "--to", target, code=1)
        self.assertFalse(target.exists())
        self.cli("restore", "linux", "--to", target, "--file", "a")
        self.assertEqual((target / "a").read_bytes(), b"two")
        self.assertEqual(self.cli("trace", digest(b"\x00\xff\n\x1a"))["archive"], "verified")

    def test_cutoff_bad_hash_and_rejected_stream_keep_previous_scan(self):
        self.snap()
        header = line(root="/tmp/q") + line(path="p", size=3, saved=True)
        for stream in (header+b"ab", header+b"abc"+line(sha256=digest(b"bad"))+line(done=True),
                       header+b"abc"+line(sha256=digest(b"abc")), line(error="offline"),
                       line(root="/tmp/q")+line(path="../x", size=0, saved=True)):
            with self.assertRaises(ValueError):
                self.transfer(stream)
        self.assertEqual([r["label"] for r in self.cli("list")["snapshots"]], ["V1"])
        self.assertFalse(self.cli("trace", digest(b"abc"))["matches"])

    def test_wsl_rejects_relative_paths_without_launching(self):
        data = self.cli("snapshot", "demo", "--wsl", "Ubuntu", "--label", "bad", code=1)
        self.assertIn("Linux 绝对路径", data["error"])
        self.assertFalse(self.repo.exists())

    def test_mounted_archive_and_mixed_case_host_path_cannot_overlap(self):
        from pathlib import PureWindowsPath
        from tracefs import wsl
        with self.assertRaisesRegex(ValueError, "相互包含"):
            wsl.source_path(PureWindowsPath("C:/Test/Repo"), "/mnt/c/test")

    def test_linux_inputs_preserve_distinct_case_before_restoration(self):
        from tracefs.cli import parser
        from tracefs.experiment import declaration
        args = parser().parse_args(["run", "/tmp/case", "--label", "X", "--wsl", "Ubuntu",
                                    "--run", "A", "--script", "a.py", "--input", "A.txt",
                                    "--input", "a.txt", "--output", "sum"])
        job = declaration(args.run, args.script, args.input, args.config, args.output,
                          linux=bool(args.wsl))
        self.assertEqual(job["roles"]["inputs"], ["A.txt", "a.txt"])
