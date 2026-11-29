"""followup_logic：轻挂念扫描时机、解析去重、到期判定、已问过过滤和提示拼接。"""

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life" / "followup_logic.py"
_spec = importlib.util.spec_from_file_location("followup_logic", _PATH)
F = importlib.util.module_from_spec(_spec)
sys.modules["followup_logic"] = F
_spec.loader.exec_module(F)


def at(hour, minute=0, day=26):
    return datetime(2026, 11, day, hour, minute)


def test_should_scan_followups_gates():
    st = F.FollowupState(last_scan_ts=at(10).timestamp(), last_his_ts=at(9, 50).timestamp())
    assert not F.should_scan_followups(at(15), st, at(9, 50).timestamp(), at(9, 55).timestamp())[0]
    assert not F.should_scan_followups(at(15), st, at(14, 55).timestamp(), at(14, 55).timestamp())[0]
    assert not F.should_scan_followups(at(12), st, at(11, 30).timestamp(), at(11, 30).timestamp())[0]
    ok, why = F.should_scan_followups(at(15), st, at(14, 30).timestamp(), at(14, 30).timestamp())
    assert ok and "整理" in why


def test_parse_followups_clamps_and_filters():
    raw = "结果：\n" + json.dumps([
        {"topic": "右边牙疼", "detail": "凌晨说右边牙疼——先去睡了", "ask": "现在好点没，还疼不疼", "delay_hours": 999},
        {"topic": "短", "detail": "x", "ask": "y", "delay_hours": 5},
        {"topic": "记账脚本skill", "detail": "找帮忙记账的skill", "ask": "那个记账skill弄得怎样了", "delay_hours": 0.5},
        {"topic": "第三条截断", "detail": "d", "ask": "a", "delay_hours": 8},
    ], ensure_ascii=False)
    items = F.parse_followups(raw, at(10))
    assert len(items) == 2
    assert "——" not in items[0]["detail"]
    assert items[0]["due_ts"] == at(10).timestamp() + 72 * 3600
    assert items[1]["due_ts"] == at(10).timestamp() + 2 * 3600
    assert F.parse_followups("没有", at(10)) == []


def test_merge_due_mark_and_expiry():
    st = F.FollowupState()
    items = F.parse_followups(json.dumps([
        {"topic": "早课高数课", "detail": "怕起不来", "ask": "今天早课赶上了没", "delay_hours": 6},
    ], ensure_ascii=False), at(8))
    assert F.merge_followups(st, items, at(8)) == 1
    assert F.merge_followups(st, items, at(8)) == 0
    assert F.due_followups(st, at(12)) == []
    due = F.due_followups(st, at(15))
    assert len(due) == 1 and due[0]["topic"] == "早课高数课"
    assert "早课高数课" in F.followup_reply_prompt(st, at(15))
    assert "今天早课赶上了没" in F.followup_intent(due[0], at(15), 7.0)
    assert F.mark_followup_asked(st, due[0]["key"]) is True
    assert F.due_followups(st, at(15)) == []
    assert F.followup_reply_prompt(st, at(15)) == ""


def test_merge_caps_max_active_and_prunes_expired():
    st = F.FollowupState()
    for i in range(6):
        item = F.parse_followups(json.dumps([
            {"topic": f"主题项目{i}号", "detail": f"细节{i}", "ask": f"问{i}", "delay_hours": 2},
        ], ensure_ascii=False), at(8 + i))
        F.merge_followups(st, item, at(8 + i), rules={"max_active": 3})
    assert len(st.items) == 3
    assert [it["topic"] for it in st.items] == ["主题项目3号", "主题项目4号", "主题项目5号"]
    far_future = at(8) + timedelta(days=10)
    assert F.due_followups(st, far_future) == []
    assert st.items == []


def test_already_followed_up():
    item = F.parse_followups(json.dumps([
        {"topic": "记账脚本skill", "detail": "帮忙记账的skill", "ask": "skill弄怎样了", "delay_hours": 4},
    ], ensure_ascii=False), at(10))[0]
    assert not F.already_followed_up(item, [(at(9).timestamp(), "你说的那个skill是啥")])
    assert not F.already_followed_up(item, [(at(12).timestamp(), "今天天气不错")])
    assert F.already_followed_up(item, [(at(12).timestamp(), "对了你那个记账skill弄完了吗")])
