"""`braingent mcp`: the protocol answers, and an id cannot climb out of the repo."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import mcp_server as mcp
import sessions_server as srv


def test_handshake_and_tool_list():
    r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"}})
    assert r["result"]["protocolVersion"] == "2025-03-26"
    assert mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    names = [t["name"] for t in mcp.handle({"jsonrpc": "2.0", "id": 2,
                                            "method": "tools/list"})["result"]["tools"]]
    assert names == ["search", "read", "sync_status"]
    assert mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"})["error"]["code"] == -32601


def _call(name, **args):
    return mcp.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                       "params": {"name": name, "arguments": args}})["result"]


def test_read_memory_and_refuse_traversal():
    old = srv.KNOWLEDGE_MEMORY
    with tempfile.TemporaryDirectory() as d:
        srv.KNOWLEDGE_MEMORY = Path(d) / "memory"
        (srv.KNOWLEDGE_MEMORY / "proj" / "pc").mkdir(parents=True)
        (srv.KNOWLEDGE_MEMORY / "proj" / "pc" / "a.md").write_text("hola", encoding="utf-8")
        (Path(d) / "secret.md").write_text("no", encoding="utf-8")
        try:
            assert _call("read", id="memory:proj/pc/a")["content"][0]["text"] == "hola"
            bad = _call("read", id="memory:../secret")
            assert bad["isError"] and "unknown id" in bad["content"][0]["text"]
            assert _call("read", id="what:ever")["isError"]
        finally:
            srv.KNOWLEDGE_MEMORY = old


def test_recall_skips_this_project_and_feedback_and_puts_you_first():
    old_mem, old_proj = srv.KNOWLEDGE_MEMORY, srv.project_of_cwd
    with tempfile.TemporaryDirectory() as d:
        srv.KNOWLEDGE_MEMORY = Path(d)
        for proj, mach, slug, typ in [("here", "pc", "local-one", "user"),
                                      ("other", "pc", "a-fact", "project"),
                                      ("other", "nb", "a-pref", "feedback"),
                                      ("other", "nb", "about-me", "user")]:
            (Path(d) / proj / mach).mkdir(parents=True, exist_ok=True)
            (Path(d) / proj / mach / f"{slug}.md").write_text(
                f"---\nname: {slug}\ndescription: about {slug}\nmetadata:\n  type: {typ}\n---\nbody",
                encoding="utf-8")
        srv.project_of_cwd = lambda cwd, fallback="": "here"
        try:
            block = mcp.recall_block("/x").splitlines()
            assert [b.split()[1] for b in block[1:3]] == ["memory:other/about-me",
                                                          "memory:other/a-fact"]
            assert "local-one" not in "\n".join(block)
            assert "a-pref" not in "\n".join(block)  # feedback is per project
            assert mcp.read("memory:other/a-pref").endswith("body")  # project/slug resolves
        finally:
            srv.KNOWLEDGE_MEMORY, srv.project_of_cwd = old_mem, old_proj


def test_stdio_loop_keeps_stdout_clean():
    """The real process: one line in, one JSON line out, nothing else on stdout."""
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "sync_status", "arguments": {}}}]
    out = subprocess.run([sys.executable, str(Path(__file__).parent / "cli.py"), "mcp"],
                         input="\n".join(json.dumps(m) for m in msgs) + "\n",
                         capture_output=True, text=True, timeout=60).stdout
    lines = [json.loads(x) for x in out.splitlines()]
    assert [x["id"] for x in lines] == [1, 2]
    assert not lines[1]["result"]["isError"]


if __name__ == "__main__":
    test_handshake_and_tool_list()
    test_read_memory_and_refuse_traversal()
    test_recall_skips_this_project_and_feedback_and_puts_you_first()
    test_stdio_loop_keeps_stdout_clean()
    print("ok")
