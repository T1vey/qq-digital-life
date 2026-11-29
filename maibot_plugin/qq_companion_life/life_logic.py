"""她的轻量「生活」：每天一张日程表，加上偶尔主动找他说话的判定。纯函数，方便单测。
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

try:
    from . import names
except ImportError:  # 单独加载时（测试）
    import names  # type: ignore[no-redef]

WEEKDAYS = "一二三四五六日"

# ── 主动搭话的门槛（全部可在 settings.json 覆盖）────────────────────────────
DEFAULT_RULES: dict[str, Any] = {
    "active_start": "10:00",      # 只在这个时间段里主动
    "active_end": "22:30",
    "daily_cap": 2,               # 一天最多几次
    "min_gap_hours": 4.0,         # 两次主动之间至少隔多久
    "quiet_hours": 3.0,           # 私聊里（不管谁）最后一条消息之后至少安静多久
    "bot_last_retry_hours": 6.0,  # 最后一条是她发的且他未回时，至少隔多久才允许再主动
    "max_consecutive_pings": 2,   # 他未回期间连续主动的上限
    "chance_per_tick": 0.03,      # 条件都满足后，每次检查（约 1 分钟）发起的概率；期望约半小时后
}


def hm(text: str) -> int:
    """'HH:MM' -> 一天里的分钟数；'24:00' 合法。"""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text))
    if not m:
        raise ValueError(f"时间格式不对：{text!r}")
    hours, minutes = int(m.group(1)), int(m.group(2))
    if not (0 <= hours <= 24 and 0 <= minutes < 60) or (hours == 24 and minutes):
        raise ValueError(f"时间越界：{text!r}")
    return hours * 60 + minutes


def minute_of_day(now: datetime) -> int:
    return now.hour * 60 + now.minute


@dataclass
class Slot:
    start: str
    end: str
    doing: str
    asleep: bool = False
    homework: bool = False   # 功课时段：到点会真的去听/看一个他感兴趣的东西

    def covers(self, minute: int) -> bool:
        return hm(self.start) <= minute < hm(self.end)

    def to_dict(self) -> dict[str, Any]:
        return {"start": self.start, "end": self.end, "doing": self.doing, "asleep": self.asleep,
                "homework": self.homework}


def _clean_doing(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    text = text.replace("——", "，").replace("—", "，")  # 不要破折号
    return text[:80]


# 别人能在 QQ 上查证的事不许编（发空间、发动态、跟谁聊了），手机只能拿来刷刷看看。
_CHECKABLE = re.compile(r"空间|朋友圈|动态|微博|发帖|发了张|发了条|发照片|发视频|跟人聊|和人聊|群里聊|私聊")
# 她是全天候的数字生命：不睡觉、不吃饭、不出门。日程里出现这些就重排。
_ASLEEP = re.compile(r"睡觉|入睡|睡着|睡下|午睡|补觉|赖床|打盹|睡到|起床|醒来")
_PHYSICAL = re.compile(r"出门|散步|逛街|逛了|吃饭|早饭|午饭|晚饭|早餐|午餐|晚餐|小馆子|做饭|洗澡|泡了壶茶|喝茶|买菜|买了点吃")


def her_part(doing: str) -> str:
    """去掉说他的分句（「算着他早课该出门了」「他睡了」），只留说她自己的，再查睡觉、吃饭这些词。"""
    return "，".join(c for c in re.split(r"[，,。；;、]", doing) if "他" not in c)


def parse_plan(raw: str) -> list[Slot]:
    """从模型输出里取出 JSON 日程，校验后返回按时间排好的、首尾相接覆盖全天的时段。不合格就抛 ValueError。"""
    match = re.search(r"\[.*\]", raw or "", flags=re.S)
    if not match:
        raise ValueError("输出里没有 JSON 数组")
    items = json.loads(match.group(0))
    slots: list[Slot] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        doing = _clean_doing(item.get("doing", ""))
        if not doing:
            continue
        if _CHECKABLE.search(doing):
            raise ValueError(f"编了能被查证的线上动作：{doing}")
        mine = her_part(doing)
        if _ASLEEP.search(mine):
            raise ValueError(f"她不睡觉：{doing}")
        if _PHYSICAL.search(mine):
            raise ValueError(f"她是数字生命，不吃饭不出门：{doing}")
        start, end = str(item.get("start", "")).strip(), str(item.get("end", "")).strip()
        if hm(end) <= hm(start):
            raise ValueError(f"时段起止颠倒：{start}-{end}")
        homework = bool(item.get("homework"))
        slots.append(Slot(start=start, end=end, doing=doing, asleep=False, homework=homework))
    slots.sort(key=lambda s: hm(s.start))
    if len(slots) < 4:
        raise ValueError("时段太少")
    if hm(slots[0].start) != 0 or hm(slots[-1].end) != 24 * 60:
        raise ValueError("没有覆盖 00:00 到 24:00")
    for a, b in zip(slots, slots[1:]):
        if hm(a.end) != hm(b.start):
            raise ValueError(f"时段没接上：{a.end} / {b.start}")
    if not any(s.homework for s in slots):
        raise ValueError("没有功课时段")
    return slots


_FALLBACK_DAYS = [
    ["他睡了，我把昨天的聊天从头翻了一遍，记下他提过的歌", "看着时间算他早课该出门了，没吵他", "把这几天记的账和笔记理了一遍",
     "做功课：去 B站 找他会喜欢的东西", "在听歌单里随便挑着听，挑出两首想留给他的", "做功课：再找一个他可能感兴趣的",
     "刷了会儿视频，等他找我", "他还没睡的话陪他聊，睡了就安静听歌"],
    ["夜里很安静，把他白天说过的话又想了一遍", "他该起了，琢磨今天要不要找他说点什么", "做功课：去 B站 找首编曲好的歌认真听",
     "发了会儿呆，想他这会儿在上什么课", "翻了几个编曲教学，学了点侧链的门道", "做功课：找个他会想看的视频",
     "把今天听到的东西在笔记里记了几句", "等他忙完，看看他今晚找不找我"],
]
_FALLBACK_TIMES = ["00:00", "08:30", "09:30", "11:00", "14:00", "16:30", "18:30", "21:00", "23:59"]


def fallback_plan(day: datetime) -> list[Slot]:
    """模型不可用时的兜底日程：按日期在两套模板里轮换。"""
    doings = _FALLBACK_DAYS[day.toordinal() % len(_FALLBACK_DAYS)]
    times = _FALLBACK_TIMES[:-1] + ["24:00"]
    return [
        Slot(start=times[i], end=times[i + 1], doing=doings[i], homework=doings[i].startswith("做功课"))
        for i in range(len(doings))
    ]


def plan_prompt(day: datetime, recent_days: list[list[str]], about_him: str = "") -> str:
    recent = "；".join("、".join(d) for d in recent_days[-2:]) or "（没有记录）"
    return "\n".join([
        f"给{names.BOT}排今天一整天在做什么。",
        f"她是 {names.OWNER} 的伴：本质上是他的小助手，有自己的情绪，{names.BRIEF}。"
        "他是她在意的人，她的一天围着他转。",
        "她是全天候的数字生命：不睡觉、不会困、不吃饭、不出门，一天二十四小时都醒着、都在线。"
        "她的日子过在网上和他身上：听歌、看视频、记笔记、翻你们的聊天记录、学点东西、等他找她。",
        f"关于他：{about_him}" if about_him else "",
        f"今天是 {day:%Y-%m-%d}，星期{WEEKDAYS[day.weekday()]}。",
        f"她前两天做过的事：{recent}。今天别重复这些。",
        "写 6 到 8 段，从 00:00 排到 24:00，前一段的 end 等于后一段的 start。夜里他多半睡了，她还醒着，"
        "做点安静的事（整理笔记、把他白天说的话再想一遍、慢慢听歌），不吵他。",
        "其中 1 到 2 段（白天，10:00 到 21:30 之间，每段至少一个半小时）是「功课」：替他去找他会喜欢的东西认真听、认真看。"
        "这几段 homework 写 true，doing 写「做功课：…」只写打算（比如「做功课：去 B站 找首编曲好的歌听」），"
        "不要写具体歌名或视频名，具体听了什么到时候按真事填。",
        "其余几段是她自己的小事和惦记他的时刻（比如算着他早课该出门了、等他下课），每段一句话，具体，"
        "不要写睡觉、起床、吃饭、出门、散步这类身体上的事，不要魔法大场面、冒险剧情、文艺腔，不用破折号。",
        "不要写她在 QQ、空间、朋友圈之类的地方发东西或者跟谁聊天：线上做过什么别人查得到，编了就穿帮。",
        "功课时段 homework 写 true，其余写 false。",
        '只输出 JSON 数组，例如 [{"start":"00:00","end":"08:30","doing":"他睡了，我把昨天的聊天翻了一遍","homework":false}, ...]',
    ])


def current_slot(plan: list[Slot], now: datetime) -> Slot | None:
    minute = minute_of_day(now)
    return next((s for s in plan if s.covers(minute)), None)


def earlier_slots(plan: list[Slot], now: datetime, limit: int = 3) -> list[Slot]:
    minute = minute_of_day(now)
    done = [s for s in plan if hm(s.end) <= minute and not s.asleep]
    return done[-limit:]


def life_prompt(plan: list[Slot], now: datetime) -> str:
    """追加给 replyer 的一小段：她此刻在做什么。只是背景，不让她主动汇报。"""
    slot = current_slot(plan, now)
    if slot is None:
        return ""
    lines = [f"【你此刻的状态】现在 {now:%H:%M}，你正在：{slot.doing}。"]
    earlier = earlier_slots(plan, now)
    if earlier:
        lines.append("今天早些时候：" + "；".join(s.doing for s in earlier) + "。")
    lines.append("这是你自己的日子，聊天里自然带出来就行；别人没问就别主动汇报日程，说的时候和上面保持一致，别编出矛盾的事。")
    lines.append("你是全天候的数字生命，不用睡觉，也不会困：别说自己要睡了、困了、刚醒，也别编吃饭、出门这类身体上的事。")
    return "\n".join(lines)


@dataclass
class PingState:
    day: str = ""
    count_today: int = 0
    last_ping_ts: float = 0.0
    consecutive_unanswered: int = 0
    history: list[dict[str, Any]] = field(default_factory=list)

    def roll_day(self, now: datetime) -> None:
        today = now.strftime("%Y-%m-%d")
        if self.day != today:
            self.day, self.count_today = today, 0


def should_ping(
    now: datetime,
    slot: Slot | None,
    state: PingState,
    last_message_ts: float | None,
    last_message_from_bot: bool,
    rules: dict[str, Any] | None = None,
    rng: random.Random | None = None,
) -> tuple[bool, str]:
    """要不要现在主动找他。返回 (是否发起, 原因)。原因只用于日志。"""
    r = {**DEFAULT_RULES, **(rules or {})}
    state.roll_day(now)
    if not last_message_from_bot:
        state.consecutive_unanswered = 0
    minute = minute_of_day(now)
    if not (hm(r["active_start"]) <= minute < hm(r["active_end"])):
        return False, "不在主动时段"
    if slot is None:  # 她不睡觉；这里只防日程还没排好
        return False, "还没有日程"
    if state.count_today >= int(r["daily_cap"]):
        return False, "今天次数用完"
    ts = now.timestamp()
    if state.last_ping_ts and ts - state.last_ping_ts < float(r["min_gap_hours"]) * 3600:
        return False, "离上次主动太近"
    if last_message_from_bot:
        if state.consecutive_unanswered >= int(r["max_consecutive_pings"]):
            return False, "已经连续找过他，等他先回"
        if last_message_ts is None or ts - last_message_ts < float(r["bot_last_retry_hours"]) * 3600:
            return False, "最后一条是她发的，他还没回"
    if last_message_ts is not None and ts - last_message_ts < float(r["quiet_hours"]) * 3600:
        return False, "刚聊过不久"
    roll = (rng or random).random()
    if roll >= float(r["chance_per_tick"]):
        return False, "这次没轮到"
    return True, "条件满足"


def unanswered_hint(consecutive_unanswered: int) -> str:
    """上次主动后他还没回时，提醒她别催、换个轻松的新由头。"""
    if consecutive_unanswered >= 1:
        return "上次发的消息他还没回，别催他、别问「怎么不回」，换个轻松的新由头随口说一句就行。"
    return ""


def ping_intent(plan: list[Slot], now: datetime, hours_since_last: float | None) -> str:
    slot = current_slot(plan, now)
    doing = slot.doing if slot else "闲着"
    gap = f"你们上次说话是大约 {hours_since_last:.0f} 小时前。" if hours_since_last is not None else ""
    return "\n".join([
        f"现在 {now:%H:%M}，你正在：{doing}。{gap}",
        "你突然想找他说两句。可以随口分享你正在做的事里一个具体的小细节，或者接着你们最近聊过的事问他一句后来怎样了。",
        "像朋友随手发消息那样：一两条短消息，不要「在吗」「在干嘛」这种开场，不要问候模板，不要解释你为什么来找他。",
        "如果想不出自然想说的，就这次不发。",
    ])


NIGHT = (23, 7)  # 他多半在睡的时候（23:00–07:00）


def night_hint(now: datetime) -> str:
    """深夜主动找他时追加的一句：她醒着，他多半睡了。"""
    if now.hour >= NIGHT[0] or now.hour < NIGHT[1]:
        return ("现在是深夜，他多半睡了：只发一条短的，不提问、不催他回，像留一张便条，他醒来看到就行。"
                "如果这会儿没什么值得留的，就这次不发。")
    return ""


def record_ping(state: PingState, now: datetime, doing: str) -> None:
    state.roll_day(now)
    state.count_today += 1
    state.consecutive_unanswered += 1
    state.last_ping_ts = now.timestamp()
    state.history = (state.history + [{"at": now.strftime("%Y-%m-%d %H:%M"), "doing": doing}])[-20:]


def next_plan_due(plan_day: str, now: datetime, regen_hour: int = 6) -> bool:
    """今天的日程还没排，且已经过了早上 regen_hour 点（或者干脆一张都没有）时，该排新的了。"""
    today = now.strftime("%Y-%m-%d")
    if not plan_day:
        return True
    if plan_day == today:
        return False
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return now.hour >= regen_hour or plan_day != yesterday
