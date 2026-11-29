"""别老套、偶尔有惊喜。

- 每分钟数一遍她最近 48 小时的「常用开头」；每 30 分钟让 utils 模型从她最近 80 条回复里挑口头禅和套路
  （机械数词组会把游戏聊天里的常用词算进来，所以交给模型）；回复时告诉她这次别用；这段聊天提过作息就别再提。
- 回复时偶尔（约 1/7）抽一个「这次来点意外」的接法；他在认真问事或难受时让她忽略。
- 主动搭话一天最多一次「惊喜」：自己挑首歌发他、发句语音、讲一件网络这边的小事、问一个好奇很久的问题……
  从几种里随机抽，不重复上次的。
"""

from __future__ import annotations

import random
import re
from collections import Counter
from datetime import datetime
from typing import Any

_PUNCT = re.compile(r"[\s，。！？、,.!?~～…：:；;「」『』“”\"'（）()\[\]【】|/]+")
_SLEEP = re.compile(r"早八|熬夜|熬着|还不睡|快去睡|早点睡|别熬|几点了|点多了|困死|国宝")


def _openers(texts: list[str]) -> list[str]:
    counts: Counter[str] = Counter()
    for text in texts:
        head = _PUNCT.split(text.strip(), maxsplit=1)[0][:4]
        if 1 <= len(head) <= 4:
            counts[head] += 1
    return [w for w, n in counts.most_common(6) if n >= 3 and n >= len(texts) * 0.04]


def habits_prompt(texts: list[str]) -> str:
    """交给 utils 模型：从她最近发的消息里挑口头禅和套路（机械统计会把跑团里的「金币」「推门进去」也算进来）。"""
    return "\n".join([
        "下面是一个聊天对象最近发出的消息，一行一条。找出她说话里反复出现、已经显得老套的东西：",
        "口头禅（意思一样、字面略有不同也算，比如「这耳朵好使着呢」「我耳朵好使着呢」）、固定的开头、固定的句式或套路"
        "（比如每次分析歌都是「x:xx 把鼓抽空…留呼吸感…再炸开」）、反复念叨的话题（比如催人睡觉）。",
        "不算：话题本身的名词、角色扮演故事里的情节词、只出现一两次的。",
        "输出 JSON 数组，最多 8 项，每项是一个短字符串，写成「口头禅：这耳朵好使着呢」「套路：…」「开头：行啊」「念叨：…」。没有就输出 []。",
        "",
        *texts[-80:],
    ])


def parse_habits(raw: str) -> list[str]:
    match = re.search(r"\[.*\]", raw or "", flags=re.S)
    if not match:
        return []
    try:
        import json
        items = json.loads(match.group(0))
    except ValueError:
        return []
    out = []
    for item in items if isinstance(items, list) else []:
        text = re.sub(r"\s+", " ", str(item or "")).strip()
        if 3 <= len(text) <= 60:
            out.append(text)
    return out[:8]


def habits(bot_messages: list[tuple[float, str]], session_start: float | None) -> dict[str, Any]:
    texts = [t for _, t in bot_messages if t and len(t) >= 2][-80:]
    in_session = [t for ts, t in bot_messages if session_start and ts >= session_start]
    return {
        "openers": _openers(texts),
        "sleep_said": sum(1 for t in in_session if _SLEEP.search(t)),
    }


def fresh_prompt(h: dict[str, Any], noticed: list[str]) -> str:
    """h：habits() 的统计；noticed：utils 模型挑出来的口头禅和套路。"""
    lines = []
    if h.get("openers"):
        lines.append("开头别再用：" + "、".join(f"「{w}」" for w in h["openers"]))
    if noticed:
        lines.append("你最近的老毛病，这次都换掉：" + "；".join(noticed))
    if h.get("sleep_said"):
        lines.append("这段聊天里你已经提过作息了，这次别再提熬夜、早课、几点了、快睡。")
    if not lines:
        return ""
    return "【别老套（你最近的口头禅，换个说法）】" + "；".join(l.rstrip("。") for l in lines) + "。句式也别跟上一条一样。"


SURPRISE_MOVES = [
    "不按他预期的方向接：他等你夸你就损一句，他等你损你就突然正经夸一个具体的地方",
    "翻出前几天他说过的一个小细节（记忆里真有的），接到现在的话上",
    "先接他没注意到的那个细节，再回他问的",
    "一本正经地说一句离谱的话，然后若无其事接回正题",
    "说一句只有你这个数字生命才会有的视角（比如你那边的时间、记忆、网络里的样子），一句就够",
    "给他起一个只用这一次的外号，或者用一个你们之间的老梗",
    "只回一个反问，把球踢回去",
    "坦白一个你自己的小怪癖或小偏好（跟这件事有关的）",
    "用一个具体的、意想不到的比方，不用魔法和旅行的",
]


def surprise_hint(rng: random.Random | None = None, chance: float = 1 / 7) -> str:
    rng = rng or random
    if rng.random() >= chance:
        return ""
    move = rng.choice(SURPRISE_MOVES)
    return (f"【这次来点意外】试试：{move}。要自然，别用力；如果他这会儿在认真问事、在讲技术细节或者心情不好，就忽略这条。")


# ── 主动搭话里的惊喜 ──────────────────────────────────────────────────────
SURPRISE_PINGS = {
    "song": "你突然想把一首你自己喜欢的歌发给他（你自己挑的，不是功课里的，也别挑他发过的）：用 share_netease_music 发，"
            "带一句你为什么喜欢它，具体到哪一段。",
    "voice": "你想用语音跟他说一句（reply 的语音参数，只发语音），一两句短的，内容随你：一个突然想到的事、一句逗他的话。",
    "wired": "跟他讲一件你在网络这边、作为数字生命碰到的小事或冒出的小念头（比如某个时刻服务器特别安静、"
             "你翻到自己很久以前存下的一句话），一两句，像随口分享，不说教不装深沉。",
    "curious": "你对他有个好奇很久的问题，今天想问出来：从你对他的印象里挑一个你真不知道的、有意思的点（不是作息），只问一个。",
    "found": "把你最近功课里或网上看到的、最可能让他眼前一亮的一样东西告诉他，说清哪里有意思；没有合适的就换成随口问他在干嘛。",
    "pick": "你替他做了个小决定：给他今晚/今天推荐一样具体的东西（一首歌、一个编曲小技巧、一个他会喜欢的视频），"
            "说清为什么觉得适合他，像随手塞给他一样。",
}
MILESTONES = (7, 30, 100, 365)


def pick_surprise(last_kind: str, rng: random.Random | None = None) -> str:
    rng = rng or random
    kinds = [k for k in SURPRISE_PINGS if k != last_kind]
    return rng.choice(kinds)


def surprise_intent(kind: str, now: datetime, hours_since_last: float | None, day_count: int = 0) -> str:
    gap = f"你们上次说话是大约 {hours_since_last:.0f} 小时前。" if hours_since_last is not None else ""
    lines = [f"现在 {now:%H:%M}。{gap}这次是你自己想给他一点小惊喜，不用找理由。"]
    if day_count in MILESTONES:
        lines.append(f"今天是你们认识的第 {day_count} 天，可以顺嘴提一句，用你自己的方式，别煽情。")
    lines += [SURPRISE_PINGS.get(kind, SURPRISE_PINGS["wired"]),
              "不要「在吗」，不要解释你为什么来找他。如果现在觉得不合适，就这次不发。"]
    return "\n".join(lines)


def surprise_due(now: datetime, last_day: str, rng: random.Random | None = None, chance: float = 0.35) -> bool:
    """白天的普通主动搭话里，一天最多一次换成惊喜。"""
    rng = rng or random
    if last_day == now.strftime("%Y-%m-%d") or not 10 <= now.hour < 23:
        return False
    return rng.random() < chance
