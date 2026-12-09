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
