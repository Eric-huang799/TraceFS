from .test_archive import Workspace, digest


class WorkbenchCase(Workspace):
    def start(self):
        from tracefs.workbench import Session
        self.snap("原版")
        app = Session(self.base/"private")
        app.open(self.repo)
        return app

    def test_scope_and_verified_text(self):
        app = self.start()
        self.assertEqual(app.find(kind="code")["total"], 1)
        self.assertEqual(app.find(label="原版", text="ext:csv")["total"], 1)
        row = app.find(text=digest(b"print(1)\n"))["rows"][0]
        info=app.inspect(row)
        self.assertEqual(info["preview"]["text"], "print(1)\n")
        self.assertEqual(info["state"], "current")
        obj=next(p for p in self.objects() if p.read_bytes()==b"print(1)\n")
        obj.write_bytes(b"not valid")
        self.assertIsNone(app.inspect(row)["preview"])

    def test_restore_requires_current_ticket_and_rechecks(self):
        app=self.start()
        file=app.find(text="loss")["rows"][0]
        dest=self.base/"恢复"
        token=app.plan(file,str(dest),False)["token"]
        self.assertFalse(dest.exists())
        with self.assertRaises(ValueError):
            app.apply("bad")
        token=app.plan(file,str(dest),False)["token"]
        app.open(self.repo)
        with self.assertRaises(ValueError):
            app.apply(token)
        token=app.plan(file,str(dest),False)["token"]
        self.assertEqual(app.apply(token)["verified"],1)
        self.assertEqual((dest/"loss.png").read_bytes(),b"old")
        with self.assertRaises(ValueError):
            app.apply(token)

    def test_selection_persistence_and_pagination(self):
        from tracefs.workbench import Session
        for i in range(58):
            (self.src/f"data{i:03}.txt").write_text("data")
        app=self.start()
        self.assertEqual(app.find(page=1)["total"],61)
        self.assertEqual(len(app.find(page=1)["rows"]),11)
        self.assertEqual(Session(app.home).start()["repo"], str(self.repo))
        self.assertFalse(app.find(text=digest(b"unknown"))["rows"])
        with self.assertRaises(ValueError):
            app.find(kind="unsupported")
        with self.assertRaises(ValueError):
            app.open(self.src)
        self.assertEqual(app.find()["total"],61)

    def test_preview_bounds_and_csv_content(self):
        import struct
        (self.src/"sample.csv").write_bytes('a,b\r\n1,"x,y"\r\n'.encode())
        (self.src/"wide.png").write_bytes(b"\x89PNG\r\n\x1a\n"+b"\0"*8+struct.pack(">II",65000,400))
        (self.src/"ok.gif").write_bytes(b"GIF89a"+struct.pack("<HH",48,32))
        app=self.start()
        def get(name):
            return app.inspect(app.find(text=name)["rows"][0])["preview"]
        self.assertEqual(get("sample.csv")["table"],[["a","b"],["1","x,y"]])
        self.assertIsNone(get("wide.png"))
        self.assertEqual(get("ok.gif")["w"],48)

    def test_path_file_filters_and_numeric_sort(self):
        app=self.start()
        self.assertEqual(app.find(order="size",desc=True)["rows"][0]["path"],"plot.py")
        self.assertEqual(app.find(text="ext:csv",kind="images")["total"],0)
        self.assertEqual(app.find(text=str(self.src/"loss.png"),file=True)["total"],1)
        self.assertEqual(app.find(text="path:demo")["total"],3)
