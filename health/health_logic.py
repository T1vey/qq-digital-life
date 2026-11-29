"""健康检查的纯逻辑：把 MaiBot 日志行认成事件、按天计数、判断要不要提醒、拼日报。不碰网络和文件。

「掉线提醒」（gateway/watchdog.py）只查连不连得上；这里查的是「连得上但在变差」：
首选模型一直失败、语音失败、插件没加载上、他发了消息她没回、她把技术词说给他听。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

TZ = timezone(timedelta(hours=8))
ANSI = re.compile(r"\x1b\[[0-9;]*m")
# docker logs -t：2026-11-25T14:05:03.123456789Z [MaiBot] 11-25 22:05:03 [所见] ...
STAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z\s?(.*)$")
TASK_NAMES = {"maisaka.replyer": "写回复", "maisaka.planner": "决定怎么回", "planner": "决定怎么回",
              "image": "看图", "emoji.see": "看表情包", "utils": "杂活", "memory": "整理记忆", "tts": "语音"}
TECH_WORDS = re.compile(r"插件|报错|接口|API|bug|Bug|BUG|服务器|代码出|系统出错|程序出错|后台出错")

QUIET = (1, 8)              # 01:00–08:00 不发不急的提醒
WINDOW = 2 * 3600           # 首选模型失败按 2 小时窗口算（夜里聊得少，30 分钟凑不够 3 次，11-25 漏过一回）
FAIL_ALERT = 3              # 窗口里至少失败这么多次
FAIL_SHARE = 0.6            # 写回复还要占这段时间的六成以上
RECOVER_OK = 2              # 恢复：最后一次失败之后，又有这么多次写回复首选模型没失败
REPLY_GRACE = 5 * 60        # 他发消息后 5 分钟内她没发任何东西，算没回
BURST_GAP = 90              # 他连着发、间隔不到 90 秒的算一批
COOLDOWN = {"model": 6 * 3600, "voice": 6 * 3600, "plugin": 3600, "unanswered": 30 * 60, "leak": 3600,
            "checker": 6 * 3600}
URGENT = {"plugin", "unanswered", "checker"}  # 夜里也发（夜里没回多半是他正在跟她聊）


@dataclass
class Event:
    ts: float
    kind: str
    detail: str = ""
    extra: str = ""


@dataclass
class Who:
    owner_label: str = "主人的私聊"
    owner_name: str = "主人"
    bot_name: str = "伊蕾娜"


def parse_line(raw: str, who: Who) -> Event | None:
    """一行 docker logs -t 的输出 → 事件；不关心的行返回 None。"""
    match = STAMP.match(ANSI.sub("", raw.rstrip("\n")))
    if not match:
        return None
    ts = datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    ts += float("0" + match.group(2)) if match.group(2) else 0.0  # 同一秒里有好几行，不能丢小数
    line = match.group(3)
    owner = f"[{who.owner_label}]"
    if "[所见]" in line:
        if f"{owner} {who.owner_name}:" in line:
            return Event(ts, "in_owner", line.split(f"{who.owner_name}:", 1)[1].strip()[:60])
        return Event(ts, "in_other")
    if "[消息发送服务]" in line and f"{who.bot_name}:" in line:
        text = line.split(f"{who.bot_name}:", 1)[1].strip()
        return Event(ts, "out_owner" if owner in line else "out_other", text[:120])
    if "[麦麦推理引擎]" in line and owner in line and "开始思考" in line:
        return Event(ts, "think_owner")
    if "[言语]" in line and "回复生成完成" in line:
        return Event(ts, "reply_done")
    m = re.search(r"任务 '([^']+)' 的模型 '([^']+)' (?:遇到|在网络错误重试)", line)
    if m:
        return Event(ts, "model_fail", m.group(1), m.group(2))
    if "底层异常" in line:
        m = re.search(r"'message': '([^']{1,120})'", line) or re.search(r"底层异常: (.{1,120})", line)
        return Event(ts, "fail_reason", m.group(1).strip() if m else "")
    if "[plugin.qq_companion_voice]" in line:
        if "合成语音" in line:
            return Event(ts, "voice_ok")
        if "改成只发语音" in line:
            return Event(ts, "voice_forced")
        if "合成失败" in line:
            return Event(ts, "voice_fail", line.split("：", 1)[-1][:120])
    if "生成语音附件失败" in line:
        return Event(ts, "voice_fail", line.split("生成语音附件失败", 1)[1].strip(" :：")[:120])
    m = re.search(r"加载插件失败 \[([^\]]+)\]: (.{0,120})", line)
    if m:
        return Event(ts, "plugin_fail", m.group(1), m.group(2).split(" exception=")[0])
    m = re.search(r"\[正文工具调用\].*工具=(\w+)", line)
    if m:
        return Event(ts, "tool", m.group(1))
    if "[plugin.qq_companion_links]" in line:
        if "读了链接" in line:
            return Event(ts, "link_ok")
        if "读链接失败" in line or "拒绝读" in line:
            return Event(ts, "link_fail")
    if "[plugin.qq_companion_share]" in line and "给他发了 B站 视频" in line:
        return Event(ts, "share")
    if "[plugin.qq_companion_presence]" in line and "贴了" in line:
        return Event(ts, "react")
    if "全部系统初始化完成" in line:
        return Event(ts, "restart")
    # 每次启动先报「向量通道尚不可用」（指纹要等第一次真实请求），后台探测一般 1 秒内就会
    # 「模型向量库已启用」。以最后一条为准；只有一直没等到启用，日报才说降级（11-26 查清）。
    if "模型向量库已启用" in line or "向量存储初始化完成" in line:
        return Event(ts, "memory", "ok")
    if "记忆运行时初始化完成" in line:
        code = re.search(r"code=(\w+)", line)
        return Event(ts, "memory", "degraded" if "尚不可用" in line else "ok", code.group(1) if code else "")
    if "Traceback (most recent call last)" in line and "停止 Bot" not in line:
        return Event(ts, "traceback")
    return None


def attach_reasons(events: list[Event]) -> list[Event]:
    """「底层异常」那行紧跟在模型失败后面，把原因并到失败事件上。"""
    out: list[Event] = []
    for event in events:
        if event.kind == "fail_reason":
            if out and out[-1].kind == "model_fail" and event.ts - out[-1].ts < 5 and event.detail:
                out[-1] = Event(out[-1].ts, out[-1].kind, out[-1].detail, out[-1].extra + "｜" + event.detail)
            continue
        out.append(event)
    return out


def local_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d")


def hm(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%H:%M")


# ── 状态（存成 JSON） ─────────────────────────────────────────────────────
@dataclass
class State:
    last_ts: float = 0.0                                          # 日志读到哪了
    days: dict[str, dict[str, Any]] = field(default_factory=dict)  # 日期 → 计数
    recent: list[list[Any]] = field(default_factory=list)          # 最近 WINDOW 内的 [ts, kind, detail, extra]
    bursts: list[dict[str, Any]] = field(default_factory=list)     # 还没判定的「他发的一批」
    alerted: dict[str, float] = field(default_factory=dict)        # 提醒 key → 上次发的时间
    down: dict[str, str] = field(default_factory=dict)             # 正在出问题的 key → 原因（等恢复）
    reported: str = ""                                             # 日报发到哪天了
    memory: str = ""                                               # 记忆通道最近一次的状态

    @classmethod
    def load(cls, data: dict[str, Any]) -> "State":
        known = {k: v for k, v in (data or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def dump(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    def day(self, ts: float) -> dict[str, Any]:
        return self.days.setdefault(local_day(ts), {})

    def bump(self, ts: float, key: str, n: int = 1) -> None:
        day = self.day(ts)
        day[key] = day.get(key, 0) + n

    def note(self, ts: float, key: str, text: str, limit: int = 5) -> None:
        items = self.day(ts).setdefault(key, [])
        if text not in items and len(items) < limit:
            items.append(text)


COUNTED = {"in_owner": "他发", "out_owner": "她回", "in_other": "群里消息", "out_other": "她在群里说",
           "reply_done": "写回复", "voice_ok": "语音", "voice_fail": "语音失败", "voice_forced": "改成只发语音",
           "link_ok": "读链接", "link_fail": "读链接失败", "share": "发视频", "react": "贴表情",
           "restart": "重启", "traceback": "报错堆栈", "plugin_fail": "插件加载失败"}


@dataclass
class Alert:
    key: str
    group: str  # COOLDOWN / URGENT 的分类
    text: str


def ingest(state: State, events: list[Event]) -> list[Alert]:
    """新读到的事件记进状态，返回这一批里就能判定的提醒（插件失败、技术词）。"""
    alerts: list[Alert] = []
    for e in events:
        if e.ts <= state.last_ts:
            continue
        state.last_ts = e.ts
        if e.kind in COUNTED:
            state.bump(e.ts, COUNTED[e.kind])
        if e.kind == "model_fail":
            state.bump(e.ts, f"失败:{e.detail}")
            reason = e.extra.split("｜")[-1] if "｜" in e.extra else ""
            if reason:
                state.note(e.ts, f"原因:{e.detail}", reason[:80])
        if e.kind == "tool":
            state.bump(e.ts, f"工具:{e.detail}")
        if e.kind in {"model_fail", "voice_fail", "think_owner", "out_owner", "restart", "traceback", "plugin_fail",
                      "reply_done"}:
            state.recent.append([e.ts, e.kind, e.detail, e.extra])
        if e.kind == "memory":
            state.memory = e.detail + (f"（{e.extra}）" if e.extra else "")
        if e.kind == "plugin_fail":
            state.note(e.ts, "插件失败明细", f"{hm(e.ts)} {e.detail}：{e.extra[:60]}")
            alerts.append(Alert(f"plugin:{e.detail}", "plugin",
                                f"【监控】插件 {e.detail} 没加载上（{hm(e.ts)}）：{e.extra[:80]}"))
        if e.kind == "voice_fail":
            alerts.append(Alert("voice", "voice", f"【监控】语音合成失败（{hm(e.ts)}）：{e.detail[:80]}。10 分钟内她会改成打字回。"))
        if e.kind == "out_owner" and TECH_WORDS.search(e.detail):
            state.note(e.ts, "技术词", f"{hm(e.ts)} {e.detail[:40]}")
            alerts.append(Alert("leak", "leak", f"【监控】她跟你说了技术上的事（{hm(e.ts)}）：「{e.detail[:60]}」"))
        if e.kind == "in_owner":
            last = state.bursts[-1] if state.bursts else None
            if last and e.ts - last["last"] < BURST_GAP:
                last["last"] = e.ts
            else:
                state.bursts.append({"first": e.ts, "last": e.ts, "text": e.detail})
    return alerts


def evaluate(state: State, now: float) -> list[Alert]:
    """按时间窗判断：首选模型连续失败（以及恢复）、他发的消息她没回。"""
    alerts: list[Alert] = []
    state.recent = [r for r in state.recent if now - r[0] < WINDOW + 3600]
    window = [r for r in state.recent if now - r[0] < WINDOW]

    # 首选模型一直失败。写回复能数出这段时间写了几次，按比例算；别的任务只按次数算。
    fails: dict[str, list[list[Any]]] = {}
    for r in window:
        if r[1] == "model_fail":
            fails.setdefault(r[2], []).append(r)
    replies = sum(1 for r in window if r[1] == "reply_done")
    for task, rows in fails.items():
        share_ok = task != "maisaka.replyer" or len(rows) >= FAIL_SHARE * max(replies, 1)
        if len(rows) >= FAIL_ALERT and share_ok:
            reason = next((r[3].split("｜")[-1] for r in reversed(rows) if "｜" in r[3]), "")
            name = TASK_NAMES.get(task, task)
            key = f"model:{task}"
            state.down[key] = reason
            what = f"写回复 {replies} 次里" if task == "maisaka.replyer" else ""
            alerts.append(Alert(key, "model", f"【监控】{name}的首选模型（{rows[-1][3].split('｜')[0]}）两小时{what}失败了 "
                                              f"{len(rows)} 次，都换成了备用模型" + (f"。原因：{reason[:80]}" if reason else "。")))
    for key in [k for k in state.down if k.startswith("model:")]:
        task = key.split(":", 1)[1]
        last_fail = max((r[0] for r in state.recent if r[1] == "model_fail" and r[2] == task), default=0)
        if task == "maisaka.replyer":
            # 失败后面紧跟的那次「回复生成完成」是备用模型写的，不算；之后的才算首选模型好了
            clean = [r for r in state.recent if r[1] == "reply_done" and r[0] - last_fail > 30]
            recovered = len(clean) >= RECOVER_OK
        else:
            recovered = now - last_fail >= WINDOW
        if recovered:
            del state.down[key]
            if key in state.alerted:
                state.alerted.pop(key)  # 下次再坏还要提醒
                alerts.append(Alert(key + ":up", "model", f"【监控】{TASK_NAMES.get(task, task)}的首选模型恢复了。"))

    # 他发的消息她没回
    keep = []
    for burst in state.bursts:
        if now - burst["last"] < REPLY_GRACE:
            keep.append(burst)
            continue
        until = burst["last"] + REPLY_GRACE
        after = [r for r in state.recent if burst["first"] <= r[0] <= until]
        if any(r[1] == "out_owner" for r in after):
            continue
        state.bump(burst["first"], "没回")
        thought = any(r[1] == "think_owner" for r in after)
        trouble = [r for r in after if r[1] in {"model_fail", "voice_fail", "restart", "traceback", "plugin_fail"}]
        if not thought or trouble:
            why = "她根本没开始看" if not thought else "那会儿出了错：" + "、".join(sorted({r[1] for r in trouble}))
            state.note(burst["first"], "没回明细", f"{hm(burst['first'])}「{burst['text'][:20]}」{why}")
            alerts.append(Alert("unanswered", "unanswered",
                                f"【监控】你 {hm(burst['first'])} 发的「{burst['text'][:30]}」她没回（{why}）。"))
    state.bursts = keep[-20:]
    return alerts


def due(state: State, alerts: list[Alert], now: float) -> list[Alert]:
    """冷却和夜间静默过滤后，真正要发的；发了的记下时间。"""
    hour = datetime.fromtimestamp(now, TZ).hour
    quiet = QUIET[0] <= hour < QUIET[1]
    out = []
    for alert in alerts:
        if quiet and alert.group not in URGENT:
            continue
        if now - state.alerted.get(alert.key, 0) < COOLDOWN.get(alert.group, 3600):
            continue
        state.alerted[alert.key] = now
        out.append(alert)
    state.alerted = {k: v for k, v in state.alerted.items() if now - v < 2 * 86400}
    return out


# ── 日报 ────────────────────────────────────────────────────────────────
def daily_report(day: str, counts: dict[str, Any], *, worker_hours: float | None, memory: str,
                 alerts_sent: int) -> str:
    c = lambda k: int(counts.get(k, 0))  # noqa: E731
    lines = [f"【日报】{day[5:]}"]
    lines.append(f"私聊：你发了 {c('他发')} 条，她回了 {c('她回')} 条" + (f"；没回上 {c('没回')} 次" if c("没回") else ""))
    if c("群里消息"):
        lines.append(f"群里：{c('群里消息')} 条消息，她说了 {c('她在群里说')} 句")
    fails = {k.split(":", 1)[1]: v for k, v in counts.items() if k.startswith("失败:")}
    reply_fail = fails.get("maisaka.replyer", 0)
    lines.append(f"写回复 {c('写回复')} 次" + (f"，其中首选模型失败 {reply_fail} 次（换了备用）" if reply_fail else "，首选模型都正常"))
    others = [f"{TASK_NAMES.get(t, t)} {n} 次" for t, n in fails.items() if t != "maisaka.replyer"]
    if others:
        lines.append("其他首选模型失败：" + "、".join(others))
    reasons = sorted({r for k, v in counts.items() if k.startswith("原因:") for r in v})
    if reasons:
        lines.append("失败原因：" + "；".join(reasons[:3]))
    if c("语音") or c("语音失败"):
        lines.append(f"语音 {c('语音')} 条" + (f"，失败 {c('语音失败')} 次" if c("语音失败") else "")
                     + (f"，{c('改成只发语音')} 次她想文字语音一起发、改成了只发语音" if c("改成只发语音") else ""))
    used = [(name, c(key)) for name, key in (("读链接", "读链接"), ("发视频", "发视频"), ("贴表情", "贴表情"),
                                             ("派活给电脑", "工具:submit_local_task"), ("查记忆", "工具:query_memory"))]
    used = [f"{name} {n}" for name, n in used if n]
    if used:
        lines.append("用工具：" + "、".join(used) + (f"（读链接失败 {c('读链接失败')}）" if c("读链接失败") else ""))
    if worker_hours is not None:
        lines.append(f"你电脑在线约 {worker_hours:.1f} 小时")
    if memory.startswith("degraded"):
        lines.append("记忆：向量检索还在降级运行" + memory[len("degraded"):] + "，只能按关键词想起东西")
    problems = []
    if c("插件加载失败"):
        problems.append(f"插件没加载上 {c('插件加载失败')} 次")
    if c("重启"):
        problems.append(f"MaiBot 重启 {c('重启')} 次")
    if c("报错堆栈"):
        problems.append(f"报错堆栈 {c('报错堆栈')} 个")
    if counts.get("技术词"):
        problems.append(f"跟你提了技术上的事 {len(counts['技术词'])} 次")
    if problems:
        lines.append("异常：" + "、".join(problems))
    for item in counts.get("没回明细", [])[:3]:
        lines.append("没回：" + item)
    if alerts_sent:
        lines.append(f"这一天发过 {alerts_sent} 条监控提醒")
    return "\n".join(lines)
