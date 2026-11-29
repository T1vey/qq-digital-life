"""style_logic：他私聊里改 chat_anlyze 的说明、把简短表达换成正常回复。"""

import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life" / "style_logic.py"
_spec = importlib.util.spec_from_file_location("style_logic", _PATH)
S = importlib.util.module_from_spec(_spec)
sys.modules["style_logic"] = S
_spec.loader.exec_module(S)


def defs():
    return [
        {"type": "function", "function": {"name": "wait", "parameters": {"properties": {}}}},
        {"type": "function", "function": {"name": "reply", "parameters": {"properties": {
            "chat_anlyze": {"type": "string", "description": "不构想或指导如何回复。"},
            "reply_style": {"type": "string", "enum": ["简短表达", "正常回复", "长回复"]}}}}},
    ]


def test_rewrite_analyze_param_only_touches_reply_and_copies():
    original = defs()
    new, changed = S.rewrite_analyze_param(original)
    assert changed
    assert len(S.CHAT_ANALYZE_HINT) <= 160
    assert new[1]["function"]["parameters"]["properties"]["chat_anlyze"]["description"] == S.CHAT_ANALYZE_HINT
    assert original[1]["function"]["parameters"]["properties"]["chat_anlyze"]["description"] == "不构想或指导如何回复。"
    assert new[0] == original[0]
    again, changed2 = S.rewrite_analyze_param(new)
    assert not changed2 and again == new


def test_rewrite_analyze_param_without_reply_tool():
    new, changed = S.rewrite_analyze_param([{"type": "function", "function": {"name": "wait"}}, "junk"])
    assert not changed


def test_loosen_reply_style():
    for style in ("简短表达", "正常回复", "长回复", ""):
        args, changed = S.loosen_reply_style({"reply_style": style, "msg_id": "1"})
        assert changed is False and args == {"reply_style": style, "msg_id": "1"}
    assert S.loosen_reply_style(None) == ({}, False)
