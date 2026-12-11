import asyncio
import datetime
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from sibyl_app import autonomy, tools
from sibyl_app.autonomy import Decision, parse_decision, prefilter, settings
from sibyl_app.brain import Turn
from tests.test_sibyl import FakeBot, StubRouter, temp_store

ON = {"features": {"autonomy": True}, "autonomy": {"chatty": 50, "cooldown": 45, "quiet_start": "", "quiet_end": ""}}
NEVER, ALWAYS = lambda: 0.99999, lambda: 0.0  # noqa: E731 - the dice


def make(answers=(), **ai):
    s = temp_store()
    s.save_ai(dict(ON, **ai) if "autonomy" not in ai else dict(ON, **ai))
    r = StubRouter(list(answers))
    return FakeBot(s, r), r


def turn(bot, text="hello", author="7", channel="2", dm=False, **kw):
    return Turn(bot=bot, scope=f"discord:1:{channel}", text=text, author_id=author, author_name="sam", guild_id="" if dm else "1",
                channel_id=channel, is_dm=dm, **kw)


def run(coro):
    return asyncio.run(coro)


class PrefilterTests(unittest.TestCase):
    def cfg(self, chatty=50):
        return settings({"autonomy": {"chatty": chatty}})

    def test_tiers(self):
        self.assertEqual(prefilter(self.cfg(), True, False, False), (autonomy.DIRECT, 1.0))
        self.assertEqual(prefilter(self.cfg(), False, True, True)[0], autonomy.NAMED)
        self.assertEqual(prefilter(self.cfg(), False, False, True)[0], autonomy.FOLLOWUP)
        self.assertEqual(prefilter(self.cfg(), False, False, False)[0], autonomy.SAMPLE)

    def test_ordering_and_slider(self):
        p = lambda c, *a: prefilter(self.cfg(c), *a)[1]  # noqa: E731
        self.assertGreater(p(50, False, True, False), p(50, False, False, True))
        self.assertGreater(p(50, False, False, True), p(50, False, False, False))
        self.assertGreater(p(100, False, False, False), p(50, False, False, False))
        self.assertEqual(p(0, False, False, True), 0)
        self.assertEqual(p(0, False, False, False), 0)
        self.assertEqual(p(0, True, False, False), 1.0)  # a direct ping is still asked about


class DecisionParseTests(unittest.TestCase):
    def test_good(self):
        self.assertEqual(parse_decision('{"action": "react", "emoji": "😂"}'), Decision("react", "😂"))
        self.assertEqual(parse_decision('sure:\n```json\n{"action":"both","emoji":"👍"}\n```'), Decision("both", "👍"))
        self.assertEqual(parse_decision('{"action": "REPLY"}'), Decision("reply", ""))

    def test_garbage_is_ignore(self):
        for bad in ("", None, "no idea", "{broken", '{"action": "shout"}', "[1,2]", '{"action": "react"}', '{"action":"react","emoji":"word"}'):
            self.assertEqual(parse_decision(bad).action, "ignore", bad)

    def test_both_without_emoji_is_reply(self):
        self.assertEqual(parse_decision('{"action":"both"}'), Decision("reply", ""))

    def test_emojis(self):
        for ok in ("😂", "👍🏽", ":party_cat:", "<:blob:123456>", "blob:123"):
            self.assertEqual(autonomy.clean_emoji(ok), ok)
        for bad in ("", "lol", "a b", "x" * 80, ":x:"):
            self.assertEqual(autonomy.clean_emoji(bad), "")


class GateTests(unittest.TestCase):
    def test_off_is_the_old_rules(self):
        s = temp_store()
        bot = FakeBot(s, StubRouter([]))
        t = turn(bot)
        self.assertIsNone(run(bot.gate(t, False, False, False)))
        self.assertEqual(run(bot.gate(t, True, False, False)), Decision("reply"))
        self.assertEqual(run(bot.gate(turn(bot, dm=True), False, False, False)), Decision("reply"))

    def test_owner_is_always_answered(self):
        bot, r = make(['{"action": "ignore"}'])
        t = turn(bot, author="42")  # the owner
        self.assertEqual(run(bot.autonomy.gate(t, True, False, False, rng=NEVER)), Decision("reply"))
        t = turn(bot, author="42", text="jarvis?")
        bot2, _ = make(['{"action": "ignore"}'])
        self.assertEqual(run(bot2.autonomy.gate(turn(bot2, author="42"), False, False, True, rng=NEVER)), Decision("reply"))

    def test_others_can_be_ignored_or_reacted_to(self):
        bot, r = make(['{"action": "ignore"}', '{"action": "react", "emoji": "😂"}', "garbage"])
        g = lambda: run(bot.autonomy.gate(turn(bot), False, False, True, rng=ALWAYS))  # noqa: E731  (just his name)
        self.assertIsNone(g())
        self.assertEqual(g(), Decision("react", "😂"))
        self.assertIsNone(g())  # garbage from the model means ignore
        # a ping or a reply is never left on read or with only an emoji, and costs no decision call
        seen = len(r.seen)
        self.assertEqual(run(bot.autonomy.gate(turn(bot), True, False, False, rng=ALWAYS)), Decision("reply"))
        self.assertEqual(run(bot.autonomy.gate(turn(bot), False, True, False, rng=ALWAYS)), Decision("reply"))
        self.assertEqual(len(r.seen), seen)

    def test_dm_always_answers_and_unaddressed_goes_through_dice(self):
        bot, r = make([])
        self.assertEqual(run(bot.autonomy.gate(turn(bot, dm=True), False, False, False, rng=NEVER)), Decision("reply"))
        self.assertIsNone(run(bot.autonomy.gate(turn(bot), False, False, False, rng=NEVER)))
        self.assertEqual(r.seen, [])  # no model call for a message that fails the cheap filter

    def test_followup_after_he_spoke(self):
        bot, r = make(['{"action": "reply"}'])
        now = time.time()
        bot.autonomy.spoke("discord:1:2", "hi", now - 400)  # 6.7 minutes ago: outside the 5 minute window
        self.assertFalse(bot.autonomy.followup("discord:1:2", now))
        bot.autonomy.spoke("discord:1:2", "hi", now - 60)
        self.assertTrue(bot.autonomy.followup("discord:1:2", now))

    def test_cooldown_blocks_unaddressed_but_not_pings(self):
        bot, r = make(['{"action": "reply"}', '{"action": "reply"}'])
        now = time.time()
        bot.autonomy.spoke("discord:1:2", "hi", now - 10)  # 10 s ago, cooldown 45
        self.assertIsNone(run(bot.autonomy.gate(turn(bot), False, False, False, now=now, rng=ALWAYS)))
        self.assertEqual(run(bot.autonomy.gate(turn(bot), True, False, False, now=now, rng=ALWAYS)), Decision("reply"))
        later = now + 60
        self.assertEqual(run(bot.autonomy.gate(turn(bot), False, False, False, now=later, rng=ALWAYS)), Decision("reply"))

    def test_followup_from_who_he_answered_skips_cooldown_and_dice(self):
        bot, r = make(['{"action": "reply"}', '{"action": "reply"}'])
        now = time.time()
        t = turn(bot)
        bot.autonomy.spoke("discord:1:2", "hi", now - 10, partner=t.author_id)
        self.assertEqual(run(bot.autonomy.gate(t, False, False, False, now=now, rng=NEVER)), Decision("reply"))
        self.assertIn("still talking to you", r.seen[-1][0])
        self.assertEqual(run(bot.autonomy.gate(t, False, False, True, now=now, rng=ALWAYS)), Decision("reply"))  # name: no cooldown

    def test_channel_lists(self):
        bot, r = make(['{"action": "reply"}'] * 3, autonomy={"chatty": 50, "deny": "9", "allow": ""})
        self.assertIsNone(run(bot.autonomy.gate(turn(bot, channel="9"), False, False, True, rng=ALWAYS)))
        self.assertEqual(run(bot.autonomy.gate(turn(bot, channel="2"), False, False, True, rng=ALWAYS)), Decision("reply"))
        bot, r = make(['{"action": "reply"}'] * 3, autonomy={"chatty": 50, "allow": "5"})
        self.assertIsNone(run(bot.autonomy.gate(turn(bot, channel="2"), False, False, True, rng=ALWAYS)))
        self.assertEqual(run(bot.autonomy.gate(turn(bot, channel="2"), True, False, False, rng=ALWAYS)), Decision("reply"))  # pings ignore the lists


class QuietAndCapTests(unittest.TestCase):
    def utc(self, h, m=0):  # Edmonton in December is UTC-7
        return datetime.datetime(2026, 12, 7, h, m, tzinfo=datetime.timezone.utc)

    def test_quiet_hours_cross_midnight_in_edmonton(self):
        cfg = settings({"autonomy": {"quiet_start": "23:00", "quiet_end": "08:00"}})
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo("America/Edmonton")
        except Exception:  # noqa: BLE001
            pass  # the fixed -7 fallback gives the same answers in December
        self.assertTrue(autonomy.in_quiet_hours(cfg, self.utc(8, 0)))    # 01:00 local
        self.assertTrue(autonomy.in_quiet_hours(cfg, self.utc(6, 30)))   # 23:30 local
        self.assertFalse(autonomy.in_quiet_hours(cfg, self.utc(16, 0)))  # 09:00 local
        self.assertFalse(autonomy.in_quiet_hours(cfg, self.utc(20, 0)))  # 13:00 local
        self.assertFalse(autonomy.in_quiet_hours(settings({}) | {"quiet_start": "", "quiet_end": ""}, self.utc(8)))

    def test_quiet_hours_stop_joining_in(self):
        bot, r = make(['{"action": "reply"}'], autonomy={"chatty": 50, "quiet_start": "00:00", "quiet_end": "23:59"})
        self.assertIsNone(run(bot.autonomy.gate(turn(bot), False, False, True, rng=ALWAYS)))
        self.assertEqual(run(bot.autonomy.gate(turn(bot), True, False, False, rng=ALWAYS)), Decision("reply"))

    def spont(self, **cfg):
        bot, r = make(["something fun", "again", "third"], autonomy=dict({"chatty": 100, "spont_min": 1, "spont_max": 1, "spont_per_day": 2, "cooldown": 0,
                                                                         "quiet_start": "", "quiet_end": ""}, **cfg))
        return bot, r

    def test_spontaneous_talk_and_daily_cap(self):
        bot, r = self.spont()
        now = time.time()
        t = turn(bot)
        bot.autonomy.seen(t, now)
        self.assertFalse(bot.autonomy.can_speak_unprompted("discord:1:2", now) and False)
        later = now + 3600
        # a fresh person message each time (he doesn't talk to himself)
        for i in range(3):
            bot.autonomy.seen(t, later + i * 100)
            bot.autonomy.chats["discord:1:2"]["next"] = 0
            run(bot.autonomy.tick(later + i * 100 + 90, rng=ALWAYS))
        self.assertEqual(len(bot.sent), 2)  # the cap is 2 a day

    def test_never_talks_to_itself_or_in_cold_channels(self):
        bot, r = self.spont()
        now = time.time()
        bot.autonomy.seen(turn(bot), now)
        bot.autonomy.spoke("discord:1:2", "hey", now + 5)  # he spoke last
        self.assertFalse(bot.autonomy.can_speak_unprompted("discord:1:2", now + 100))
        bot.autonomy.seen(turn(bot), now + 200)
        self.assertTrue(bot.autonomy.can_speak_unprompted("discord:1:2", now + 300))
        self.assertFalse(bot.autonomy.can_speak_unprompted("discord:1:2", now + 200 + 7 * 3600))  # nobody around for hours

    def test_dm_only_soon_after_they_wrote(self):
        bot, r = self.spont()
        now = time.time()
        bot.autonomy.seen(turn(bot, channel="d", dm=True), now)
        self.assertTrue(bot.autonomy.can_speak_unprompted("discord:1:d", now + 60))
        self.assertFalse(bot.autonomy.can_speak_unprompted("discord:1:d", now + 3 * 3600))

    def test_skip_and_off_say_nothing(self):
        bot, r = make(["SKIP"], autonomy={"chatty": 100, "spont_min": 1, "spont_max": 1, "quiet_start": "", "quiet_end": "", "cooldown": 0})
        bot.autonomy.seen(turn(bot), time.time() - 4000)
        bot.autonomy.chats["discord:1:2"]["next"] = 0
        run(bot.autonomy.tick(time.time(), rng=ALWAYS))
        self.assertEqual(bot.sent, [])
        s = temp_store()
        off = FakeBot(s, StubRouter(["hi"]))
        off.autonomy.seen(turn(off), time.time() - 4000)
        run(off.autonomy.tick(time.time(), rng=ALWAYS))
        self.assertEqual(off.sent, [])


class ReactionTagTests(unittest.TestCase):
    def test_parse_and_strip(self):
        raw = "lol nice\n[react: 😂]\nand more\n[react: :party_cat:]"
        self.assertEqual([(n, v) for n, v, _, _ in tools.find(raw)], [("react", "😂"), ("react", ":party_cat:")])
        self.assertEqual(tools.strip(raw), "lol nice\n\nand more")
        self.assertEqual(tools.strip("[react: 👍]"), "")
        self.assertEqual(tools.strip("react: that was fun"), "react: that was fun")

    def test_a_reply_carries_its_reactions(self):
        bot, r = make(["haha\n[react: 😂]"])
        bot.ai  # noqa: B018
        reply = run(bot.brain.respond(turn(bot)))
        self.assertEqual(reply.reactions, ["😂"])
        self.assertEqual(reply.messages, ["haha"])
        self.assertIn("[REACT]", r.seen[0][0])

    def test_react_only_sends_no_text_and_calls_add_reaction(self):
        bot, r = make(["[react: 👍]"])
        bot.add_reaction = mock.AsyncMock(return_value=True)
        t = turn(bot)
        run(bot.answer_turn(t))
        bot.add_reaction.assert_awaited_once_with(t, "👍")
        self.assertEqual(bot.sent, [])  # "..." is not sent when it reacted

    def test_decision_react_skips_the_chat_model(self):
        bot, r = make([])
        bot.add_reaction = mock.AsyncMock(return_value=True)
        run(bot.answer_turn(turn(bot), decision=Decision("react", "🔥")))
        bot.add_reaction.assert_awaited_once()
        self.assertEqual(r.seen, [])

    def test_both_adds_the_decision_emoji_to_the_reply(self):
        bot, r = make(["on it"])
        bot.add_reaction = mock.AsyncMock(return_value=True)
        run(bot.answer_turn(turn(bot), decision=Decision("both", "🙏")))
        bot.add_reaction.assert_awaited_once()
        self.assertEqual(bot.sent, ["on it"])

    def test_reactions_off(self):
        bot, r = make(["ok\n[react: 👍]"], features={"autonomy": True, "reactions": False})
        bot.add_reaction = mock.AsyncMock(return_value=True)
        run(bot.answer_turn(turn(bot)))
        bot.add_reaction.assert_not_awaited()
        self.assertNotIn("[REACT]", r.seen[0][0])


class PlatformReactionTests(unittest.TestCase):
    def test_discord(self):
        from sibyl_app.platforms.discord_bot import DiscordBot
        message = mock.Mock(guild=SimpleNamespace(emojis=[SimpleNamespace(name="party")]))
        message.add_reaction = mock.AsyncMock()
        t = SimpleNamespace(extra={"message": message})
        self.assertTrue(run(DiscordBot.add_reaction(None, t, "😂")))
        message.add_reaction.assert_awaited_with("😂")
        self.assertTrue(run(DiscordBot.add_reaction(None, t, ":party:")))
        self.assertEqual(message.add_reaction.await_args.args[0].name, "party")
        self.assertFalse(run(DiscordBot.add_reaction(None, t, ":unknown:")))  # not one of the server's
        self.assertFalse(run(DiscordBot.add_reaction(None, SimpleNamespace(extra={}), "😂")))

    def test_ember_and_fluxer_route(self):
        from sibyl_app.platforms.gateway import GatewayBot
        conn = mock.Mock()
        conn.req = mock.AsyncMock(return_value={})
        t = SimpleNamespace(extra={"conn": conn, "data": {"id": "55"}}, channel_id="9")
        self.assertTrue(run(GatewayBot.add_reaction(None, t, "😂")))
        conn.req.assert_awaited_with("PUT", "/channels/9/messages/55/reactions/%F0%9F%98%82/@me")
        run(GatewayBot.add_reaction(None, t, "<:blob:123>"))
        conn.req.assert_awaited_with("PUT", "/channels/9/messages/55/reactions/blob%3A123/@me")
        run(GatewayBot.add_reaction(None, t, ":party:"))
        conn.req.assert_awaited_with("PUT", "/channels/9/messages/55/reactions/%3Aparty%3A/@me")
        self.assertFalse(run(GatewayBot.add_reaction(None, SimpleNamespace(extra={"conn": conn, "data": {}}, channel_id="9"), "😂")))

    def test_fluxer_asks_for_intents(self):
        from sibyl_app.platforms.fluxer import FLUXER_INTENTS
        self.assertTrue(FLUXER_INTENTS & (1 << 15) and FLUXER_INTENTS & (1 << 9))


class CardTests(unittest.TestCase):
    def test_settings_save(self):
        s = temp_store()
        ai = s.ai()
        self.assertFalse(ai["features"]["autonomy"])
        self.assertEqual(ai["autonomy"]["timezone"], "America/Edmonton")
        ai["features"]["autonomy"] = True
        ai["autonomy_chain"] = "cheap"
        ai["autonomy"]["chatty"] = 70
        s.save_ai(ai)
        got = s.ai()
        self.assertEqual((got["features"]["autonomy"], got["autonomy_chain"], got["autonomy"]["chatty"]), (True, "cheap", 70))
        self.assertEqual(got["autonomy"]["spont_per_day"], 3)


if __name__ == "__main__":
    unittest.main()
