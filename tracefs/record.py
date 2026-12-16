"""Explicit declarations about a captured version, never inferred from timing."""
from .catalog import by_label


def record(db, label, run, script, inputs, configs, outputs, status="success", observed=None):
    snap = by_label(db, label)
    if not run.strip() or (status == "success" and not outputs):
        raise ValueError("运行编号不能为空，成功运行至少要有一项输出")
    if db.execute("SELECT 1 FROM runs WHERE environment=? AND run=?",
                  (snap["environment"], run)).fetchone():
        raise ValueError(f"该环境已有此运行编号 {run}")
    rid = db.execute("INSERT INTO runs(snapshot,environment,run,status) VALUES(?,?,?,?)",
                     (snap["id"], snap["environment"], run, status)).lastrowid
    for role, names in [("script", [script]), ("input", inputs),
                        ("config", configs), ("output", outputs)]:
        for name in names:
            path = name if snap["environment"].startswith("wsl:") else name.replace("\\", "/")
            found = db.execute("SELECT 1 FROM versions WHERE snapshot=? AND path=?",
                               (snap["id"], path)).fetchone()
            if not found:
                raise ValueError(f"快照 {label} 中未找到 {path}")
            db.execute("INSERT INTO run_files VALUES(?,?,?,?)", (rid, snap["id"], path, role))
    if observed is not None:
        for path, kind in observed.get("changes", {}).items():
            db.execute("INSERT INTO output_evidence VALUES(?,?,?)",(rid,path,kind))
        log(db, snap["environment"], snap["root"], label, observed, rid)
    return dict(label=label, run=run, status=status,
                evidence="observed" if observed else "manual")


def log(db, env, root, label, observation, rid=None, error=None):
    db.execute("""INSERT INTO observations(run_id,environment,root,label,run,started,finished,error)
                  VALUES(?,?,?,?,?,?,?,?)""",
               (rid, env, str(root), label, observation["run"], observation["started"],
                observation["finished"], error))


def bind(db, sid, label, observation):
    for name, expected in observation["before"].items():
        match = db.execute("SELECT sha256 FROM versions WHERE snapshot=? AND path=?",
                           (sid, name)).fetchone()
        if not match or match["sha256"] != expected:
            raise ValueError(f"采集时输入或脚本已变化 {name}")
    for name, expected in observation["after"].items():
        match = db.execute("SELECT sha256 FROM versions WHERE snapshot=? AND path=?",
                           (sid, name)).fetchone()
        if not match or match["sha256"] != expected:
            raise ValueError(f"采集时输出发生变化 {name}")
    result = record(db, label, observation["run"], **observation["roles"], observed=observation)
    return dict(result, verified_inputs=len(observation["before"]),
                started=observation["started"], finished=observation["finished"])


def has_log(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observations'").fetchone()


def history(db):
    events = []
    if has_log(db):
        events = [dict(r) for r in db.execute("""
            SELECT run,environment,root,label,started,finished,error,'observed' evidence,
                   CASE WHEN run_id IS NULL THEN 'failed' ELSE 'success' END status
            FROM observations ORDER BY id
        """)]
    sql = """SELECT r.run,s.environment,s.root,s.label,r.status,'manual' evidence
             FROM runs r JOIN snapshots s ON r.snapshot=s.id"""
    if has_log(db):
        sql += " WHERE NOT EXISTS(SELECT 1 FROM observations o WHERE o.run_id=r.id)"
    events.extend(dict(r) for r in db.execute(sql + " ORDER BY r.id"))
    return {"runs": events}


def sources(db, digest):
    hits = db.execute("""
        SELECT DISTINCT r.id, r.run, s.environment, s.label, s.root
        FROM versions v JOIN run_files f USING(snapshot,path)
        JOIN runs r ON r.id=f.run_id JOIN snapshots s ON s.id=v.snapshot
        WHERE v.sha256=? AND f.role='output' AND r.status='success'
        ORDER BY r.id
    """, (digest,))
    results = []
    logged = has_log(db)
    evidence = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='output_evidence'").fetchone()
    for row in hits:
        run = dict(row)
        info = db.execute("SELECT started,finished FROM observations WHERE run_id=?",
                          (row["id"],)).fetchone() if logged else None
        run["evidence"] = "observed" if info else "manual"
        if evidence and info:
            run["changes"] = dict(db.execute("SELECT path,change_kind FROM output_evidence WHERE run_id=?", (row["id"],)))
        if info:
            run.update(dict(info))
        files = db.execute("""
            SELECT f.role,f.path,v.sha256 FROM run_files f JOIN versions v USING(snapshot,path)
            WHERE f.run_id=? ORDER BY f.rowid
        """, (run.pop("id"),))
        run["files"] = [dict(f) for f in files]
        results.append(run)
    return results
