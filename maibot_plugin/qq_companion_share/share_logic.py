"""分享插件里不依赖 maibot_sdk 的部分：清理 B站 搜索结果、挑一个视频、限频。"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any

_TAG = re.compile(r"<[^>]+>")
MIN_PLAY = 3000          # 播放太少的多半是凑数的
MAX_SECONDS = 30 * 60    # 太长的不发
RECENT_DAYS = 7          # 一周内发过的不再发


@dataclass
class Video:
    bvid: str
    title: str
    author: str
    play: int
    seconds: int
    pic: str
    desc: str

    @property
    def url(self) -> str:
        return f"https://www.bilibili.com/video/{self.bvid}"

    @property
    def mini_path(self) -> str:
        """B站 QQ 小程序里的视频页。卡片的 jumpUrl 要填这个；填网页地址的话点开只到小程序首页（11-25 实测）。"""
        return f"pages/video/video?bvid={self.bvid}"


def clean(text: Any) -> str:
    """去掉搜索高亮的 <em> 标签和 HTML 转义。"""
    return html.unescape(_TAG.sub("", str(text or ""))).strip()


def duration_seconds(text: Any) -> int:
    """「12:34」「1:02:03」或秒数 → 秒；看不懂返回 0。"""
    if isinstance(text, (int, float)):
        return int(text)
    parts = str(text or "").strip().split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    total = 0
    for n in nums:
        total = total * 60 + n
    return total


def full_url(url: Any) -> str:
    url = str(url or "").strip()
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[len("http://"):]
    return url


def to_video(item: dict[str, Any]) -> Video | None:
    """搜索结果或热门列表里的一项 → Video；字段不全返回 None。"""
    bvid = str(item.get("bvid") or "").strip()
    title = clean(item.get("title"))
    if not bvid or not title:
        return None
    owner = item.get("owner") or {}
    stat = item.get("stat") or {}
    play = item.get("play", stat.get("view", 0))
    try:
        play = int(play)
    except (TypeError, ValueError):
        play = 0
    return Video(bvid=bvid, title=title, author=clean(item.get("author") or owner.get("name")),
                 play=play, seconds=duration_seconds(item.get("duration")),
                 pic=full_url(item.get("pic")), desc=clean(item.get("description") or item.get("desc"))[:60])


def pick(items: list[dict[str, Any]], recent: set[str]) -> Video | None:
    """按原顺序挑第一个像样的：最近没发过、播放够、不太长、有封面。都不行就退一步只要求没发过。"""
    videos = [v for v in (to_video(i) for i in items or []) if v is not None and v.bvid not in recent]
    for v in videos:
        if v.play >= MIN_PLAY and 0 < v.seconds <= MAX_SECONDS and v.pic:
            return v
    return videos[0] if videos else None


@dataclass
class ShareLimiter:
    """两次之间至少 gap 秒，每天最多 daily_cap 次；记住一周内发过的 bvid。"""
    gap: float = 60.0
    daily_cap: int = 10
    last: float = -1e18
    day: str = ""
    count: int = 0
    sent: dict[str, float] = field(default_factory=dict)  # bvid -> 时间

    def recent(self, now: float) -> set[str]:
        return {b for b, t in self.sent.items() if now - t < RECENT_DAYS * 86400}

    def check(self, now: float, day: str) -> str:
        if now - self.last < self.gap:
            return "刚发过一个视频，别连着发。"
        if day == self.day and self.count >= self.daily_cap:
            return "今天发的视频够多了。"
        return ""

    def record(self, bvid: str, now: float, day: str) -> None:
        self.last = now
        self.count = self.count + 1 if day == self.day else 1
        self.day = day
        self.sent[bvid] = now


@dataclass
class Song:
    song_id: str
    title: str
    artist: str
    seconds: int
    pic: str = ""

    @property
    def url(self) -> str:
        return f"https://music.163.com/song?id={self.song_id}"


def to_song(item: dict[str, Any]) -> Song | None:
    if not isinstance(item, dict):
        return None
    sid = str(item.get("id") or "").strip()
    title = clean(item.get("name"))
    if not sid.isdigit() or not title:
        return None
    artists = [clean(a.get("name")) for a in (item.get("artists") or item.get("ar") or []) if isinstance(a, dict) and a.get("name")]
    album = item.get("album") or item.get("al") or {}
    pic = full_url(album.get("picUrl") or "")
    dur = item.get("duration") or item.get("dt") or 0
    try:
        seconds = int(dur) // 1000
    except (TypeError, ValueError):
        seconds = 0
    return Song(song_id=sid, title=title, artist=" / ".join(a for a in artists if a), seconds=seconds, pic=pic)


def pick_song(items: list[dict[str, Any]], recent: set[str]) -> Song | None:
    songs = [s for s in (to_song(i) for i in items or []) if s is not None and f"ncm:{s.song_id}" not in recent]
    for s in songs:
        if 30 <= s.seconds <= MAX_SECONDS:
            return s
    return songs[0] if songs else None
