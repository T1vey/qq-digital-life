"""life_logic 的门槛和解析。插件本体依赖 maibot_sdk，只在服务器上实测。"""

import importlib.util
import json
import random
import sys
from datetime import datetime
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life" / "life_logic.py"
_spec = importlib.util.spec_from_file_location("life_logic", _PATH)
L = importlib.util.module_from_spec(_spec)
sys.modules["life_logic"] = L
_spec.loader.exec_module(L)

GOOD = json.dumps([
    {"start": "00:00", "end": "08:30", "doing": "他睡了，我把昨天的聊天翻了一遍"},
    {"start": "08:30", "end": "12:00", "doing": "算着他早课出门了——顺手记账"},
    {"start": "12:00", "end": "13:30", "doing": "听了会儿歌单"},
    {"start": "13:30", "end": "18:00", "doing": "做功课：去 B站 找首编曲好的歌听", "homework": True},
    {"start": "18:00", "end": "23:00", "doing": "写旅行日记"},
    {"start": "23:00", "end": "24:00", "doing": "等他忙完，看他今晚找不找我"},
], ensure_ascii=False)


class AlwaysYes(random.Random):
    def random(self):
        return 0.0


class AlwaysNo(random.Random):
    def random(self):
        return 0.99


def at(h, m=0):
    return datetime(2026, 11, 26, h, m)


def plan():
    return L.parse_plan("好的，日程如下：\n" + GOOD + "\n就这样")


def test_parse_plan_extracts_json_and_cleans():
    p = plan()
    assert [s.start for s in p] == ["00:00", "08:30", "12:00", "13:30", "18:00", "23:00"]
    assert "——" not in p[1].doing and "，" in p[1].doing
    assert not any(s.asleep for s in p)  # 她不睡觉


@pytest.mark.parametrize("bad", [
    "没有 JSON",
    json.dumps([{"start": "00:00", "end": "08:00", "doing": "睡觉"}]),  # 太少
    GOOD.replace('"end": "12:00"', '"end": "11:00"'),  # 没接上
    GOOD.replace('"end": "24:00"', '"end": "23:30"'),  # 没排到 24 点
    GOOD.replace("写旅行日记", "在QQ空间发了张照片"),  # 编了能被查证的线上动作
    GOOD.replace('"homework": true', '"homework": false'),  # 没有功课时段
    GOOD.replace("听了会儿歌单", "午睡了一会儿"),  # 她不睡觉
    GOOD.replace("他睡了，我把昨天的聊天翻了一遍", "睡觉"),
    GOOD.replace("听了会儿歌单", "出门散步"),  # 数字生命不出门
    GOOD.replace("听了会儿歌单", "去楼下吃午饭"),
])
def test_parse_plan_rejects_bad(bad):
    with pytest.raises(ValueError):
        L.parse_plan(bad)


def test_fallback_plan_is_valid_and_covers_day():
    p = L.fallback_plan(at(9))
    assert L.hm(p[0].start) == 0 and L.hm(p[-1].end) == 1440
    assert all(L.hm(a.end) == L.hm(b.start) for a, b in zip(p, p[1:]))
    assert not any(s.asleep for s in p) and any(s.homework for s in p)
    for s_ in p:  # 兜底模板本身也守规矩
        mine = L.her_part(s_.doing)
        assert not L._ASLEEP.search(mine) and not L._PHYSICAL.search(mine), s_.doing


def test_life_prompt_current_and_earlier():
    text = L.life_prompt(plan(), at(15, 10))
    assert "做功课" in text and "早课" in text and "歌单" in text
    night = L.life_prompt(plan(), at(2))
    assert "不用睡觉" in night and "吵醒" not in night


def gate(now, *, state=None, last=None, from_bot=False, rng=AlwaysYes(), rules=None):
    p = plan()
    return L.should_ping(now, L.current_slot(p, now), state or L.PingState(), last, from_bot, rules, rng)


def test_ping_happy_path():
    assert gate(at(15), last=at(10).timestamp()) == (True, "条件满足")


def test_ping_gates():
    assert gate(at(9))[1] == "不在主动时段"
    assert gate(at(23, 10))[1] == "不在主动时段"
    assert gate(at(15), rules={"active_start": "00:00", "active_end": "24:00"}, last=None)[0]
    assert gate(at(23, 10), rules={"active_start": "00:00", "active_end": "24:00"})[0]  # 她不睡觉，只看他的时段
    assert L.should_ping(at(15), None, L.PingState(), None, False, None, AlwaysYes())[1] == "还没有日程"
    assert gate(at(15), last=at(13).timestamp())[1] == "刚聊过不久"
    assert gate(at(15), last=at(10).timestamp(), from_bot=True)[1] == "最后一条是她发的，他还没回"
    assert gate(at(17), last=at(10).timestamp(), from_bot=True) == (True, "条件满足")
    assert gate(at(15), last=None, rng=AlwaysNo())[1] == "这次没轮到"


def test_unanswered_ping_cap_and_reset():
    s = L.PingState()
    # 第 1 次她发完后过 >= 6h 允许主动一次
    assert gate(at(15), state=s, last=at(8).timestamp(), from_bot=True) == (True, "条件满足")
    L.record_ping(s, at(15), "first")
    assert s.consecutive_unanswered == 1
    assert "别催" in L.unanswered_hint(s.consecutive_unanswered)
    # 过 6 小时再发第 2 次（需把 min_gap_hours 满足）
    assert gate(at(22), state=s, last=at(15).timestamp(), from_bot=True) == (True, "条件满足")
    L.record_ping(s, at(22), "second")
    assert s.consecutive_unanswered == 2
    # 跨午夜不重置 consecutive_unanswered，第 3 次被拦下
    next_day = datetime(2026, 11, 27, 15, 0)
    assert gate(next_day, state=s, last=at(22).timestamp(), from_bot=True)[1] == "已经连续找过他，等他先回"
    assert s.consecutive_unanswered == 2
    # 他回复之后（from_bot=False）归零，重新放行
    assert gate(next_day, state=s, last=datetime(2026, 11, 27, 10, 0).timestamp(), from_bot=False) == (True, "条件满足")
    assert s.consecutive_unanswered == 0
    assert L.unanswered_hint(0) == ""


def test_ping_daily_cap_and_gap_and_day_roll():
    s = L.PingState()
    L.record_ping(s, at(10, 30), "x")
    assert gate(at(13), state=s)[1] == "离上次主动太近"
    L.record_ping(s, at(15), "y")
    assert gate(at(20), state=s)[1] == "今天次数用完"
    assert gate(datetime(2026, 11, 27, 20), state=s)[0]  # 第二天重新计数
    assert s.count_today == 0


def test_next_plan_due():
    now = at(7)
    assert L.next_plan_due("", now)
    assert not L.next_plan_due("2026-11-26", now)
    assert L.next_plan_due("2026-11-25", now)  # 过了 6 点，换新的一天
    assert not L.next_plan_due("2026-11-25", at(3))  # 凌晨还用昨天的
    assert L.next_plan_due("2026-11-20", at(3))  # 太旧了，直接重排


def test_ping_intent_mentions_state_and_allows_skip():
    text = L.ping_intent(plan(), at(15), 5.2)
    assert "做功课" in text and "5 小时" in text and "就这次不发" in text


def test_parse_plan_keeps_homework_flag():
    p = plan()
    assert [s.homework for s in p] == [False, False, False, True, False, False]
    assert L.Slot(**p[3].to_dict()).homework


def test_her_part_ignores_clauses_about_him():
    assert L.her_part("算着他早课该出门了，没吵他") == ""
    assert L.her_part("他睡了，我出门散步") == "我出门散步"
    assert L.parse_plan(GOOD.replace("听了会儿歌单", "他去吃饭了，我在听歌"))  # 说他吃饭不算


def test_night_hint_only_late():
    assert "深夜" in L.night_hint(at(3)) and "深夜" in L.night_hint(at(23, 30))
    assert L.night_hint(at(7)) == "" and L.night_hint(at(15)) == ""


def test_ping_any_time_with_full_day_window():
    rules = {"active_start": "00:00", "active_end": "24:00"}
    assert gate(at(3), rules=rules)[0] and gate(at(23, 59), rules=rules)[0]
