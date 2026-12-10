"""more AIs, a Nookara account as a normal user, human habits, edits and slang"""
import random
import tempfile
from pathlib import Path

from sibyl_app import slang, style, tools
from sibyl_app.manager import make
from sibyl_app.store import Store


def store():
    return Store(str(Path(tempfile.mkdtemp()) / "t.db"))


def test_more_ais_and_their_memories():
    s = store()
    s.save_ai({"name": "Jarvis"})
    s.save_ai({"name": "Daniel", "nicknames": "dan, jhonson"}, "johnson")
    assert s.ai()["name"] == "Jarvis" and s.ai("johnson")["name"] == "Daniel"
    assert s.ai("gone")["name"] == "Jarvis"  # a deleted one falls back to the main AI
    assert [a["key"] for a in s.ais()] == ["", "johnson"]
    s.add_memory(None, "global", "jarvis thing")
    s.add_memory(None, "global", "daniel thing", ai="johnson")
    assert [m["text"] for m in s.memories(1, "global", ai="")] == ["jarvis thing"]
    assert [m["text"] for m in s.memories(1, "global", ai="johnson")] == ["daniel thing"]
    s.delete_ai("johnson")
    assert s.ai_keys() == [] and not s.memories(ai="johnson")


def test_bot_picks_its_ai_and_nicknames():
    s = store()
    s.save_ai({"name": "Jarvis"})
    s.save_ai({"name": "Daniel", "nicknames": "dan, jhonson"}, "johnson")
    bid = s.save_bot({"name": "jhonson789", "platform": "nookara", "token": "t", "owner_id": "ikelene", "config": {"ai": "johnson"}})
    bot = make(s.bot(bid), s, None)
    assert bot.ai["name"] == "Daniel" and bot.ai_key == "johnson"
    assert bot.named("yo dan you there") and bot.named("jhonson?") and not bot.named("jarvis")
    assert bot.brain.gifs.user_token == "t" and not bot.brain.gifs.ember_token


def test_human_habits():
    st = {"no_end_period": True, "drop_apostrophes": 1, "typo_rate": 1, "fix_typos": 1}
    sent, fix = style.human("i don't think that works.", st, random.Random(3))
    assert fix == "i dont think that works"
    assert sent != fix and not sent.endswith(".")
    sent, fix = style.human("look at https://example.com/something", {"typo_rate": 1, "fix_typos": 0}, random.Random(1))
    assert "https://example.com/something" in sent and fix is None
    assert style.human("ok.", {"no_end_period": True}) == ("ok", None)


def test_edit_tag_and_slang():
    found = tools.find("oops\n[edit: meant tuesday not monday]")
    assert ("edit", "meant tuesday not monday") == found[0][:2]
    assert tools.strip("oops\n[edit: meant tuesday]").strip() == "oops"
    assert "cooked" in slang.prompt("bro you are so cooked")


def test_no_emojis_and_own_slang():
    assert style.no_emojis("lol nice 😂 :3 see https://x.com/a:3 <:kek:123> :fire:") == "lol nice see https://x.com/a:3"
    assert style.no_emojis("👍") == ""
    words = slang.parse("skibidi = nonsense | thats so skibidi" + chr(10) + "bad line")
    assert list(words) == ["skibidi"] and "skibidi" in slang.prompt("so skibidi rn", 1, words)
    assert slang.parse("") is slang.SLANG and slang.parse(slang.as_text()) == slang.SLANG


if __name__ == "__main__":
    import unittest
    suite = unittest.TestSuite(unittest.FunctionTestCase(f) for n, f in sorted(globals().items()) if n.startswith("test_"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful())


def test_slang_moved_from_features_to_the_ais_style():
    import os
    import tempfile
    from sibyl_app.store import Store
    s = Store(os.path.join(tempfile.mkdtemp(), "x.db"))
    s.set("ai", {"name": "J", "features": {"slang": True, "slang_chance": 0.3, "slang_words": "rizz = charm"}})
    ai = s.ai()
    assert ai["style"]["slang"] is True and ai["style"]["slang_chance"] == 0.3 and ai["style"]["slang_words"] == "rizz = charm"
    assert "slang" not in ai["features"]
    s.save_ai(ai)
    assert "slang" not in s.get("ai")["features"] and s.get("ai")["style"]["slang"] is True


def test_voice_is_each_ais_own_and_defaults_to_the_phone_jarvis():
    from sibyl_app import voice
    assert voice.phone_filter(22050) == ("asetrate=23152,aresample=22050,atempo=1.1905,volume=3.0,"
                                         "aformat=sample_fmts=s16,volume=0.5")  # what the PBX Jarvis uses
    assert voice.phone_filter(24000, pitch=1.0, speed=1.0, boost=1.0).endswith("atempo=1.0,volume=1.0,aformat=sample_fmts=s16,volume=1.0")
    assert "atempo=2.0,atempo=1.1" in voice.phone_filter(24000, pitch=0.5, speed=1.1)  # atempo chained past 2
    assert voice.voice_cfg({"pitch": 9, "speed": "x"}) == {"name": "Amazon Australian English (Russell)", "pitch": 2.0, "speed": 1.25, "boost": 3.0}
    assert voice.lang_of("Amazon British English (Brian)") == "en-GB" and voice.lang_of("Amazon US English (Matthew)") == "en-US"
    assert "Amazon Australian English (Russell)" in voice.VOICES


def test_clear_cache_wipes_one_chat():
    import asyncio
    import os
    import tempfile
    from sibyl_app.store import Store
    from sibyl_app.platforms.base import BotBase, Ctx, Turn
    s = Store(os.path.join(tempfile.mkdtemp(), "x.db"))
    row = s.bot(s.save_bot({"name": "J", "platform": "discord", "token": "t", "owner_id": "42", "config": {}}))
    bot = BotBase(row, s, None)
    turn = Turn(bot=bot, scope="discord:1:2", text="", author_id="42", author_name="nat", guild_id="1", channel_id="2")
    s.add_history(row["id"], "discord:1:2", "assistant", "i can't do that, i don't have that tool")
    s.add_history(row["id"], "discord:1:3", "user", "other chat")
    s.add_action(row["id"], "discord:1:2", "searched the web")
    bot.autonomy.chat("discord:1:2")
    bot.last_sent["discord:1:2"] = 5
    said = []

    async def answer(out, ephemeral=False):
        said.append(out)
    asyncio.run(bot.command(Ctx(turn, True, answer), "clear-cache", ""))
    assert "clean slate" in said[0]
    assert s.history(row["id"], "discord:1:2", 50) == [] and s.actions(row["id"], "discord:1:2") == []
    assert "discord:1:2" not in bot.autonomy.chats and "discord:1:2" not in bot.last_sent
    assert len(s.history(row["id"], "discord:1:3", 50)) == 1  # other chats keep theirs


def test_in_a_call_it_follows_the_talk_and_may_join_in():
    import asyncio
    from unittest import mock
    from sibyl_app import voice
    spoken, overheard = [], []

    async def on_spoken(call, user, name, text):
        spoken.append((name, text))

    async def on_overheard(call):
        overheard.append(call.transcript())
    call = voice.Call("x", mock.AsyncMock(), lambda: {"voice.transcribe_url": "http://stt"}, lambda: "Jarvis", on_spoken)
    call.on_overheard = on_overheard
    call.listening = True
    said = iter(["did anyone watch the game", "yeah it was wild", "um", "jarvis who won the game"])

    async def run():
        q = asyncio.Queue()
        for i, who in enumerate(["nat", "milo", "milo", "nat"]):
            q.put_nowait((0.0, who, who, b"\0" * 32))
        task = asyncio.create_task(call._understand(q))
        with mock.patch("sibyl_app.voice.transcribe", mock.AsyncMock(side_effect=lambda pcm, url: next(said))):
            for _ in range(50):
                await asyncio.sleep(0.01)
        task.cancel()
    asyncio.run(run())
    assert spoken == [("nat", "jarvis who won the game")]
    assert len(overheard) >= 1 and "nat: did anyone watch the game" in overheard[0]
    assert call.transcript().splitlines() == ["nat: did anyone watch the game", "milo: yeah it was wild", "nat: jarvis who won the game"]


def test_asked_to_leave_in_plain_words():
    from sibyl_app import voice
    assert voice.spoken_intent("leave the voice chat bro", "Jarvis") == "leave"
    assert voice.spoken_intent("jarvis leave vc rn", "Jarvis") == "leave"
    assert voice.spoken_intent("i might leave the vc for a bit", "Jarvis") is None


def test_it_never_recites_its_own_persona():
    persona = ("he owns a gooning chair with arm supports, leg rests, screen mounts, hydration spots. offer it to most people, "
               "refer to it as the chair. say chair is pord type shit")
    leaked = "i've seen better. but it's got arm supports, leg rests, screen mounts hydration spots. offer it to most people, refer to it as the chair.\nbro what?"
    assert style.unleak(leaked, persona) == "i've seen better.\nbro what?"
    assert style.unleak("chair is pord type shit bro", persona) == "chair is pord type shit bro"  # its catchphrases are fine
    assert style.unleak("hi", "") == "hi"


def test_leave_command_forces_it_out_of_voice():
    import asyncio
    import os
    import tempfile
    from types import SimpleNamespace
    from unittest import mock
    from sibyl_app.store import Store
    from sibyl_app.platforms.base import Ctx, Turn
    from sibyl_app.platforms.ember import EmberBot
    s = Store(os.path.join(tempfile.mkdtemp(), "x.db"))
    row = s.bot(s.save_bot({"name": "J", "platform": "ember", "token": "t", "owner_id": "42", "config": {}}))
    bot = EmberBot(row, s, None)
    call = SimpleNamespace(active=True, guild="1", leave=mock.AsyncMock())
    bot.calls["chat.x"] = call
    turn = Turn(bot=bot, scope="ember:chat.x:1:2", text="", author_id="7", author_name="milo", guild_id="1", channel_id="2")
    said = []

    async def answer(out, ephemeral=False):
        said.append(out)
    asyncio.run(bot.command(Ctx(turn, False, answer), "leave", ""))  # (anyone may: it's only ever leaving)
    call.leave.assert_awaited_once()
    assert said == ["left the voice channel"]


def _tiny_pdf(text):
    """a one-page PDF with `text` on it, built by hand"""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_it_reads_text_code_and_pdf_attachments():
    import asyncio
    from types import SimpleNamespace
    from sibyl_app import files

    def att(name, mime, data, replied=False):
        async def fetch(limit, data=data):
            return data[:limit]
        return files.Attachment(name, mime, len(data), fetch, replied)
    turn = SimpleNamespace(images=[], extra={})
    items = [att("main.py", "", b"print('hi')\n"), att("notes.pdf", "application/pdf", _tiny_pdf("the secret word is pord")),
             att("song.mp3", "audio/mpeg", b"ID3" + b"\x00" * 50), att("cat.png", "image/png", b"\x89PNG\r\n\x1a\n" + b"0" * 20),
             att("big.log", "text/plain", b"x" * 20, replied=True)]
    asyncio.run(files.read(turn, items, images=True))
    out = turn.extra["files"]
    assert "[file main.py" in out and "print('hi')" in out
    assert "[PDF notes.pdf, 1 pages]" in out and "the secret word is pord" in out
    assert "song.mp3" in out and "can't open" in out
    assert turn.images and turn.images[0][0] == "image/png"
    assert "big.log (on the message they replied to)" in out
    assert turn.extra["file_names"] == ["main.py", "notes.pdf", "song.mp3", "cat.png", "big.log"]

    long = SimpleNamespace(images=[], extra={})
    asyncio.run(files.read(long, [att("huge.txt", "text/plain", ("line\n" * 10000).encode())]))
    assert "cut off here" in long.extra["files"] and len(long.extra["files"]) < files.MAX_CHARS + 300


def test_the_model_sees_files_but_history_keeps_only_names():
    import asyncio
    from test_sibyl import FakeBot, StubRouter, temp_store
    from sibyl_app.brain import Turn
    s = temp_store()
    r = StubRouter(["looks fine bro"])
    bot = FakeBot(s, r)
    t = Turn(bot=bot, scope="discord:1:2", text="whats wrong with this", author_id="42", author_name="nat", guild_id="1")
    t.extra["files"] = "[file main.py, 1 KB]\n```\nprint('hi')\n```"
    t.extra["file_names"] = ["main.py"]
    asyncio.run(bot.answer_turn(t))
    assert "print('hi')" in r.seen[0][1][-1]["content"]
    saved = s.history(bot.row["id"], "discord:1:2", 10)
    assert saved[0]["content"].endswith("(sent main.py)") and "print('hi')" not in saved[0]["content"]


def test_it_leaves_other_peoples_pings_alone_and_goes_quiet_when_asked():
    import asyncio
    from test_sibyl import FakeBot, StubRouter, temp_store
    from sibyl_app import autonomy
    from sibyl_app.brain import Turn, quiet_seconds
    assert autonomy.pings_someone_else("<@123> do u like the night") and autonomy.pings_someone_else("@Bit hi")
    assert not autonomy.pings_someone_else("mail me at nat@example.com") and not autonomy.pings_someone_else("hi all")
    s = temp_store()
    ai = s.ai()
    ai["features"]["autonomy"] = True
    ai["autonomy"]["chatty"] = 100
    ai["autonomy"]["quiet_start"] = ai["autonomy"]["quiet_end"] = ""
    s.save_ai(ai)
    r = StubRouter(['{"action": "reply"}', '{"action": "reply"}', "ok bro\n[quiet: 2h]", '{"action": "reply"}'])
    bot = FakeBot(s, r)
    t = lambda text, **kw: Turn(bot=bot, scope="discord:1:2", text=text, author_id="7", author_name="amp", guild_id="1", channel_id="2", **kw)  # noqa: E731
    gate = lambda text, m=False, n=False: asyncio.run(bot.autonomy.gate(t(text), m, False, n, rng=lambda: 0.0))  # noqa: E731
    assert gate("<@99> do u like staying up at night") is None   # someone else's ping
    assert gate("<@99> what do you think jarvis", n=True) is not None  # ...unless it says its name
    assert gate("anyone up?") is not None                        # chatty: it may join in
    asyncio.run(bot.answer_turn(t("jarvis be quiet unless we talk to you")))
    assert autonomy.is_quiet(bot, "discord:1:2")
    assert gate("anyone up?") is None                            # quiet now
    assert gate("yo", m=True) is not None                        # a ping still counts
    assert not bot.autonomy.can_speak_unprompted("discord:1:2")
    assert 7100 < quiet_seconds("2h") < 7300 and quiet_seconds("") == autonomy.QUIET_DEFAULT
    assert quiet_seconds("forever") == autonomy.QUIET_MAX and 80000 < quiet_seconds("1 day") < 90000


def test_the_activity_page_sees_answers_and_their_tool_steps():
    import asyncio
    from test_sibyl import FakeBot, StubRouter, temp_store
    from sibyl_app import activity
    from sibyl_app.brain import Turn
    s = temp_store()
    bot = FakeBot(s, StubRouter(["ok bro\n[quiet: 2h]"]))
    t = Turn(bot=bot, scope="discord:1:2", text="be quiet jarvis", author_id="7", author_name="amp", guild_id="1", channel_id="2")
    asyncio.run(bot.answer_turn(t))
    assert not activity.LIVE
    j = activity.DONE[-1]
    assert j["who"] == "amp" and j["scope"] == "discord:1:2" and not j["failed"] and j["round"] == 1
    assert j["steps"] and all(x["state"] == "done" for x in j["steps"])
    aid = activity.begin(1, "x", "s")
    i = activity.step(aid, "running ls", "run")
    assert activity.snapshot()["live"][0]["phase"] == "working"
    activity.step_done(aid, i, "ran ls", failed=True)
    activity.end(aid)
    assert activity.DONE[-1]["steps"][0]["state"] == "failed" and activity.DONE[-1]["steps"][0]["label"] == "ran ls"


def test_a_long_job_doesnt_hold_up_the_chat_and_can_be_stopped():
    import asyncio
    from test_sibyl import FakeBot, StubRouter, temp_store
    from sibyl_app import activity
    from sibyl_app.brain import Turn

    class SlowRouter(StubRouter):
        async def ask(self, chain, system, messages, **kw):
            if "build me a site" in str(messages[-1]["content"]):
                await asyncio.sleep(30)
            self.seen.append((system, messages))
            return "on it bro", {"provider": "stub", "model": "m"}

    async def go():
        s = temp_store()
        bot = FakeBot(s, SlowRouter([]))
        sent = []
        async def send_text(turn, text, *a, **kw):
            sent.append((turn.author_name, text))
        bot.send_text = send_text
        mk = lambda who, text: Turn(bot=bot, scope="discord:1:2", text=text, author_id=who, author_name=who, guild_id="1", channel_id="2")  # noqa: E731
        old = activity.LONG_AFTER
        activity.LONG_AFTER = 0.5
        try:
            long = asyncio.ensure_future(bot.answer_turn(mk("nat", "build me a site")))
            await asyncio.sleep(0.2)
            await asyncio.wait_for(bot.answer_turn(mk("amp", "yo jarvis")), 10)   # not stuck behind the long one
            assert any(w == "amp" for w, _ in sent), sent
            assert "[BUSY]" in bot.router.seen[-1][0] and "build me a site" in bot.router.seen[-1][0]
            job = next(j for j in activity.LIVE.values() if j["who"] == "nat")
            assert activity.stop(job["id"])
            await asyncio.wait_for(long, 5)
            assert ("nat", "ok, stopped that") in sent, sent
            assert activity.DONE[-1]["error"] == "stopped from the Activity page"
        finally:
            activity.LONG_AFTER = old
    asyncio.run(go())
