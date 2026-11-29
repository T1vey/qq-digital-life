"""看视频（watch_video 工具）的纯逻辑：认链接、挑码流、写给模型的提示、看完后交给她的话。

B站：取 DASH 里最小的画面流和音轨，homework.py 用 ffmpeg 压成 240p、每秒 1 帧，交给百炼 qwen3.8-omni-flash。
要一分钟左右，所以工具先返回「开始看了」让她回一句；看完发起一次主动任务，把看到的交给她再聊。
YouTube 链接能认出来，但当前的听看模型打不开，工具会让她改用 read_link 读文字。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

WATCH_RULES = {
    "max_seconds": 12 * 60,     # B站 视频最长看多久的
    "max_bytes": 40 * 1024 * 1024,
    "daily_cap": 12,
}
INLINE_VIDEO_MAX_BYTES = 12 * 1024 * 1024

_BV = re.compile(r"BV[0-9A-Za-z]{10}")
_YT_ID = re.compile(r"^[0-9A-Za-z_-]{11}$")


@dataclass
class Target:
    site: str          # "bili" | "youtube"
    ref: str           # bvid，或 YouTube 的规范网址
    page: int = 1      # B站 分 P


def host_of(url: str) -> str:
    return (urlsplit(url if "//" in url else "https://" + url).hostname or "").lower()


def _is(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def parse_target(text: str) -> Target | None:
    """从网址或 BV 号认出要看什么；b23.tv 短链要先跳转再认（这里返回 None）。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    m = _BV.search(raw)
    host = host_of(raw) if ("." in raw or "//" in raw) else ""
    if m and (not host or _is(host, "bilibili.com")):
        page = 1
        try:
            page = max(1, int((parse_qs(urlsplit(raw).query).get("p") or ["1"])[0]))
        except ValueError:
            page = 1
        return Target("bili", m.group(0), page)
    if host and (_is(host, "youtube.com") or host == "youtu.be"):
        parts = urlsplit(raw if "//" in raw else "https://" + raw)
        vid = ""
        if host == "youtu.be":
            vid = parts.path.strip("/").split("/")[0]
        elif parts.path.startswith("/watch"):
            vid = (parse_qs(parts.query).get("v") or [""])[0]
        elif parts.path.startswith(("/shorts/", "/live/", "/embed/")):
            vid = parts.path.split("/")[2] if len(parts.path.split("/")) > 2 else ""
        if _YT_ID.match(vid):
            return Target("youtube", f"https://www.youtube.com/watch?v={vid}")
    return None


def is_short_link(text: str) -> bool:
    host = host_of(str(text or "").strip())
    return host == "b23.tv" or host.endswith(".b23.tv")


def pick_page(view: dict[str, Any], page: int) -> tuple[int, int, str]:
    """(cid, 秒数, 分P标题)。分 P 不存在就用第一 P。"""
    pages = list(view.get("pages") or [])
    if pages and 1 <= page <= len(pages):
        p = pages[page - 1]
        return int(p.get("cid") or 0), int(p.get("duration") or 0), str(p.get("part") or "")
    return int(view.get("cid") or 0), int(view.get("duration") or 0), ""


def pick_streams(dash: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """DASH 里最小的画面流和最小的音轨（没有就 None）。"""
    videos = [t for t in (dash.get("video") or []) if t.get("baseUrl") or t.get("base_url")]
    audios = [t for t in (dash.get("audio") or []) if t.get("baseUrl") or t.get("base_url")]
    video = min(videos, key=lambda t: t.get("bandwidth") or 1 << 40) if videos else None
    audio = min(audios, key=lambda t: t.get("bandwidth") or 1 << 40) if audios else None
    return video, audio


def stream_urls(track: dict[str, Any]) -> list[str]:
    first = track.get("baseUrl") or track.get("base_url")
    backups = list(track.get("backupUrl") or track.get("backup_url") or [])
    return [u for u in [first, *backups] if u]


def estimate_seconds(total_bytes: int) -> int:
    """大概要多久：上传按 0.3 MB/s，再加处理和生成约 25 秒。"""
    return int(total_bytes / 300_000) + 25


def watch_prompt(title: str, focus: str, separate_audio: bool, meta_hint: str = "") -> str:
    how = "第一段是视频画面（没有声音），第二段是同一个视频的声音。" if separate_audio else ""
    ask = f"看的人特别想知道：{focus}。先回答这个。" if focus.strip() else ""
    lines = [f"{how}你在认真看一个视频（标题：{title}）。{ask}"]
    if meta_hint.strip():
        lines.append(f"视频背景信息（供对照，别把背景信息当成画面里看到的）：{meta_hint.strip()}")
    lines += [
        "用中文写，总共不超过 450 字：",
        "1) 画面上都有什么：场景、人物、画面上的字（看得清才写）；2) 讲了什么、发生了什么；",
        "3) 按时间说三四个最值得说的时刻，标出大概第几分第几秒；4) 整体是什么感觉，哪里好看、哪里拉胯。",
        "只写你确实看到、听到的；看不清、听不清或没出现的内容直接说不确定，绝不脑补剧情或画面。不要转写歌词。",
    ]
    return "\n".join(lines)


def watch_started(title: str, seconds: int, wait_seconds: int) -> str:
    minutes = f"{seconds // 60} 分 {seconds % 60} 秒" if seconds else "时长不明"
    return (f"已经开始看《{title}》（{minutes}），画面和声音都会真的看，大概要 {wait_seconds} 秒。"
            "现在先随口回他一句（比如「等我看看」），别现在编里面的内容；看完会把你看到的交给你，到时候再跟他细聊。")


def watch_intent(title: str, notes: str, focus: str) -> str:
    ask = f"他想知道的是：{focus}。" if focus.strip() else ""
    return "\n".join([
        f"你刚把他发的视频《{title}》从头看完了（画面和声音都看了）。{ask}下面是你边看边记的：",
        notes.strip(),
        "现在跟他说说你看到的：挑一两处最想说的讲具体（第几分钟那里怎么了），带上你自己的看法和情绪，"
        "别整段念笔记，别列提纲。笔记里说不确定的地方就照实说没看清。可以分两三条发。",
    ])


def watch_failed_intent(title: str) -> str:
    return (f"你刚才说要看他发的视频《{title}》，结果没看成（网络出了问题）。"
            "跟他说一声这次没看成、等会儿再试，别编里面的内容，也别讲技术细节。")
