"""bond_logic（画像、亲近、时间感）和 assistant_logic（小本子、schedule 说明），以及联网工具的作用范围。"""

import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

_DIR = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


B = _load("bond_logic")
A = _load("assistant_logic")
R = _load("research_logic")


def at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute)


# ── 整理印象 ──────────────────────────────────────────────────────────────
def test_reflect_due_rules():
    st = B.BondState()
    assert B.reflect_due(at(28, 5), st, None) == (True, "清早整理")
    assert B.reflect_due(at(28, 14), st, None) == (True, "太久没整理")      # 从没整理过
    assert B.reflect_due(at(28, 5), st, at(28, 4, 50).timestamp())[0] is False  # 正在聊
    st.updated_ts = at(28, 5).timestamp()
    assert B.reflect_due(at(28, 20), st, None)[0] is False
    assert B.reflect_due(at(29, 5), st, None) == (True, "清早整理")
    assert B.reflect_due(at(29, 9), st, None) == (False, "等清早")
    assert B.reflect_due(at(29, 14), st, None) == (True, "太久没整理")
    assert B.reflect_due(at(29, 12), B.BondState(updated_ts=at(28, 5).timestamp() - 3600), None)[0] is True


def test_parse_and_apply_reflection_clamps_and_merges():
    st = B.BondState(closeness=60, portrait={"他是谁": "学生", "作息和习惯": "常熬夜"})
    raw = "好的\n" + json.dumps({"portrait": {"他是谁": "学画画的学生", "在忙和在琢磨": "写一个记账工具",
                                             "我们之间": "半夜聊天", "乱写的栏目": "x"},
                                "closeness_delta": -30, "feeling": "有点烦他", "feeling_why": "放我鸽子",
                                "thought": "被存下来的我，算不算我——"}, ensure_ascii=False)
    refl = B.parse_reflection(raw)
    assert refl["delta"] == -8 and "乱写的栏目" not in refl["portrait"]
    assert "——" not in refl["thought"]
    B.apply_reflection(st, refl, at(28, 5))
    assert st.closeness == 52 and st.portrait["作息和习惯"] == "常熬夜" and st.portrait["他是谁"] == "学画画的学生"
    assert st.history[-1]["delta"] == -8 and st.feeling == "有点烦他"
    p = B.bond_prompt(st)
    assert "有点烦他" in p and "冷暴力" in p and "学画画的学生" in p
    assert "52/100" in B.portrait_memory_text(st, at(28, 5))
    with pytest.raises(ValueError):
        B.parse_reflection('{"portrait": {"他是谁": "x"}}')
    st2 = B.BondState(closeness=98)
    B.apply_reflection(st2, {**refl, "delta": 8}, at(28, 5))
    assert st2.closeness == 100


def test_reflect_prompt_mentions_both_directions():
    p = B.reflect_prompt(["[11-28 01:00] 他：来下棋"], B.BondState(), "主人", ["学过画画"], [], ["#1 买 画板"], at(28, 5))
    assert "有点烦" in p and "亲近" in p and "来下棋" in p and "买 画板" in p and "数字生命" in p
    assert B.bond_prompt(B.BondState()) == ""


def test_closeness_labels_cover_range():
    labels = {B.closeness_label(n) for n in (0, 30, 50, 70, 90)}
    assert len(labels) == 5


# ── 时间感 ────────────────────────────────────────────────────────────────
def test_session_shape_finds_last_gap():
    t = [at(27, 14).timestamp(), at(27, 14, 5).timestamp(), at(28, 0, 50).timestamp(),
         at(28, 1, 0).timestamp(), at(28, 1, 20).timestamp()]
    start, before = B.session_shape(t)
    assert start == at(28, 0, 50).timestamp() and round(before) == 11
    start, before = B.session_shape(t[:2])
    assert start == t[0] and before is None
    assert B.session_shape([]) == (None, None)


def test_time_prompt():
    now = at(28, 1, 30)
    p = B.time_prompt(now, at(28, 0, 50).timestamp(), 10.7, at(28, 1, 28).timestamp(), at(25, 15).timestamp())
    assert "星期六" in p and "深夜" in p and "00:50" in p and "11 小时" in p and "2 分钟前" in p and "第 4 天" in p
    assert "认识" not in B.time_prompt(now, None, None, None, 0.0)


# ── 小本子 ────────────────────────────────────────────────────────────────
def test_notebook_add_dedupe_find_done_remove():
    st = A.NotebookState()
    now = at(28, 1)
    a, new = A.add_item(st, "  买个 画板 ", "want", now)
    assert new and a["id"] == 1 and a["text"] == "买个 画板"
    assert A.add_item(st, "买个画板", "todo", now) == (a, False)
    b, _ = A.add_item(st, "周末把记账工具的界面写完", "todo", now)
    c, _ = A.add_item(st, "随便", "weird", now)
    assert c["kind"] == "note"
    assert A.find_item(st, "2") is b and A.find_item(st, text="界面") is b and A.find_item(st, "99") is None
    A.finish_item(st, b, now)
    assert [i["id"] for i in A.open_items(st)] == [1, 3]
    assert A.find_item(st, text="界面") is None  # 办完的不按文字找
    A.remove_item(st, c)
    assert "画板" in A.notebook_prompt(st) and "界面" not in A.notebook_prompt(st)
    with pytest.raises(ValueError):
        A.add_item(st, "   ", "note", now)
    assert A.notebook_prompt(A.NotebookState()) == ""


def test_stale_todo_and_cap():
    st = A.NotebookState()
    A.add_item(st, "交作业", "todo", at(25, 10))
    A.add_item(st, "想法", "idea", at(25, 10))
    assert A.stale_item(st, at(26, 10)) is None
    assert A.stale_item(st, at(28, 10))["text"] == "交作业"
    big = A.NotebookState()
    for i in range(A.NOTEBOOK_MAX + 5):
        item, _ = A.add_item(big, f"事{i}", "note", at(28, 1))
        if i < 10:
            A.finish_item(big, item, at(28, 1))
    assert len(big.items) == A.NOTEBOOK_MAX
    assert "画板" not in A.memory_line({"text": "x", "kind": "todo"}, at(28, 1)) and "待办" in A.memory_line({"text": "x", "kind": "todo"}, at(28, 1))


def test_schedule_desc_rewrite():
    defs = [{"type": "function", "function": {"name": "schedule", "description": "old"}},
            {"type": "function", "function": {"name": "reply", "description": "r"}}]
    new, changed = A.rewrite_schedule_desc(defs)
    assert changed and new[0]["function"]["description"] == A.SCHEDULE_HINT and defs[0]["function"]["description"] == "old"
    assert A.rewrite_schedule_desc(new)[1] is False


# ── 联网工具只在他私聊 ────────────────────────────────────────────────────
def test_owner_gets_web_tools_injected():
    defs = [{"type": "function", "function": {"name": "reply", "description": "r"}}]
    new, changed = R.scope_web_tools(defs, is_owner=True)
    assert changed and [d["function"]["name"] for d in new] == ["reply", "web_search", "web_fetch"]
    assert R.scope_web_tools(new, is_owner=True)[1] is False
    assert R.scope_web_tools(new, is_owner=False)[0] == defs


def test_strip_web_reminder_and_drop_calls():
    text = ("\n\n<system-reminder>\n以下工具当前未直接暴露给你，但可以通过 tool_search 工具发现并在后续轮次中使用：\n"
            "1. view_forward_message: 看转发\n2. web_search: 搜索互联网\n3. web_fetch: 读网页\n4. find_user_qq_id: 查 QQ\n\n"
            "如需其中某个工具，请先调用 tool_search。\n</system-reminder>")
    items = [{"item_type": "SystemMessageItem", "parts": [{"type": "text", "text": "人设"}, {"type": "text", "text": text}]},
             {"item_type": "UserMessageItem", "parts": [{"type": "text", "text": "我想 web_search 一下"}]}]
    new, changed = R.strip_web_reminder(items)
    t = new[0]["parts"][1]["text"]
    assert changed and "web_search" not in t and "web_fetch" not in t and "view_forward_message" in t and "find_user_qq_id" in t
    assert new[1] == items[1] and "web_search" in items[0]["parts"][1]["text"]
    assert R.strip_web_reminder(new)[1] is False
    out = [{"tool_call": {"func_name": "web_search", "args": {}}}, {"tool_call": {"func_name": "reply", "args": {}}},
           {"item_type": "ReasoningItem"}]
    kept, dropped = R.drop_web_calls(out)
    assert dropped == 1 and len(kept) == 2
