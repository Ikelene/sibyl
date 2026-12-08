"""Subscription providers (Claude Code / Codex CLIs) with the subprocess mocked."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sibyl_app import providers
from sibyl_app.providers import Provider, ProviderError, Router
from sibyl_app.store import Store


def prov(kind, **extra):
    return Provider({"id": 1, "name": kind, "kind": kind, "keys": [], "extra": extra})


class FakeProc:
    def __init__(self, out=b"", err=b"", code=0, hang=False):
        self.out, self.err, self.returncode, self.hang, self.killed = out, err, code, hang, False

    async def communicate(self, data=None):
        self.stdin = data
        if self.hang:
            await asyncio.sleep(10)
        return self.out, self.err

    def kill(self):
        self.killed = True


def patch_exec(proc, seen=None):
    async def fake(*argv, **kw):
        if seen is not None:
            seen.append((argv, kw))
        return proc
    return mock.patch("asyncio.create_subprocess_exec", fake), mock.patch("shutil.which", lambda n: "/bin/" + n)


def run_chat(p, proc, messages=None, seen=None, **opts):
    a, b = patch_exec(proc, seen)
    with a, b:
        return asyncio.run(p.chat("sonnet", "be nice", messages or [{"role": "user", "content": "hi"}], opts, None))


class ClaudeTests(unittest.TestCase):
    def test_args_enable_no_tools(self):
        argv = prov("claude_code").claude_argv("claude", "opus", "sys")
        self.assertEqual(argv[:2], ["claude", "-p"])
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--max-turns") + 1], "1")
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertEqual(argv[argv.index("--system-prompt") + 1], "sys")
        self.assertIn("json", argv)

    def test_parses_result(self):
        seen = []
        proc = FakeProc(json.dumps({"type": "result", "is_error": False, "result": " hello there "}).encode())
        text = run_chat(prov("claude_code"), proc, [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"},
                                                  {"role": "user", "content": "again"}], seen)
        self.assertEqual(text, "hello there")
        self.assertIn(b"[assistant]\nyo", proc.stdin)
        self.assertIn(b"again", proc.stdin)

    def test_error_result_hints_login(self):
        proc = FakeProc(json.dumps({"is_error": True, "result": "Not logged in. Please run /login"}).encode(), code=1)
        with self.assertRaises(ProviderError) as e:
            run_chat(prov("claude_code"), proc)
        self.assertIn("docs/subscriptions.md", str(e.exception))

    def test_timeout_kills(self):
        proc = FakeProc(hang=True)
        with self.assertRaises(ProviderError) as e:
            run_chat(prov("claude_code"), proc, timeout=0.05)
        self.assertIn("didn't answer", str(e.exception))
        self.assertTrue(proc.killed)

    def test_missing_cli(self):
        with mock.patch("shutil.which", lambda n: None):
            with self.assertRaises(ProviderError) as e:
                asyncio.run(prov("claude_code").chat("sonnet", "", [{"role": "user", "content": "x"}], {}, None))
        self.assertIn("isn't installed", str(e.exception))

    def test_models(self):
        self.assertIn("sonnet", asyncio.run(prov("claude_code").models()))
        self.assertTrue(asyncio.run(prov("codex").models()))


class CodexTests(unittest.TestCase):
    def test_args_are_read_only(self):
        argv = prov("codex").codex_argv("codex", "gpt-5", "/w", "/w/o.txt")
        self.assertEqual(argv[:2], ["codex", "exec"])
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        self.assertIn("--skip-git-repo-check", argv)
        self.assertEqual(argv[argv.index("-o") + 1], "/w/o.txt")
        self.assertEqual(argv[-1], "-")

    def test_reads_output_file(self):
        seen = []
        proc = FakeProc()
        real = providers.Provider.codex_argv

        def argv(self, exe, model, workdir, outfile, images=()):
            Path(outfile).write_text("  the answer \n", encoding="utf-8")
            return real(self, exe, model, workdir, outfile, images)
        with mock.patch.object(providers.Provider, "codex_argv", argv):
            text = run_chat(prov("codex"), proc, seen=seen)
        self.assertEqual(text, "the answer")
        self.assertIn(b"be nice", proc.stdin)
        self.assertNotEqual(seen[0][1].get("cwd"), None)

    def test_failure_with_no_answer(self):
        with self.assertRaises(ProviderError) as e:
            run_chat(prov("codex"), FakeProc(err=b"please log in", code=1))
        self.assertIn("docs/subscriptions.md", str(e.exception))


class OwnerOnlyTests(unittest.TestCase):
    def test_owner_only_step_is_skipped_for_others(self):
        s = Store(str(Path(tempfile.mkdtemp()) / "t.db"))
        sub = s.save_provider({"name": "sub", "kind": "claude_code", "extra": {"owner_only": True}})
        api = s.save_provider({"name": "api", "kind": "ollama"})
        s.save_chain({"name": "main", "steps": [{"provider": sub, "model": "sonnet"}, {"provider": api, "model": "m"}]})
        calls = []

        async def fake(self, model, system, messages, opts, key):
            calls.append(self.name)
            return "ok"
        with mock.patch.object(providers.Provider, "chat", fake):
            asyncio.run(Router(s).ask("main", "", [], is_owner=False))
            asyncio.run(Router(s).ask("main", "", [], is_owner=True))
        self.assertEqual(calls, ["api", "sub"])

    def test_only_owner_only_steps_is_an_error(self):
        s = Store(str(Path(tempfile.mkdtemp()) / "t.db"))
        sub = s.save_provider({"name": "sub", "kind": "codex", "extra": {"owner_only": True}})
        s.save_chain({"name": "main", "steps": [{"provider": sub, "model": "gpt-5"}]})
        with self.assertRaises(ProviderError):
            asyncio.run(Router(s).ask("main", "", [], is_owner=False))


if __name__ == "__main__":
    unittest.main()


def test_codex_models_come_from_its_own_cache(tmp_path):
    import json
    from sibyl_app import providers
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "gpt-6-sol", "visibility": "list", "priority": 7},
        {"slug": "hidden-one", "visibility": "hide", "priority": 1},
        {"slug": "gpt-6.2-sol", "visibility": "list", "priority": 1}]}))
    assert providers.codex_models(str(tmp_path)) == ["default", "gpt-6.2-sol", "gpt-6-sol"]
    assert providers.codex_models(str(tmp_path / "nope")) == ["default"]


def test_codex_default_model_means_no_flag():
    from sibyl_app.providers import Provider
    p = Provider({"id": 1, "name": "c", "kind": "codex", "base_url": "", "keys": "[]", "extra": "{}", "enabled": 1})
    assert "-m" not in p.codex_argv("codex", "default", "/w", "/w/o")
    argv = p.codex_argv("codex", "gpt-6.2-sol", "/w", "/w/o")
    assert argv[argv.index("-m") + 1] == "gpt-6.2-sol"
