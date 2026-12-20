"""Read-only comparisons of recorded manifests. Never consult the live tree."""
from contextlib import contextmanager
from pathlib import PureWindowsPath

from . import catalog


# Only changed paths enter the grouping and sort. A one-to-one match in the
# delta is insufficient: a third copy may still exist at an unchanged path.
_CHANGES = """
WITH changes(path,old_sha,new_sha) AS (
    SELECT a.path,a.sha256,b.sha256
    FROM versions a LEFT JOIN versions b ON b.snapshot=:after AND b.path=a.path
    WHERE a.snapshot=:before AND a.sha256 IS NOT b.sha256
    UNION ALL
    SELECT b.path,NULL,b.sha256
    FROM versions b
    WHERE b.snapshot=:after AND NOT EXISTS (
        SELECT 1 FROM versions a WHERE a.snapshot=:before AND a.path=b.path
    )
),
pairs AS (
    SELECT coalesce(old_sha,new_sha) AS digest,
           max(CASE WHEN old_sha IS NOT NULL THEN path END) AS src,
           max(CASE WHEN new_sha IS NOT NULL THEN path END) AS dest
    FROM changes WHERE :same_source AND (old_sha IS NULL OR new_sha IS NULL)
    GROUP BY digest HAVING count(old_sha)=1 AND count(new_sha)=1
)
SELECT d.path,d.old_sha,d.new_sha,p.src,p.dest
FROM changes d LEFT JOIN pairs p
    ON (d.old_sha IS NULL OR d.new_sha IS NULL)
   AND p.digest=coalesce(d.old_sha,d.new_sha)
   AND NOT EXISTS (
       SELECT 1 FROM versions v WHERE v.sha256=p.digest AND
           ((v.snapshot=:before AND v.path<>p.src) OR (v.snapshot=:after AND v.path<>p.dest))
   )
ORDER BY d.path
"""


@contextmanager
def read_view(db):
    """Keep the labels, skipped paths, counts and page in one SQLite view."""
    if db.in_transaction:
        yield
        return
    db.execute("BEGIN")
    try:
        yield
    finally:
        db.rollback()


def _pagination(offset, limit):
    if type(offset) is not int or not 0 <= offset < 2**63:
        raise ValueError("偏移量必须是非负整数")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("每页应为 1 到 1000 项")


def _page(rows, total, offset):
    end = offset + len(rows)
    return dict(rows=rows, total=total, offset=offset,
                next_offset=end if end < total else None)


def _relative(path):
    if (not isinstance(path, str) or not path or "\x00" in path
            or PureWindowsPath(path).anchor or ".." in PureWindowsPath(path).parts
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise ValueError("请使用归档中的相对文件路径")
    return path


def _skipped(db, snapshot):
    if not catalog._has_table(db, "skipped"):
        return set()
    return {r[0] for r in db.execute("SELECT path FROM skipped WHERE snapshot=?", (snapshot,))}


def _unknown(path, skipped):
    """An absent descendant is inconclusive when its directory was skipped."""
    if not skipped:
        return False
    if "." in skipped:
        return True
    while path:
        if path in skipped:
            return True
        path = path.rpartition("/")[0]
    return False


def compare_snapshots(db, before, after, *, offset=0, limit=100, kind=""):
    """Count all recorded differences and page only changes of the requested kind.

    A move is an inference from unique content within a single source, not an
    observed filesystem operation. Missing entries hidden by skipped paths are
    counted separately rather than being called additions or deletions.
    """
    _pagination(offset, limit)
    if kind not in ("", "added", "removed", "modified", "moved"):
        raise ValueError("请选择全部变化、新增、删除、修改或疑似移动")
    with read_view(db):
        a = catalog.by_label(db, before)
        b = catalog.by_label(db, after)
        same = a["root"] == b["root"] and a["environment"] == b["environment"]
        left, right = _skipped(db, a["id"]), _skipped(db, b["id"])
        original = db.execute("SELECT count(*) FROM versions WHERE snapshot=?", (a["id"],))
        summary = dict(added=0, removed=0, modified=0, moved=0, unchanged=original.fetchone()[0])
        rows, total, uncertain = [], 0, 0
        params = dict(before=a["id"], after=b["id"], same_source=same)
        for path, old, new, src, dest in db.execute(_CHANGES, params):
            if old is not None:
                summary["unchanged"] -= 1
            if (old is None and _unknown(path, left)) or (new is None and _unknown(path, right)):
                uncertain += 1
                continue
            old_path = path if old is not None else ""
            if src is not None and not _unknown(src, right) and not _unknown(dest, left):
                if path == src:
                    continue  # Emit one row at the destination's sort position.
                change, old_path, old = "moved", src, new
            elif old is None:
                change = "added"
            elif new is None:
                change = "removed"
            else:
                change = "modified"
            summary[change] += 1
            if kind and change != kind:
                continue
            if offset <= total < offset + limit:
                rows.append(dict(kind=change, path=_relative(path),
                                 old_path=_relative(old_path) if old_path else "",
                                 before_sha256=old or "", after_sha256=new or ""))
            total += 1
    warnings = []
    if not same:
        warnings.append("快照的目录或环境不同，仅比较相对路径，不推断移动。")
    if left or right:
        warnings.append(f"两份快照分别跳过 {len(left)} 和 {len(right)} 项，"
                        f"已排除 {uncertain} 个无法判定变化的文件。")
    return dict(_page(rows, total, offset), before=before, after=after, summary=summary,
                same_source=same, complete=not (left or right), before_skipped=len(left),
                after_skipped=len(right), uncertain=uncertain, warnings=warnings)


def file_history(db, label, path, *, offset=0, limit=100):
    """List occurrences at this exact path in the anchor's source, newest first."""
    _pagination(offset, limit)
    with read_view(db):
        anchor = catalog.by_label(db, label)
        if isinstance(path, str) and not anchor["environment"].startswith("wsl:"):
            path = path.replace("\\", "/")
        args = (anchor["environment"], anchor["root"], _relative(path))
        source = """
            FROM snapshots s JOIN versions v ON v.snapshot=s.id
            JOIN contents c ON c.sha256=v.sha256
            WHERE s.environment=? AND s.root=? AND v.path=?"""
        total = db.execute("SELECT count(*)" + source, args).fetchone()[0]
        query = ("SELECT s.label,v.path,v.sha256,c.size,c.archived,s.created" + source
                 + " ORDER BY s.created DESC,s.id DESC LIMIT ? OFFSET ?")
        rows = [dict(r) for r in db.execute(query, (*args, limit, offset))]
    return dict(_page(rows, total, offset), label=label, path=path)
