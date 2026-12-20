"""Isolated live stdio checks for managed grants, with an optional frozen Agent."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tracefs import catalog, mcp_setup


async def check(root, executable=None):
    home, source, repo = root / "TraceFS", root / "source", root / "archive"
    source.mkdir()
    (source / "report.csv").write_text("sample", encoding="utf8")
    catalog.snapshot(repo, source, "A")
    program = executable.resolve() if executable else Path(sys.executable)
    env = dict(os.environ, LOCALAPPDATA=str(root), USERPROFILE=str(root), HOME=str(root))
    with patch.object(Path, "home", return_value=root), \
            patch.object(mcp_setup, "agent_exe", return_value=program):
        grant = mcp_setup.save(home, enabled=True, folder=str(source), repo=str(repo),
                               snapshot=True, duration_minutes=60)
        client = json.loads(grant["config"])["mcpServers"]["tracefs"]
        assert client["args"][0] == "--managed" and len(client["args"]) == 2
        args = [] if executable else ["-B", "-X", "utf8", "-m", "tracefs.mcp_server"]
        server = StdioServerParameters(command=client["command"], args=args + client["args"], env=env)
        async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as session:
            await session.initialize()
            tools = {item.name for item in (await session.list_tools()).tools}
            assert "tracefs_snapshot_create" in tools

            async def lookup():
                return await session.call_tool("tracefs_search_archive", {"query": "report.csv"})

            before = await lookup()
            assert not before.isError and before.structuredContent["total"] == 1
            written = await session.call_tool("tracefs_snapshot_create", {"label": "B"})
            assert not written.isError, written.content
            mcp_setup.revoke(home, grant["skill_state"], "snapshot")
            denied = await session.call_tool("tracefs_snapshot_create", {"label": "C"})
            assert denied.isError and "撤销" in denied.content[0].text
            after = await lookup()
            assert not after.isError and after.structuredContent["total"] == 2
            mcp_setup.revoke(home, grant["skill_state"], "all")
            revoked = await lookup()
            assert revoked.isError and "撤销" in revoked.content[0].text
            fresh = mcp_setup.save(home, enabled=True, repo=str(repo))
            assert fresh["config"] != grant["config"]
            assert (await lookup()).isError
            with catalog.catalog(repo) as db:
                assert [item["label"] for item in catalog.snapshots(db)["snapshots"]] == ["A", "B"]
    print(json.dumps({"managed": True, "packaged": bool(executable), "checks": 6,
                      "passed": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="tracefs-managed-") as tmp:
        asyncio.run(asyncio.wait_for(check(Path(tmp), args.exe), timeout=90))
