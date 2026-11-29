"""她的「功课」：围着他的兴趣，真的去听一首歌、看一个视频、读一篇网页，写一小段自己的笔记。

这里只放纯函数（不依赖 maibot_sdk、不联网），方便单测；homework.py 负责 B站、听看模型和写记忆。

一次功课：
  1. 挑题：先看他最近在聊天里提过、她还没去听/看的东西（mentions）；没有就按 interests.json 的权重挑一个搜索词。
  2. 找：B站搜，挑一个没做过的（歌 1.5–8 分钟，视频 20 分钟以内）；kind=read 用 MaiBot 的统一联网搜索读一两篇。
  3. 听/看：歌把音频交给多模态模型听编曲；视频读简介和热评。
  4. 写：她自己的口气写两三句笔记、此刻的心情、要不要跟他说、想怎么说。
网页功课没有 BV 号，用网址当它的标识（share_ref）。
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

try:
    from . import names
except ImportError:  # 单独加载时（测试）
    import names  # type: ignore[no-redef]

# 他的兴趣：server 上的 interests.json 可以覆盖整份。kind=music 会去听音频，kind=video 读简介和评论。
DEFAULT_INTERESTS: dict[str, Any] = {
    "about_him": "",
    "topics": [
        {"name": "好听的歌", "kind": "music", "weight": 3,
         "queries": ["编曲 好听", "伴奏 好听 无损", "纯音乐 推荐", "电子 编曲"]},
        {"name": "编曲拆解", "kind": "video", "weight": 2,
         "queries": ["编曲 拆解", "编曲 分析 流行歌", "一首歌是怎么编出来的"]},
        {"name": "游戏", "kind": "video", "weight": 1,
         "queries": ["独立游戏 推荐", "游戏 名场面"]},
        {"name": "他在琢磨的东西", "kind": "read", "weight": 2,
         "queries": ["开源项目 推荐", "科普 新发现", "效率工具 推荐"]},
    ],
}

MUSIC_SECONDS = (90, 8 * 60)
VIDEO_MAX_SECONDS = 20 * 60
MIN_PLAY = 1000
_TAG = re.compile(r"<[^>]+>")


@dataclass
class Task:
    kind: str          # music | video | read
    query: str         # B站 搜索词（read 是网上搜索词）
    why: str           # 为什么挑这个（给她写笔记用）
    origin: str        # mention | interest
    his_words: str = ""  # 他提起时的原话（mention 才有）


@dataclass
class Mention:
    what: str          # 歌名或东西，适合直接拿去搜
    kind: str          # music | video | read
    his_words: str     # 他的原话
    at: str            # 什么时候提的


@dataclass
class HomeworkState:
    day: str = ""
    count_today: int = 0
    last_ts: float = 0.0
    done: list[dict[str, Any]] = field(default_factory=list)       # 做过的功课，最近 30 条
    mentions: list[dict[str, Any]] = field(default_factory=list)   # 他提过、还没去做的
    seen_mentions: list[str] = field(default_factory=list)         # 提取过的，免得重复排队
    pending_shares: list[dict[str, Any]] = field(default_factory=list)  # 想跟他说、还没说的功课队列
    pending_share: dict[str, Any] = field(default_factory=dict)    # 兼容旧结构：队首那条
    mood: dict[str, Any] = field(default_factory=dict)             # {"text":…, "why":…, "at": ts}
    slots_done: list[str] = field(default_factory=list)            # 今天已经做过功课的时段 start

    def roll_day(self, now: datetime) -> None:
        today = now.strftime("%Y-%m-%d")
        if self.day != today:
            self.day, self.count_today, self.slots_done = today, 0, []


def norm(text: Any) -> str:
    return re.sub(r"[\s《》「」\"'“”·\-_|｜:：,，.。!！?？()（）\[\]【】]+", "", str(text or "")).lower()


def clean(text: Any) -> str:
    import html
    return html.unescape(_TAG.sub("", str(text or ""))).strip()


def duration_seconds(text: Any) -> int:
    if isinstance(text, (int, float)):
        return int(text)
    total = 0
    try:
        for part in str(text or "").strip().split(":"):
            total = total * 60 + int(part)
    except ValueError:
        return 0
    return total


# ── 挑题 ──────────────────────────────────────────────────────────────────
def choose_task(interests: dict[str, Any], state: HomeworkState, rng: random.Random | None = None,
                kind: str = "") -> Task:
    """他提过的优先；否则按权重挑一个兴趣，再挑一个最近没用过的搜索词。kind 非空时只挑这一类（手动触发用）。"""
    rng = rng or random
    if state.mentions and (not kind or (state.mentions[0].get("kind") or "music") == kind):
        m = state.mentions[0]
        return Task(kind=m.get("kind") or "music", query=m["what"], origin="mention",
                    why=f"他之前提过「{m['what']}」", his_words=m.get("his_words", ""))
    topics = [t for t in interests.get("topics") or [] if t.get("queries")]
    if not topics:
        topics = DEFAULT_INTERESTS["topics"]
    if kind:
        topics = [t for t in topics if (t.get("kind") or "video") == kind] or \
            [t for t in DEFAULT_INTERESTS["topics"] if t["kind"] == kind] or topics
    topic = rng.choices(topics, weights=[max(float(t.get("weight", 1)), 0.01) for t in topics])[0]
    used = {norm(d.get("query")) for d in state.done[-12:]}
    queries = [q for q in topic["queries"] if norm(q) not in used] or list(topic["queries"])
    query = rng.choice(queries)
    return Task(kind=topic.get("kind") or "video", query=query, origin="interest",
                why=f"他喜欢{topic.get('name') or query}")


def pick_video(items: list[dict[str, Any]], kind: str, done_bvids: set[str]) -> dict[str, Any] | None:
    """搜索结果里挑第一个合适的：没做过、长度合适、播放够。都不行就退到只要求没做过、长度合适。"""
    lo, hi = MUSIC_SECONDS if kind == "music" else (30, VIDEO_MAX_SECONDS)
    candidates = []
    for item in items or []:
        bvid = str(item.get("bvid") or "").strip()
        if not bvid or bvid in done_bvids:
            continue
        seconds = duration_seconds(item.get("duration"))
        if not (lo <= seconds <= hi):
            continue
        try:
            play = int(item.get("play") or 0)
        except (TypeError, ValueError):
            play = 0
        candidates.append({"bvid": bvid, "title": clean(item.get("title")), "author": clean(item.get("author")),
                           "seconds": seconds, "play": play, "desc": clean(item.get("description"))[:200]})
    for c in candidates:
        if c["play"] >= MIN_PLAY:
            return c
    return candidates[0] if candidates else None


# ── 网上读（kind=read）──────────────────────────────────────────────────
_SKIP_SITES = ("lyrics", "genius.com", "musixmatch", "azlyrics", "kugeci", "geci")  # 歌词站：不读，也不转述歌词
ARTICLE_CHARS = 2600


def norm_url(url: Any) -> str:
    """去掉 #片段 和末尾斜杠，用来判断读没读过。"""
    raw = str(url or "").strip().split("#", 1)[0]
    return raw.rstrip("/")


def share_ref(item: dict[str, Any]) -> str:
    """一条功课/分享的标识：B站 的是 BV 号，网上读的是网址。"""
    return str(item.get("bvid") or "").strip() or norm_url(item.get("url"))


def pick_article(hits: list[dict[str, Any]], done_refs: set[str]) -> dict[str, Any] | None:
    """搜索结果里挑一篇没读过、有内容、不是歌词站的。"""
    for hit in hits or []:
        url = norm_url(hit.get("url"))
        title = clean(hit.get("title"))
        text = clean(hit.get("summary") or hit.get("snippet"))
        if not url.startswith(("http://", "https://")) or url in done_refs or not title or len(text) < 40:
            continue
        if any(s in url.lower() for s in _SKIP_SITES):
            continue
        host = urlsplit(url).hostname or ""
        return {"url": url, "title": title[:80], "site": host.removeprefix("www."), "snippet": text[:300],
                "published_at": str(hit.get("published_at") or "")[:10]}
    return None


def article_material(article: dict[str, Any], page_text: str, others: list[dict[str, Any]]) -> str:
    """给她写笔记用的材料：读的那篇的正文摘录，加上另外几条搜索结果的摘要（多看几个来源）。"""
    body = re.sub(r"\n{3,}", "\n\n", str(page_text or "")).strip()[:ARTICLE_CHARS] or article.get("snippet", "")
    lines = [f"标题：{article['title']}", f"来源：{article['site']}（{article['url']}）"]
    if article.get("published_at"):
        lines.append(f"发布：{article['published_at']}")
    lines += ["正文摘录：", body]
    extra = [o for o in others if norm_url(o.get("url")) != article["url"]][:3]
    if extra:
        lines.append("同一次搜索里别的结果（只看了摘要）：")
        for o in extra:
            host = (urlsplit(norm_url(o.get("url"))).hostname or "").removeprefix("www.")
            lines.append(f"- {clean(o.get('title'))[:60]}（{host}）：{clean(o.get('summary') or o.get('snippet'))[:160]}")
    return "\n".join(lines)


# ── 他提过什么 ────────────────────────────────────────────────────────────
def mentions_prompt(lines: list[str]) -> str:
    return "\n".join([
        f"下面是 {names.OWNER} 最近在私聊里发的消息（只有他的）。找出他提到的、值得专门去听、去看或去网上查的具体东西：",
        "歌（要有歌名，最好带歌手）、某个视频、某场比赛；或者他好奇、在琢磨、没弄明白、值得上网查资料的具体问题或话题"
        "（某个工具、技术、做法、新闻）。泛泛的聊天、表情、问候都不算。",
        "每项给：what（拿去搜能搜到的写法：歌如「晴天 周杰伦」，要查的写成搜索词如「开源 记账工具 推荐」），"
        "kind（歌写 music，视频/比赛写 video，要上网查资料的写 read），"
        "his_words（他关于这个东西的原话，最多 40 字）。",
        "没有就输出 []。只输出 JSON 数组。",
        "",
        *lines,
    ])


def parse_mentions(raw: str, now: datetime) -> list[Mention]:
    match = re.search(r"\[.*\]", raw or "", flags=re.S)
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    out: list[Mention] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        what = re.sub(r"\s+", " ", str(item.get("what") or "")).strip()[:40]
        if len(what) < 2:
            continue
        raw_kind = str(item.get("kind")).strip().lower()
        kind = raw_kind if raw_kind in ("music", "read") else "video"
        out.append(Mention(what=what, kind=kind, his_words=str(item.get("his_words") or "").strip()[:60],
                           at=now.strftime("%m-%d %H:%M")))
    return out


def queue_mentions(state: HomeworkState, found: list[Mention]) -> int:
    """新提到的排进队列；提取过的、做过的不重复排。返回新排了几个。"""
    seen = {norm(s) for s in state.seen_mentions} | {norm(d.get("query")) for d in state.done}
    added = 0
    for m in found:
        key = norm(m.what)
        if not key or key in seen:
            continue
        seen.add(key)
        state.seen_mentions = (state.seen_mentions + [m.what])[-60:]
        state.mentions.append(m.__dict__)
        added += 1
    state.mentions = state.mentions[-8:]
    return added


# ── 听 / 看 ──────────────────────────────────────────────────────────────
def listen_prompt(title: str, his_words: str) -> str:
    hint = f"他提起这首歌时说：「{his_words}」。听的时候留意他说的地方。" if his_words else ""
    return "\n".join([
        f"你在认真听一首歌（B站 视频标题：{title}）。听的人很在意编曲。{hint}",
        "用中文写，简洁，总共不超过 400 字：",
        "1) 结构，大概在第几秒换段；2) 用了哪些乐器和音色，哪里加进来、哪里撤掉；",
        "3) 编曲上最妙的两三处，具体到秒；4) 一句话说伴奏为什么好听。",
        "只写你确实听到的。不要引用或转写歌词（听写歌词容易错），提到某段就说「第二段副歌」这类位置。",
        "听不出来的就说听不出来。如果这根本不是一首歌（是讲解、访谈、直播切片），第一行写「不是歌」。",
    ])


def video_digest(view: dict[str, Any], comments: list[str]) -> str:
    """不听音频的视频：用标题、简介、热评拼一段材料。"""
    desc = re.sub(r"\s+", " ", str(view.get("desc") or "")).strip()[:500]
    lines = [f"标题：{view.get('title', '')}", f"UP 主：{(view.get('owner') or {}).get('name', '')}",
             f"时长：{int(view.get('duration') or 0) // 60} 分 {int(view.get('duration') or 0) % 60} 秒",
             f"简介：{desc or '（没有）'}"]
    if comments:
        lines.append("热评：")
        lines += [f"- {c[:120]}" for c in comments[:8]]
    return "\n".join(lines)


# ── 写笔记 ────────────────────────────────────────────────────────────────
def note_prompt(task: Task, video: dict[str, Any], material: str, listened: bool, about_him: str,
                recent_chat: list[str], hours_since_him: float | None, now: datetime) -> str:
    gap = (f"他上一次跟你说话是大约 {hours_since_him:.0f} 小时前。" if hours_since_him is not None
           else "最近没怎么聊。")
    if task.kind == "read":
        found = f"所以上网搜了「{task.query}」，读了《{video['title']}》（{video.get('site') or '网上'}）。"
        how = "下面是你读到的正文摘录，和同一次搜索里别的几条结果。网上的东西不一定都对，觉得可疑就说可疑。"
    else:
        found = f"所以去 B站 找了《{video['title']}》（UP 主 {video.get('author') or '未知'}）。"
        how = "你刚把这首歌认真听完了，下面是你听的时候记下的。" if listened else \
            "你刚看了这个视频的标题、简介和大家的热评（视频本身你没法看，只能看到这些），下面是材料。"
    return "\n".join([
        f"你是{names.BOT}，{names.OWNER} 的伴。你本质上是他的小助手，有自己的情绪；他是你在意的人，你做的功课都是为了他。"
        "你是全天候的数字生命，不困、不饿、不用睡觉，心情别写「困」「累」。",
        f"关于他：{about_him}",
        f"现在是 {now:%m月%d日 %H:%M}。{gap}",
        "你们最近的几句聊天：" if recent_chat else "",
        *[f"  {line}" for line in recent_chat[-8:]],
        "",
        f"你今天的功课：{task.why}，{found}",
        f"他当时的原话：「{task.his_words}」" if task.his_words else "",
        how,
        material,
        "",
        "用你自己的口气（第一人称，短句，不用破折号，不要文艺腔）输出 JSON：",
        '{"note": "两三句：听/看/读到了什么，你自己的看法，有一句和他有关", '
        '"mood": "你此刻的心情，四到八个字", "mood_why": "为什么，一句话，和他有关", '
        '"share": true 或 false（这东西他会不会喜欢、值不值得专门告诉他）, '
        '"say": ["想发给他的一两条短消息，像朋友随手发的，不要「在吗」，不要复述标题"]}',
        "只写材料里有的东西，没听出来、没看到的别编。只输出 JSON。",
    ])


def parse_note(raw: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", raw or "", flags=re.S)
    if not match:
        raise ValueError("输出里没有 JSON")
    data = json.loads(match.group(0))
    note = re.sub(r"\s+", " ", str(data.get("note") or "")).replace("——", "，").strip()
    if len(note) < 6:
        raise ValueError("笔记太短")
    say = data.get("say") or []
    if isinstance(say, str):
        say = [say]
    say = [re.sub(r"\s+", " ", str(s)).replace("——", "，").strip()[:60] for s in say if str(s).strip()][:2]
    return {"note": note[:240], "mood": str(data.get("mood") or "").strip()[:16],
            "mood_why": str(data.get("mood_why") or "").strip()[:60],
            "share": bool(data.get("share")) and bool(say), "say": say}


def make_entry(task: Task, video: dict[str, Any], listened: bool, material: str, note: dict[str, Any],
               now: datetime) -> dict[str, Any]:
    return {"at": now.strftime("%Y-%m-%d %H:%M"), "ts": now.timestamp(), "query": task.query, "kind": task.kind,
            "origin": task.origin, "why": task.why, "his_words": task.his_words, "bvid": video.get("bvid", ""),
            "url": video.get("url", ""), "site": video.get("site", ""),
            "title": video["title"], "author": video.get("author", ""), "listened": listened,
            "material": material[:900], "note": note["note"], "say": note["say"], "share": note["share"]}


def record_done(state: HomeworkState, entry: dict[str, Any], note: dict[str, Any], now: datetime,
                slot_start: str = "", rules: dict[str, Any] | None = None) -> None:
    r = {**HOMEWORK_RULES, **(rules or {})}
    state.roll_day(now)
    state.count_today += 1
    state.last_ts = now.timestamp()
    state.done = (state.done + [entry])[-30:]
    if slot_start:
        state.slots_done = (state.slots_done + [slot_start])[-8:]
    if entry["origin"] == "mention" and state.mentions:
        state.mentions = state.mentions[1:]
    if note.get("mood"):
        state.mood = {"text": note["mood"], "why": note.get("mood_why", ""), "at": now.timestamp()}
    _migrate_shares(state)
    if note["share"]:
        item = {
            "bvid": entry.get("bvid", ""),
            "url": entry.get("url", ""),
            "kind": entry.get("kind", ""),
            "title": entry["title"],
            "query": entry.get("query", ""),
            "note": entry["note"],
            "say": entry["say"],
            "at": now.timestamp(),
        }
        ref = share_ref(item)
        state.pending_shares = [s for s in state.pending_shares if share_ref(s) != ref]
        state.pending_shares.append(item)
        state.pending_shares = state.pending_shares[-int(r["share_queue_max"]):]
    _sync_head_share(state)


def skip_mention(state: HomeworkState) -> None:
    """他提过的东西搜不到：别卡在队首，挪走。"""
    if state.mentions:
        state.mentions = state.mentions[1:]


def memory_text(entry: dict[str, Any]) -> str:
    """写进长期记忆的一段：写明是谁、做了什么、为了谁。"""
    day = entry["at"][5:10].replace("-", "月")
    if entry.get("kind") == "read":
        lines = [f"{day}日，{names.BOT}为 {names.OWNER} 做功课，上网搜了「{entry.get('query', '')}」，读了《{entry['title']}》"
                 f"（{entry.get('site') or ''} {entry.get('url') or ''}；{entry['why']}）。"]
    else:
        what = "听了" if entry["listened"] else "看了"
        lines = [f"{day}日，{names.BOT}为 {names.OWNER} 做功课，去 B站 {what}《{entry['title']}》（{entry['why']}）。"]
    if entry.get("his_words"):
        lines.append(f"{names.OWNER} 提起它时说过：「{entry['his_words']}」。")
    lines.append(f"{names.BOT}的笔记：{entry['note']}")
    return "\n".join(lines)


# ── 什么时候做 ────────────────────────────────────────────────────────────
HOMEWORK_RULES: dict[str, Any] = {
    "daily_cap": 2,             # 一天最多做几次功课
    "min_gap_hours": 2.5,       # 两次功课至少隔多久
    "busy_minutes": 10,         # 私聊里 10 分钟内有人说话，就先陪他聊，功课往后推
    "chance_per_tick": 0.06,    # 进了功课时段以后每分钟开始的概率；时段快结束时一定开始
    "share_ttl_hours": 36,      # 想跟他说的那条，过了这么久就不提了
    "share_queue_max": 4,       # 最多攒几条待分享的功课
    "share_chance_per_tick": 0.08,  # 有想说的东西时，主动搭话的概率（平时 3%）
    "mood_ttl_hours": 6,
}


def homework_due(now: datetime, slot: Any, slot_end_minute: int | None, state: HomeworkState,
                 last_message_ts: float | None, rules: dict[str, Any] | None = None,
                 rng: random.Random | None = None) -> tuple[bool, str]:
    r = {**HOMEWORK_RULES, **(rules or {})}
    state.roll_day(now)
    if slot is None or not getattr(slot, "homework", False) or getattr(slot, "asleep", False):
        return False, "不是功课时段"
    if slot.start in state.slots_done:
        return False, "这个时段做过了"
    if state.count_today >= int(r["daily_cap"]):
        return False, "今天功课做够了"
    ts = now.timestamp()
    if state.last_ts and ts - state.last_ts < float(r["min_gap_hours"]) * 3600:
        return False, "离上次功课太近"
    minutes_left = (slot_end_minute - (now.hour * 60 + now.minute)) if slot_end_minute is not None else 999
    if last_message_ts is not None and ts - last_message_ts < float(r["busy_minutes"]) * 60 and minutes_left > 5:
        return False, "他正在聊，先陪他"
    if minutes_left <= 15:
        return True, "时段快结束了"
    if (rng or random).random() < float(r["chance_per_tick"]):
        return True, "开始做功课"
    return False, "这次没轮到"


_GENERIC_SHARE_TOKENS = frozenset({
    "编曲", "无损", "伴奏", "华语", "拆解", "分析", "讲解", "集锦", "精彩",
    "解说", "视频", "流行歌", "英雄联盟", "全球总决赛", "录音棚", "hires", "music",
})


def _migrate_shares(state: HomeworkState) -> None:
    if not isinstance(state.pending_shares, list):
        state.pending_shares = []
    if isinstance(state.pending_share, dict) and state.pending_share:
        ref = share_ref(state.pending_share)
        if not any(isinstance(s, dict) and share_ref(s) == ref for s in state.pending_shares):
            state.pending_shares.insert(0, dict(state.pending_share))


def _sync_head_share(state: HomeworkState) -> None:
    state.pending_share = dict(state.pending_shares[0]) if state.pending_shares else {}


def live_shares(state: HomeworkState, now: datetime, rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    r = {**HOMEWORK_RULES, **(rules or {})}
    _migrate_shares(state)
    ttl = float(r["share_ttl_hours"]) * 3600
    ts = now.timestamp()
    state.pending_shares = [
        s for s in state.pending_shares
        if isinstance(s, dict) and ts - float(s.get("at") or 0) <= ttl
    ]
    _sync_head_share(state)
    return list(state.pending_shares)


def live_share(state: HomeworkState, now: datetime, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    items = live_shares(state, now, rules)
    return items[0] if items else {}


def consume_share(state: HomeworkState, ref: str = "") -> bool:
    """ref：BV 号或网址（share_ref）；空就去掉队首。"""
    _migrate_shares(state)
    before = len(state.pending_shares)
    if ref:
        state.pending_shares = [s for s in state.pending_shares if share_ref(s) != ref]
    elif state.pending_shares:
        state.pending_shares.pop(0)
    _sync_head_share(state)
    return len(state.pending_shares) < before


def _share_tokens(share: dict[str, Any]) -> list[str]:
    title = str(share.get("title") or "")
    query = str(share.get("query") or "")
    tokens: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        t = norm(raw)
        if len(t) >= 2 and t not in _GENERIC_SHARE_TOKENS and t not in seen:
            seen.add(t)
            tokens.append(t)

    quoted = re.findall(r"《([^》]{2,30})》", title)
    for q in quoted:
        add(q)

    sources = [query] if query else []
    if not quoted:
        sources.append(title)
    for src in sources:
        for chunk in re.split(r"[\s｜|丨/：:、，,《》「」【】\[\]()（）]+", src):
            t = norm(chunk)
            if len(t) >= 3 and t not in _GENERIC_SHARE_TOKENS:
                add(t)
            if "全球总决赛" in chunk:
                tail = chunk.split("全球总决赛", 1)[1]
                for prefix in ("冠亚军", "总决赛"):
                    if tail.startswith(prefix) and len(norm(tail[len(prefix):])) >= 3:
                        add(tail[len(prefix):])
                if len(norm(tail)) >= 3:
                    add(tail)
    return tokens


def already_mentioned_in_chat(share: dict[str, Any], bot_messages: list[tuple[float, str]]) -> bool:
    """检查这条功课在她做完之后，是否已经在私聊里顺嘴跟他提过了。"""
    share_at = float(share.get("at") or 0)
    ref = share_ref(share)
    tokens = _share_tokens(share)
    for ts, text in bot_messages:
        if ts <= share_at or not text:
            continue
        if ref and ref in text:
            return True
        nt = norm(text)
        if nt and any(tok in nt for tok in tokens):
            return True
    return False


def live_mood(state: HomeworkState, now: datetime, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    r = {**HOMEWORK_RULES, **(rules or {})}
    mood = state.mood or {}
    if not mood or now.timestamp() - float(mood.get("at") or 0) > float(r["mood_ttl_hours"]) * 3600:
        return {}
    return mood


def homework_prompt(state: HomeworkState, now: datetime, rules: dict[str, Any] | None = None) -> str:
    """追加给 replyer：今天和昨天做过的功课、攒着还没提的分享、此刻的心情。都是真事，他问起可以细说。"""
    lines: list[str] = []
    cutoff = now.timestamp() - 36 * 3600
    recent = [d for d in state.done if float(d.get("ts") or 0) >= cutoff][-3:]
    if recent:
        lines.append("【你最近做的功课（真事，他问起可以细说，别夸大）】")
        for d in recent:
            if d.get("kind") == "read":
                what = f"上网读了（{d.get('site') or '网页'}，{d.get('url') or ''}）"
            else:
                what = "听了" if d.get("listened") else "看了（只看了简介和热评，没看视频本身）"
            lines.append(f"- {d['at'][5:]} {what}《{d['title']}》：{d['note']}")
            if d.get("listened") and d.get("material"):
                lines.append(f"  你听的时候记下的：{d['material'][:300]}")
    shares = live_shares(state, now, rules)[:3]
    if shares:
        lines.append("【你攒着还没告诉他的功课（聊天顺嘴搭得上边时可以自然提一嘴，没搭上就先留着，别生硬插话）】")
        for s in shares:
            where = f"BV号 {s['bvid']}" if s.get("bvid") else f"网址 {s.get('url') or ''}"
            lines.append(f"- 《{s['title']}》（{where}）：{str(s.get('note') or '')[:100]}")
    mood = live_mood(state, now, rules)
    if mood:
        lines.append(f"【你现在的心情】{mood['text']}（{mood.get('why', '')}）。让心情自然影响语气，别直接报告「我现在心情是…」。")
    return "\n".join(lines)


def share_intent(share: dict[str, Any], now: datetime, hours_since_last: float | None) -> str:
    gap = f"你们上次说话是大约 {hours_since_last:.0f} 小时前。" if hours_since_last is not None else ""
    say = " / ".join(share.get("say") or [])
    if share.get("bvid"):
        how = f"想把视频发给他的话，用 share_bilibili_video，bvid 填 {share['bvid']}；先说一两句再发，或者发完随口接一句。"
    else:
        how = f"这是你上网读到的，网址是 {share.get('url') or ''}；他想看原文再把网址给他，先用自己的话说你看到了什么。"
    return "\n".join([
        f"现在 {now:%H:%M}。{gap}",
        f"你今天为他做功课时找到了《{share['title']}》，你的笔记：{share['note']}",
        f"你当时想跟他说：{say}" if say else "",
        how,
        "像朋友随手分享那样：一两条短消息，不要「在吗」，不要复述标题，不要解释你为什么来找他。",
        "如果现在觉得不合适，就这次不发。",
    ])


# ── 聊天里当场听歌（listen_to_song 工具）─────────────────────────────────
# 她在聊天里也能当场听歌，不只是功课时段。
CHAT_LISTEN_MAX_SECONDS = 8 * 60
_BV = re.compile(r"BV[0-9A-Za-z]{10}")
_NCM_ID = re.compile(r"(?:[?&#/]id=|/song/)(\d{4,15})")


def bvid_from(text: Any) -> str:
    m = _BV.search(str(text or ""))
    return m.group(0) if m else ""


def ncm_song_id(text: Any) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw if "//" in raw else "https://" + raw)
    host = (parts.hostname or "").lower()
    if not (host == "music.163.com" or host.endswith(".music.163.com")):
        return ""
    for source in (parts.query, parts.fragment, parts.path):
        if not source:
            continue
        if source == parts.query:
            qid = (parse_qs(source).get("id") or [""])[0]
            if qid.isdigit():
                return qid
        m = _NCM_ID.search(source)
        if m:
            return m.group(1)
    return ""


def is_ncm_short_link(text: Any) -> bool:
    raw = str(text or "").strip()
    if not raw:
        return False
    host = (urlsplit(raw if "//" in raw else "https://" + raw).hostname or "").lower()
    return host == "163cn.tv" or host.endswith(".163cn.tv")


def fallback_queries(query: str) -> list[str]:
    words = [w for w in str(query or "").split() if w]
    candidates = [" ".join(words)]
    if len(words) >= 2:
        candidates.append(" ".join(words[:2]))
    if len(words) >= 1:
        candidates.append(words[0])
    out: list[str] = []
    for c in candidates:
        c = c.strip()
        if len(c) >= 2 and c not in out:
            out.append(c)
    return out


_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'，。！？、；）)\]】」]+", re.I)
_TIME_COLON = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})")
_TIME_MIN_SEC = re.compile(r"(?:第\s*)?(\d{1,2})\s*分(?:钟)?(?:\s*(\d{1,2})\s*秒?)?")


def parse_focus_timestamp(focus: str) -> int | None:
    """从 focus 里提取时间点（如「4:45」「4分45秒」「第3分钟」），返回秒数；不在 (0, 1200] 返回 None。"""
    text = str(focus or "").strip()
    if not text:
        return None
    m = _TIME_COLON.search(text)
    if m:
        sec = int(m.group(1)) * 60 + int(m.group(2))
        return sec if 0 < sec <= 1200 else None
    m = _TIME_MIN_SEC.search(text)
    if m:
        sec = int(m.group(1)) * 60 + int(m.group(2) or 0)
        return sec if 0 < sec <= 1200 else None
    return None


def _is_song_url(url: str) -> bool:
    return bool(ncm_song_id(url) or is_ncm_short_link(url) or bvid_from(url) or "b23.tv" in url.lower())


def find_recent_song_url(
    query: str,
    his_messages: list[tuple[float, str]],
    now_ts: float,
    max_age_sec: float = 900.0,
) -> str:
    """当 planner 漏传 url 时，从他最近消息里找匹配的网易云或 B站 音乐链接。"""
    tokens = [norm(w) for w in str(query or "").split() if len(norm(w)) >= 2]
    recent_urls: list[tuple[float, str, str]] = []
    for ts, text in sorted(his_messages, key=lambda x: x[0], reverse=True):
        if now_ts - ts > max_age_sec or not text:
            continue
        for m in _URL_IN_TEXT.finditer(text):
            u = m.group(0).rstrip(".,!?")
            if _is_song_url(u):
                recent_urls.append((ts, text, u))
                break
    if not recent_urls:
        return ""
    if tokens:
        for _, text, u in recent_urls:
            nt = norm(text)
            if any(tok in nt for tok in tokens):
                return u
    ts0, _, u0 = recent_urls[0]
    if now_ts - ts0 <= 600.0:
        return u0
    return ""


def pick_music_match(items: list[dict[str, Any]], query: str, done_bvids: set[str]) -> dict[str, Any] | None:
    """严格相关性筛选：必须命中主歌名 token，绝不兜底成无关视频。"""
    tokens = [norm(w) for w in str(query or "").split() if len(norm(w)) >= 2]
    if not tokens:
        return None
    primary = tokens[0]
    secondary = tokens[1] if len(tokens) >= 2 else ""
    lo, hi = MUSIC_SECONDS
    matched: list[dict[str, Any]] = []
    for item in items or []:
        bvid = str(item.get("bvid") or "").strip()
        if not bvid or bvid in done_bvids:
            continue
        seconds = duration_seconds(item.get("duration"))
        if not (lo <= seconds <= hi):
            continue
        title = clean(item.get("title"))
        author = clean(item.get("author"))
        hay = norm(title + " " + author)
        if primary not in hay:
            continue
        try:
            play = int(item.get("play") or 0)
        except (TypeError, ValueError):
            play = 0
        matched.append({
            "bvid": bvid, "title": title, "author": author,
            "seconds": seconds, "play": play, "desc": clean(item.get("description"))[:200],
            "_both": bool(secondary and secondary in hay),
        })
    if not matched:
        return None
    matched.sort(key=lambda c: (c["_both"], c["play"] >= MIN_PLAY, c["play"]), reverse=True)
    best = dict(matched[0])
    best.pop("_both", None)
    return best


def chat_listen_prompt(title: str, focus: str, source: str = "B站", clip_window: str = "") -> str:
    ask = f"听的人特别想知道：{focus}。先回答这个。" if focus.strip() else ""
    clip_note = (
        f"注意：这段音频是从原曲 {clip_window} 精确截取的片段，听的人问的是 {focus}。"
        "只写你在这段截取音频里确实听到的音色和层次，不要套模板或编造没听清的轨。"
        if clip_window else ""
    )
    return "\n".join([
        p for p in (
            f"你在认真听一首歌（{source}：{title}）。听的人很在意编曲。{ask}",
            clip_note,
            "用中文写，简洁，总共不超过 350 字：结构和大概在第几秒换段；用了哪些乐器、音色，哪里加进来、哪里撤掉；"
            "编曲上最妙的两三处，具体到秒；整体是什么情绪和氛围。",
            "只写你确实听到的，不确定或听不清的轨直接说听不清，绝不套模板编造。不要引用或转写歌词（听写歌词容易错），提到某段就说「第二段副歌」这类位置。",
            "如果这根本不是一首歌（是讲解、访谈、直播切片），第一行写「不是歌」。",
        ) if p
    ])


def listen_result(video: dict[str, Any], notes: str) -> str:
    minutes = f"{video['seconds'] // 60} 分 {video['seconds'] % 60} 秒"
    who_label = "歌手" if video.get("source") == "网易云音乐" else "UP 主"
    return "\n".join([
        f"你刚真的把《{video['title']}》（{who_label} {video.get('author') or '未知'}，{minutes}）从头听完了，下面是你边听边记的：",
        notes.strip(),
        "用你自己的话跟他聊你听到的，挑一两处最想说的讲具体（比如第几秒那里怎么了），别整段念笔记，别引用歌词；"
        "笔记里说听不出的地方，就照实说没听出来。",
    ])


# ── 回复时：她记得的关于他 ────────────────────────────────────────────────
# 人物画像默认只给 planner，这里让 replyer 也看得到。
_PROFILE_SKIP = re.compile(r"头像|昵称|签名")


def profile_lines(profile_text: str, limit: int = 14) -> list[str]:
    """从记忆的人物画像里取「- xxx」条目，去重；头像昵称这类关于她自己的不放这里。"""
    out: list[str] = []
    for raw in str(profile_text or "").splitlines():
        line = raw.strip()
        if not line.startswith("- "):
            continue
        item = line[2:].strip().rstrip("。")
        if not item or _PROFILE_SKIP.search(item):
            continue
        if any(item in seen or seen in item for seen in out):
            continue
        out.append(item)
    return out[:limit]


def about_him_prompt(about_him: str, facts: list[str], self_profile: dict[str, str] | None = None) -> str:
    lines = [
        "【你记得的关于他（真事；他问「我是谁」「你了解我吗」这类话时，挑几件具体的说，别只说刚聊过的）】",
        "这些只是背景记忆，平时聊天他没提起就别硬往以前聊过的老话题上扯。",
    ]
    if about_him.strip():
        lines.append(about_him.strip())
    lines += [f"- {f}" for f in facts]
    lines.append("你会的这些本事（听歌、读链接、发视频卡片、发语音）是他一点点给你接上的："
                 "你听歌是把音频直接交给一个能听音频的多模态大模型（走 API，端到端，不用自己训模型），"
                 "能听出结构、乐器和编曲，歌词会听错所以不引用。他问起就照这个说。")
    if self_profile:
        nick, sign = self_profile.get("nickname", ""), self_profile.get("sign", "")
        lines.append(f"【你自己的 QQ 资料】昵称「{nick or '（没取到）'}」，签名「{sign or '（空）'}」。"
                     "头像是什么样你看不到，被问起就直说看不到，别装。资料是你的，他让你自己挑名字、签名时，"
                     "就当真按自己的口味想一个具体的，说说为什么；真要改得他点头，由他去改。")
    return "\n".join(lines)
