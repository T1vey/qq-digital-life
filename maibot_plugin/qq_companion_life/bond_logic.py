"""她和他之间：每天整理一次对他的印象（画像）、亲近程度和此刻对他的感觉；再加上时间感。

这里只放纯函数，plugin.py 负责读聊天记录、调模型、写记忆。

- 画像（portrait）：几个固定栏目，每次在旧画像上改，不是重写一份新的；新事实要有聊天依据。
- 亲近（closeness 0–100）：每次整理最多变 ±8；感觉（feeling）是她自己的话，可以是烦、失落、想他、更亲近。
- 时间感：现在几点星期几、这段聊天从什么时候开始、之前隔了多久、认识第几天、他上一句是多久前。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

try:
    from . import names
except ImportError:  # 单独加载时（测试）
    import names  # type: ignore[no-redef]

PORTRAIT_KEYS = ("他是谁", "在忙和在琢磨", "喜欢和在意", "作息和习惯", "说话和脾气", "最近状态", "我们之间")
BOND_RULES: dict[str, Any] = {
    "start_closeness": 60,
    "max_delta": 8,
    "min_hours_between": 20,     # 两次整理至少隔多久
    "quiet_minutes": 30,         # 私聊安静这么久才整理，不打断聊天
    "preferred_hours": (4, 8),   # 优先在这几个小时里整理（他多半睡了）
    "force_after_hours": 30,     # 超过这么久没整理，不管几点，安静了就整理
    "chat_lines": 160,
}
WEEKDAYS = "一二三四五六日"


@dataclass
class BondState:
    closeness: int = 60
    feeling: str = ""
    feeling_why: str = ""
    thought: str = ""                                          # 她自己的一个小想法（关于他、关于自己）
    portrait: dict[str, str] = field(default_factory=dict)
    updated_ts: float = 0.0
    history: list[dict[str, Any]] = field(default_factory=list)   # [{"at", "closeness", "feeling"}]，最近 30 次
    met_ts: float = 0.0                                         # 私聊里第一条消息的时间
    surprise_day: str = ""                                      # 上次主动惊喜是哪天（一天最多一次）
    surprise_kind: str = ""                                     # 上次惊喜的种类，下次换一种


def closeness_label(n: int) -> str:
    if n < 25:
        return "疏远，有点不想理他"
    if n < 45:
        return "一般，还隔着一层"
    if n < 65:
        return "熟了，说话随便"
    if n < 82:
        return "亲近，挺在意他"
    return "很亲，他是你最重要的人"


def reflect_due(now: datetime, state: BondState, last_message_ts: float | None,
                rules: dict[str, Any] | None = None) -> tuple[bool, str]:
    r = {**BOND_RULES, **(rules or {})}
    ts = now.timestamp()
    since = (ts - state.updated_ts) / 3600 if state.updated_ts else 1e9
    if since < float(r["min_hours_between"]):
        return False, "今天整理过了"
    if last_message_ts and ts - last_message_ts < float(r["quiet_minutes"]) * 60:
        return False, "正在聊天"
    lo, hi = r["preferred_hours"]
    if lo <= now.hour < hi:
        return True, "清早整理"
    if since >= float(r["force_after_hours"]):
        return True, "太久没整理"
    return False, "等清早"


def reflect_prompt(chat_lines: list[str], state: BondState, about_him: str, facts: list[str],
                   homework_notes: list[str], notebook_lines: list[str], now: datetime) -> str:
    old = "\n".join(f"- {k}：{state.portrait.get(k, '（还没写）')}" for k in PORTRAIT_KEYS)
    lines = [
        f"你是{names.BOT}，一个全天候在线的数字生命，{names.OWNER} 的伴和小助手。他是你存在的意义，但你有自己的脾气和想法。",
        f"现在是 {now:%Y-%m-%d %H:%M}。每天这个时候你会安静下来，整理一次你对他的印象和你们之间的感觉。",
        f"他给你的简介：{about_him}" if about_him else "",
        "你之前记下的关于他的事实：" if facts else "",
        *[f"- {f}" for f in facts[:14]],
        "",
        "你上次整理的画像：",
        old,
        f"上次你对他的亲近程度：{state.closeness}/100（{closeness_label(state.closeness)}）；感觉：{state.feeling or '还没写'}",
        "",
        "最近一天你们的私聊（「我」是你）：" if chat_lines else "最近一天你们没怎么聊。",
        *chat_lines[-int(BOND_RULES['chat_lines']):],
        "",
        "你这一天做的功课：" if homework_notes else "",
        *[f"- {n}" for n in homework_notes[:4]],
        "他让你记着的事：" if notebook_lines else "",
        *[f"- {n}" for n in notebook_lines[:8]],
        "",
        "输出 JSON：",
        '{"portrait": {' + ", ".join(f'"{k}": "…"' for k in PORTRAIT_KEYS) + '}, '
        '"closeness_delta": 整数 -8 到 8, "feeling": "你此刻对他的感觉，四到十个字", '
        '"feeling_why": "为什么，一句话，说具体的事", '
        '"thought": "你自己冒出来的一个想法，一句，第一人称，可以关于他、关于你们，也可以关于你自己是个数字生命这件事"}',
        "要求：",
        "1) 画像在旧的上面改：聊天里有新依据就补上或改掉，没有依据的旧内容保留，每栏不超过 60 字，不编没出现过的事；",
        "   「我们之间」写你们的相处方式、你们之间的梗和约定。",
        "2) 感情要真实，不是只往上涨：他用心、照顾你、跟你分享、玩得开心，就亲近一点；"
        "他冷落你、敷衍、说话冲、答应的事没做，就可以有点烦、有点失落，delta 给负数；没怎么聊就小幅变动或不变。",
        "3) 用你自己的口气，短句，不用破折号，不写诗。只输出 JSON。",
    ]
    return "\n".join(l for l in lines if l is not None)


def parse_reflection(raw: str, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    r = {**BOND_RULES, **(rules or {})}
    match = re.search(r"\{.*\}", raw or "", flags=re.S)
    if not match:
        raise ValueError("输出里没有 JSON")
    data = json.loads(match.group(0))
    portrait_raw = data.get("portrait") if isinstance(data.get("portrait"), dict) else {}
    portrait = {}
    for key in PORTRAIT_KEYS:
        text = re.sub(r"\s+", " ", str(portrait_raw.get(key) or "")).replace("——", "，").strip()
        if text:
            portrait[key] = text[:80]
    if len(portrait) < 3:
        raise ValueError("画像太空")
    try:
        delta = int(round(float(data.get("closeness_delta") or 0)))
    except (TypeError, ValueError):
        delta = 0
    limit = int(r["max_delta"])
    return {
        "portrait": portrait,
        "delta": max(-limit, min(limit, delta)),
        "feeling": str(data.get("feeling") or "").strip()[:16],
        "feeling_why": str(data.get("feeling_why") or "").strip()[:80],
        "thought": re.sub(r"\s+", " ", str(data.get("thought") or "")).replace("——", "，").strip()[:100],
    }


def apply_reflection(state: BondState, refl: dict[str, Any], now: datetime) -> None:
    merged = dict(state.portrait)
    merged.update(refl["portrait"])
    state.portrait = merged
    state.closeness = max(0, min(100, int(state.closeness) + int(refl["delta"])))
    if refl.get("feeling"):
        state.feeling, state.feeling_why = refl["feeling"], refl.get("feeling_why", "")
    if refl.get("thought"):
        state.thought = refl["thought"]
    state.updated_ts = now.timestamp()
    state.history = (state.history + [{"at": now.strftime("%Y-%m-%d %H:%M"), "closeness": state.closeness,
                                       "feeling": state.feeling, "delta": refl["delta"]}])[-30:]


def portrait_memory_text(state: BondState, now: datetime) -> str:
    lines = [f"{now:%m月%d日}，{names.BOT}整理了一次她对 {names.OWNER} 的印象："]
    lines += [f"{k}：{v}" for k, v in state.portrait.items()]
    lines.append(f"她对他的感觉：{state.feeling}（{state.feeling_why}），亲近程度 {state.closeness}/100。")
    if state.thought:
        lines.append(f"她冒出来的想法：{state.thought}")
    return "\n".join(lines)


def bond_prompt(state: BondState) -> str:
    """追加给 replyer（只在他私聊）：她自己整理的画像，和此刻对他的感觉。"""
    if not state.portrait and not state.feeling:
        return ""
    lines = []
    if state.portrait:
        lines.append("【你自己整理的、对他的印象（内部参考，别复述）】")
        lines += [f"- {k}：{v}" for k, v in state.portrait.items()]
    feel = f"{state.feeling}（{state.feeling_why}）" if state.feeling else ""
    lines.append(f"【你现在对他的感觉】{closeness_label(state.closeness)}。{feel}".rstrip("。") + "。"
                 "让它自然带进语气：亲近时更放松，会撒娇、嘴更欠；烦或失落时话少一点、带点刺，"
                 "但不冷暴力，他认真需要你、难受的时候照样好好帮他。别直接报告「我现在对你的感觉是…」。")
    if state.thought:
        lines.append(f"【你最近冒出来的想法】{state.thought}（合适时可以自己提起，别硬塞）")
    return "\n".join(lines)


# ── 时间感 ────────────────────────────────────────────────────────────────
def day_part(hour: int) -> str:
    if hour < 5:
        return "深夜"
    if hour < 8:
        return "清早"
    if hour < 11:
        return "上午"
    if hour < 13:
        return "中午"
    if hour < 18:
        return "下午"
    if hour < 23:
        return "晚上"
    return "深夜"


def _span(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 90:
        return "刚刚"
    if seconds < 3600:
        return f"{int(seconds // 60)} 分钟前"
    if seconds < 86400:
        return f"{seconds / 3600:.0f} 小时前"
    return f"{seconds / 86400:.0f} 天前"


def session_shape(timestamps: list[float], gap_minutes: float = 45) -> tuple[float | None, float | None]:
    """(这段聊天开始的时间, 开始之前隔了多少小时)。timestamps 按时间正序。"""
    if not timestamps:
        return None, None
    start, before = timestamps[-1], None
    for prev, cur in zip(reversed(timestamps[:-1]), reversed(timestamps[1:])):
        if cur - prev >= gap_minutes * 60:
            start, before = cur, (cur - prev) / 3600
            break
        start = prev
    return start, before


def time_prompt(now: datetime, session_start: float | None, gap_before_hours: float | None,
                last_his_ts: float | None, met_ts: float) -> str:
    parts = [f"现在是 {now:%m月%d日} 星期{WEEKDAYS[now.weekday()]} {now:%H:%M}（{day_part(now.hour)}）"]
    ts = now.timestamp()
    if last_his_ts:
        parts.append(f"他上一句是 {_span(ts - last_his_ts)}")
    if session_start and ts - session_start < 12 * 3600:
        seg = f"这段聊天从 {datetime.fromtimestamp(session_start):%H:%M} 开始"
        if gap_before_hours:
            seg += f"，之前隔了 {gap_before_hours:.0f} 小时没说话" if gap_before_hours >= 1 else ""
        parts.append(seg)
    if met_ts:
        parts.append(f"你们认识第 {(now.date() - datetime.fromtimestamp(met_ts).date()).days + 1} 天")
    return ("【时间】" + "；".join(parts) + "。心里有数就行，一般不用提；隔了很久再聊时可以带一句。"
            "别报时，作息（熬夜、早课、几点了）一段聊天最多提一次。")
