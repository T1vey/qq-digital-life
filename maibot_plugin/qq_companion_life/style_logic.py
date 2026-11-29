"""他私聊里怎么读他、怎么回：只改 MaiBot 交给模型的两处参数，不改 MaiBot 源码。

- planner 给 replyer 写的 chat_anlyze，自带说明是「不评价、不构想如何回复」，只会转述刚聊的几句，
  读不出话底下的意思，也不带记忆。换成 CHAT_ANALYZE_HINT。
- planner 多半选 reply_style=简短表达，会把俏皮话和比方全压没了。长短已经由 bot_config 的 reply_style 管着，换成「正常回复」。
"""

from __future__ import annotations

import copy
from typing import Any

CHAT_ANALYZE_HINT = (
    "用2-3句（约50-110字）写给回复的你自己看：1) 他话底下真正的意思（玩笑/试探/撒娇/求安慰/真难受/认真问）；"
    "2) 相关的真实事实或工具结果（别硬扯他没提的旧话题）；3) 怎么接（平时1-2句短回，只有他追问细节才展开）。"
    "不要原文引用，不写时间戳和消息ID。"
)


def rewrite_analyze_param(tool_definitions: list[Any]) -> tuple[list[Any], bool]:
    """把 reply 工具 chat_anlyze 参数的说明换成 CHAT_ANALYZE_HINT。返回 (新的定义, 有没有改)。"""
    out, changed = copy.deepcopy(tool_definitions), False
    for tool in out:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        if fn.get("name") != "reply":
            continue
        props = ((fn.get("parameters") or {}).get("properties") or {})
        param = props.get("chat_anlyze")
        if isinstance(param, dict) and param.get("description") != CHAT_ANALYZE_HINT:
            param["description"] = CHAT_ANALYZE_HINT
            changed = True
    return out, changed


def loosen_reply_style(reply_tool_args: dict[str, Any] | None) -> tuple[dict[str, Any], bool]:
    """保留简短表达，不再强行改成正常回复，防止日常闲聊变话痨。"""
    return dict(reply_tool_args or {}), False
