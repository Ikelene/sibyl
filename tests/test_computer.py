import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from sibyl_app import computer, sites, tools
from sibyl_app.brain import Turn
from tests.test_sibyl import FakeBot, StubRouter, temp_store

TOKEN = "ghp_SECRETTOKEN123"


class FakeDocker:
    """stands in for the docker CLI: records every call, answers the few the sandbox makes"""

    def __init__(self, probe="BLOCKED", status=b"", files=None):
        self.calls, self.inputs = [], []
        self.probe, self.status, self.files = probe, status, files or {}

    async def run(self, *args, input=None, timeout=60, cap=0):
        args = [str(a) for a in args]
        self.calls.append(args)
        self.inputs.append(input)
        if args[:2] == ["network", "inspect"]:
            return 0, b"172.30.77.1\n", b""
        if args[0] == "run" and "--rm" in args:
            return 0, self.probe.encode(), b""
        if "rev-parse" in args:
            return 0, b"abc123\n", b""
        if "status" in args:
            return 0, self.status, b""
        if "head" in " ".join(args) and args[-1].startswith("/work/"):
            return 0, self.files.get(args[-1], b"content"), b""
        return 0, b"", b""


def box_with(docker, **cfg):
    box = computer.Sandbox(dict({"computer.image": "img"}, **cfg), docker)
    box.isolated_at = time.time()  # the isolation probe has its own tests
    return box


class TagTests(unittest.TestCase):
    def test_blocks_and_lines(self):
        raw = "on it\n[run]\nfor i in 1 2; do\n  echo $((i+1)) [ -f x ] > a\ndone\n[/run]\n[write: app.py]\n```python\nprint('hi')\nx = [search: nope]\n```\n[/write]\n[read: app.py]\n[run: ls -la | wc -l]\n[pr: a/b | the title | the body]"
        got = [(n, v) for n, v, _, _ in tools.find(raw)]
        self.assertEqual([n for n, _ in got], ["run", "write", "read", "run", "pr"])  # no search tag from inside the file
        self.assertIn("echo $((i+1))", got[0][1])
        self.assertEqual(tools.split_write(got[1][1]), ("app.py", "print('hi')\nx = [search: nope]"))
        self.assertEqual(got[3][1], "ls -la | wc -l")
        self.assertEqual(tools.split_pr(got[4][1]), ("a/b", "the title", "the body"))

    def test_one_line_write(self):
        (n, v, _, _), = tools.find("[write: a.txt | hello there]")
        self.assertEqual((n, tools.split_write(v)), ("write", ("a.txt", "hello there")))

    def test_nothing_leaks_into_chat(self):
        raw = "ok doing it\n[run]\nrm -rf x\n[/run]\nand then\n[write: a.py]\nsecret code\n[/write]\n[read: a.py]\n[host: site]\ndone"
        self.assertEqual(tools.strip(raw), "ok doing it\nand then\ndone")
        self.assertEqual(tools.strip("hi\n[run]\nnever closed\nmore"), "hi")  # an unclosed block is dropped too
        self.assertIn("[run: x]", tools.strip("a\n[run: x]", names={"search"}))
        self.assertEqual(tools.strip("run: it works fine\nread: this"), "run: it works fine\nread: this")  # plain words stay

    def test_old_tags_still_parse(self):
        self.assertEqual([t[:2] for t in tools.find("[gif: x] [search: y]")], [("gif", "x"), ("search", "y")])


class AddressTests(unittest.TestCase):
    def test_blocked(self):
        for a in ("192.168.1.220", "10.1.2.3", "172.16.0.1", "172.30.77.1", "127.0.0.1", "169.254.169.254", "100.64.0.9", "::1",
                  "fd00::1", "fe80::1", "::ffff:192.168.1.1", "[::1]", "0.0.0.0", "224.0.0.1"):
            self.assertTrue(computer.is_blocked_address(a), a)

    def test_public_and_names(self):
        for a in ("8.8.8.8", "140.82.112.3", "2606:4700::1111", "github.com", ""):
            self.assertFalse(computer.is_blocked_address(a), a)

    def test_clone_urls(self):
        self.assertEqual(computer.repo_from_url("https://github.com/Foo/bar.git"), ("Foo/bar", "bar"))
        for bad in ("http://192.168.1.5/a/b", "https://localhost/a/b", "git@github.com:a/b", "https://u:p@github.com/a/b", "https://github.com/a"):
            with self.assertRaises(computer.ComputerError):
                computer.repo_from_url(bad)

    def test_allowed_repos(self):
        self.assertTrue(computer.repo_allowed("any/thing", ""))
        self.assertTrue(computer.repo_allowed("Nat/site", "nat/*"))
        self.assertTrue(computer.repo_allowed("nat/site", "other, nat"))
        self.assertFalse(computer.repo_allowed("evil/site", "nat/site, other/*"))

    def test_paths_stay_in_work(self):
        self.assertEqual(computer.clean_path("a/b.py"), "/work/a/b.py")
        for bad in ("../etc/passwd", "/etc/passwd", "/work/../etc", ""):
            with self.assertRaises(computer.ComputerError):
                computer.clean_path(bad)


class SandboxTests(unittest.TestCase):
    def test_container_is_locked_down(self):
        args = box_with(FakeDocker()).create_args("sbx")
        joined = " ".join(args)
        self.assertNotIn("--privileged", args)
        self.assertNotIn("-v", args)
        self.assertNotIn("--volume", args)
        self.assertNotIn("--mount", args)
        self.assertNotIn("host", " ".join(args[args.index("--network"):args.index("--network") + 2]))
        for want in ("--cap-drop ALL", "no-new-privileges", "--read-only", "--user 1000:1000", f"--network {computer.NETWORK}",
                     "--memory ", "--cpus ", "--pids-limit ", "size="):
            self.assertIn(want, joined)

    def test_isolation_probe(self):
        async def go(answer):
            box = computer.Sandbox({}, FakeDocker(probe=answer))
            with mock.patch.object(computer, "lan_address", return_value="192.168.1.220"):
                await box.verify_isolation()
            return box
        asyncio.run(go("BLOCKED"))
        with self.assertRaises(computer.ComputerError):
            asyncio.run(go("REACHED"))

    def test_nothing_starts_unless_isolated(self):
        d = FakeDocker(probe="REACHED")
        box = computer.Sandbox({}, d)
        with mock.patch.object(computer, "lan_address", return_value="192.168.1.220"):
            with self.assertRaises(computer.ComputerError):
                asyncio.run(box.run("scope", "echo hi"))
        self.assertFalse(any(c[:2] == ["run", "-d"] for c in d.calls))

    def test_idle_containers_are_removed(self):
        d = FakeDocker()
        box = box_with(d, **{"computer.idle_minutes": 1})

        async def go():
            await box.run("s", "echo hi")
            box.live["s"]["used"] -= 120
            return await box.reap()
        self.assertEqual(asyncio.run(go()), 1)
        self.assertTrue(any(c[:2] == ["rm", "-f"] and c[2].startswith("sibyl-sbx-") for c in d.calls[1:]))
        self.assertEqual(box.live, {})

    def test_token_never_reaches_docker(self):
        d = FakeDocker(status=b" M app.py\0?? new.txt\0 D gone.txt\0")
        box = box_with(d)
        store = temp_store()
        store.set("computer.github_token", TOKEN)
        store.set("computer.github_allowed", "nat/*")
        bot = FakeBot(store, StubRouter([]))
        seen = {}

        async def fake_pr(token, repo, title, body, head, files, session=None):
            seen.update(token=token, repo=repo, head=head, files=files)
            return "https://github.com/nat/site/pull/1"

        async def go():
            await box.clone("scope", "https://github.com/nat/site")
            with mock.patch("sibyl_app.computer.open_pull_request", fake_pr):
                return await bot.brain.open_pr(box, "scope", store.settings(), "nat/site | fix it | did a thing")
        url = asyncio.run(go())
        self.assertEqual(url, "https://github.com/nat/site/pull/1")
        self.assertEqual(seen["token"], TOKEN)  # Sibyl has it...
        self.assertEqual(set(seen["files"]), {"app.py", "new.txt", "gone.txt"})
        self.assertIsNone(seen["files"]["gone.txt"])
        everything = repr(d.calls) + repr(d.inputs) + repr(box.create_args("x"))
        self.assertNotIn(TOKEN, everything)  # ...and docker never does
        self.assertNotIn("ghp_", everything)

    def test_pr_refuses_other_repos_and_unknown_clones(self):
        store = temp_store()
        store.set("computer.github_token", TOKEN)
        store.set("computer.github_allowed", "nat/*")
        bot = FakeBot(store, StubRouter([]))
        box = box_with(FakeDocker())
        for value in ("evil/repo | t | b", "nat/never-cloned | t | b"):
            with self.assertRaises(computer.ComputerError):
                asyncio.run(bot.brain.open_pr(box, "s", store.settings(), value))

    def test_bad_paths_from_the_container_are_refused(self):
        d = FakeDocker(status=b" M ../../etc/passwd\0")
        box = box_with(d)

        async def go():
            await box.clone("s", "https://github.com/nat/site")
            await box.changes("s", "/work/site")
        with self.assertRaises(computer.ComputerError):
            asyncio.run(go())


class SitesTests(unittest.TestCase):
    def test_serving_rules(self):
        root = Path(tempfile.mkdtemp())
        (root / "blog-1").mkdir()
        (root / "blog-1" / "index.html").write_text("hi")
        (root / "blog-1" / "sub").mkdir()
        (root / "blog-1" / "sub" / "a.css").write_text("x")
        (root / "blog-1" / ".meta.json").write_text("{}")
        (root / "secret.txt").write_text("no")
        self.assertEqual(sites.resolve(root, "blog-1", "").name, "index.html")
        self.assertEqual(sites.resolve(root, "blog-1", "sub/a.css").name, "a.css")
        self.assertIsNone(sites.resolve(root, "blog-1", "sub"))        # no directory listing
        self.assertIsNone(sites.resolve(root, "blog-1", ".meta.json"))  # no dotfiles
        self.assertIsNone(sites.resolve(root, "blog-1", "../secret.txt"))
        self.assertIsNone(sites.resolve(root, "..", "secret.txt"))
        self.assertIsNone(sites.resolve(root, "nope", ""))
        self.assertEqual(sites.site_for("blog-1.sites.x.com:8711", "sites.x.com"), "blog-1")
        self.assertEqual(sites.site_for("a.b.sites.x.com", "sites.x.com"), "")

    def test_install_drops_links(self):
        root = Path(tempfile.mkdtemp())
        src = root / "in"
        src.mkdir()
        (src / "index.html").write_text("ok")
        try:
            (src / "link").symlink_to("/etc/passwd")
        except (OSError, NotImplementedError):
            pass
        s = computer.Sites(root / "sites")
        s.install("x-1", src, False)
        self.assertTrue((root / "sites" / "x-1" / "index.html").exists())
        self.assertFalse((root / "sites" / "x-1" / "link").exists())
        self.assertEqual(s.url({"computer.host_domain": "sites.x.com"}, "x-1"), "https://x-1.sites.x.com/")
        self.assertEqual(s.url({"computer.host_domain": "jarvis.x.com", "computer.host_style": "path"}, "x-1", "a.html"),
                         "https://jarvis.x.com/x-1/a.html")
        with self.assertRaises(computer.ComputerError):
            s.url({}, "x-1")


class BrainTests(unittest.TestCase):
    def test_actions_show_their_work_and_results_loop_back(self):
        store = temp_store()
        store.save_ai({"features": {"computer": True}, "computer_chain": "strong"})
        r = StubRouter(["let me try\n[run]\necho hi\n[/run]", "it printed hi"])
        bot = FakeBot(store, r)
        box = mock.Mock()
        box.run = mock.AsyncMock(return_value=("hi\n[exit code 0]", 0))

        class Rec:
            spoken = []

            def __init__(self):
                self.log = []

            async def say(self, text):
                self.log.append(("say", text))

            async def start(self, label, kind=None):
                self.log.append(("start", kind))
                return 1

            async def done(self, handle, label):
                self.log.append(("done", label))
        steps = Rec()
        turn = Turn(bot=bot, scope="discord:1:2", text="say hi", author_id="9", author_name="x", guild_id="1")
        with mock.patch("sibyl_app.brain.sandbox_for", return_value=box):
            asyncio.run(bot.brain.respond(turn, steps))
        self.assertIn(("start", "computer.run"), steps.log)
        self.assertEqual(r.chains, ["", "strong"])
        self.assertIn("[RUN", r.seen[1][1][-1]["content"])
        self.assertIn("COMPUTER", r.seen[0][0])  # the system prompt documents the tags
        self.assertNotIn("echo hi", " ".join(t for k, t in steps.log if k == "say"))

    def test_off_means_off(self):
        store = temp_store()
        r = StubRouter(["[run: rm -rf /]"])
        bot = FakeBot(store, r)
        turn = Turn(bot=bot, scope="discord:1:2", text="x", author_id="9", author_name="x", guild_id="1")
        with mock.patch("sibyl_app.brain.sandbox_for") as sb:
            asyncio.run(bot.brain.respond(turn))
        sb.assert_not_called()
        self.assertNotIn("[COMPUTER]", r.seen[0][0])


class FeaturesCardTests(unittest.TestCase):
    def test_computer_chain_saves(self):
        store = temp_store()
        self.assertEqual(store.ai()["computer_chain"], "")
        self.assertFalse(store.ai()["features"]["computer"])
        store.save_ai(dict(store.ai(), computer_chain="claude-sub", features=dict(store.ai()["features"], computer=True)))
        ai = store.ai()
        self.assertEqual((ai["computer_chain"], ai["features"]["computer"]), ("claude-sub", True))

    def test_the_card_posts_it(self):
        js = (Path(__file__).parent.parent / "sibyl_app" / "web" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('model("computer"', js)
        self.assertIn('"features.computer"', js)

    def test_github_token_is_a_secret_setting(self):
        from sibyl_app.web.server import SECRET_SETTINGS
        self.assertIn("computer.github_token", SECRET_SETTINGS)


if __name__ == "__main__":
    unittest.main()


def _tar(entries):
    """entries: (name, bytes) for files, (name, None) for a folder, (name, '->target') for a symlink"""
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif isinstance(data, str):
                info.type, info.linkname = tarfile.SYMTYPE, data[2:]
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class CopyOutTests(unittest.TestCase):
    def test_untar_keeps_only_plain_files_inside(self):
        with tempfile.TemporaryDirectory() as d:
            data = _tar([("site", None), ("site/index.html", b"<h1>hi</h1>"), ("site/css/a.css", b"x"),
                         ("site/evil", "->/etc/passwd"), ("../escape.txt", b"no"), ("/abs.txt", b"no"), ("site/../../up.txt", b"no")])
            computer.untar_safe(data, d)
            root = Path(d)
            self.assertEqual((root / "site/index.html").read_bytes(), b"<h1>hi</h1>")
            self.assertTrue((root / "site/css/a.css").is_file())
            self.assertFalse((root / "site/evil").exists())
            self.assertFalse((root.parent / "escape.txt").exists())
            self.assertFalse((root / "abs.txt").exists())
            self.assertFalse((root.parent.parent / "up.txt").exists())

    def test_untar_caps_the_size(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(computer.ComputerError):
                computer.untar_safe(_tar([("a", b"1"), ("b", b"2"), ("c", b"3")]), d, max_files=2)

    def test_host_streams_a_tar_instead_of_docker_cp(self):
        """/work is a tmpfs, which docker cp can't read: hosting has to work through docker exec + tar"""
        class TarDocker(FakeDocker):
            async def run(self, *args, input=None, timeout=60, cap=0):
                a = [str(x) for x in args]
                if a[0] == "exec" and "sh" in a and "-c" in a:
                    self.calls.append(a)
                    return 0, b"dir 1 4\n", b""
                if a[0] == "exec" and "tar" in a:
                    self.calls.append(a)
                    return 0, _tar([("jarvis-site", None), ("jarvis-site/index.html", b"<h1>hey</h1>")]), b""
                return await super().run(*args, input=input, timeout=timeout, cap=cap)
        docker = TarDocker()
        box = box_with(docker)
        with tempfile.TemporaryDirectory() as d:
            s = computer.Sites(Path(d) / "sites")
            slug, entry = asyncio.run(box.host("web:x", "/work/jarvis-site", s))
            self.assertEqual((Path(d) / "sites" / slug / "index.html").read_bytes(), b"<h1>hey</h1>")
            self.assertEqual(entry, "")
        self.assertFalse(any(c[0] == "cp" for c in docker.calls))
        tar_call = next(c for c in docker.calls if "tar" in c)
        self.assertEqual(tar_call[-6:], ["tar", "-C", "/work", "-cf", "-", "jarvis-site"])


class HostingNamesTests(unittest.TestCase):
    def sites(self, d):
        s = computer.Sites(Path(d) / "sites")
        src = Path(d) / "src"
        src.mkdir()
        (src / "index.html").write_text("<h1>x</h1>")
        return s, src

    def test_names_owners_list_and_remove(self):
        with tempfile.TemporaryDirectory() as d:
            s, src = self.sites(d)
            self.assertEqual(s.claim("My Cool Site!", "chat:a"), "my-cool-site")
            s.install("my-cool-site", src, False, info={"scope": "chat:a", "source": "/work/site"})
            self.assertEqual(s.claim("my-cool-site", "chat:a"), "my-cool-site")  # same chat may update it
            with self.assertRaises(computer.ComputerError):
                s.claim("my-cool-site", "chat:b")                               # another chat can't take it over
            self.assertEqual(s.claim("my-cool-site", "chat:b", is_owner=True), "my-cool-site")
            with self.assertRaises(computer.ComputerError):
                s.claim("!", "chat:a")
            listed = s.list()
            self.assertEqual([(x["slug"], x["scope"], x["source"], x["files"]) for x in listed],
                             [("my-cool-site", "chat:a", "/work/site", 1)])
            with self.assertRaises(computer.ComputerError):
                s.remove("my-cool-site", "chat:b")
            self.assertEqual(s.remove("https://jarvis.x.com/my-cool-site/", "chat:a"), "my-cool-site")
            self.assertEqual(s.list(), [])
            with self.assertRaises(computer.ComputerError):
                s.remove("nothing-here", "chat:a")

    def test_an_empty_folder_is_not_hosted(self):
        with tempfile.TemporaryDirectory() as d:
            s, _ = self.sites(d)
            empty = Path(d) / "empty"
            empty.mkdir()
            with self.assertRaises(computer.ComputerError):
                s.install("e", empty, False)
            self.assertFalse((Path(d) / "sites" / "e").exists())

    def test_touch_keeps_the_owner(self):
        with tempfile.TemporaryDirectory() as d:
            s, src = self.sites(d)
            s.install("k", src, False, info={"scope": "chat:a"})
            s.touch("k")
            self.assertEqual(s.meta("k")["scope"], "chat:a")

    def test_tags(self):
        found = tools.find("ok\n[host: /work/site | my-site]\n[sites]\n[unhost: old-one]\ndone")
        self.assertEqual([(n, v) for n, v, _, _ in found], [("host", "/work/site | my-site"), ("sites", ""), ("unhost", "old-one")])
        self.assertEqual(tools.split_host("/work/site | my-site"), ("/work/site", "my-site"))
        self.assertEqual(tools.split_host("/work/site"), ("/work/site", ""))
        self.assertEqual(tools.strip("ok\n[host: /work/site | my-site]\n[sites]\n[unhost: old-one]\ndone"), "ok\ndone")
