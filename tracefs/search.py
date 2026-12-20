"""File-only query subset. Compile terms to parameterized SQLite filters."""
import re


TOKEN = re.compile(r'\||(?:[^\s"|]+|"[^"]*")+')
LATEST = """s.id=(SELECT max(t.id) FROM snapshots t
                  WHERE t.environment=s.environment AND t.root=s.root)"""


def match_text(column, value, params):
    value = value.casefold()
    if "*" not in value and "?" not in value:
        params.append(value)
        return f"instr({column}, ?) > 0"
    # LIKE matches the whole string. Escape SQL's own wildcard characters.
    escaped = value.replace("~", "~~").replace("_", "~_").replace("%", "~%")
    params.append(escaped.replace("*", "%").replace("?", "_"))
    return f"{column} LIKE ? ESCAPE '~'"


def predicate(token, params, *, relative_only=False):
    field, colon, value = token.replace('"', "").partition(":")
    if not colon:
        field, value = "file", field
    field = field.casefold()
    if field == "file":
        return match_text("v.name_key", value, params)
    if field == "path":
        column = "fold_path(v.path)" if relative_only else "fold_path(s.root || '/' || v.path)"
        return match_text(column, value.replace("\\", "/"), params)
    if field == "ext":
        choices = value.casefold().split(";")
        params.extend(choices)
        return "v.extension IN (" + ",".join("?" for _ in choices) + ")"
    if field in ("snap", "env"):
        params.append(value)
        return "s.label=?" if field == "snap" else "s.environment=?"
    if field == "run":
        params.append(value)
        # Resolve a small set of output rows once, not once per indexed version.
        return """v.rowid IN (
            SELECT a.rowid FROM runs r JOIN run_files f ON f.run_id=r.id
            JOIN versions a ON a.snapshot=f.snapshot AND a.path=f.path
            WHERE r.run=? AND r.status='success' AND f.role='output'
        )"""
    raise ValueError(f"未知查询字段 {field}")


def filters(expression, *, relative_only=False):
    """Precedence from QL-060. Each adjacent group is a disjunction."""
    if expression.count('"') % 2:
        raise ValueError("查询中的双引号未闭合")
    groups, params = [], []
    join_next = False
    for token in TOKEN.findall(expression):
        if token == "|":
            if join_next or not groups:
                raise ValueError("竖线左侧缺少条件")
            join_next = True
            continue
        if token == "!":
            raise ValueError("请在 ! 后紧跟条件")
        if not join_next:
            groups.append([])
        clause = predicate(token.removeprefix("!"), params, relative_only=relative_only)
        groups[-1].append(f"NOT ({clause})" if token.startswith("!") else clause)
        join_next = False
    if join_next:
        raise ValueError("竖线右侧缺少条件")
    return ["(" + " OR ".join(g) + ")" for g in groups], params


def search(db, expression="", latest=False, count=False, limit=50, offset=0, *, relative_only=False):
    if not 1 <= limit <= 1000 or offset < 0:
        raise ValueError("每页应为 1 到 1000 项，偏移量不能为负")
    clauses, params = filters(expression, relative_only=relative_only)
    if latest:
        clauses.append(LATEST)
    db.create_function("fold_path", 1, lambda s: s.replace("\\", "/").casefold(),
                       deterministic=True)
    sql = " FROM versions v JOIN snapshots s ON s.id=v.snapshot"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    if count:
        return {"count": db.execute("SELECT count(*)" + sql, params).fetchone()[0]}
    fields = "SELECT s.label,s.environment,s.root,v.path,v.sha256"
    order = " ORDER BY v.name_key,v.path,v.snapshot DESC LIMIT ? OFFSET ?"
    rows = db.execute(fields + sql + order, [*params, limit, offset])
    return {"candidates": [dict(r) for r in rows]}
