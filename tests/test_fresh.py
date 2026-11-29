"""fresh_logic：常用开头、作息念叨、模型挑的口头禅解析、意外接法和主动惊喜。"""

import importlib.util
import random
import sys
from datetime import datetime
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life" / "fresh_logic.py"
_spec = importlib.util.spec_from_file_location("fresh_logic", _PATH)
F = importlib.util.module_from_spec(_spec)
sys.modules["fresh_logic"] = F
_spec.loader.exec_module(F)


def test_habits_openers_and_sleep_in_session():
    msgs = [(i, t) for i, t in enumerate(["行啊，那我听听", "行，就这样", "行啊 你说", "确实挺好", "这首不错",
                                           "你明天没早课啊", "别熬了快去睡", "好"] * 2)]
    h = F.habits(msgs, session_start=14)
    assert h["openers"][0] in ("行啊", "行")
    assert h["sleep_said"] == 1  # 只数这段聊天（ts>=14）里的
    assert F.habits([], None) == {"openers": [], "sleep_said": 0}


def test_parse_habits_and_prompt():
    raw = '好的：\n["口头禅：这耳朵好使着呢", "开头：行啊", "", "x", "' + "长" * 80 + '"]'
    found = F.parse_habits(raw)
    assert found == ["口头禅：这耳朵好使着呢", "开头：行啊"]
    assert F.parse_habits("没有") == [] and F.parse_habits("[坏的") == []
    p = F.fresh_prompt({"openers": ["行啊"], "sleep_said": 2}, found)
    assert "「行啊」" in p and "这耳朵好使着呢" in p and "作息" in p
    assert F.fresh_prompt({"openers": [], "sleep_said": 0}, []) == ""
    assert "金币" not in F.habits_prompt(["推门进去", "金币"]).split("\n")[0]


class FixedRng(random.Random):
    def __init__(self, value):
        super().__init__(0)
        self.value = value

    def random(self):
        return self.value


def test_surprise_hint_probability():
    assert F.surprise_hint(FixedRng(0.9)) == ""
    hint = F.surprise_hint(FixedRng(0.01))
    assert hint.startswith("【这次来点意外】") and "忽略" in hint


def test_surprise_pings():
    now = datetime(2026, 12, 1, 15, 0)
    assert F.surprise_due(now, "", FixedRng(0.1))
    assert not F.surprise_due(now, "2026-12-01", FixedRng(0.1))
    assert not F.surprise_due(datetime(2026, 12, 1, 2, 0), "", FixedRng(0.1))
    assert not F.surprise_due(now, "", FixedRng(0.9))
    for _ in range(20):
        assert F.pick_surprise("song") != "song"
    text = F.surprise_intent("song", now, 5, day_count=7)
    assert "share_netease_music" in text and "第 7 天" in text
    assert "第 8 天" not in F.surprise_intent("voice", now, None, day_count=8)
