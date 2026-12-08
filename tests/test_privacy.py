"""The second wall: the machine's own public address and the owner's own list never reach the model or the chat.
The addresses here are documentation ranges (RFC 5737), never a real one."""
import unittest

from sibyl_app import privacy


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        privacy._ips.clear()
        privacy._ips.add("203.0.113.45")

    def tearDown(self):
        privacy._ips.clear()

    def test_ip_in_every_shape_is_blocked(self):
        for text in ("your ip: 203.0.113.45", "host d203-0-113-45.example.net", "45.113.0.203.in-addr.arpa"):
            out = privacy.clean(text)
            self.assertNotIn("113", out.replace(privacy.BLOCKED, ""), text)
            self.assertIn(privacy.BLOCKED, out)

    def test_other_numbers_survive(self):
        self.assertEqual(privacy.clean("1203.0.113.456 and 198.51.100.7"), "1203.0.113.456 and 198.51.100.7")

    def test_owner_list(self):
        out = privacy.clean("she lives at 12 Example Street, ok", "12 example street\nab")
        self.assertEqual(out, f"she lives at {privacy.BLOCKED}, ok")  # 'ab' is too short to be used


class BingTests(unittest.TestCase):
    def test_parse_and_unwrap_links(self):
        import base64
        from sibyl_app.tools import web
        real = "https://en.wikipedia.org/wiki/Fox"
        ck = "https://www.bing.com/ck/a?!&amp;&amp;p=x&amp;u=a1" + base64.urlsafe_b64encode(real.encode()).decode().rstrip("=") + "&amp;ntb=1"
        page = ('<li class="b_algo"><h2><a href="' + ck + '">Fox - <b>Wikipedia</b></a></h2><p class="b_x">A fox is a small canid.</p></li>'
                '<li class="b_algo"><h2><a href="https://example.com/">Example</a></h2></li>')
        out = web._bing(page, 6)
        self.assertEqual(out[0], {"title": "Fox - Wikipedia", "url": real, "snippet": "A fox is a small canid."})
        self.assertEqual(out[1]["url"], "https://example.com/")


class DefaultsTests(unittest.TestCase):
    def test_changing_the_ai_never_touches_the_defaults(self):
        from sibyl_app.store import AI_DEFAULTS
        from tests.test_sibyl import temp_store
        before = AI_DEFAULTS["features"]["autonomy"]
        temp_store().ai()["features"]["autonomy"] = not before
        self.assertEqual(AI_DEFAULTS["features"]["autonomy"], before)


class MovingEmojiTests(unittest.TestCase):
    def test_running_task_gets_the_animated_icon(self):
        from sibyl_app import emojis
        from tests.test_sibyl import FakeBot, StubRouter, temp_store
        self.assertIn("sibyl_browse_go", emojis.names())
        self.assertTrue(emojis.data_uri("sibyl_browse_go").startswith("data:image/gif;base64,R0lGOD"))
        self.assertEqual(emojis.fmt("sibyl_browse_go", "5"), "<a:sibyl_browse_go:5>")
        bot = FakeBot(temp_store(), StubRouter([]))
        bot.emoji_place = lambda turn: "app"
        bot.save_emojis("app", {"sibyl_browse": "1", "sibyl_browse_go": "2", "sibyl_done": "3"})
        self.assertEqual(bot.emoji_for("browse", None, moving=True), "<a:sibyl_browse_go:2>")
        self.assertEqual(bot.emoji_for("browse", None), "<:sibyl_browse:1>")
        self.assertEqual(bot.emoji_for("done", None, moving=True), "<:sibyl_done:3>")  # no animated one: the still one

    def test_a_refused_gif_doesnt_stop_the_still_ones(self):
        import asyncio
        from sibyl_app import emojis
        made = []

        async def request(method, path, body):
            if method == "GET":
                return []
            if body["image"].startswith("data:image/gif"):
                raise RuntimeError("no animated emojis here")
            made.append(body["name"])
            return {"id": "1"}
        ids = asyncio.run(emojis.sync(request, "/x", wanted=["sibyl_browse_go", "sibyl_search_go", "sibyl_done"]))
        self.assertEqual((made, list(ids)), (["sibyl_done"], ["sibyl_done"]))
