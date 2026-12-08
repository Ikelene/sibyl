import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from sibyl_app import brain, computer, tools
from sibyl_app.brain import Turn
from tests.test_computer import FakeDocker, box_with
from tests.test_sibyl import FakeBot, StubRouter, temp_store


def run(coro):
    return asyncio.run(coro)


class BrowserTagTests(unittest.TestCase):
    def test_block_line_and_attach(self):
        raw = ("looking\n[browser]\npage.goto('https://a.b')\nprint(page.inner_text('h1'))  # [search: not a tag]\n[/browser]\n"
               "[browser: https://example.com]\n[attach: /work/screenshot.png]\ndone")
        got = tools.find(raw)
        self.assertEqual([n for n, *_ in got], ["browser", "browser", "attach"])
        self.assertIn("page.goto", got[0][1])
        self.assertEqual(got[1][1], "https://example.com")
        self.assertEqual(got[2][1], "/work/screenshot.png")

    def test_none_of_it_reaches_chat_and_text_after_a_line_tag_stays(self):
        raw = "ok\n[browser]\nprint(1)\n[/browser]\n[attach: /work/a.png]\n[browser: https://x.y]\nthere you go"
        self.assertEqual(tools.strip(raw), "ok\nthere you go")
        self.assertEqual(tools.strip("a\n[run: ls]\nbye"), "a\nbye")
        self.assertEqual(tools.strip("hi\n[browser]\nnever closed"), "hi")

    def test_web_browse_tag_is_a_different_thing(self):
        self.assertEqual([n for n, *_ in tools.find("[browse: https://x.y]")], ["browse"])


class SandboxBrowserTests(unittest.TestCase):
    def test_an_address_becomes_a_script_and_runs_in_the_sandbox(self):
        d = FakeDocker()
        out, code = run(box_with(d).browse("web:x", "https://example.com/a?b=1"))
        self.assertEqual(code, 0)
        call = next(c for c in d.calls if "sibyl-browse" in c)
        self.assertEqual(call[0], "exec")
        script = d.inputs[d.calls.index(call)].decode()
        self.assertIn("page.goto('https://example.com/a?b=1')", script)
        self.assertIn("shot(", script)

    def test_a_script_goes_in_as_it_is_and_nothing_else_changes_the_container(self):
        d = FakeDocker()
        run(box_with(d).browse("web:x", "page.goto('https://a.b')\nprint(text())"))
        self.assertEqual(d.inputs[-1].decode(), "page.goto('https://a.b')\nprint(text())")
        run_calls = [c for c in d.calls if c[0] == "run" and "--rm" not in c]
        self.assertEqual(len(run_calls), 1)  # the container is made once, by create_args, unchanged
        self.assertEqual(run_calls[0], box_with(d).create_args(run_calls[0][3]))

    def test_nothing_to_browse(self):
        with self.assertRaises(computer.ComputerError):
            run(box_with(FakeDocker()).browse("web:x", "  "))

    def test_attach_sends_any_single_file_from_work(self):
        d = FakeDocker(files={})

        class D(FakeDocker):
            async def run(self, *a, input=None, timeout=60, cap=0):
                a = [str(x) for x in a]
                if a[0] == "exec" and "head" in " ".join(a):
                    self.calls.append(a)
                    return 0, b"\x89PNG....", b""
                return await super().run(*a, input=input, timeout=timeout, cap=cap)
        box = box_with(D())
        self.assertEqual(run(box.fetch("web:x", "shot.png")), ("shot.png", b"\x89PNG....", "image/png"))
        self.assertEqual(run(box.fetch("web:x", "/work/shot.png"))[0], "shot.png")
        name, data, mime = run(box.fetch("web:x", "out/report.pdf"))
        self.assertEqual((name, mime), ("report.pdf", "application/pdf"))  # any kind of file now
        self.assertEqual(run(box.fetch("web:x", "/work/notes.weird"))[2], "application/octet-stream")
        for bad in ("../../etc/passwd", "/etc/shadow"):
            with self.assertRaises(computer.ComputerError, msg=bad):  # only /work
                run(box.fetch("web:x", bad))
        del d

    def test_attach_size_cap(self):
        class Big(FakeDocker):
            async def run(self, *a, input=None, timeout=60, cap=0):
                if str(a[0]) == "exec" and "head" in " ".join(map(str, a)):
                    return 0, b"x" * (computer.MAX_ATTACH + 1), b""
                return await super().run(*a, input=input, timeout=timeout, cap=cap)
        with self.assertRaises(computer.ComputerError):
            run(box_with(Big()).fetch("web:x", "/work/big.png"))


class Rec:
    spoken = []

    def __init__(self):
        self.log = []

    async def say(self, text):
        pass

    async def start(self, label, kind=None):
        self.log.append(kind)
        return 1

    async def done(self, handle, label, failed=False):
        self.log.append(label)


def turn_for(bot):
    return Turn(bot=bot, scope="discord:1:2", text="screenshot example.com", author_id="9", author_name="x", guild_id="1")


class BrainBrowserTests(unittest.TestCase):
    def _go(self, features, answers):
        store = temp_store()
        store.save_ai({"features": features})
        r = StubRouter(answers)
        bot = FakeBot(store, r)
        box = mock.Mock()
        box.browse = mock.AsyncMock(return_value=("title: Example\n[exit code 0]", 0))
        box.fetch = mock.AsyncMock(return_value=("screenshot.png", b"png", "image/png"))
        steps, t = Rec(), turn_for(bot)
        with mock.patch("sibyl_app.brain.sandbox_for", return_value=box):
            reply = run(bot.brain.respond(t, steps))
        return reply, box, steps, r

    def test_browse_then_attach(self):
        reply, box, steps, r = self._go({"computer": True},
                                        ["on it\n[browser: https://example.com]", "[attach: /work/screenshot.png]", "here it is"])
        box.browse.assert_awaited_once()
        box.fetch.assert_awaited_once()
        self.assertEqual(reply.files, [("screenshot.png", b"png", "image/png")])
        self.assertIn("computer.browser", steps.log)
        self.assertIn("computer.attach", steps.log)
        self.assertIn("[BROWSER", r.seen[1][1][-1]["content"])
        self.assertIn("[BROWSER]", r.seen[0][0])  # documented in the prompt

    def test_the_toggle_turns_it_off(self):
        reply, box, steps, r = self._go({"computer": True, "browser": False}, ["[browser: https://example.com]", "ok no browser"])
        box.browse.assert_not_awaited()
        self.assertIn("turned off", r.seen[1][1][-1]["content"])
        self.assertNotIn("[BROWSER]", r.seen[0][0])

    def test_the_browser_needs_the_computer(self):
        store = temp_store()
        r = StubRouter(["[browser: https://example.com]"])
        bot = FakeBot(store, r)
        with mock.patch("sibyl_app.brain.sandbox_for") as sb:
            run(bot.brain.respond(turn_for(bot)))
        sb.assert_not_called()
        self.assertNotIn("[BROWSER]", r.seen[0][0])

    def test_default_on_with_computer(self):
        self.assertTrue(temp_store().ai()["features"]["browser"])
        self.assertIn("[browser", brain.computer_prompt({}, {"browser": True}))
        self.assertNotIn("[BROWSER]", brain.computer_prompt({}, {"browser": False}))


class DeliverFilesTests(unittest.TestCase):
    def test_files_go_out_after_the_words_and_a_refusal_is_said(self):
        bot = FakeBot(temp_store(), StubRouter([]))
        bot.send_file = mock.AsyncMock()
        t = turn_for(bot)
        run(bot.deliver(t, brain.Reply(messages=["here"], files=[("a.png", b"x", "image/png")])))
        bot.send_file.assert_awaited_once_with(t, "a.png", b"x", "image/png")
        self.assertEqual(bot.sent, ["here"])
        bot.send_file = mock.AsyncMock(side_effect=RuntimeError("no"))
        run(bot.deliver(t, brain.Reply(files=[("b.png", b"x", "image/png")])))
        self.assertIn("couldn't attach", bot.sent[-1])

    def test_a_platform_without_uploads_says_so(self):
        bot = FakeBot(temp_store(), StubRouter([]))
        run(bot.deliver(turn_for(bot), brain.Reply(files=[("b.png", b"x", "image/png")])))
        self.assertIn("couldn't attach", bot.sent[-1])


class PlatformUploadTests(unittest.TestCase):
    def test_discord_sends_a_file(self):
        from sibyl_app.platforms.discord_bot import DiscordBot
        channel = SimpleNamespace(send=mock.AsyncMock())
        t = SimpleNamespace(extra={"message": SimpleNamespace(channel=channel)}, channel_id="5")
        run(DiscordBot.send_file(None, t, "a.png", b"png", "image/png"))
        f = channel.send.await_args.kwargs["file"]
        self.assertEqual(f.filename, "a.png")
        self.assertEqual(f.fp.read(), b"png")

    def test_ember_and_fluxer_upload_multipart(self):
        from sibyl_app.platforms.gateway import Connection, GatewayBot
        conn = mock.Mock()
        conn.send_file = mock.AsyncMock()
        t = SimpleNamespace(extra={"conn": conn}, channel_id="5")
        run(GatewayBot.send_file(None, t, "a.png", b"png", "image/png"))
        conn.send_file.assert_awaited_once_with("5", "a.png", b"png", "image/png")
        c = Connection.__new__(Connection)
        c.req = mock.AsyncMock(return_value={})
        run(c.send_file("5", "a.png", b"png", "image/png"))
        method, path = c.req.await_args.args
        self.assertEqual((method, path), ("POST", "/channels/5/messages"))
        form = c.req.await_args.kwargs["data"]
        names = [f[0]["name"] for f in form._fields]
        self.assertEqual(names, ["payload_json", "files[0]"])


class CardTests(unittest.TestCase):
    def test_the_card_has_the_browser_switch_and_the_image_has_chromium(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        js = (root / "sibyl_app/web/static/app.js").read_text(encoding="utf-8")
        self.assertIn('"features.browser"', js)
        docker = (root / "computer/Dockerfile").read_text()
        self.assertIn("playwright install --with-deps --only-shell chromium", docker)
        self.assertIn("rm -rf /var/lib/apt/lists", docker)
        self.assertIn("USER 1000:1000", docker)
        self.assertIn("--no-sandbox", (root / "computer/sibyl-browse.py").read_text())


if __name__ == "__main__":
    unittest.main()
