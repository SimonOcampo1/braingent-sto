"""remote/api/mcp.py: the OAuth handshake Claude runs, and search/read over a
fake corpus (no GitHub)."""
import base64
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "remote" / "api"))
import mcp as remote  # noqa: E402

ENV = {"BRAINGENT_SECRET": "s3cret", "BRAINGENT_KEY": "open-sesame"}
ORIGIN = "https://braingent.example"
MEM = {
    "proj/pc/old-pref.md": '---\nname: old-pref\ndescription: "stale"\nmetadata:\n  type: feedback\n  modified: 2026-01-01\n---\nold body',
    "proj/laptop/old-pref.md": '---\nname: old-pref\ndescription: "no emojis anywhere"\nmetadata:\n  type: feedback\n  modified: 2026-06-01\n---\nnew body',
    "stray.md": "not a memory",
}
VAULT = {"wiki/index.md": "# Index\nemojis are banned", "wiki/other.md": "nothing here"}
DOCS = remote.build_corpus(MEM, VAULT)


def call(method, path, query="", body=b"", headers=None):
    return remote.route(method, path, query, headers or {}, body, ORIGIN, ENV, lambda: DOCS)


def test_corpus_keeps_newest_copy_and_searches():
    assert set(DOCS) == {"memory:proj/old-pref", "note:wiki/index.md", "note:wiki/other.md"}
    assert remote.read(DOCS, "memory:proj/old-pref").endswith("new body")
    hits = remote.search(DOCS, "emojis").splitlines()
    assert hits[0].startswith("memory:proj/old-pref")  # match in the description ranks first
    assert any(h.startswith("note:wiki/index.md") for h in hits)
    assert remote.search(DOCS, "emojis", kind="note").startswith("note:")
    assert remote.search(DOCS, "emojis zzz").startswith("no hits")
    try:
        remote.read(DOCS, "note:../../etc/passwd")
        raise AssertionError("read an id it never listed")
    except ValueError:
        pass


def test_redirects_only_back_to_claude_or_localhost():
    assert remote.redirect_ok("https://claude.ai/api/mcp/auth_callback")
    assert remote.redirect_ok("http://localhost:6274/cb")
    assert not remote.redirect_ok("https://evil.com/claude.ai")
    assert not remote.redirect_ok("https://notclaude.ai/cb")
    assert not remote.redirect_ok("http://claude.ai/cb")


def test_full_oauth_then_tools():
    s, _, b = call("GET", "/mcp")
    assert s == 401
    s, _, b = call("POST", "/oauth/register",
                   body=json.dumps({"redirect_uris": ["https://evil.com/cb"]}).encode())
    assert s == 400
    redirect = "https://claude.ai/api/mcp/auth_callback"
    s, _, b = call("POST", "/oauth/register", body=json.dumps({"redirect_uris": [redirect]}).encode())
    assert s == 201
    verifier = "v" * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"redirect_uri": redirect, "code_challenge": challenge,
         "code_challenge_method": "S256", "state": "xyz"}
    s, h, b = call("GET", "/oauth/authorize", urlencode(q))
    assert s == 200 and b"password" in b
    s, h, b = call("POST", "/oauth/authorize", body=urlencode({**q, "key": "wrong"}).encode())
    assert s == 200 and b"Wrong key" in b
    s, h, _ = call("POST", "/oauth/authorize", body=urlencode({**q, "key": "open-sesame"}).encode())
    assert s == 302
    back = parse_qs(urlparse(h["location"]).query)
    assert back["state"] == ["xyz"]
    tok = {"grant_type": "authorization_code", "code": back["code"][0],
           "redirect_uri": redirect, "code_verifier": "wrong"}
    assert call("POST", "/oauth/token", body=urlencode(tok).encode())[0] == 400
    tok["code_verifier"] = verifier
    s, _, b = call("POST", "/oauth/token", body=urlencode(tok).encode())
    assert s == 200
    pair = json.loads(b)
    s, _, b = call("POST", "/oauth/token", body=urlencode(
        {"grant_type": "refresh_token", "refresh_token": pair["refresh_token"]}).encode())
    assert s == 200
    # a refresh token is not an access token
    auth = {"authorization": f"Bearer {pair['refresh_token']}"}
    assert call("POST", "/mcp", body=b"{}", headers=auth)[0] == 401
    auth = {"authorization": f"Bearer {pair['access_token']}"}
    batch = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": "read", "arguments": {"id": "memory:proj/old-pref"}}},
             {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
              "params": {"name": "read", "arguments": {"id": "nope"}}}]
    s, _, b = call("POST", "/mcp", body=json.dumps(batch).encode(), headers=auth)
    out = json.loads(b)
    assert [r["id"] for r in out] == [1, 2, 3]
    assert [t["name"] for t in out[0]["result"]["tools"]] == ["search", "read"]
    assert out[1]["result"]["content"][0]["text"].endswith("new body")
    assert out[2]["result"]["isError"]
    # only a notification: accepted, no body
    s, _, _ = call("POST", "/mcp", headers=auth,
                   body=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode())
    assert s == 202


def test_missing_env_fails_loud():
    s, _, b = remote.route("GET", "/mcp", "", {}, b"", ORIGIN, {}, lambda: DOCS)
    assert s == 500 and b"BRAINGENT_KEY" in b


if __name__ == "__main__":
    test_corpus_keeps_newest_copy_and_searches()
    test_redirects_only_back_to_claude_or_localhost()
    test_full_oauth_then_tools()
    test_missing_env_fails_loud()
    print("ok")
