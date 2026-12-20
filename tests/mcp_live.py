"""Optional real stdio integration test. All persistent paths point to a disposable workspace."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tracefs import bundled
from tracefs.version import VERSION
from tracefs.visual import VisualSession
from winbuild.check_assets import generate


def build_index(profile, gallery):
    session = VisualSession(profile)
    try:
        session.dispatch("select",path=str(gallery))
        until = time.monotonic()+180
        while True:
            state = session.status()
            if state["available"]:
                break
            if state["verify_error"] and not state["verifying"]:
                raise AssertionError(state["verify_error"])
            if time.monotonic() >= until:
                raise AssertionError("visual verification timeout")
            time.sleep(.1)
        session.dispatch("build")
        until = time.monotonic()+240
        while (s:=session.status())["busy"] and time.monotonic()<until:
            time.sleep(.1)
        assert not s["error"] and s["info"]["total"]==4, s["error"]
    finally:
        session.close()


async def check(args, tmp):
    folder = generate(tmp)
    repo = bundled.prepare(tmp/"archive",folder)
    params = ["--folder",str(folder),"--repo",str(repo)]
    exe = str(args.exe.resolve()) if args.exe else sys.executable
    if args.visual:
        await asyncio.to_thread(build_index,tmp/"TraceFS",folder)
        params.extend(["--gallery",str(folder)])
    if args.snapshot:
        params.append("--allow-snapshot")
    if not args.exe:
        params = ["-B","-X","utf8","-m","tracefs.mcp_server",*params]
    env = dict(os.environ,LOCALAPPDATA=str(tmp),TRACEFS_VISUAL_PYTHON=sys.executable)
    server = StdioServerParameters(command=exe,args=params,env=env)
    async with stdio_client(server) as (reader, writer), ClientSession(reader,writer) as session:
        hello=await session.initialize()
        assert hello.serverInfo.version==VERSION,hello.serverInfo
        tools=(await session.list_tools()).tools
        names=sorted(t.name for t in tools)
        assert all(t.annotations.readOnlyHint and not t.annotations.destructiveHint
                   for t in tools if t.name!="tracefs_snapshot_create")
        expected_tools = {"tracefs_find_files", "tracefs_search_archive", "tracefs_trace_output",
                          "tracefs_compare_snapshots", "tracefs_file_history", "tracefs_get_lineage"}
        if args.visual:
            expected_tools.add("tracefs_search_images")
        if args.snapshot:
            expected_tools.add("tracefs_snapshot_create")
        assert names == sorted(expected_tools), names

        async def query(name, **kw):
            data = await session.call_tool("tracefs_"+name,kw)
            assert not data.isError,data.content
            result=data.structuredContent
            assert result is not None and "data:image/" not in str(result)
            assert str(tmp) not in json.dumps(result, ensure_ascii=False).replace("\\\\", "\\")
            return result

        webp=await query("find_files",query="file: ext:webp")
        png=await query("find_files",query="ext:png",limit=1)
        page2=await query("find_files",query="ext:png",offset=png["next_offset"],limit=1)
        assert png["items"][0]["path"]!=page2["items"][0]["path"]
        archive=await query("search_archive",query="loss ext:png")
        assert len(archive["items"])==3
        by_label={item["label"]:item["sha256"] for item in archive["items"]}
        first=await query("trace_output",sha256=by_label["V1"])
        second=await query("trace_output",sha256=by_label["V2"])
        runs=[r for r in first["items"] if r["kind"]=="run"]
        scripts=[it for it in runs[0]["files"] if it["role"]=="script"]
        data=[it for it in runs[0]["files"] if it["role"]=="input"]
        newest=await query("search_archive",query="loss ext:png",latest=True)
        answers=[
            str(png["total"]),str(archive["total"]),str(len(set(by_label.values()))),
            str(first["successful_runs"]),str(second["successful_runs"]),
            ",".join(sorted(r["run"] for r in runs)),scripts[0]["path"],data[0]["path"],
            str(newest["total"]),webp["items"][0]["path"],
        ]
        expected=[p.findtext("answer") for p in ET.parse(Path(__file__).with_name("mcp_eval.xml")).getroot()]
        assert answers==expected,(answers,expected)
        assert (await session.call_tool("tracefs_trace_output",{"sha256":"bad"})).isError
        assert (await session.call_tool("tracefs_search_archive",{"query":"a","limit":51})).isError
        delta=await query("compare_snapshots", before="V1", after="V2", kind="modified")
        assert {r["path"] for r in delta["items"]} == {"plot.py", "loss.png"}
        assert delta["complete"] and delta["summary"]["unchanged"] == 1
        history=await query("file_history", label="V1", path="loss.png", limit=1)
        assert history["total"] == 2 and history["items"][0]["label"] == "V2"
        older=await query("file_history", label="V1", path="loss.png", offset=history["next_offset"])
        assert older["items"][0]["label"] == "V1"
        parents=await query("get_lineage", sha256=by_label["V1"])
        assert parents["total"] == 4
        assert {r["source_role"] for r in parents["items"]} == {"script", "input"}
        children=await query("get_lineage", sha256=data[0]["sha256"], direction="downstream")
        assert {r["target"] for r in children["items"]} == set(by_label.values())
        assert (await session.call_tool("tracefs_file_history",{"label":"V1","path":"../outside"})).isError
        if args.snapshot:
            snap=await query("snapshot_create",label="agent-live")
            assert snap["label"]=="agent-live" and snap["files"]>0, snap
            assert str(tmp) not in str(snap)
        if args.visual:
            visual=await query("search_images",query="蓝色折线 ext:webp")
            assert visual["items"][0]["path"]=="formats/curve.WEBP"
            ref=await query("search_images",reference="V1/loss.png")
            assert ref["items"][0]["sha256"]==by_label["V1"]
            assert (await query("trace_output",sha256=ref["items"][0]["sha256"]))["successful_runs"]==2
            mixed=await query("search_images",reference="formats/curve.jpg",query="蓝色 ext:webp")
            assert mixed["total"]==1
            assert (await query("search_images",query="蓝色 ext:gif"))["total"]==0
            assert (await session.call_tool("tracefs_search_images",{"reference":"../outside.png"})).isError
        print(json.dumps(dict(version=VERSION,tools=names,checks=len(answers),audit_checks=3,visual=args.visual,
                              packaged=bool(args.exe),passed=True)),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--exe",type=Path)
    parser.add_argument("--visual",action="store_true")
    parser.add_argument("--snapshot",action="store_true")
    with tempfile.TemporaryDirectory() as work:
        asyncio.run(asyncio.wait_for(check(parser.parse_args(),Path(work)),timeout=420))
