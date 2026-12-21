#!/usr/bin/env python3
"""`braingent mcp`: the repo, queryable from inside a Claude Code session.

MCP over stdio is newline-delimited JSON-RPC: `initialize`, `tools/list`,
`tools/call`. That is a read loop and `json`, so it stays stdlib.

Three tools, not twenty. Engram needs a "Memory Protocol" pasted into
`CLAUDE.md` so the model remembers its 20 tools after compaction; a surface
this small does not. `search` returns ids and one line each, `read` returns the
full text of one id: the token budget is the design constraint, so the model
pays for a body only when it asked for that body.

The server lives as long as the session, which is why `search_all`'s in-process
index is enough here and the FTS5 cache in the roadmap is not needed for it.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import cli
import sessions_server as srv
import ui_data as ui

PROTOCOL = "2025-06-18"
READ_CAP = 20000   # chars; a long session is truncated, never sent whole

TOOLS = [
    {"name": "search",
     "description": "Search everything braingent syncs across the user's machines: "
                    "memories from every project, past sessions (any machine) and "
                    "vault notes. Returns ids with one line each; pass an id to `read`.",
     "inputSchema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "space-separated terms, all must match"},
         "kind": {"type": "string", "enum": ["memory", "session", "note"],
                  "description": "only this corpus"},
         "limit": {"type": "integer", "default": 10}}}},
    {"name": "read",
     "description": "Full text of one id returned by `search` "
                    "(memory:..., session:..., note:...).",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {
         "id": {"type": "string"}}}},
    {"name": "sync_status",
     "description": "Whether this machine's braingent repo is ahead of, behind or "
                    "dirty against the remote, as of the last fetch.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def _hit_id(h):
    ref = h["ref"]
    if h["kind"] == "memory":
        return f"memory:{ref['project']}/{ref['machine']}/{ref['slug']}"
    if h["kind"] == "session":
        return f"session:{ref['id']}"
    return "note:" + Path(ref["path"]).relative_to(srv.REPO_ROOT / "vault").as_posix()


def search(query, kind=None, limit=10):
    # one memory lives once per machine that wrote it: keep the newest copy
    hits, seen = [], set()
    for h in sorted((h for h in ui.search_all(query, limit=200)
                     if h["kind"] != "tool" and (not kind or h["kind"] == kind)),
                    key=lambda h: (-h["score"], -h["mtime"])):
        key = (h["ref"]["project"], h["ref"]["slug"]) if h["kind"] == "memory" else id(h)
        if key not in seen:
            seen.add(key)
            hits.append(h)
    hits = hits[:int(limit)]
    if not hits:
        return f"no hits for {query!r}"
    descs = {(p["project"], m["slug"]): m["description"]
             for p in srv.list_memory() for m in p["memories"]}
    out = []
    for h in hits:
        day = datetime.fromtimestamp(h["mtime"]).strftime("%Y-%m-%d") if h["mtime"] else ""
        desc = descs.get((h["ref"]["project"], h["ref"]["slug"])) if h["kind"] == "memory" else ""
        out.append(f"{_hit_id(h)}  {day}  {h['label']} ({h['sub']})"
                   + (f" - {desc}" if desc else ""))
    return "\n".join(out)


def _inside(root, rel):
    """`root/rel`, or None when `rel` climbs out of `root`: the id comes from
    the model, and the model can be told anything by what it read."""
    path = (root / rel).resolve()
    return path if path.is_relative_to(root.resolve()) and path.is_file() else None


def read(id):
    kind, _, rest = id.partition(":")
    if kind == "memory":
        path = _inside(srv.KNOWLEDGE_MEMORY, rest + ".md")
        if path is None and rest.count("/") == 1:  # project/slug: the newest copy
            proj, slug = rest.split("/")
            copies = [c for c in (_inside(srv.KNOWLEDGE_MEMORY, f"{proj}/{d.name}/{slug}.md")
                                  for d in (srv.KNOWLEDGE_MEMORY / proj).glob("*/")) if c]
            path = max(copies, key=lambda c: c.stat().st_mtime, default=None)
    elif kind == "note":
        path = _inside(srv.REPO_ROOT / "vault", rest)
    elif kind == "session":
        rows, _ = cli.cached_sessions()
        row, err = cli.resolve_id(rest, rows) if rest else (None, "empty id")
        if err:
            raise ValueError(ui.strip_ansi(err))
        with open(row["path"], encoding="utf-8", errors="replace") as fh:
            prompts = srv.dx.parse_lines(fh)["prompts"]
        text = f"# {row['title']} ({row['project']})\n\n" + "\n\n---\n\n".join(prompts)
        return text[:READ_CAP] + ("\n\n[truncated]" if len(text) > READ_CAP else "")
    else:
        path = None
    if path is None:
        raise ValueError(f"unknown id {id!r}")
    return path.read_text(encoding="utf-8", errors="replace")[:READ_CAP]


def sync_status():
    s = srv.sync_status(fetch=False)
    if not s["remote"]:
        return "no remote configured"
    return (f"{s['remote']} {s['branch']}: ahead {s['ahead']}, behind {s['behind']}"
            f"{', dirty' if s['dirty'] else ''} (machine {s['machine']})")


CALLS = {"search": search, "read": read, "sync_status": sync_status}

RECALL_LINES = 12
RECALL_ABOUT_YOU = 6    # of those, at most this many `user`
RECALL_DESC = 80        # chars per description; the block stays under ~2 KB


def recall_block(cwd):
    """What a `SessionStart` hook prints: memories from the user's *other*
    projects, one line each.

    This project's memories are already in context: Claude Code loads its own
    `MEMORY.md`, and `import_memory` brought the other machines' copies into
    the same directory. What it never sees is the rest of the repo. `user`
    goes first because it is about the person, so it holds in any project; the
    rest is the most recent, as a hint of what else exists. `feedback` is left
    out: Claude Code saves it per project ("menus in rows in lifestyle-app",
    "argument style for the thesis"), so in another repo it is noise, and what
    holds everywhere belongs in the global CLAUDE.md. An index, never full
    text: `read` is one call away.
    """
    here = srv.project_of_cwd(cwd)
    seen, about, other = set(), [], []
    for p in srv.list_memory():
        if p["project"] == here:
            continue
        for m in p["memories"]:
            if m["slug"] in seen or m["type"] == "feedback":
                continue
            seen.add(m["slug"])
            (about if m["type"] == "user" else other).append((p, m))
    about.sort(key=lambda x: -x[1]["mtime"])
    other.sort(key=lambda x: -x[1]["mtime"])
    picked = about[:RECALL_ABOUT_YOU]
    picked += other[:RECALL_LINES - len(picked)]
    if not picked:
        return ""
    lines = ["## From your other work (braingent)"]
    for p, m in picked:
        desc = (m["description"] or "").replace("\n", " ").replace('\\"', '"')
        if len(desc) > RECALL_DESC:
            desc = desc[:RECALL_DESC - 1] + "…"
        lines.append(f"- memory:{p['project']}/{m['slug']} [{m['type']}] {desc}")
    lines.append("Full text: the braingent `read` tool with the id; `search` for anything else.")
    return "\n".join(lines)


def handle(msg):
    """The response to one message, or None for a notification."""
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": msg.get("params", {}).get("protocolVersion", PROTOCOL),
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "braingent", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        p = msg.get("params", {})
        fn = CALLS.get(p.get("name"))
        if fn is None:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": f"unknown tool {p.get('name')!r}"}}
        try:
            text, err = fn(**(p.get("arguments") or {})), False
        except Exception as e:  # a tool error is an answer, not a dead server
            text, err = f"error: {e}", True
        result = {"content": [{"type": "text", "text": text}], "isError": err}
    else:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve():
    # stdout is the protocol: anything the engine prints goes to stderr instead
    out, sys.stdout = sys.stdout, sys.stderr
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            res = handle(json.loads(line))
        except json.JSONDecodeError:
            res = {"jsonrpc": "2.0", "id": None,
                   "error": {"code": -32700, "message": "parse error"}}
        if res is not None:
            out.write(json.dumps(res) + "\n")
            out.flush()
    sys.exit(0)


if __name__ == "__main__":
    serve()
