"""小助理：帮他记事、到点提醒。

- 有时间的（「明早 8 点叫我」「周五交作业提醒我」）：用 MaiBot 自带的 schedule 工具。到点 MaiBot 会在他私聊里唤醒她，
  她自己发消息提醒他。自带说明太泛，他私聊里换成 SCHEDULE_HINT。
- 没时间的（「记一下这个想法」「我想买本书」）：schedule 在非主人桌面会话里必须带时间，
  所以插件自己加一个 notebook 工具，存在 state.json，也写进长期记忆；回复时带上还没办的几条。
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

try:
    from . import names
except ImportError:  # 单独加载时（测试）
    import names  # type: ignore[no-redef]

SCHEDULE_HINT = (
    "给他记有时间的事并按时提醒：他说「几点提醒我」「明天要干嘛」「周五交作业」之类，就 action=add，"
    "text 写成到时候你要提醒他的话（写清是什么事），due_at 用带 +08:00 的 ISO 时间（按聊天里的当前时间推算，"
    "他说「提前半小时」就往前算）；记完用一句话跟他确认时间。到点你会被唤醒：直接给他发消息提醒，"
    "语气照常，然后 action=complete。他问有什么安排用 list；改时间用 update，不要了用 cancel。"
    "没有具体时间的事别用这个，用 notebook。"
)
NOTEBOOK_MAX = 120
KINDS = ("todo", "note", "idea", "want")
KIND_NAMES = {"todo": "待办", "note": "记着", "idea": "想法", "want": "想要的"}


@dataclass
class NotebookState:
    items: list[dict[str, Any]] = field(default_factory=list)   # {"id","text","kind","at","ts","done_at"}
    next_id: int = 1


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def add_item(state: NotebookState, text: str, kind: str, now: datetime) -> tuple[dict[str, Any], bool]:
    """返回 (那一条, 是不是新加的)。同样内容没办完的不重复记。"""
    text = re.sub(r"\s+", " ", str(text or "")).strip()[:200]
    if not text:
        raise ValueError("要记的内容是空的")
    kind = kind if kind in KINDS else "note"
    for item in state.items:
        if not item.get("done_at") and _norm(item["text"]) == _norm(text):
            return item, False
    item = {"id": state.next_id, "text": text, "kind": kind, "at": now.strftime("%m-%d %H:%M"),
            "ts": now.timestamp(), "done_at": ""}
    state.next_id += 1
    state.items.append(item)
    if len(state.items) > NOTEBOOK_MAX:  # 先丢办完的旧条目
        done = [i for i in state.items if i.get("done_at")]
        drop = {id(i) for i in done[: len(state.items) - NOTEBOOK_MAX]}
        state.items = [i for i in state.items if id(i) not in drop][-NOTEBOOK_MAX:]
    return item, True


def find_item(state: NotebookState, item_id: Any = None, text: str = "") -> dict[str, Any] | None:
    try:
        wanted = int(item_id) if item_id not in (None, "") else None
    except (TypeError, ValueError):
        wanted = None
    if wanted is not None:
        return next((i for i in state.items if i["id"] == wanted), None)
    key = _norm(text)
    if not key:
        return None
    open_items = [i for i in state.items if not i.get("done_at")]
    return next((i for i in reversed(open_items) if key in _norm(i["text"]) or _norm(i["text"]) in key), None)


def finish_item(state: NotebookState, item: dict[str, Any], now: datetime) -> None:
    item["done_at"] = now.strftime("%m-%d %H:%M")


def remove_item(state: NotebookState, item: dict[str, Any]) -> None:
    state.items = [i for i in state.items if i is not item]


def open_items(state: NotebookState) -> list[dict[str, Any]]:
    return [i for i in state.items if not i.get("done_at")]


def item_line(item: dict[str, Any]) -> str:
    return f"#{item['id']} [{KIND_NAMES.get(item.get('kind'), '记着')}] {item['text']}（{item.get('at', '')} 记的）"


def notebook_prompt(state: NotebookState, limit: int = 8) -> str:
    items = open_items(state)[-limit:]
    if not items:
        return ""
    return "\n".join(["【他让你记着的事（还没办完；聊到相关的可以提醒他或问进度，办完了就用 notebook 标掉）】",
                      *[f"- {item_line(i)}" for i in items]])


def stale_item(state: NotebookState, now: datetime, min_days: float = 2.0) -> dict[str, Any] | None:
    """记了好几天还没办的待办，主动搭话时可以顺嘴问一句。"""
    old = [i for i in open_items(state) if i.get("kind") == "todo" and now.timestamp() - float(i.get("ts") or 0) >= min_days * 86400]
    return old[0] if old else None


def memory_line(item: dict[str, Any], now: datetime) -> str:
    return f"{now:%m月%d日}，{names.OWNER} 让{names.BOT}帮他记下（{KIND_NAMES.get(item.get('kind'), '记着')}）：{item['text']}"


def rewrite_schedule_desc(tool_definitions: list[Any]) -> tuple[list[Any], bool]:
    out, changed = copy.deepcopy(tool_definitions), False
    for tool in out:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        if fn.get("name") == "schedule" and fn.get("description") != SCHEDULE_HINT:
            fn["description"] = SCHEDULE_HINT
            changed = True
    return out, changed
