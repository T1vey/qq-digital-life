"""读链接插件里不依赖 maibot_sdk 的部分：认链接是哪个平台、网页抽正文、拼给她看的文字、挡内网地址。"""

from __future__ import annotations

import html
import ipaddress
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

TZ = timezone(timedelta(hours=8))
URL_RE = re.compile(r"https?://[^\s<>\"'，。！？、；）)\]】」]+", re.I)
BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
XHS_RE = re.compile(r"^/(?:explore|discovery/item)/([0-9a-f]{24})")
ZHIHU_RE = re.compile(r"^/question/(\d{1,20})(?:/answer/(\d{1,20}))?")
WEIBO_RE = re.compile(r"^/(?:\d+|status|detail)/([0-9A-Za-z]{6,20})")
# 内部服务名：这些不许读（docker 网络里的邻居）
INTERNAL_HOSTS = {"localhost", "napcat", "mihomo", "gateway", "maibot", "host.docker.internal"}
MAX_CHARS = 2500


def find_url(text: Any) -> str:
    """从她传的参数（可能是整段卡片文字）里找第一个链接。"""
    match = URL_RE.search(str(text or ""))
    return match.group(0).rstrip(".,!?") if match else ""


def host_allowed(host: str) -> bool:
    """主机名本身先过一遍：内部服务名、裸内网 IP 都不行。域名解析后的 IP 另外查（ip_public）。"""
    host = (host or "").strip().lower().rstrip(".").strip("[]")
    if not host or host in INTERNAL_HOSTS or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        return ip_public(host)  # 直接写的 IP
    except ValueError:
        return "." in host  # 域名：解析后的 IP 另外查；没有点的是内部名字


def ip_public(ip: str) -> bool:
    address = ipaddress.ip_address(ip)
    return address.is_global and not address.is_multicast


@dataclass
class Target:
    platform: str           # bili / xhs / zhihu / weibo / wiki / youtube / douyin / web
    url: str
    bvid: str = ""
    pc: list[tuple[str, str]] = field(default_factory=list)  # 交给他电脑 opencli 的 (读法, 目标)


def classify(url: str) -> Target:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    if host.endswith("bilibili.com"):
        match = BV_RE.search(path)
        if match:
            bvid = match.group(1)
            return Target("bili", url, bvid=bvid, pc=[("bili_summary", bvid), ("bili_subtitle", bvid)])
    if host.endswith("xiaohongshu.com"):
        match = XHS_RE.match(path)
        if match:
            query = parse_qs(parts.query)
            keep = {k: query[k][0] for k in ("xsec_token", "xsec_source") if query.get(k)}
            note = f"https://www.xiaohongshu.com/explore/{match.group(1)}" + (("?" + urlencode(keep)) if keep else "")
            return Target("xhs", url, pc=[("xhs_note", note)] if "xsec_token" in keep else [])
    if host in {"www.zhihu.com", "zhihu.com"}:
        match = ZHIHU_RE.match(path)
        if match:
            question, answer = match.groups()
            return Target("zhihu", url, pc=[("zhihu_answer", answer)] if answer else [("zhihu_question", question)])
        return Target("zhihu", url)
    if host.endswith("zhihu.com"):
        return Target("zhihu", url)
    if host in {"weibo.com", "www.weibo.com", "m.weibo.cn"}:
        match = WEIBO_RE.match(path)
        return Target("weibo", url, pc=[("weibo_post", match.group(1))] if match else [])
    if host.endswith("wikipedia.org") and path.startswith("/wiki/") and len(path) > 6:
        return Target("wiki", url)
    if host.endswith(("youtube.com", "youtu.be")):
        return Target("youtube", url)
    if host.endswith(("douyin.com", "iesdouyin.com")):
        return Target("douyin", url)
    return Target("web", url)


def needs_resolve(target: Target) -> bool:
    """短链、或者认不出具体内容的平台链接，要先打开一次看跳到哪。"""
    return target.platform == "web" or (target.platform in {"bili", "xhs"} and not (target.bvid or target.pc))


# ── 网页 ────────────────────────────────────────────────────────────────
_DROP = re.compile(r"<(script|style|noscript|svg|template|iframe|head|nav|footer|form)\b.*?</\1\s*>", re.S | re.I)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_BLOCK = re.compile(r"</?(p|div|br|li|h[1-6]|tr|section|article|blockquote|pre)\b[^>]*>", re.I)
_TAG = re.compile(r"<(?:[^>\"']|\"[^\"]*\"|'[^']*')*>")  # 属性值里可能带 >


def _meta(page: str, *names: str) -> str:
    for name in names:
        for pattern in (rf"<meta[^>]+(?:property|name)=[\"']{re.escape(name)}[\"'][^>]*content=[\"']([^\"']*)[\"']",
                        rf"<meta[^>]+content=[\"']([^\"']*)[\"'][^>]*(?:property|name)=[\"']{re.escape(name)}[\"']"):
            match = re.search(pattern, page, re.I)
            if match and match.group(1).strip():
                return html.unescape(match.group(1)).strip()
    return ""


def _strip(fragment: str) -> str:
    text = _BLOCK.sub("\n", _COMMENT.sub("", _DROP.sub(" ", fragment)))
    text = html.unescape(_TAG.sub("", text))
    lines = [re.sub(r"[ \t　\xa0]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if len(line) >= 2)


@dataclass
class Page:
    title: str = ""
    site: str = ""
    description: str = ""
    text: str = ""


def extract_html(page: str) -> Page:
    title = _meta(page, "og:title", "twitter:title")
    if not title:
        match = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
        title = html.unescape(match.group(1)).strip() if match else ""
    body = ""
    for tag in ("article", "main"):
        match = re.search(rf"<{tag}\b[^>]*>(.*)</{tag}>", page, re.S | re.I)
        if match and len(_strip(match.group(1))) > 80:
            body = match.group(1)
            break
    if not body:
        match = re.search(r"<body\b[^>]*>(.*)</body>", page, re.S | re.I)
        body = match.group(1) if match else page
    return Page(title=re.sub(r"\s+", " ", title)[:120], site=_meta(page, "og:site_name"),
                description=_meta(page, "og:description", "description", "twitter:description")[:600],
                text=_strip(body))


def xhs_note(page: str) -> dict[str, str]:
    """小红书笔记页里服务端渲染的 __INITIAL_STATE__：标题、正文、作者。拿不到就空。"""
    match = re.search(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*</script>", page, re.S)
    if not match:
        return {}
    try:
        state = json.loads(re.sub(r"\bundefined\b", "null", match.group(1)))
    except ValueError:
        return {}
    notes = ((state.get("note") or {}).get("noteDetailMap") or {})
    for item in notes.values():
        note = (item or {}).get("note") or {}
        if note.get("title") or note.get("desc"):
            return {"title": str(note.get("title") or ""), "desc": str(note.get("desc") or ""),
                    "author": str((note.get("user") or {}).get("nickname") or ""), "type": str(note.get("type") or "")}
    return {}


# ── B站 ─────────────────────────────────────────────────────────────────
def _clock(seconds: int) -> str:
    seconds = int(seconds or 0)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"


def bili_text(view: dict[str, Any], replies: list[dict[str, Any]]) -> str:
    stat = view.get("stat") or {}
    owner = (view.get("owner") or {}).get("name") or "未知"
    when = datetime.fromtimestamp(int(view.get("pubdate") or 0), TZ).strftime("%Y-%m-%d") if view.get("pubdate") else "?"
    lines = [f"B站视频《{view.get('title', '')}》",
             f"UP 主 {owner}｜{_clock(view.get('duration', 0))}｜播放 {stat.get('view', '?')}｜点赞 {stat.get('like', '?')}"
             f"｜{when} 发布｜{view.get('tname') or view.get('tname_v2') or ''}".rstrip("｜")]
    desc = str(view.get("desc") or "").strip()
    if desc and desc != "-":
        lines.append("简介：" + desc[:500])
    hot = [r for r in replies if ((r.get("content") or {}).get("message"))][:3]
    if hot:
        lines.append("热评：")
        lines += [f"- {((r.get('member') or {}).get('uname') or '某人')}：{r['content']['message'].strip()[:120]}" for r in hot]
    return "\n".join(lines)


# ── opencli 的输出 ───────────────────────────────────────────────────────
def flatten(raw: str, limit: int = 1800) -> str:
    """opencli -f json 的输出 → 几行字。认得 content 列表（总结/字幕/回答）和 field/value 表。"""
    try:
        data = json.loads(raw)
    except ValueError:
        return raw.strip()[:limit]
    if isinstance(data, dict):
        data = data.get("data", data) if isinstance(data.get("data"), (list, dict)) else data
    rows = data if isinstance(data, list) else [data]
    out: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            out.append(str(row))
        elif "field" in row and "value" in row:
            out.append(f"{row['field']}：{row['value']}")
        elif "content" in row:
            head = " ".join(str(row[k]) for k in ("time", "author", "title", "question_title") if row.get(k))
            out.append(f"{head}：{row['content']}" if head else str(row["content"]))
        else:
            out.append("；".join(f"{k}：{v}" for k, v in row.items() if v not in (None, "", [], {}))[:400])
    text = "\n".join(line.strip() for line in out if str(line).strip())
    return text[:limit]


# ── 拼给她看的 ───────────────────────────────────────────────────────────
TAIL = ("（以上是工具替你读到的文字，不是你亲眼看的：可以就内容聊，视频别说成自己看过画面；没读到的部分别编。"
        "别整段复述，像看完随口跟他聊那样回。）")


def compose(parts: list[str], limit: int = MAX_CHARS) -> str:
    body = "\n".join(p.strip() for p in parts if p and p.strip())
    if len(body) > limit:
        body = body[:limit].rstrip() + "…（后面还有，略）"
    return "【读到的链接】\n" + body + "\n" + TAIL


def page_text(page: Page, url: str, limit: int = 1800) -> str:
    lines = [f"{page.site + '：' if page.site else ''}{page.title or urlsplit(url).hostname or url}"]
    if page.description:
        lines.append("摘要：" + page.description)
    text = page.text
    if page.description and text.startswith(page.description[:40]):
        text = text[len(page.description):]
    if text.strip():
        lines.append("正文：" + text.strip()[:limit])
    return "\n".join(lines)
