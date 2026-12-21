import json
import os
import pathlib
import tempfile
from pathlib import Path

import cli
import i18n

# The CLI translates what it prints; these asserts are about the Spanish
# strings, so the language is pinned here instead of depending on the machine.
i18n.LANG = "es"


def _fake_session(dirpath, name, prompt="hola mundo"):
    p = Path(dirpath) / name
    p.write_text(json.dumps(
        {"type": "user", "cwd": str(dirpath),
         "message": {"role": "user", "content": prompt}}) + "\n", encoding="utf-8")
    return p


def test_cached_sessions_reuses_entry_and_reparses_on_change():
    with tempfile.TemporaryDirectory() as d:
        proj = Path(d) / "projects" / "projA"
        proj.mkdir(parents=True)
        f = _fake_session(proj, "aaaaaaaa-0000-0000-0000-000000000000.jsonl", "primer prompt")
        cache = Path(d) / "cache.json"
        kn = Path(d) / "knowledge"

        rows, prompts = cli.cached_sessions(projects_dir=Path(d) / "projects",
                                            knowledge_dir=kn, cache_path=cache)
        assert len(rows) == 1
        assert rows[0]["title"] == "primer prompt"
        assert rows[0]["path"] == str(f)
        assert rows[0]["machine"] is None
        assert "primer prompt" in prompts[rows[0]["id"]]
        assert cache.exists()

        # unchanged: the cache entry is reused (nothing is parsed again)
        calls = []
        real = cli.srv.session_meta
        try:
            cli.srv.session_meta = lambda p: calls.append(p) or real(p)
            rows2, _ = cli.cached_sessions(projects_dir=Path(d) / "projects",
                                           knowledge_dir=kn, cache_path=cache)
            assert calls == []
            assert rows2[0]["title"] == "primer prompt"

            # the file and its mtime change: it is parsed again
            f.write_text(json.dumps(
                {"type": "user", "cwd": str(proj),
                 "message": {"role": "user", "content": "prompt nuevo"}}) + "\n",
                encoding="utf-8")
            os.utime(f, (0, 0))
            rows3, _ = cli.cached_sessions(projects_dir=Path(d) / "projects",
                                           knowledge_dir=kn, cache_path=cache)
            assert calls == [f]
            assert rows3[0]["title"] == "prompt nuevo"
        finally:
            cli.srv.session_meta = real


def test_cached_sessions_drops_deleted_and_survives_corrupt_cache():
    with tempfile.TemporaryDirectory() as d:
        proj = Path(d) / "projects" / "projA"
        proj.mkdir(parents=True)
        f1 = _fake_session(proj, "aaaaaaaa-0000-0000-0000-000000000000.jsonl", "uno")
        _fake_session(proj, "bbbbbbbb-0000-0000-0000-000000000000.jsonl", "dos")
        cache = Path(d) / "cache.json"
        kn = Path(d) / "knowledge"
        args = dict(projects_dir=Path(d) / "projects", knowledge_dir=kn, cache_path=cache)

        assert len(cli.cached_sessions(**args)[0]) == 2
        f1.unlink()
        rows, _ = cli.cached_sessions(**args)
        assert len(rows) == 1
        assert str(f1) not in cache.read_text(encoding="utf-8")

        cache.write_text("{no es json", encoding="utf-8")
        assert len(cli.cached_sessions(**args)[0]) == 1  # it rebuilds itself

        cache.write_text(json.dumps({"version": 999, "entries": {"x": {}}}), encoding="utf-8")
        assert len(cli.cached_sessions(**args)[0]) == 1  # an old version is discarded


def test_cached_sessions_fills_the_project_path_registry():
    """The TUI reads sessions through here and never through `list_sessions`,
    so the hook that records where a project lives has to be on this side too.

    The cwd a local transcript was recorded in *is* that path, which is why
    nobody has to type it; see `srv.remember_project_paths`.
    """
    real = cli.srv.KNOWLEDGE_PROJECTS
    with tempfile.TemporaryDirectory() as d:
        cli.srv.KNOWLEDGE_PROJECTS = Path(d) / "registry"
        try:
            proj = Path(d) / "projects" / "projA"
            proj.mkdir(parents=True)
            _fake_session(proj, "aaaaaaaa-0000-0000-0000-000000000000.jsonl")
            args = {"projects_dir": Path(d) / "projects",
                    "knowledge_dir": Path(d) / "knowledge",
                    "cache_path": Path(d) / "cache.json"}

            rows, _ = cli.cached_sessions(**args)
            paths = cli.srv.project_paths()
            assert paths.get(rows[0]["project"], {}).get(cli.srv.LOCAL_MACHINE) \
                == str(proj), paths

            # a warm cache still answers: an entry stored before `cwd` existed
            # is reparsed once rather than hiding the project forever
            cli.srv.KNOWLEDGE_PROJECTS = Path(d) / "registry2"
            cli.cached_sessions(**args)
            assert cli.srv.project_paths().get(rows[0]["project"]), \
                "the warm-cache run lost the path"
        finally:
            cli.srv.KNOWLEDGE_PROJECTS = real


def test_search_finds_prompts_reloaded_from_cache():
    """Closes the cache -> _PROMPTS_INDEX -> search_sessions seam.

    On a warm-cache run `cached_sessions` never calls `session_meta`, so
    `_PROMPTS_INDEX` can only be refilled if `cached_sessions` re-injects what
    it persisted in the cache (scripts/cli.py, `srv._PROMPTS_INDEX.update`).
    If that line disappeared this test would fail: `_PROMPTS_INDEX` would stay
    empty after the `.clear()` and `search_sessions` would not find the rare
    word, which only lives in the second prompt (not in the title, which comes
    from the first).
    """
    with tempfile.TemporaryDirectory() as d:
        proj = Path(d) / "projects" / "projA"
        proj.mkdir(parents=True)
        sid = "aaaaaaaa-0000-0000-0000-000000000000"
        p = proj / f"{sid}.jsonl"
        p.write_text(
            json.dumps({"type": "user", "cwd": str(proj),
                        "message": {"role": "user", "content": "primer prompt"}}) + "\n"
            + json.dumps({"type": "user", "cwd": str(proj),
                          "message": {"role": "user",
                                      "content": "segundo prompt con la palabra rarisima"}})
            + "\n",
            encoding="utf-8")
        cache = Path(d) / "cache.json"
        kn = Path(d) / "knowledge"
        args = dict(projects_dir=Path(d) / "projects", knowledge_dir=kn, cache_path=cache)

        cli.cached_sessions(**args)              # cold run: fills the on-disk cache
        cli.srv._PROMPTS_INDEX.clear()            # like starting a fresh process

        calls = []
        real = cli.srv.session_meta
        try:
            cli.srv.session_meta = lambda pp: calls.append(pp) or real(pp)
            rows, _ = cli.cached_sessions(**args)  # cache hit: must not touch session_meta
        finally:
            cli.srv.session_meta = real
        assert calls == []

        hits = cli.srv.search_sessions("rarisima", rows=rows)
        assert len(hits) == 1 and hits[0]["id"] == sid


def test_setup_on_windows_names_python_and_swaps_a_stale_path():
    win = ["C:/Program Files/Python312/python.exe", "C:/repos/braingent/scripts/cli.py", "recall"]
    with tempfile.TemporaryDirectory() as d:
        settings = Path(d) / "settings.json"
        old = {"hooks": [{"type": "command", "command": '"C:/old/python.exe" "C:/old/scripts/cli.py" recall'}]}
        settings.write_text(json.dumps({"hooks": {"SessionStart": [old]}}), encoding="utf-8")
        assert cli.install_recall_hook(Path(d), win) is True
        assert cli.install_recall_hook(Path(d), win) is False
        starts = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
        assert [h["hooks"][0]["command"] for h in starts] == [
            '"C:/Program Files/Python312/python.exe" C:/repos/braingent/scripts/cli.py recall'], starts


def test_setup_adds_the_recall_hook_once_and_keeps_the_others():
    with tempfile.TemporaryDirectory() as d:
        settings = Path(d) / "settings.json"
        other = {"hooks": [{"type": "command", "command": "echo hi"}]}
        settings.write_text(json.dumps({"model": "opus", "hooks": {"SessionStart": [other]}}),
                            encoding="utf-8")
        assert cli.install_recall_hook(Path(d)) is True
        assert cli.install_recall_hook(Path(d)) is False  # idempotent
        data = json.loads(settings.read_text(encoding="utf-8"))
        starts = data["hooks"]["SessionStart"]
        assert data["model"] == "opus" and starts[0] == other, data
        assert sum("braingent recall" in json.dumps(h) for h in starts) == 1, starts
    with tempfile.TemporaryDirectory() as d:  # no settings.json yet
        assert cli.install_recall_hook(Path(d)) is True
        assert "braingent recall" in (Path(d) / "settings.json").read_text(encoding="utf-8")


def test_color_off_emits_no_ansi():
    old = cli.COLOR
    try:
        cli.COLOR = False
        assert cli.c("hola", cli.CYAN) == "hola"
        cli.COLOR = True
        assert cli.c("hola", cli.CYAN) == "\033[36mhola\033[0m"
    finally:
        cli.COLOR = old


def test_unknown_command_lists_valid_ones():
    res = cli.main(["noexiste"])
    assert "error" in res
    assert "status" in res["error"] and "memory" in res["error"]


def test_no_args_defaults_to_status():
    called = []
    old = cli.CLI["status"]
    try:
        cli.CLI["status"] = lambda *a: called.append(a) or {"message": "ok"}
        assert cli.main([]) == {"message": "ok"}
        assert called == [()]
    finally:
        cli.CLI["status"] = old


def test_bad_arity_is_a_usage_error():
    old = cli.CLI["status"]
    try:
        cli.CLI["status"] = lambda: {"message": "ok"}
        res = cli.main(["status", "de", "mas"])
        assert res["error"].startswith("uso: braingent status")
    finally:
        cli.CLI["status"] = old


def test_ui_rejects_extra_args_instead_of_opening():
    # `braingent ui junk` must not open the TUI silently: same arity error as any
    # other command, and without importing the TUI at all.
    res = cli.main(["ui", "basura"])
    assert res["error"].startswith("uso: braingent ui")


def _rows(*specs):
    """specs: (id, project, title, mtime, machine)"""
    return [{"id": i, "project": p, "title": t, "mtime": m, "machine": mc,
             "n_prompts": 3, "n_tools": 7, "errors": 0, "path": f"/tmp/{i}.jsonl"}
            for i, p, t, m, mc in specs]


def test_sessions_groups_by_project():
    rows = _rows(("aaaaaaaa-1", "projA", "hacer X", 200.0, None),
                 ("bbbbbbbb-2", "projA", "hacer Y", 100.0, "OtraPC"),
                 ("cccccccc-3", "projB", "hacer Z", 300.0, None))
    old, cli.COLOR = cli.COLOR, False
    try:
        cli.cached_sessions = lambda *a, **k: (rows, {})
        msg = cli.cmd_sessions()["message"]
        lines = msg.splitlines()
        assert "projB" in lines[0]           # most recent first
        assert "projA" in lines[1]
        assert "2 sesiones" in lines[1]
        assert "OtraPC" in lines[1]
    finally:
        cli.COLOR = old
        _restore_cached()


def test_sessions_of_one_project_and_long_name_alignment():
    largo = "un-proyecto-con-nombre-larguisimo-que-pasa-la-columna"
    rows = _rows(("aaaaaaaa-1", largo, "hacer X", 200.0, None))
    old, cli.COLOR = cli.COLOR, False
    try:
        cli.cached_sessions = lambda *a, **k: (rows, {})
        assert largo in cli.cmd_sessions()["message"]      # not clipped, does not blow up
        msg = cli.cmd_sessions(largo)["message"]
        assert "aaaaaaaa" in msg and "hacer X" in msg
        assert "error" in cli.cmd_sessions("noexiste")
        assert "braingent sessions" in cli.cmd_sessions("noexiste")["error"]
    finally:
        cli.COLOR = old
        _restore_cached()


def test_sessions_empty():
    old_cached = cli.cached_sessions
    try:
        cli.cached_sessions = lambda *a, **k: ([], {})
        assert "error" in cli.cmd_sessions()
    finally:
        cli.cached_sessions = old_cached


_REAL_CACHED = cli.cached_sessions


def _restore_cached():
    cli.cached_sessions = _REAL_CACHED


def test_resolve_id_unique_missing_and_ambiguous():
    rows = _rows(("aaaaaaaa-1111", "projA", "hacer X", 200.0, None),
                 ("aaaaaaaa-2222", "projA", "hacer Y", 100.0, None),
                 ("bbbbbbbb-3333", "projB", "hacer Z", 300.0, None))
    row, err = cli.resolve_id("bbbb", rows)
    assert err is None and row["id"] == "bbbbbbbb-3333"

    row, err = cli.resolve_id("zzzz", rows)
    assert row is None and "no existe" in err and "braingent sessions" in err

    row, err = cli.resolve_id("aaaa", rows)
    assert row is None and "ambiguo" in err
    assert "hacer X" in err and "hacer Y" in err


def test_show_renders_roles_and_returns_footer():
    rows = _rows(("aaaaaaaa-1111", "projA", "hacer X", 200.0, None))
    paged = []
    old_color, cli.COLOR = cli.COLOR, False
    old_page, old_tl = cli.page, cli.srv.session_timeline
    try:
        cli.cached_sessions = lambda *a, **k: (rows, {})
        cli.page = paged.append
        cli.srv.session_timeline = lambda p: {"id": "aaaaaaaa-1111", "project": "projA",
            "timeline": [{"role": "user", "text": "hola"},
                         {"role": "assistant", "text": "chau"},
                         {"role": "tool", "tool": "Bash", "detail": "ls -la"},
                         {"role": "error", "text": "boom"},
                         {"role": "image", "media_type": "image/png", "data": "x"}]}
        res = cli.cmd_show("aaaa")
        assert "aaaaaaaa" in res["message"]
        body = paged[0]
        assert "hola" in body and "chau" in body and "boom" in body
        assert "Bash" in body and "ls -la" in body
        assert "[imagen]" in body
        assert "error" not in res
        assert "error" in cli.cmd_show()          # no id
        assert "error" in cli.cmd_show("zzzz")    # id inexistente
    finally:
        cli.COLOR, cli.page, cli.srv.session_timeline = old_color, old_page, old_tl
        _restore_cached()


def test_search_snippet_highlights_and_falls_back_to_title():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "s.jsonl"
        largo = "x" * 100
        p.write_text(json.dumps({"type": "user", "message": {
            "role": "user", "content": f"{largo} arreglar el SYNC de memoria {largo}"}}),
            encoding="utf-8")
        row = {"id": "aaaaaaaa-1", "project": "projA", "title": "titulo",
               "mtime": 1.0, "machine": None, "n_prompts": 1, "n_tools": 0,
               "errors": 0, "path": str(p)}
        old, cli.COLOR = cli.COLOR, True
        try:
            frag = cli.snippet(row, ["sync"])
            assert "\033[33mSYNC\033[0m" in frag   # highlights, keeping the casing
            assert frag.startswith("…") and frag.endswith("…")
            assert len(frag) < 200                  # a slice, not the whole prompt
            assert cli.snippet(row, ["inexistente"]) == "titulo"

            # second term: if the first one is in no prompt, it tries the next
            frag2 = cli.snippet(row, ["inexistente", "sync"])
            assert "\033[33mSYNC\033[0m" in frag2
        finally:
            cli.COLOR = old


def test_search_splits_quoted_phrase_into_terms_for_snippet():
    """braingent search "sto cli" (a single argv) must split into terms just like
    braingent search sto cli (two argv), so that snippet() does not fall back to the
    title by looking for the whole literal phrase."""
    rows = _rows(("aaaaaaaa-1", "projA", "hacer algo", 1.0, None))
    captured = []
    old_color, cli.COLOR = cli.COLOR, False
    old_search, old_snip = cli.srv.search_sessions, cli.snippet
    try:
        cli.cached_sessions = lambda *a, **k: (rows, {})
        cli.srv.search_sessions = lambda q, **k: rows
        cli.snippet = lambda row, terms: captured.append(terms) or "frag"
        cli.cmd_search("sto cli")            # a single quoted argv
        assert captured[-1] == ["sto", "cli"]
        cli.cmd_search("arreglar", "sync")   # two argv, unquoted
        assert captured[-1] == ["arreglar", "sync"]
    finally:
        cli.COLOR, cli.srv.search_sessions, cli.snippet = old_color, old_search, old_snip
        _restore_cached()


def test_search_lists_hits_and_reports_extras():
    rows = _rows(*[(f"{i:08d}-1", "projA", f"hacer {i}", float(i), None)
                   for i in range(15)])
    old_color, cli.COLOR = cli.COLOR, False
    old_search, old_snip = cli.srv.search_sessions, cli.snippet
    try:
        cli.cached_sessions = lambda *a, **k: (rows, {})
        cli.srv.search_sessions = lambda q, **k: rows
        cli.snippet = lambda row, term: row["title"]
        msg = cli.cmd_search("hacer")["message"]
        assert msg.count("hacer") >= 10
        assert "y 5 más" in msg
        assert "error" in cli.cmd_search()
        cli.srv.search_sessions = lambda q, **k: []
        assert "sin resultados" in cli.cmd_search("nada")["message"]
    finally:
        cli.COLOR, cli.srv.search_sessions, cli.snippet = old_color, old_search, old_snip
        _restore_cached()


def test_skills_lists_and_shows():
    paged = []
    old_color, cli.COLOR = cli.COLOR, False
    old_list, old_get, old_page = cli.srv.list_skills, cli.srv.get_skill, cli.page
    try:
        cli.srv.list_skills = lambda: [
            {"id": "personal:brainstorming", "name": "brainstorming",
             "source": "personal", "description": "convertir ideas en specs"},
            {"id": "plugin:ponytail", "name": "ponytail",
             "source": "plugin", "description": "dev vago"}]
        msg = cli.cmd_skills()["message"]
        assert "personal:brainstorming" in msg and "dev vago" in msg

        cli.srv.get_skill = lambda sid: (
            {"id": sid, "name": "ponytail", "source": "plugin", "description": "d",
             "path": "/x/y", "body": "cuerpo del skill", "content": "---\n---\ncuerpo"}
            if sid == "plugin:ponytail" else None)
        cli.page = paged.append
        res = cli.cmd_skills("plugin:ponytail")
        assert "cuerpo del skill" in paged[0]
        assert "error" not in res

        err = cli.cmd_skills("ponytail")["error"]     # id incompleto
        assert "plugin:ponytail" in err               # suggests the one that matches
        err2 = cli.cmd_skills("noexiste")["error"]
        assert "braingent skills" in err2
    finally:
        cli.COLOR, cli.srv.list_skills, cli.srv.get_skill, cli.page = (
            old_color, old_list, old_get, old_page)


def test_skills_pack_zips_for_claude_ai():
    import tempfile
    import zipfile
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        good = root / "good"
        (good / "refs" / "__pycache__").mkdir(parents=True)
        (good / "SKILL.md").write_text("---\nname: good\ndescription: does a thing\n---\nbody")
        (good / "refs" / "a.md").write_text("ref")
        (good / "refs" / "__pycache__" / "x.pyc").write_text("junk")
        bad = root / "bad"
        bad.mkdir()
        (bad / "SKILL.md").write_text("---\nname: Bad Name\ndescription: x\n---\n")
        long = root / "long"
        long.mkdir()
        (long / "SKILL.md").write_text("---\nname: long\ndescription: " + "x" * 1100 + "\n---\n")
        out = root / "out"
        assert cli.pack_skill(good, out) is None
        names = zipfile.ZipFile(out / "good.zip").namelist()
        assert sorted(names) == ["good/SKILL.md", "good/refs/a.md"]  # folder inside, junk out
        assert "Bad Name" in cli.pack_skill(bad, out)
        assert "1100" in cli.pack_skill(long, out)
    assert "error" in cli.cmd_skills("pack")


def test_usage_renders_limits_and_warns_without_ccusage():
    old_color, cli.COLOR = cli.COLOR, False
    old_snap = cli.srv.usage_snapshot
    try:
        cli.srv.usage_snapshot = lambda detail=True: {
            "block": None, "daily": [],
            "limits": [{"kind": "session", "label": None, "percent": 23,
                        "resetsAt": "2026-08-14T04:30:00.318370+00:00"},
                       {"kind": "weekly_all", "label": None, "percent": 91,
                        "resetsAt": "2026-08-19T09:00:00+00:00"}],
            "error": "ccusage unavailable"}
        msg = cli.cmd_usage()["message"]
        assert "session" in msg and "23%" in msg
        assert "weekly_all" in msg and "91%" in msg
        assert "2026-08-14 04:30" in msg
        assert "ccusage unavailable" in msg      # it warns, it does not blow up

        cli.srv.usage_snapshot = lambda detail=True: {
            "block": None, "error": None, "limits": None,
            "daily": [{"date": "2026-08-12", "inputTokens": 1000,
                       "outputTokens": 500, "totalCost": 1.5}]}
        msg2 = cli.cmd_usage()["message"]
        assert "2026-08-12" in msg2 and "1,500" in msg2 and "1.50" in msg2

        cli.srv.usage_snapshot = lambda detail=True: {"block": None, "daily": [], "limits": None,
                                          "error": "ccusage unavailable"}
        assert "error" in cli.cmd_usage()        # nothing to show at all: that is an error
    finally:
        cli.COLOR, cli.srv.usage_snapshot = old_color, old_snap


def test_machines_marks_the_local_one():
    old_color, cli.COLOR = cli.COLOR, False
    old_lm = cli.srv.list_machines
    try:
        cli.srv.list_machines = lambda: {"LaptopA": {"type": "laptop", "local": True},
                                         "DeskB": {"type": "desktop", "local": False}}
        msg = cli.cmd_machines()["message"]
        assert "LaptopA" in msg and "laptop" in msg and "(esta)" in msg
        assert msg.count("(esta)") == 1
    finally:
        cli.COLOR, cli.srv.list_machines = old_color, old_lm


_GRAPH = {
    "nodes": [{"id": "a", "label": "Alpha"}, {"id": "b", "label": "Beta"},
              {"id": "cc", "label": "Gamma"}, {"id": "d", "label": "Huerfano"},
              {"id": "e", "label": "Alpina"}],
    "links": [{"source": "a", "target": "b", "relation": "contains"},
              {"source": "a", "target": "cc", "relation": "imports"},
              {"source": "b", "target": "cc", "relation": "calls"}],
}


MEM = """---
name: regla-a
description: No usar borde vertical dorado
metadata:
  type: feedback
---

Cuerpo de la memoria A. Ver [[otra]].
"""


def test_memory_lists_shows_and_searches():
    with tempfile.TemporaryDirectory() as d:
        km = Path(d) / "km"
        (km / "C--x-Projects-proyA" / "PC").mkdir(parents=True)
        (km / "C--x-Projects-proyA" / "PC" / "regla-a.md").write_text(MEM, encoding="utf-8")
        real = cli.srv.KNOWLEDGE_MEMORY
        old, cli.COLOR = cli.COLOR, False
        try:
            cli.srv.KNOWLEDGE_MEMORY = km
            # the listing uses the short name, not the flattened path
            assert "proyA" in cli.cmd_memory()["message"]
            assert "C--x" not in cli.cmd_memory()["message"]
            # …and the lookup takes both the short name and the whole slug
            assert "regla-a" in cli.cmd_memory("proyA")["message"]
            assert "regla-a" in cli.cmd_memory("C--x-Projects-proyA")["message"]
            assert "desconocido" in cli.cmd_memory("noExiste")["error"]
            assert "Cuerpo de la memoria A" in cli.cmd_memory("show", "proyA/regla-a")["message"]
            assert "no existe" in cli.cmd_memory("show", "proyA/nada")["error"]
            assert "proyA/regla-a" in cli.cmd_memory("search", "borde vertical")["message"]
            assert "sin resultados" in cli.cmd_memory("search", "zzzz")["message"]
            assert "uso:" in cli.cmd_memory("search")["error"]
        finally:
            cli.srv.KNOWLEDGE_MEMORY = real
            cli.COLOR = old


def test_status_and_config_print_text_not_json():
    reales = (cli.srv.sync_status, cli.srv.get_sync_prefs, cli.srv.CONFIG_MODULES)
    old, cli.COLOR = cli.COLOR, False
    try:
        cli.srv.sync_status = lambda *a, **k: {
            "remote": "git@github.com:yo/sto.git", "branch": "main", "ahead": 3,
            "behind": 0, "dirty": True, "machine": "PC", "fetchError": None}
        cli.srv.get_sync_prefs = lambda: ["skills"]
        cli.srv.CONFIG_MODULES = {"skills": (), "hooks": ()}
        msg = cli.cmd_status()["message"]
        assert "main" in msg and "3" in msg and "{" not in msg      # nada de JSON
        cfg = cli.cmd_config()["message"]
        assert "[x] skills" in cfg and "[ ] hooks" in cfg
        cli.srv.sync_status = lambda *a, **k: {
            "remote": None, "branch": None, "ahead": 0, "behind": 0,
            "dirty": False, "machine": "PC", "fetchError": None}
        assert "`braingent`" in cli.cmd_status()["error"]
    finally:
        cli.srv.sync_status, cli.srv.get_sync_prefs, cli.srv.CONFIG_MODULES = reales
        cli.COLOR = old


def test_graph_stats_counts_orphans_and_top():
    s = cli.graph_stats(_GRAPH)
    assert s["nodes"] == 5 and s["links"] == 3
    assert s["orphans"] == 2                      # Huerfano y Alpina
    assert s["top"][0] == ("Alpha", 2) or s["top"][0] == ("Gamma", 2)
    assert len(s["top"]) == 3


def test_graph_neighbors_splits_in_and_out():
    n, err = cli.graph_neighbors(_GRAPH, "Beta")
    assert err is None
    assert n["label"] == "Beta"
    assert n["out"] == [("Gamma", "calls")]
    assert n["in"] == [("Alpha", "contains")]

    n, err = cli.graph_neighbors(_GRAPH, "zzz")
    assert n is None and "no hay nodo" in err

    n, err = cli.graph_neighbors(_GRAPH, "Alp")   # Alpha y Alpina
    assert n is None and "ambiguo" in err and "Alpina" in err

    n, err = cli.graph_neighbors(_GRAPH, "alpha")  # exacto gana aunque haya prefijos
    assert err is None and n["label"] == "Alpha"


def test_graph_command_without_file():
    old = cli.srv.GRAPH_JSON
    try:
        cli.srv.GRAPH_JSON = Path("no") / "existe" / "graph.json"
        res = cli.cmd_graph()
        assert "graphify update" in res["error"]
    finally:
        cli.srv.GRAPH_JSON = old


def _con_html(fn):
    """Run fn(html_path) with a fake graph.html in a temp dir."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        html = Path(d) / "graph.html"
        html.write_text("<html></html>", encoding="utf-8")
        viejo = cli.GRAPH_HTML
        try:
            cli.GRAPH_HTML = html
            return fn(html)
        finally:
            cli.GRAPH_HTML = viejo


def test_graph_open_launches_a_chromeless_window():
    def caso(html):
        lanzados, real = [], cli.find_app_browser
        try:
            cli.find_app_browser = lambda: r"C:\x\msedge.exe"
            res = cli.open_graph(launcher=lambda cmd, **kw: lanzados.append(cmd),
                                 fallback=lambda url: lanzados.append(("browser", url)))
            assert "ventana" in res["message"] and "error" not in res
            cmd = lanzados[0]
            assert cmd[0].endswith("msedge.exe")
            # --app is what removes tabs, address bar and menu
            assert any(a.startswith("--app=") for a in cmd)
            assert html.resolve().as_uri() in cmd[1]
            assert not any(a == ("browser", html.as_uri()) for a in lanzados)
        finally:
            cli.find_app_browser = real
    _con_html(caso)


def test_ui_opens_the_go_tui_building_it_once_per_version():
    import tempfile
    real = (cli.TUI_CACHE, cli._tui_tree, cli.shutil.which, cli.subprocess.run)
    runs = []

    def run(cmd, **k):
        runs.append([str(c) for c in cmd])
        if cmd[0] == "go":                  # the build leaves the binary behind
            Path(cmd[cmd.index("-o") + 1]).write_text("bin")
        return type("R", (), {"returncode": 0})()
    try:
        cli.TUI_CACHE = Path(tempfile.mkdtemp())
        (cli.TUI_CACHE / "braingent-tui-old").write_text("stale")
        cli._tui_tree = lambda: "abc123"
        cli.shutil.which = lambda name: "/usr/bin/go" if name == "go" else None
        cli.subprocess.run = run
        exe = str(cli.TUI_CACHE / ("braingent-tui-abc123" + cli.EXE))

        assert cli.cmd_ui() == {"message": ""}
        assert runs[0][:3] == ["go", "build", "-o"] and runs[1] == [exe]
        assert not (cli.TUI_CACHE / "braingent-tui-old").exists()

        runs.clear()
        cli.shutil.which = lambda name: None   # built already: go is not needed
        cli.cmd_ui()
        assert runs == [[exe]]
    finally:
        (cli.TUI_CACHE, cli._tui_tree, cli.shutil.which, cli.subprocess.run) = real


def test_ui_downloads_the_build_of_its_version_where_go_is_missing():
    import tempfile
    real = (cli.TUI_CACHE, cli._tui_tree, cli.shutil.which, cli.subprocess.run, cli._download, cli._platform)
    runs, got = [], []
    try:
        cli.TUI_CACHE = Path(tempfile.mkdtemp())
        cli._tui_tree = lambda: "abcdef1234567890"
        cli.shutil.which = lambda name: None
        cli._platform = lambda: ("linux", "arm64")
        cli._download = lambda url, dest: got.append(url) or Path(dest).write_bytes(b"bin")
        cli.subprocess.run = lambda cmd, **k: runs.append([str(c) for c in cmd])
        exe = cli.TUI_CACHE / ("braingent-tui-abcdef1234567890" + cli.EXE)

        assert cli.cmd_ui() == {"message": ""}
        assert got == [cli.TUI_RELEASES + "/tui-abcdef123456/braingent-tui-linux-arm64" + cli.EXE], got
        assert runs == [[str(exe)]] and os.access(exe, os.X_OK)

        # no network, no go: nothing half-written is left to run next time
        exe.unlink()
        def fail(url, dest):
            Path(dest).write_bytes(b"half")
            raise OSError("offline")
        cli._download = fail
        assert cli._go_tui() is None and not list(cli.TUI_CACHE.iterdir())
    finally:
        (cli.TUI_CACHE, cli._tui_tree, cli.shutil.which, cli.subprocess.run, cli._download, cli._platform) = real


def test_ui_says_what_is_missing_instead_of_opening_nothing():
    """With no Go TUI to build or download, `braingent ui` says what to do. The
    failure worth guarding against is the silent one: an empty message and a
    user staring at a prompt."""
    real_go = cli._go_tui
    try:
        cli._go_tui = lambda: None
        res = cli.cmd_ui()
        assert res["error"] == cli.t("tui_missing"), res
    finally:
        cli._go_tui = real_go


def test_ui_takes_no_flag_at_all():
    """`--textual` is not a flavour any more: passing it has to be the same
    arity error as any other unknown argument."""
    for flag in ("--textual", "--web"):
        try:
            cli.cmd_ui(flag)
            assert False, f"{flag} went through"
        except TypeError:
            pass


def test_graph_open_falls_back_to_the_browser_without_chromium():
    def caso(html):
        abierto, real = [], cli.find_app_browser
        try:
            cli.find_app_browser = lambda: None
            res = cli.open_graph(launcher=lambda *a, **k: abierto.append("app"),
                                 fallback=abierto.append)
            assert abierto == [html.resolve().as_uri()]
            assert "navegador" in res["message"]     # it says so, it does not hide it
        finally:
            cli.find_app_browser = real
    _con_html(caso)


def test_graph_open_without_the_html():
    viejo = cli.GRAPH_HTML
    try:
        cli.GRAPH_HTML = Path("no") / "existe" / "graph.html"
        res = cli.open_graph(launcher=lambda *a, **k: None, fallback=lambda u: None)
        assert "graphify update" in res["error"]
    finally:
        cli.GRAPH_HTML = viejo


def test_cached_sessions_hides_subagent_sessions_by_default():
    with tempfile.TemporaryDirectory() as d:
        proj = Path(d) / "projects" / "projA"
        proj.mkdir(parents=True)
        _fake_session(proj, "aaaaaaaa-0000-0000-0000-000000000000.jsonl", "prompt humano")
        _fake_session(proj, "agent-bbbbbbbb-0000-0000-0000-000000000000.jsonl", "brief de subagente")
        args = dict(projects_dir=Path(d) / "projects", knowledge_dir=Path(d) / "knowledge",
                    cache_path=Path(d) / "cache.json")

        rows, _ = cli.cached_sessions(**args)
        assert [r["title"] for r in rows] == ["prompt humano"]

        rows, _ = cli.cached_sessions(include_agents=True, **args)
        assert sorted(r["title"] for r in rows) == ["brief de subagente", "prompt humano"]


def test_timeline_lines_is_what_show_prints():
    with tempfile.TemporaryDirectory() as d:
        proj = Path(d) / "projects" / "projA"
        proj.mkdir(parents=True)
        f = _fake_session(proj, "cccccccc-0000-0000-0000-000000000000.jsonl", "hola")
        rows, _ = cli.cached_sessions(projects_dir=Path(d) / "projects",
                                      knowledge_dir=Path(d) / "knowledge",
                                      cache_path=Path(d) / "cache.json")
        lines = cli.timeline_lines(rows[0])
        assert lines[0].startswith("projA")
        assert any("hola" in l for l in lines)



def test_the_graph_window_is_painted_in_the_accent_you_picked():
    """The window is the one surface outside the TUI that carries the accent,
    and it was hardcoded turquoise however the config was set."""
    assert cli.MEMORY_TEMPLATE.read_text(encoding="utf-8").count(
        cli.TEMPLATE_ACCENT) == 1, "the template stopped declaring the accent"
    root = pathlib.Path(tempfile.mkdtemp()) / "memory" / "proj" / "PC"
    root.mkdir(parents=True)
    (root / "n.md").write_text("cuerpo", encoding="utf-8")
    real_mem, real_prefs = cli.srv.KNOWLEDGE_MEMORY, cli.i18n.get_prefs
    try:
        cli.srv.KNOWLEDGE_MEMORY = root.parent.parent
        cli.i18n.get_prefs = lambda: {"accent": "35"}
        html = cli.build_memory_graph(
            dest=pathlib.Path(tempfile.mkdtemp()) / "g.html").read_text(encoding="utf-8")
        assert f'--accent:{cli.ACCENT_HEX["35"]}' in html, "the window ignored the accent"
        assert cli.TEMPLATE_ACCENT not in html
        # the project spheres take the accent too: it is read off --accent
        cli.i18n.get_prefs = lambda: {}          # never configured → default
        html = cli.build_memory_graph(
            dest=pathlib.Path(tempfile.mkdtemp()) / "g.html").read_text(encoding="utf-8")
        assert f'--accent:{cli.ACCENT_HEX["36"]}' in html
    finally:
        cli.srv.KNOWLEDGE_MEMORY, cli.i18n.get_prefs = real_mem, real_prefs


def test_memory_graph_carries_the_body_so_the_window_can_read_it():
    """The graph window is one offline HTML file with no server behind it, so
    `read memory` only works if the text travelled inside the JSON."""
    import tempfile
    root = Path(tempfile.mkdtemp()) / "memory" / "proj" / "PC"
    root.mkdir(parents=True)
    (root / "nota.md").write_text(
        "---\nname: nota\ndescription: una\nmetadata:\n  type: user\n---\n\ncuerpo completo acá.\n",
        encoding="utf-8")
    src = root.parent.parent
    sin = cli.srv.memory_graph(src=src)
    con = cli.srv.memory_graph(src=src, bodies=True)
    mem = lambda g: [n for n in g["nodes"] if n["kind"] == "memory"][0]
    assert "body" not in mem(sin)                    # the API keeps paying nothing
    assert mem(con)["body"] == "cuerpo completo acá."  # frontmatter stripped


def test_the_graph_template_renders_markdown_and_escapes_it():
    """The reader is a markdown subset written by hand (no CDN in an offline
    file). Runs it under node when node is around; skipped otherwise."""
    import shutil as sh
    import subprocess
    import tempfile
    if not sh.which("node"):
        return
    html = cli.MEMORY_TEMPLATE.read_text(encoding="utf-8")
    part = html.split("// ── the reader ──", 1)[1].split("// ── detail panel ──", 1)[0]
    stub = """
const esc = s => String(s).replace(/[<>&]/g, ch => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;" }[ch]));
const nodes = [{id:'p/otra', label:'otra', kind:'memory', type:'user', machine:'PC',
                mtime:0, project:'p', body:''}];
const byId = new Map(nodes.map(n => [n.id, n]));
const day = () => '';
const document = {getElementById: () => ({classList:{add(){},remove(){},contains:()=>false},
  querySelectorAll:()=>[], set innerHTML(v){}, set textContent(v){}, set onclick(v){}, scrollTop:0})};
"""
    tail = """
const html = md(['# T', '', 'a **b** `c` [[otra]] [[nadie]].', 'sigue.', '',
                 '- uno', '', '```', '<script>x</script>', '```'].join(String.fromCharCode(10)));
const must = ['<h3>T</h3>', '<b>b</b>', '<code>c</code>', 'class="wiki" data-id="p/otra"',
              'class="dead"', '<ul><li>uno</li></ul>', '&lt;script&gt;x&lt;/script&gt;',
              'sigue.</p>'];
let bad = must.filter(m => !html.includes(m));
if (html.includes('<script>')) bad.push('raw script survived');
if (bad.length) { console.error(bad.join(' | ')); process.exit(1); }
"""
    d = Path(tempfile.mkdtemp()) / "reader.js"
    d.write_text(stub + part + tail.replace("`", chr(96)), encoding="utf-8")
    r = subprocess.run(["node", str(d)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr




def test_the_graph_html_survives_a_memory_that_quotes_markup():
    """Two real bugs, both fired the day memory bodies started travelling:

    1. a memory quoting `<script` put the HTML tokenizer into double-escaped
       state, so the real closing tag stopped closing the block;
    2. the template mentioned the data placeholder in its own opening comment,
       so the substitution hit both copies — and a memory quoting an HTML
       comment terminator closed that comment early and dumped the entire
       graph into the page as text.
    """
    import tempfile
    tpl = cli.MEMORY_TEMPLATE.read_text(encoding="utf-8")
    assert tpl.count(cli.PLACEHOLDER) == 1      # bug 2: one copy, in the script

    nasty = '<script>x</script> <!-- y --> ' + repr(chr(0x2028))[1:-1]
    out = cli._embeddable(json.dumps({"body": nasty + chr(0x2028)}))
    assert "<" not in out                      # bug 1: no raw markup at all
    assert chr(0x2028) not in out               # legal JSON, a newline to JS
    assert json.loads(out)["body"].startswith(nasty)   # and it still round-trips

    root = Path(tempfile.mkdtemp()) / "memory" / "proj" / "PC"
    root.mkdir(parents=True)
    (root / "n.md").write_text("cuerpo con <script>alert(1)</script> y <!-- x -->",
                               encoding="utf-8")
    real = cli.srv.KNOWLEDGE_MEMORY
    try:
        cli.srv.KNOWLEDGE_MEMORY = root.parent.parent
        built = cli.build_memory_graph(dest=Path(tempfile.mkdtemp()) / "g.html")
    finally:
        cli.srv.KNOWLEDGE_MEMORY = real
    html = built.read_text(encoding="utf-8")
    # the page still ends where it should: one script, one canvas, and the
    # markup the memory quoted never became markup
    assert html.count("</script>") == 1
    assert html.index("<canvas") < html.index("<script>")
    assert "alert(1)" in html and "<script>alert(1)" not in html



def test_a_chat_of_ours_that_only_the_repo_has_can_be_brought():
    """Claude Code prunes its transcripts; the export stays. The row is ours
    (no machine) but there is nothing on disk to resume."""
    row = {"machine": None, "synced": True,
           "path": str(cli.srv.KNOWLEDGE_SESSIONS / "me" / "p" / "x.jsonl")}
    assert cli.session_todo(row) == "bring"
    assert cli.session_todo(dict(row, path="/home/me/.claude/projects/p/x.jsonl")) is None


def test_session_todo():
    # local and never exported → keep; from elsewhere → bring; exported → nothing
    with tempfile.TemporaryDirectory() as d:
        live = Path(d) / "live.jsonl"
        live.write_text("{}", encoding="utf-8")
        old = cli.srv.KNOWLEDGE_SESSIONS
        cli.srv.KNOWLEDGE_SESSIONS = Path(d) / "k"
        try:
            rows = [{"id": "a", "project": "p", "path": str(live), "machine": None},
                    {"id": "b", "project": "p", "path": str(live), "machine": "other"}]
            cli.mark_synced(rows)
            assert [cli.session_todo(r) for r in rows] == ["keep", "bring"]
            out = cli.srv.KNOWLEDGE_SESSIONS / cli.srv.LOCAL_MACHINE / "p" / "a.jsonl"
            out.parent.mkdir(parents=True)
            out.write_text("{}", encoding="utf-8")
            os.utime(out, (live.stat().st_mtime + 5,) * 2)
            cli.mark_synced(rows)
            assert cli.session_todo(rows[0]) is None
        finally:
            cli.srv.KNOWLEDGE_SESSIONS = old
    # the band moved to `braingent data` / `braingent act`
    assert "mod" not in cli.CLI


def test_data_detail_turns_a_chat_or_a_memory_into_markdown():
    real = (cli.cached_sessions, cli.srv.session_timeline, cli.srv.KNOWLEDGE_MEMORY)
    try:
        cli.cached_sessions = lambda **k: ([{"id": "abc", "title": "Fix it", "project": "p",
                                             "mtime": 1.0, "path": "/x.jsonl"}], {})
        cli.srv.session_timeline = lambda path: {"timeline": [
            {"role": "user", "text": "why?"}, {"role": "tool", "tool": "Bash", "detail": "ls"},
            {"role": "assistant", "text": "because"}]}
        d = json.loads(cli.main(["data", "detail", "chat", "abc"])["message"])
        assert d["title"] == "Fix it"
        md = d["markdown"]
        assert md.index("why?") < md.index("Bash") < md.index("because"), md
        # the reader tells who spoke: a tool call belongs to Claude's turn
        assert [x["who"] for x in d["turns"]] == ["user", "claude"], d["turns"]
        assert d["turns"][0]["markdown"] == "why?"
        claude = d["turns"][1]["markdown"]
        assert claude.index("Bash") < claude.index("because"), claude

        cli.srv.KNOWLEDGE_MEMORY = Path(tempfile.mkdtemp())
        f = cli.srv.KNOWLEDGE_MEMORY / "my proj" / "pc" / "a-note.md"
        f.parent.mkdir(parents=True)
        f.write_text("# hello", encoding="utf-8")
        d = json.loads(cli.main(["data", "detail", "memory", "my proj/pc/a-note"])["message"])
        assert d == {"title": "a-note", "markdown": "# hello"}

        for bad in (["chat", "nope"], ["memory", "../../etc/passwd"], ["what", "x"]):
            assert "error" in json.loads(cli.main(["data", "detail", *bad])["message"]), bad
    finally:
        cli.cached_sessions, cli.srv.session_timeline, cli.srv.KNOWLEDGE_MEMORY = real


def test_settings_are_read_and_set_through_data_and_act():
    real = (cli.i18n.LANG, cli.i18n.PREFS)
    try:
        cli.i18n.PREFS = Path(tempfile.mkdtemp()) / "prefs.json"
        _, final = None, json.loads(cli.main(["act", "set", "lang", "es"])["message"])
        assert final["done"] is True
        s = json.loads(cli.main(["data", "settings"])["message"])
        assert s["lang"] == "es" and s["langs"] == ["en", "es"]
        cli.main(["act", "set", "accent", "32"])
        s = json.loads(cli.main(["data", "settings"])["message"])
        assert s["accent"] == "32" and {"code": "32", "name": cli.i18n.t("c_verde")} in s["accents"]
        for bad in (["lang", "fr"], ["accent", "99"], ["volume", "11"]):
            assert "error" in json.loads(cli.main(["act", "set", *bad])["message"]), bad
    finally:
        cli.i18n.set_lang(real[0])
        cli.i18n.LANG, cli.i18n.PREFS = real


def test_act_delete_takes_many_targets_here_or_everywhere():
    import contextlib, io
    names = ("delete_skill", "forget", "plugin_cmd", "delete_session", "delete_memory")
    real = {n: getattr(cli.srv, n) for n in names}
    calls = []

    def run(*argv):
        with contextlib.redirect_stdout(io.StringIO()):
            return json.loads(cli.main(["act", "delete", *argv])["message"])
    try:
        cli.srv.delete_skill = lambda sid: calls.append(("rm skill", sid)) or None
        cli.srv.forget = lambda target, apply=False: calls.append(("forget", target, apply)) or ([], None)
        cli.srv.plugin_cmd = lambda verb, name: calls.append((verb, name)) or {}
        cli.srv.delete_session = lambda sid, everywhere=False: calls.append(("chat", sid, everywhere)) or None
        cli.srv.delete_memory = lambda project, slug: calls.append(("memory", project, slug)) or None

        final = run("skill:x", "plugin:y@m", "chat:c1")
        assert final["done"] is True, final
        assert calls == [("rm skill", "personal:x"), ("uninstall", "y@m"), ("chat", "c1", False)], calls

        calls.clear()
        final = run("--scope", "everywhere", "skill:x", "memory:my proj/pc/s", "chat:c1")
        assert final["done"] is True, final
        assert calls == [("rm skill", "personal:x"), ("forget", "skill:x", True),
                         ("memory", "my proj", "s"), ("chat", "c1", True)], calls

        # a memory has no "only here": refused, and the rest still goes
        calls.clear()
        final = run("memory:p/pc/s", "skill:x")
        assert "error" in final and calls == [("rm skill", "personal:x")], (final, calls)

        # everywhere is fine when one of the two sides had it
        cli.srv.delete_skill = lambda sid: "skill not found"
        assert run("--scope", "everywhere", "skill:x")["done"] is True
        cli.srv.forget = lambda target, apply=False: ([], "not in repo")
        assert "error" in run("--scope", "everywhere", "skill:x")
    finally:
        for n, f in real.items():
            setattr(cli.srv, n, f)


def test_settings_cover_sync_modules_badge_and_this_machines_look():
    import contextlib, io
    names = ("config_status", "get_sync_prefs", "set_sync_prefs", "badge_status", "set_badge",
             "machine_look", "set_machine_look", "set_project_path")
    real = {n: getattr(cli.srv, n) for n in names}
    real_ui = (cli._ui()._origin, cli._ui()._upstream)
    state = {"mods": ["skills"], "badge": False, "look": {"icon": "desktop", "color": "cyan"}, "paths": {}}

    def run(*argv):
        with contextlib.redirect_stdout(io.StringIO()):
            return json.loads(cli.main(list(argv))["message"])
    try:
        cli.srv.config_status = lambda: [{"id": m, "enabled": m in state["mods"]} for m in ("skills", "hooks")]
        cli.srv.get_sync_prefs = lambda: list(state["mods"])
        cli.srv.set_sync_prefs = lambda mods: state.update(mods=mods) or mods
        cli.srv.badge_status = lambda: {"on": state["badge"]}
        cli.srv.set_badge = lambda on: state.update(badge=on) or {}
        cli.srv.machine_look = lambda m: dict(state["look"])
        cli.srv.set_machine_look = lambda **k: state["look"].update(k) or state["look"]
        cli.srv.set_project_path = lambda p, path: state["paths"].update({p: path}) or {}
        cli._ui()._origin = lambda: "git@github.com:me/brain.git"
        cli._ui()._upstream = lambda: "https://github.com/x/braingent-sto"

        s = run("data", "settings")
        assert s["modules"] == [{"id": "skills", "enabled": True}, {"id": "hooks", "enabled": False}]
        assert s["badge"] is False and s["look"] == {"icon": "desktop", "color": "cyan"}
        assert "laptop" in s["icons"] and "green" in s["colors"]
        assert s["cloud"] == "git@github.com:me/brain.git"

        assert run("act", "set", "module", "hooks", "on")["done"] and state["mods"] == ["skills", "hooks"]
        assert run("act", "set", "module", "skills", "off")["done"] and state["mods"] == ["hooks"]
        assert run("act", "set", "badge", "on")["done"] and state["badge"] is True
        assert run("act", "set", "icon", "laptop")["done"] and state["look"]["icon"] == "laptop"
        assert run("act", "set", "color", "green")["done"] and state["look"]["color"] == "green"
        for bad in (["module", "nope", "on"], ["badge", "maybe"], ["icon", "toaster"], ["color", "pink"]):
            assert "error" in run("act", "set", *bad), bad

        here = tempfile.mkdtemp()
        assert run("act", "set-folder", "p", here)["done"] and state["paths"] == {"p": here}
        assert "error" in run("act", "set-folder", "p", here + "/missing")   # a folder that is not there
    finally:
        for n, f in real.items():
            setattr(cli.srv, n, f)
        cli._ui()._origin, cli._ui()._upstream = real_ui


def test_update_graph_and_usage_reach_the_engine():
    import contextlib, io
    real = (cli.srv.update_apply, cli.open_memory_graph, cli.srv.usage_snapshot)

    def run(*argv):
        with contextlib.redirect_stdout(io.StringIO()):
            return json.loads(cli.main(list(argv))["message"])
    try:
        cli.srv.update_apply = lambda progress=None: {"ok": True, "message": "merged"}
        assert run("act", "update")["done"] is True
        cli.srv.update_apply = lambda progress=None: {"error": "dirty tree"}
        assert run("act", "update") == {"error": "dirty tree"}
        cli.open_memory_graph = lambda: {"message": "opened"}
        assert run("act", "graph")["done"] is True
        cli.srv.usage_snapshot = lambda detail=False: {"limits": [{"kind": "session", "percent": 34}]}
        assert run("data", "usage") == {"limits": [{"kind": "session", "percent": 34}]}
    finally:
        cli.srv.update_apply, cli.open_memory_graph, cli.srv.usage_snapshot = real


def test_data_views_print_json_and_never_a_traceback():
    import ui_data as ui
    real = (ui.status_data, cli.cached_sessions, cli.mark_synced, cli.srv.list_memory,
            cli.srv.project_paths)
    try:
        ui.status_data = lambda cwd=None, fetch=False, limits=False, all_chats=False: {
            "state": "uptodate", "cwd": cwd, "fetch": fetch, "limits": limits, "all": all_chats}
        cli.cached_sessions = lambda **k: ([{"id": "a", "title": "t", "project": "p",
                                             "mtime": 1.0, "machine": None, "path": "/x"}], {})
        cli.mark_synced = lambda rows: [r.update(synced=False) or r for r in rows]
        cli.srv.list_memory = lambda: [{"project": "p", "memories": []}]
        cli.srv.project_paths = lambda: {"p": {cli.srv.LOCAL_MACHINE: "/work/p"}}

        s = json.loads(cli.main(["data", "status", "--cwd", "/w", "--fetch"])["message"])
        assert s == {"state": "uptodate", "cwd": "/w", "fetch": True, "limits": False,
                     "all": False}
        s = json.loads(cli.main(["data", "status", "--limits", "--all"])["message"])
        assert s["limits"] is True and s["fetch"] is False and s["all"] is True
        c = json.loads(cli.main(["data", "chats"])["message"])
        assert c["rows"][0]["state"] == "local"
        assert c["rows"][0]["machine"] == cli.srv.LOCAL_MACHINE
        assert c["folders"] == {"p": "/work/p"}
        m = json.loads(cli.main(["data", "memories"])["message"])
        assert m["projects"][0]["project"] == "p"

        ui.status_data = lambda **k: 1 / 0
        assert "ZeroDivisionError" in json.loads(cli.main(["data", "status"])["message"])["error"]
        assert "error" in json.loads(cli.main(["data", "bogus"])["message"])
    finally:
        (ui.status_data, cli.cached_sessions, cli.mark_synced, cli.srv.list_memory,
         cli.srv.project_paths) = real


def test_act_streams_steps_and_ends_in_exactly_one_final_line():
    import contextlib, io
    real = (cli.srv.sync_pull, cli.srv.sync_push, cli.project_todo,
            cli.srv.keep_session, cli.srv.resume_session, cli.srv.project_of_cwd,
            cli.srv.local_project_path, cli.srv.forget)

    def run(*argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            final = cli.main(["act", *argv])["message"]
        return [json.loads(l) for l in buf.getvalue().splitlines()], json.loads(final)

    try:
        def pull(progress=None):
            progress("s_fetch")
            return {"ok": True}
        cli.srv.sync_pull = pull
        cli.srv.sync_push = lambda progress=None: {"ok": True}
        cli.project_todo = lambda p: (["k1"], ["b1"])
        cli.srv.keep_session = lambda sid: {"ok": True}
        cli.srv.resume_session = lambda sid: {"ok": True}
        cli.srv.project_of_cwd = lambda cwd, fallback="": "p"
        cli.srv.local_project_path = lambda p: "/work/p"

        steps, final = run("sync", "--cwd", "/work/p")
        assert [s["step"] for s in steps] == [i18n.t("s_fetch"), i18n.t("s_chats")]
        assert final["done"] is True

        kept, brought, asked = [], [], []
        cli.project_todo = lambda p: asked.append(p) or (["k1", "k2"], ["b1"])
        cli.srv.keep_session = lambda sid: kept.append(sid) or {"ok": True}
        cli.srv.resume_session = lambda sid: brought.append(sid) or {"ok": True}
        _, final = run("sync", "--all")     # the TUI: send every chat, bring none
        assert asked == [None] and kept == ["k1", "k2"] and brought == []
        assert final["done"] is True

        asked.clear()
        _, final = run("bring-chats", "p")  # a whole project's chats, by hand
        assert asked == ["p"] and brought == ["b1"] and kept == ["k1", "k2"]
        assert final["done"] is True
        cli.srv.local_project_path = lambda p: None
        _, final = run("bring-chats", "p")  # nowhere here to file them
        assert "error" in final and brought == ["b1"]
        cli.srv.local_project_path = lambda p: "/work/p"

        cli.srv.sync_push = lambda progress=None: {"error": "no network"}
        _, final = run("sync")
        assert final == {"error": "no network"}

        cli.srv.forget = lambda target, apply=False: (["knowledge/config/skills/skills/x"], None)
        _, final = run("forget", "skill:x", "--dry")
        assert final["paths"] == ["knowledge/config/skills/skills/x"]

        _, final = run("bogus")
        assert "error" in final
        cli.srv.sync_pull = lambda progress=None: 1 / 0
        _, final = run("pull")
        assert "ZeroDivisionError" in final["error"]
    finally:
        (cli.srv.sync_pull, cli.srv.sync_push, cli.project_todo,
         cli.srv.keep_session, cli.srv.resume_session, cli.srv.project_of_cwd,
         cli.srv.local_project_path, cli.srv.forget) = real



def test_sync_steps_carry_a_rising_percent():
    import contextlib, io
    def pull(say):
        for k in ("s_fetch", "s_merge", "s_apply", "s_import"):
            say(k)
        return {}
    def push(say):
        for k in ("s_fetch", "s_sessions", "s_config", "s_memory", "s_add", "s_commit", "s_push"):
            say(k)
        return {}
    old = cli.srv.sync_pull, cli.srv.sync_push
    cli.srv.sync_pull, cli.srv.sync_push = pull, push
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            cli._act_sync()
    finally:
        cli.srv.sync_pull, cli.srv.sync_push = old
    pcts = [json.loads(l)["pct"] for l in out.getvalue().splitlines() if l.strip()]
    assert len(pcts) == 11 and pcts == sorted(pcts) and 0 < pcts[0] and pcts[-1] <= 100, pcts
    with contextlib.redirect_stdout(io.StringIO()) as o:
        cli._step("s_fetch")   # outside a sync: a step with no percent
    assert "pct" not in json.loads(o.getvalue())

if __name__ == "__main__":
    test_cached_sessions_reuses_entry_and_reparses_on_change()
    test_cached_sessions_drops_deleted_and_survives_corrupt_cache()
    test_cached_sessions_fills_the_project_path_registry()
    test_search_finds_prompts_reloaded_from_cache()
    test_setup_adds_the_recall_hook_once_and_keeps_the_others()
    test_setup_on_windows_names_python_and_swaps_a_stale_path()
    test_color_off_emits_no_ansi()
    test_sync_steps_carry_a_rising_percent()
    test_unknown_command_lists_valid_ones()
    test_no_args_defaults_to_status()
    test_bad_arity_is_a_usage_error()
    test_ui_rejects_extra_args_instead_of_opening()
    test_sessions_groups_by_project()
    test_sessions_of_one_project_and_long_name_alignment()
    test_sessions_empty()
    test_resolve_id_unique_missing_and_ambiguous()
    test_show_renders_roles_and_returns_footer()
    test_search_snippet_highlights_and_falls_back_to_title()
    test_search_splits_quoted_phrase_into_terms_for_snippet()
    test_search_lists_hits_and_reports_extras()
    test_skills_lists_and_shows()
    test_skills_pack_zips_for_claude_ai()
    test_usage_renders_limits_and_warns_without_ccusage()
    test_machines_marks_the_local_one()
    test_memory_lists_shows_and_searches()
    test_status_and_config_print_text_not_json()
    test_graph_stats_counts_orphans_and_top()
    test_graph_neighbors_splits_in_and_out()
    test_graph_command_without_file()
    test_graph_open_launches_a_chromeless_window()
    test_graph_open_falls_back_to_the_browser_without_chromium()
    test_ui_says_what_is_missing_instead_of_opening_nothing()
    test_ui_opens_the_go_tui_building_it_once_per_version()
    test_ui_downloads_the_build_of_its_version_where_go_is_missing()
    test_ui_takes_no_flag_at_all()
    test_graph_open_without_the_html()
    test_cached_sessions_hides_subagent_sessions_by_default()
    test_timeline_lines_is_what_show_prints()
    test_the_graph_window_is_painted_in_the_accent_you_picked()
    test_memory_graph_carries_the_body_so_the_window_can_read_it()
    test_the_graph_template_renders_markdown_and_escapes_it()
    test_the_graph_html_survives_a_memory_that_quotes_markup()
    test_session_todo()
    test_a_chat_of_ours_that_only_the_repo_has_can_be_brought()
    test_data_views_print_json_and_never_a_traceback()
    test_act_streams_steps_and_ends_in_exactly_one_final_line()
    test_data_detail_turns_a_chat_or_a_memory_into_markdown()
    test_settings_are_read_and_set_through_data_and_act()
    test_act_delete_takes_many_targets_here_or_everywhere()
    test_settings_cover_sync_modules_badge_and_this_machines_look()
    test_update_graph_and_usage_reach_the_engine()
    print("OK")
