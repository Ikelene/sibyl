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
