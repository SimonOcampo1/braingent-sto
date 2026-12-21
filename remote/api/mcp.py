"""braingent's remote MCP: `search` and `read` for Claude on the web, the phone
and agents that run in the cloud, which never see the local repo.

A Vercel Python function, stdlib only like the rest of braingent. It reads the
user's private knowledge repo through GitHub's GraphQL API -- one query brings
every memory and vault note -- so no machine has to be on. Sessions stay out:
they are most of the repo's weight and the local `braingent mcp` already has them.

Auth is the same minimal, stateless OAuth 2.1 as lifestyle's remote MCP
(dynamic registration, PKCE, HMAC-signed codes and tokens): the person types
`BRAINGENT_KEY` once when connecting. Rotating `BRAINGENT_SECRET` revokes
every token.

Env: BRAINGENT_KEY, BRAINGENT_SECRET, GITHUB_TOKEN (fine-grained, contents:read
on the one repo), BRAINGENT_REPO (owner/name).
"""
import base64
import hashlib
import hmac
import html
import json
import os
import re
import time
import uuid
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

PROTOCOL = "2025-06-18"
READ_CAP = 20000
CACHE_TTL = 300  # seconds a warm function reuses the corpus (a cold load takes ~13 s)

TOOLS = [
    {"name": "search",
     "description": "Search what braingent syncs across the user's machines: memories "
                    "from every project (who the user is, how they want to work, "
                    "project state) and vault notes. All terms must match. Returns ids "
                    "with one line each; pass an id to `read`.",
     "inputSchema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "space-separated terms"},
         "kind": {"type": "string", "enum": ["memory", "note"]},
         "limit": {"type": "integer", "default": 10}}}},
    {"name": "read",
     "description": "Full text of one id returned by `search` (memory:..., note:...).",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {
         "id": {"type": "string"}}}},
]


# ── corpus ───────────────────────────────────────────────────────────────

def _tree(depth):
    """GraphQL selection for a tree `depth` levels deep, blobs with their text."""
    inner = "... on Blob { text }"
    for _ in range(depth):
        inner = f"... on Blob {{ text }} ... on Tree {{ entries {{ name object {{ {inner} }} }} }}"
    return inner


QUERY = ("query($o: String!, $r: String!) { repository(owner: $o, name: $r) {"
         f' mem: object(expression: "HEAD:knowledge/memory") {{ {_tree(3)} }}'
         f' vault: object(expression: "HEAD:vault") {{ {_tree(4)} }} }} }}')


def _files(obj, prefix=""):
    """{path: text} for every .md blob under a GraphQL tree object."""
    out = {}
    for e in (obj or {}).get("entries", []):
        path, o = prefix + e["name"], e.get("object") or {}
        if "entries" in o:
            out.update(_files(o, path + "/"))
        elif path.endswith(".md") and o.get("text") is not None:
            out[path] = o["text"]
    return out


def frontmatter(text):
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    meta = {}
    for line in text[3:end if end > 0 else 0].splitlines():
        m = re.match(r"\s*(name|description|type|modified):\s*(.*)", line)
        if m and m.group(1) not in meta:
            meta[m.group(1)] = m.group(2).strip().strip('"').replace('\\"', '"')
    return meta


def build_corpus(mem, vault):
    """Docs from raw {path: text}. A memory exists once per machine that wrote
    it (project/machine/slug.md): keep the newest copy, by its `modified`."""
    docs = {}
    for path, text in mem.items():
        parts = path.split("/")
        if len(parts) != 3:
            continue
        proj, machine, slug = parts[0], parts[1], parts[2][:-3]
        meta = frontmatter(text)
        did = f"memory:{proj}/{slug}"
        if did in docs and docs[did]["modified"] >= meta.get("modified", ""):
            continue
        docs[did] = {"id": did, "kind": "memory", "title": slug, "text": text,
                     "sub": f"{proj} [{meta.get('type', '?')}]",
                     "desc": meta.get("description", ""),
                     "modified": meta.get("modified", "")}
    for path, text in vault.items():
        did = f"note:{path}"
        docs[did] = {"id": did, "kind": "note", "title": path.rsplit("/", 1)[-1][:-3],
                     "text": text, "sub": path.rsplit("/", 1)[0] if "/" in path else "",
                     "desc": "", "modified": ""}
    return docs


def search(docs, query, kind=None, limit=10):
    terms = [t for t in str(query).lower().split() if t]
    if not terms:
        return "empty query"
    hits = []
    for d in docs.values():
        if kind and d["kind"] != kind:
            continue
        head, body = f"{d['title']} {d['desc']}".lower(), d["text"].lower()
        if all(t in head or t in body for t in terms):
            score = sum(5 * head.count(t) + min(body.count(t), 10) for t in terms)
            hits.append((score, d["modified"], d))
    hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
    if not hits:
        return f"no hits for {query!r}"
    return "\n".join(f"{d['id']}  {d['title']} ({d['sub']})"
                     + (f" - {d['desc']}" if d["desc"] else "")
                     for _, _, d in hits[:int(limit)])


def read(docs, id):
    d = docs.get(str(id))
    if d is None:
        raise ValueError(f"unknown id {id!r}")
    t = d["text"]
    return t[:READ_CAP] + ("\n\n[truncated]" if len(t) > READ_CAP else "")


_CACHE = {"docs": None, "until": 0.0}


def load_docs():
    if _CACHE["docs"] is not None and _CACHE["until"] > time.time():
        return _CACHE["docs"]
    if not os.environ.get("GITHUB_TOKEN") or "/" not in os.environ.get("BRAINGENT_REPO", ""):
        raise RuntimeError("set GITHUB_TOKEN and BRAINGENT_REPO (owner/name) in Vercel")
    owner, _, name = os.environ["BRAINGENT_REPO"].partition("/")
    req = Request("https://api.github.com/graphql",
                  data=json.dumps({"query": QUERY,
                                   "variables": {"o": owner, "r": name}}).encode(),
                  headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                           "User-Agent": "braingent-remote"})
    with urlopen(req, timeout=25) as r:
        res = json.load(r)
    if res.get("errors"):
        raise RuntimeError(res["errors"][0].get("message", "GitHub error"))
    repo = res["data"]["repository"]
    _CACHE.update(docs=build_corpus(_files(repo["mem"]), _files(repo["vault"])),
                  until=time.time() + CACHE_TTL)
    return _CACHE["docs"]


# ── OAuth (stateless, one owner) ─────────────────────────────────────────

def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _mac(secret, data):
    return _b64(hmac.new(secret.encode(), data.encode(), hashlib.sha256).digest())


def sign(secret, data, seconds):
    body = _b64(json.dumps({**data, "exp": int(time.time()) + seconds}).encode())
    return f"{body}.{_mac(secret, body)}"


def verify(secret, token, kind):
    body, _, sig = (token or "").partition(".")
    if not body or not sig or not hmac.compare_digest(sig, _mac(secret, body)):
        return None
    try:
        x = json.loads(_unb64(body))
    except ValueError:
        return None
    return x if x.get("t") == kind and x.get("exp", 0) > time.time() else None


def redirect_ok(uri):
    """Back to Claude (web, phone, cloud agents) or to a local machine only."""
    try:
        u = urlparse(uri)
    except ValueError:
        return False
    host = u.hostname or ""
    if u.scheme == "http":
        return host in ("localhost", "127.0.0.1")
    return u.scheme == "https" and re.search(r"(^|\.)claude\.(ai|com)$", host) is not None


def key_page(params, error=""):
    hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
                     for k, v in params.items())
    err = f"<p>{html.escape(error)}</p>" if error else ""
    return ('<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>Connect braingent</title><style>"
            "body{font:16px/1.5 system-ui,sans-serif;background:#0f1115;color:#e6e6e6;"
            "display:grid;place-items:center;min-height:100vh;margin:0}"
            "form{display:grid;gap:12px;width:min(320px,90vw)}h1{font-size:22px;margin:0}"
            "input[type=password]{font:inherit;padding:10px 12px;border:1px solid #3a3f4b;"
            "border-radius:8px;background:#181b22;color:inherit}"
            "button{font:inherit;padding:10px;border:0;border-radius:8px;background:#e6e6e6;"
            "color:#0f1115;cursor:pointer}p{margin:0;color:#ff7a6b}</style>"
            f'<form method="post"><h1>Connect Claude to braingent</h1>{hidden}'
            '<input type="password" name="key" placeholder="Key" autofocus required>'
            f"{err}<button>Connect</button></form></html>")


# ── routing ──────────────────────────────────────────────────────────────

def rpc(msg, docs_fn):
    mid, method = msg.get("id"), msg.get("method")

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "initialize":
        return ok({"protocolVersion": (msg.get("params") or {}).get("protocolVersion", PROTOCOL),
                   "capabilities": {"tools": {}},
                   "serverInfo": {"name": "braingent", "version": "1"},
                   "instructions": "The user's synced memory across projects and machines. "
                                   "`search` before asking the user something they may "
                                   "have already decided."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        p = msg.get("params") or {}
        fn = {"search": search, "read": read}.get(p.get("name"))
        if fn is None:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": f"unknown tool {p.get('name')!r}"}}
        try:
            text, err = fn(docs_fn(), **(p.get("arguments") or {})), False
        except Exception as e:  # a tool error is an answer, not a dead server
            text, err = f"error: {e}", True
        return ok({"content": [{"type": "text", "text": text}], "isError": err})
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": f"method not found: {method}"}}


def route(method, path, query, headers, body, origin, env, docs_fn=load_docs):
    """(status, headers, body bytes) for one request. Pure: the handler and the
    tests both call it."""
    secret, key = env.get("BRAINGENT_SECRET", ""), env.get("BRAINGENT_KEY", "")
    cors = {"access-control-allow-origin": "*"}

    def js(x, status=200, extra=None):
        return status, {"content-type": "application/json", **cors, **(extra or {})}, json.dumps(x).encode()
    if not secret or not key:
        return 500, {}, b"set BRAINGENT_SECRET and BRAINGENT_KEY in Vercel"
    if method == "OPTIONS":
        return 204, {**cors, "access-control-allow-headers": "*",
                     "access-control-allow-methods": "GET, POST, OPTIONS"}, b""
    if path.startswith("/.well-known/oauth-protected-resource"):
        return js({"resource": f"{origin}/mcp", "authorization_servers": [origin]})
    if path.startswith("/.well-known/oauth-authorization-server"):
        return js({"issuer": origin,
                   "authorization_endpoint": f"{origin}/oauth/authorize",
                   "token_endpoint": f"{origin}/oauth/token",
                   "registration_endpoint": f"{origin}/oauth/register",
                   "response_types_supported": ["code"],
                   "grant_types_supported": ["authorization_code", "refresh_token"],
                   "code_challenge_methods_supported": ["S256"],
                   "token_endpoint_auth_methods_supported": ["none"]})
    if path == "/oauth/register" and method == "POST":
        try:
            x = json.loads(body or b"{}")
        except ValueError:
            x = {}
        uris = x.get("redirect_uris") if isinstance(x.get("redirect_uris"), list) else []
        if not uris or not all(isinstance(u, str) and redirect_ok(u) for u in uris):
            return js({"error": "invalid_redirect_uri"}, 400)
        # stateless: the client_id is not stored; the key and the allowed redirect protect it
        return js({"client_id": f"braingent-{uuid.uuid4()}", "client_name": x.get("client_name"),
                   "redirect_uris": uris, "token_endpoint_auth_method": "none",
                   "grant_types": ["authorization_code", "refresh_token"],
                   "response_types": ["code"]}, 201)
    if path == "/oauth/authorize":
        params = dict(parse_qsl(body.decode() if method == "POST" else query))
        redirect, challenge = params.get("redirect_uri", ""), params.get("code_challenge", "")
        if not redirect_ok(redirect) or not challenge or params.get("code_challenge_method") != "S256":
            return 400, {}, b"invalid authorization request"
        page = {"content-type": "text/html; charset=utf-8"}
        given = params.pop("key", None)
        if method != "POST":
            return 200, page, key_page(params).encode()
        if not hmac.compare_digest((given or "").encode(), key.encode()):
            return 200, page, key_page(params, "Wrong key").encode()
        code = sign(secret, {"t": "code", "ru": redirect, "cc": challenge}, 300)
        u = urlparse(redirect)
        q = parse_qsl(u.query) + [("code", code)]
        if params.get("state"):
            q.append(("state", params["state"]))
        return 302, {"location": urlunparse(u._replace(query=urlencode(q)))}, b""
    if path == "/oauth/token" and method == "POST":
        p = dict(parse_qsl(body.decode()))

        def pair():
            return js({"access_token": sign(secret, {"t": "acc"}, 3600), "token_type": "Bearer",
                       "expires_in": 3600, "refresh_token": sign(secret, {"t": "ref"}, 90 * 86400)})
        if p.get("grant_type") == "authorization_code":
            # ponytail: a code stays valid its 5 minutes after use (stateless); PKCE limits it to who asked
            c = verify(secret, p.get("code", ""), "code")
            want = _b64(hashlib.sha256(p.get("code_verifier", "").encode()).digest())
            if not c or c.get("ru") != p.get("redirect_uri") or c.get("cc") != want:
                return js({"error": "invalid_grant"}, 400)
            return pair()
        if p.get("grant_type") == "refresh_token":
            return pair() if verify(secret, p.get("refresh_token", ""), "ref") else js({"error": "invalid_grant"}, 400)
        return js({"error": "unsupported_grant_type"}, 400)
    if path in ("/mcp", "/api/mcp"):
        token = re.sub(r"^Bearer ", "", headers.get("authorization", ""), flags=re.I)
        if not verify(secret, token, "acc"):
            return js({"error": "invalid_token"}, 401, {
                "www-authenticate": f'Bearer resource_metadata="{origin}/.well-known/oauth-protected-resource"'})
        if method != "POST":
            return 405, {"allow": "POST"}, b""
        try:
            msg = json.loads(body)
        except ValueError:
            return js({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "invalid JSON"}}, 400)
        batch = msg if isinstance(msg, list) else [msg]
        out = [rpc(m, docs_fn) for m in batch
               if isinstance(m, dict) and m.get("id") is not None and m.get("method")]
        if not out:
            return 202, {}, b""
        return js(out if isinstance(msg, list) else out[0])
    return 404, {}, b"not found"


class handler(BaseHTTPRequestHandler):
    def _go(self):
        u = urlparse(self.path)
        q = dict(parse_qsl(u.query))
        path = q.pop("r", None) or u.path  # vercel.json rewrites put the original path in ?r=
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n) if n else b""
        origin = f"https://{self.headers.get('x-forwarded-host') or self.headers.get('host')}"
        hdrs = {k.lower(): v for k, v in self.headers.items()}
        status, out_h, out = route(self.command, path, urlencode(q), hdrs, body, origin, os.environ)
        self.send_response(status)
        for k, v in out_h.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_OPTIONS = _go
