"""轻挂念 / 未完待续钩子：从聊天里记下他还没收尾的事，到点在闲聊或主动时自然问一句。

这里只放纯函数（不依赖 maibot_sdk、不联网），方便单测；plugin.py 负责读消息、调 utils 和发主动任务。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

FOLLOWUP_RULES: dict[str, Any] = {
    "scan_interval_hours": 4.0,
    "quiet_before_scan_minutes": 15,
    "max_active": 5,
    "default_delay_hours": 8.0,
    "min_delay_hours": 2.0,
    "max_delay_hours": 72.0,
    "ttl_after_due_hours": 48.0,
    "chance_per_tick": 0.08,
}

_STOP_TOKENS = frozenset({
    "这个", "那个", "事情", "东西", "今天", "明天", "昨天", "晚上", "早上", "下午",
    "后来", "怎样", "怎么", "一下", "准备", "打算", "继续", "看看", "问问", "刚才",
    "最近", "有点", "还是", "时候", "问题", "测试", "项目",
})


@dataclass
class FollowupState:
    items: list[dict[str, Any]] = field(default_factory=list)
    seen_keys: list[str] = field(default_factory=list)
    last_scan_ts: float = 0.0
    last_his_ts: float = 0.0


def norm_key(text: Any) -> str:
    return re.sub(r"[\s《》「」\"'“”·\-_|｜:：,，.。!！?？()（）\[\]【】]+", "", str(text or "")).lower()


def should_scan_followups(
    now: datetime,
    state: FollowupState,
    latest_his_ts: float | None,
    latest_msg_ts: float | None,
    rules: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    r = {**FOLLOWUP_RULES, **(rules or {})}
    if latest_his_ts is None or latest_his_ts <= state.last_his_ts:
        return False, "没有他的新消息"
    ts = now.timestamp()
    if latest_msg_ts is not None and ts - latest_msg_ts < float(r["quiet_before_scan_minutes"]) * 60:
        return False, "还在聊，等停下来再整理"
    if state.last_scan_ts and ts - state.last_scan_ts < float(r["scan_interval_hours"]) * 3600:
        return False, "离上次整理太近"
    return True, "有新对话可整理挂念"


def followup_extract_prompt(recent_chat: list[str], existing_topics: list[str], now: datetime) -> str:
    existing = "、".join(t for t in existing_topics if t) or "（无）"
    return "\n".join([
        "从下面的私聊记录里找出 0 到 2 件「未完待续、过几小时或第二天作为朋友会想顺嘴问一句后来怎样了」的具体事。",
        f"现在是 {now:%Y-%m-%d %H:%M}。",
        "算：他说明天要交的作业/早课/赶工、他正在折腾但还没弄完的活、他说晚点要试的东西、他刚提到的身体不舒服或烦心事。",
        "不算：打招呼、已经聊完的玩笑、单纯提到的歌或视频（那些由功课处理）、技术排障细节。",
        f"已经在记事里的（别重复提）：{existing}。",
        "每项输出：topic（简短主题，最多 24 字）、detail（前因后果，最多 70 字）、ask（到点想顺嘴问他的一句，最多 45 字）、"
        "delay_hours（大概隔多少小时问合适，数字 2 到 72）。",
        "没有值得记的就输出 []。只输出 JSON 数组。",
        "",
        *[f"  {line}" for line in recent_chat[-16:]],
    ])


def parse_followups(raw: str, now: datetime, rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    r = {**FOLLOWUP_RULES, **(rules or {})}
    match = re.search(r"\[.*\]", raw or "", flags=re.S)
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    if not isinstance(items, list):
        return []
    created_ts = now.timestamp()
    lo, hi = float(r["min_delay_hours"]), float(r["max_delay_hours"])
    default_delay = float(r["default_delay_hours"])
    ttl_after_due = float(r["ttl_after_due_hours"])
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        topic = re.sub(r"\s+", " ", str(item.get("topic") or "")).replace("——", "，").strip()[:24]
        detail = re.sub(r"\s+", " ", str(item.get("detail") or "")).replace("——", "，").strip()[:70]
        ask = re.sub(r"\s+", " ", str(item.get("ask") or "")).replace("——", "，").strip()[:45]
        key = norm_key(topic)
        if len(topic) < 3 or not ask or not key:
            continue
        try:
            delay = float(item.get("delay_hours"))
        except (TypeError, ValueError):
            delay = default_delay
        delay = min(max(delay, lo), hi)
        due_ts = created_ts + delay * 3600
        out.append({
            "key": key,
            "topic": topic,
            "detail": detail or topic,
            "ask": ask,
            "created_ts": created_ts,
            "due_ts": due_ts,
            "expire_ts": due_ts + ttl_after_due * 3600,
            "asked": False,
        })
        if len(out) >= 2:
            break
    return out


def prune_followups(state: FollowupState, now: datetime) -> None:
    ts = now.timestamp()
    state.items = [
        item for item in state.items
        if isinstance(item, dict)
        and not item.get("asked")
        and ts < float(item.get("expire_ts") or 0)
    ]


def _keys_conflict(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return a == b or (len(a) >= 4 and a in b) or (len(b) >= 4 and b in a)


def merge_followups(
    state: FollowupState,
    found: list[dict[str, Any]],
    now: datetime,
    rules: dict[str, Any] | None = None,
) -> int:
    r = {**FOLLOWUP_RULES, **(rules or {})}
    prune_followups(state, now)
    existing_keys = [norm_key(item.get("key") or item.get("topic")) for item in state.items]
    seen_keys = [norm_key(k) for k in state.seen_keys if norm_key(k)]
    added = 0
    for item in found:
        key = norm_key(item.get("key") or item.get("topic"))
        if not key:
            continue
        if any(_keys_conflict(key, ek) for ek in existing_keys) or any(_keys_conflict(key, sk) for sk in seen_keys):
            continue
        state.items.append({**item, "key": key})
        existing_keys.append(key)
        seen_keys.append(key)
        state.seen_keys = (state.seen_keys + [key])[-60:]
        added += 1
    max_active = int(r["max_active"])
    if len(state.items) > max_active:
        state.items = state.items[-max_active:]
    return added


def due_followups(state: FollowupState, now: datetime) -> list[dict[str, Any]]:
    prune_followups(state, now)
    ts = now.timestamp()
    due = [
        item for item in state.items
        if not item.get("asked") and float(item.get("due_ts") or 0) <= ts < float(item.get("expire_ts") or 0)
    ]
    due.sort(key=lambda item: float(item.get("due_ts") or 0))
    return due


def mark_followup_asked(state: FollowupState, key: str) -> bool:
    target = norm_key(key)
    kept: list[dict[str, Any]] = []
    removed = False
    for item in state.items:
        item_key = norm_key(item.get("key") or item.get("topic"))
        if not removed and target and item_key == target:
            item["asked"] = True
            removed = True
            continue
        kept.append(item)
    state.items = kept
    return removed


def _extract_tokens(topic: str) -> list[str]:
    raw_chunks = re.findall(r"[A-Za-z0-9_+#.-]{2,}|[\u4e00-\u9fff]{2,}", str(topic or ""))
    tokens: list[str] = []
    seen: set[str] = set()
    for chunk in raw_chunks:
        t = norm_key(chunk)
        if len(t) < 2 or t in _STOP_TOKENS or t in seen:
            continue
        seen.add(t)
        tokens.append(t)
    return tokens


def already_followed_up(item: dict[str, Any], bot_messages: list[tuple[float, str]]) -> bool:
    created_ts = float(item.get("created_ts") or 0)
    tokens = _extract_tokens(str(item.get("topic") or ""))
    if not tokens:
        return False
    for ts, text in bot_messages:
        if ts <= created_ts:
            continue
        norm_text = norm_key(text)
        if not norm_text:
            continue
        hits = [tok for tok in tokens if tok in norm_text]
        if any(len(tok) >= 3 for tok in hits) or len(hits) >= 2:
            return True
    return False


def followup_intent(item: dict[str, Any], now: datetime, hours_since_last: float | None) -> str:
    gap = f"你们上次说话是大约 {hours_since_last:.0f} 小时前。" if hours_since_last is not None else ""
    return "\n".join([
        f"现在 {now:%H:%M}。{gap}",
        f"你之前记着一件事：{item.get('detail', item.get('topic', ''))}。",
        f"你可以顺嘴问他一句：{item.get('ask', '')}",
        "像熟人随手发消息那样：一两条短消息，不要「在吗」，不要解释你怎么记得的，语气自然带点关心。",
        "如果这会儿觉得不合适，就这次不发。",
    ])


def followup_reply_prompt(state: FollowupState, now: datetime) -> str:
    due = due_followups(state, now)[:2]
    if not due:
        return ""
    lines = ["【你记在心上还没问他的事（聊天顺嘴时可以问一句后来怎样了，没搭上就别硬转话题）】"]
    for item in due:
        lines.append(f"- {item['topic']}：{item['detail']}（可问：{item['ask']}）")
    return "\n".join(lines)
