"""Content-addressed data lineage built from recorded successful runs.

Lineage is derived, never inferred: an edge exists only when a successful
run declared an upstream path as script, input or config and a downstream
path as output in the same snapshot.  Paths are joined through their
SHA-256 content, so a renamed copy participates in the same graph.  Static
analysis of a script is deliberately not used here; a candidate discovered
by reading source code is not evidence that a run actually used the file.
"""
from collections import defaultdict, deque
from pathlib import Path

from . import record, store
from .history import read_view


def resolve(query):
    """Resolve a CLI query (existing file or full SHA-256) to a digest."""
    text = str(query).strip()
    if store.SHA.fullmatch(text):
        return text.lower()
    path = Path(text)
    if path.is_file():
        return store.sha256(path)
    raise ValueError(f"找不到普通文件，也不是完整 SHA-256：{text}")


def _run_files(db):
    return db.execute(
        """
        SELECT r.id AS run_id, r.run, r.environment, r.snapshot, s.label,
               f.role, f.path, v.sha256
        FROM runs r
        JOIN run_files f ON f.run_id = r.id
        JOIN versions v ON v.snapshot = f.snapshot AND v.path = f.path
        JOIN snapshots s ON s.id = r.snapshot
        WHERE r.status = 'success'
        ORDER BY r.id, f.rowid
        """
    ).fetchall()


def edges(db):
    """Return every edge declared by a successful run, with its run evidence."""
    runs = {}
    for row in _run_files(db):
        run = runs.setdefault(
            row["run_id"],
            dict(run_id=row["run_id"], run=row["run"], environment=row["environment"],
                 label=row["label"], snapshot=row["snapshot"], inputs=[], outputs=[]),
        )
        item = dict(role=row["role"], path=row["path"], sha256=row["sha256"])
        (run["outputs"] if row["role"] == "output" else run["inputs"]).append(item)

    result = []
    for run in runs.values():
        seen = set()
        for upstream in run["inputs"]:
            for output in run["outputs"]:
                key = (upstream["role"], upstream["path"], upstream["sha256"],
                       output["path"], output["sha256"])
                if key in seen:
                    continue
                seen.add(key)
                result.append(
                    dict(source=upstream["sha256"], target=output["sha256"],
                         run=run["run"], run_id=run["run_id"],
                         environment=run["environment"], label=run["label"],
                         source_role=upstream["role"], source_path=upstream["path"],
                         target_path=output["path"])
                )
    return result


def neighbors(db, sha256, direction="upstream", limit=12, offset=0):
    """Page through one hop of successful runs without building the full graph.

    The caller can follow source (upstream) or target (downstream) digests.
    Paths are catalog entries only. Never resolve user input as a live file.
    """
    if not isinstance(sha256, str) or not store.SHA.fullmatch(sha256):
        raise ValueError("请提供完整 SHA-256")
    if direction not in ("upstream", "downstream"):
        raise ValueError("方向必须是 upstream 或 downstream")
    if (type(limit) is not int or not 1 <= limit <= 1000 or
            type(offset) is not int or not 0 <= offset < 2 ** 63):
        raise ValueError("分页范围无效")
    digest = sha256.lower()
    # Anchor the indexed lookup on the requested side. Otherwise SQLite can
    # visit every file in the snapshot for each path sharing this digest.
    # Unary + keeps the second run_files lookup on its run_id primary key
    # while still checking that both roles belong to the same snapshot.
    version, first, other, peer = (("dst", "o", "i", "src") if direction == "upstream"
                                   else ("src", "i", "o", "dst"))
    joins = f"""
        FROM versions {version}
        CROSS JOIN run_files {first}
          ON {first}.snapshot={version}.snapshot AND {first}.path={version}.path
        CROSS JOIN runs r ON r.id={first}.run_id AND r.snapshot={first}.snapshot
        CROSS JOIN run_files {other} ON {other}.run_id=r.id AND +{other}.snapshot=r.snapshot
        CROSS JOIN versions {peer}
          ON {peer}.snapshot={other}.snapshot AND {peer}.path={other}.path
        CROSS JOIN snapshots s ON s.id=r.snapshot
        WHERE {version}.sha256=? AND r.status='success'
          AND i.role IN ('script','input','config') AND o.role='output'
    """
    with read_view(db):
        total = db.execute("SELECT count(*) " + joins, (digest,)).fetchone()[0]
        evidence = ("CASE WHEN EXISTS(SELECT 1 FROM observations obs WHERE obs.run_id=r.id) "
                    "THEN 'observed' ELSE 'manual' END" if record.has_log(db) else "'manual'")
        select = f"""
            SELECT src.sha256 AS source, dst.sha256 AS target, r.run, r.id AS run_id,
                   r.environment, s.label, i.role AS source_role, i.path AS source_path,
                   o.path AS target_path, {evidence} AS evidence
        """
        items = [dict(row) for row in db.execute(
            select + joins + "ORDER BY r.id, i.rowid, o.rowid LIMIT ? OFFSET ?",
            (digest, limit, offset))]
    end = offset + len(items)
    return dict(items=items, total=total, next_offset=end if end < total else None,
                offset=offset, sha256=digest, direction=direction)


def _nodes(db, digests):
    result = {
        text: dict(sha256=text, name=text[:12], size=None, paths=[])
        for text in digests
    }
    if not digests:
        return result
    placeholders = ",".join("?" for _ in digests)
    rows = db.execute(
        f"""
        SELECT v.sha256, v.path, s.label, s.environment, s.root, s.created, c.size
        FROM versions v
        JOIN snapshots s ON s.id = v.snapshot
        JOIN contents c ON c.sha256 = v.sha256
        WHERE v.sha256 IN ({placeholders})
        ORDER BY s.id DESC, v.path
        """,
        list(digests),
    ).fetchall()
    for row in rows:
        node = result[row["sha256"]]
        node["name"] = row["path"].rsplit("/", 1)[-1]
        node["size"] = row["size"]
        node["paths"].append(
            dict(path=row["path"], label=row["label"], environment=row["environment"],
                 root=row["root"], created=row["created"])
        )
    return result


def _walk(edge_list, start, direction, depth):
    forward = defaultdict(set)
    backward = defaultdict(set)
    for edge in edge_list:
        forward[edge["source"]].add(edge["target"])
        backward[edge["target"]].add(edge["source"])
    visited = {start: 0}
    traversed = set()
    queue = deque([(start, 0)])
    while queue:
        node, level = queue.popleft()
        if depth is not None and level >= depth:
            continue
        if direction in ("upstream", "both"):
            for source in backward.get(node, ()):
                traversed.add((source, node))
                if source not in visited:
                    visited[source] = level + 1
                    queue.append((source, level + 1))
        if direction in ("downstream", "both"):
            for target in forward.get(node, ()):
                traversed.add((node, target))
                if target not in visited:
                    visited[target] = level + 1
                    queue.append((target, level + 1))
    return visited, traversed


def lineage(db, sha256, direction="both", depth=None):
    """Return the subgraph reachable from *sha256* in the requested direction.

    ``depth=None`` means no limit.  ``nodes`` includes the queried digest at
    depth 0.  Edges always point from upstream content to downstream content,
    whichever direction was traversed, and each edge keeps the run that
    declared it.
    """
    if direction not in ("upstream", "downstream", "both"):
        raise ValueError("方向必须是 upstream、downstream 或 both")
    if depth is not None and (type(depth) is not int or depth < 1):
        raise ValueError("血缘深度必须是正整数")
    digest = sha256.lower()
    edge_list = edges(db)
    visited, traversed = _walk(edge_list, digest, direction, depth)
    info = _nodes(db, visited)
    nodes = []
    for key, level in visited.items():
        node = dict(info[key], depth=level)
        nodes.append(node)
    nodes.sort(key=lambda node: (node["depth"], node["name"], node["sha256"]))
    selected = [edge for edge in edge_list if (edge["source"], edge["target"]) in traversed]
    return dict(sha256=digest, direction=direction, depth=depth, nodes=nodes,
                edges=selected)


def trace_ancestors(db, sha256, depth=None):
    """Upstream nodes (scripts, inputs and configs), excluding the query."""
    data = lineage(db, sha256, "upstream", depth)
    return [node for node in data["nodes"] if node["depth"] > 0]


def trace_descendants(db, sha256, depth=None):
    """Downstream outputs, excluding the query."""
    data = lineage(db, sha256, "downstream", depth)
    return [node for node in data["nodes"] if node["depth"] > 0]


def find_affected_outputs(db, sha256, depth=None):
    """Outputs that would be affected if this content changed.

    Since every forward edge targets an output, this is the downstream set.
    """
    return trace_descendants(db, sha256, depth)


def compare_lineage(db, a, b, depth=None):
    """Compare the upstream ancestry of two content digests (including self)."""
    left = {node["sha256"] for node in trace_ancestors(db, a, depth)} | {a.lower()}
    right = {node["sha256"] for node in trace_ancestors(db, b, depth)} | {b.lower()}
    common = _nodes(db, left & right)
    only_a = _nodes(db, left - right)
    only_b = _nodes(db, right - left)

    def listed(mapping):
        return sorted(mapping.values(), key=lambda node: (node["name"], node["sha256"]))

    return dict(a=a.lower(), b=b.lower(), depth=depth,
                common=listed(common), only_a=listed(only_a), only_b=listed(only_b))


def _mermaid_text(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "'").replace("\n", " "))


def mermaid(data):
    """Render a lineage result as a self-contained Mermaid flowchart."""
    lines = ["flowchart LR"]
    ids = {}
    for index, node in enumerate(data["nodes"]):
        ident = f"n{index}"
        ids[node["sha256"]] = ident
        label = _mermaid_text(node["name"]) + "<br/>" + node["sha256"][:10]
        lines.append(f'    {ident}["{label}"]')
    grouped = defaultdict(list)
    for edge in data["edges"]:
        grouped[(edge["source"], edge["target"])].append(edge["run"])
    for (source, target), runs in sorted(grouped.items()):
        label = ", ".join(dict.fromkeys(runs))
        if label:
            lines.append(f'    {ids[source]} -->|"{_mermaid_text(label)}"| {ids[target]}')
        else:
            lines.append(f"    {ids[source]} --> {ids[target]}")
    if data["sha256"] in ids:
        lines.append(f"    class {ids[data['sha256']]} query")
        lines.append("    classDef query fill:#fff3bf,stroke:#f08c00,stroke-width:2px")
    return "\n".join(lines)
