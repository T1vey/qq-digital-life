"""读链接：他（或群里的人）发了链接、小程序卡片，她想知道里面讲什么时，用 read_link 读一下。

两层：
- 云上自己读（一直可用）：B站 用官方接口（简介、数据、热评）；普通网页抓正文；YouTube 走代理读简介；
  小红书分享页能读到的话读正文。知乎 403、微博要访客验证、抖音是脚本页，这些云上读不到。
- 他电脑上的 opencli（只在主人私聊里用，他电脑在线、Chrome 的 OpenCLI 扩展连着时）：经网关交给 Worker，
  用他 Chrome 里已登录的账号读 B站 AI 总结/字幕、小红书笔记、知乎问答、微博。读不到就只用云上那层。

安全：只读 http/https；内部服务名、内网/回环地址、解析到内网的域名都拒绝，每一跳跳转都重新查；
正文最多读 2 MB；每个会话每小时最多 30 次；同一个链接 10 分钟内读到过就直接用上次的结果。

配置在同目录 secrets.json（不进仓库，chmod 600）：
  {"gateway_url": "http://gateway:8787", "token": "<GATEWAY_MCP_TOKEN>", "owner_session": "<主人私聊 session_id>",
   "proxy": "http://mihomo:7890"}
"""

from __future__ import annotations

import asyncio
import collections
import ipaddress
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from maibot_sdk import MaiBotPlugin, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType

from .links_logic import (bili_text, classify, compose, extract_html, find_url, flatten, host_allowed,
                          ip_public, needs_resolve, page_text, xhs_note)

log = logging.getLogger("plugin.qq_companion_links")
HERE = Path(__file__).resolve().parent
SECRETS = json.loads((HERE / "secrets.json").read_text(encoding="utf-8"))
OWNER_SESSION = str(SECRETS["owner_session"]).strip()
PROXY = str(SECRETS.get("proxy") or "http://mihomo:7890")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0 Safari/537.36")
MAX_BYTES = 2_000_000
MAX_HOPS = 5
PER_HOUR = 30
CACHE_SEC = 600
PC_TIMEOUT = 22.0
# 国内直连不通、直接走代理的
FOREIGN = ("youtube.com", "youtu.be", "google.com", "wikipedia.org", "x.com", "twitter.com", "reddit.com",
           "medium.com", "github.com")


class Blocked(Exception):
    """不许读的地址。"""


class QQCompanionLinksPlugin(MaiBotPlugin):
    def __init__(self) -> None:
        super().__init__()
        common = dict(trust_env=False, follow_redirects=False, headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})
        self._direct = httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=4.0), **common)
        self._proxy = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0), proxy=PROXY, **common)
        self._bili = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(10.0, connect=4.0), follow_redirects=True,
                                       headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"})
        self._gateway = httpx.AsyncClient(base_url=str(SECRETS["gateway_url"]).rstrip("/"), trust_env=False,
                                          headers={"Authorization": "Bearer " + str(SECRETS["token"])},
                                          timeout=httpx.Timeout(PC_TIMEOUT + 8, connect=5.0))
        self._cookie_at = 0.0
        self._uses: dict[str, collections.deque[float]] = collections.defaultdict(collections.deque)
        self._cache: dict[tuple[str, bool], tuple[float, dict[str, Any]]] = {}

    async def on_load(self) -> None:
        """Nothing to start: the tool runs on demand."""

    async def on_unload(self) -> None:
        for client in (self._direct, self._proxy, self._bili, self._gateway):
            await client.aclose()

    async def on_config_update(self, scope: str, config_data: dict[str, Any], version: str) -> None:
        """No plugin config of its own (secrets.json); nothing to reload."""
        del scope, config_data, version

    # ── 安全地打开一个网址 ────────────────────────────────────────────────
    async def _check_host(self, host: str) -> None:
        if not host_allowed(host):
            raise Blocked(host)
        if host.lower().endswith(FOREIGN):
            return  # 固定的几家境外大站，走代理由代理解析；本地 DNS 对它们常被污染成假地址
        try:
            ipaddress.ip_address(host.strip("[]"))
            return  # 直接写的公网 IP，host_allowed 已经查过
        except ValueError:
            pass
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, None)
        except OSError as error:
            raise Blocked(f"{host} 解析不了") from error
        if not infos or not all(ip_public(str(info[4][0])) for info in infos):
            raise Blocked(f"{host} 是内网地址")

    async def _get_once(self, client: httpx.AsyncClient, url: str) -> tuple[int, httpx.Headers, bytes]:
        async with client.stream("GET", url) as response:
            if response.is_redirect or response.status_code >= 400:
                return response.status_code, response.headers, b""
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            return response.status_code, response.headers, bytes(body)

    async def _get(self, url: str) -> tuple[int, httpx.Headers, bytes]:
        host = (urlsplit(url).hostname or "").lower()
        if host.endswith(FOREIGN):
            return await self._get_once(self._proxy, url)
        try:
            return await self._get_once(self._direct, url)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout):
            return await self._get_once(self._proxy, url)  # 直连不通，可能是境外站

    async def _fetch(self, url: str) -> tuple[str, int, str, str]:
        """跟着跳转打开网址（每一跳都查地址）。返回 (最终网址, 状态码, content-type, 文本)。"""
        for _ in range(MAX_HOPS + 1):
            parts = urlsplit(url)
            if parts.scheme not in {"http", "https"}:
                raise Blocked(parts.scheme)
            await self._check_host(parts.hostname or "")
            status, headers, body = await self._get(url)
            if 300 <= status < 400 and headers.get("location"):
                url = urljoin(url, headers["location"])
                continue
            ctype = headers.get("content-type", "")
            return url, status, ctype, _decode(body, ctype)
        raise Blocked("跳转太多")

    # ── B站 ──────────────────────────────────────────────────────────────
    async def _bili_json(self, path: str, **params: Any) -> dict[str, Any]:
        if "buvid3" not in self._bili.cookies or time.monotonic() - self._cookie_at > 6 * 3600:
            await self._bili.get("https://www.bilibili.com/")
            self._cookie_at = time.monotonic()
        data = (await self._bili.get("https://api.bilibili.com" + path, params=params)).json()
        if data.get("code") != 0:
            raise RuntimeError(f"B站接口 {path} 返回 {data.get('code')} {data.get('message')}")
        return data.get("data") or {}

    async def _bili_video(self, bvid: str) -> str:
        view = await self._bili_json("/x/web-interface/view", bvid=bvid)
        try:
            replies = (await self._bili_json("/x/v2/reply", type=1, oid=view.get("aid"), sort=1, ps=5)).get("replies") or []
        except Exception as error:
            log.info("B站评论没读到：%s", error)
            replies = []
        return bili_text(view, replies)

    # ── 维基百科：用官方摘要接口，网页正文太乱 ─────────────────────────────
    async def _wiki(self, url: str) -> str:
        parts = urlsplit(url)
        title = parts.path.split("/wiki/", 1)[1]
        api = f"https://{parts.hostname}/api/rest_v1/page/summary/{title}"
        status, _, body = await self._get(api)
        if status >= 400 or not body:
            raise RuntimeError(f"维基摘要接口 {status}")
        data = json.loads(body)
        extract = str(data.get("extract") or "").strip()[:1500]
        return f"维基百科：{data.get('title', '')}\n{extract}"

    # ── 他电脑上的 opencli ────────────────────────────────────────────────
    async def _pc(self, kind: str, target: str) -> str:
        try:
            response = await self._gateway.post("/api/links/read", json={"kind": kind, "target": target, "timeout": PC_TIMEOUT})
            data = response.json()
        except Exception as error:
            log.info("电脑那边读不了（%s）：%s: %s", kind, type(error).__name__, error)
            return ""
        if not data.get("ok"):
            log.info("电脑那边读不了（%s）：%s", kind, str(data.get("error", ""))[:200])
            return ""
        return flatten(str(data.get("text", "")))

    async def _pc_first(self, pairs: list[tuple[str, str]]) -> tuple[str, str]:
        """按顺序试，返回第一个读到的 (读法, 文字)。"""
        for kind, target in pairs:
            text = await self._pc(kind, target)
            if text.strip():
                return kind, text
        return "", ""

    # ── 读 ──────────────────────────────────────────────────────────────
    async def _read(self, url: str, use_pc: bool) -> dict[str, Any]:
        target = classify(url)
        status, ctype, body = 0, "", ""
        if needs_resolve(target):
            url, status, ctype, body = await self._fetch(url)
            target = classify(url)
        pc_pairs = target.pc if use_pc else []
        pc_task = asyncio.create_task(self._pc_first(pc_pairs)) if pc_pairs else None

        parts: list[str] = []
        try:
            if target.platform == "bili" and target.bvid:
                parts.append(await self._bili_video(target.bvid))
            elif target.platform == "wiki":
                parts.append(await self._wiki(url))
            elif not body and target.platform != "bili":
                url, status, ctype, body = await self._fetch(url)
        except Blocked:
            if pc_task:
                pc_task.cancel()
            raise
        except Exception as error:
            log.info("云上没读到 %s：%s: %s", url[:80], type(error).__name__, error)
        server = ""
        if not parts and body and status < 400 and ("html" in ctype or not ctype):
            note = xhs_note(body) if target.platform == "xhs" else {}
            if note:
                server = "小红书笔记《{title}》（{author}）\n{desc}".format(**note)
            else:
                page = extract_html(body)
                if target.platform == "youtube":
                    page.text = ""  # 脚本页，正文只剩页脚；标题和简介在 meta 里
                if target.platform in {"zhihu", "weibo", "douyin"} and len(page.text) < 200 and not page.description:
                    server = ""  # 登录墙、验证页
                else:
                    server = page_text(page, url)
        elif not parts and body and status < 400:
            server = f"这是一个文件（{ctype.split(';')[0]}），不是网页。"
        if server:
            parts.append(server)

        kind, pc_text = await pc_task if pc_task else ("", "")
        if pc_text:
            label = {"bili_summary": "B站 AI 总结", "bili_subtitle": "字幕节选"}.get(kind, "")
            if target.platform in {"xhs", "zhihu", "weibo"}:
                parts = [pc_text]  # 登录后读到的更全，换掉云上那份
            else:
                parts.append(f"{label}：\n{pc_text}" if label else pc_text)
        if not parts:
            why = "要登录才能看" if target.platform in {"zhihu", "weibo", "xhs", "douyin"} else f"打不开（{status or '连不上'}）"
            return {"success": False, "content": f"这个链接读不到内容（{why}）。照实跟他说你点不开、只看到标题就行，别编内容，也别提技术上的事。"}
        log.info("读了链接（%s%s）：%s，%d 字", target.platform, "+电脑" if pc_text else "", url[:100], sum(map(len, parts)))
        return {"success": True, "content": compose(parts)}

    def _allow(self, session: str) -> bool:
        now, uses = time.monotonic(), self._uses[session]
        while uses and now - uses[0] > 3600:
            uses.popleft()
        if len(uses) >= PER_HOUR:
            return False
        uses.append(now)
        return True

    @Tool(
        "read_link",
        description=(
            "读一个链接里的内容（网页正文、B站视频的简介/热评/AI 总结、小红书笔记、知乎、微博等）。"
            "他发了链接或小程序卡片、你想知道里面讲什么再聊时用；卡片文字里「链接:」后面那个网址就是。"
            "读到的是文字，视频你并没有看过画面。别每个链接都读，看标题就够聊的就不用。"
        ),
        parameters=[
            ToolParameterInfo(name="url", param_type=ToolParamType.STRING, required=True,
                              description="要读的网址，原样抄聊天里的（b23.tv、xhslink 这种短链也行）。"),
        ],
        platforms="qq",
        visibility="visible",
    )
    async def read_link(self, url: str = "", stream_id: str = "", **kwargs: Any) -> dict[str, Any]:
        link = find_url(url)
        if not link:
            return {"success": False, "content": "没找到网址。把聊天里那个 http 开头的链接原样给我。"}
        session = stream_id or "?"
        use_pc = bool(stream_id) and stream_id == OWNER_SESSION
        cached = self._cache.get((link, use_pc))
        if cached and time.monotonic() - cached[0] < CACHE_SEC:
            return cached[1]
        if not self._allow(session):
            return {"success": False, "content": "这一小时读的链接太多了，先不读了。"}
        try:
            result = await asyncio.wait_for(self._read(link, use_pc), timeout=PC_TIMEOUT + 20)
        except Blocked as error:
            log.warning("拒绝读 %s：%s", link[:100], error)
            result = {"success": False, "content": "这个链接打不开。照实跟他说就行，别编内容。"}
        except Exception as error:
            log.warning("读链接失败 %s：%s: %s", link[:100], type(error).__name__, error)
            result = {"success": False, "content": "这个链接这会儿打不开。照实跟他说就行，别编内容，也别提技术上的事。"}
        if result.get("success"):
            self._cache[(link, use_pc)] = (time.monotonic(), result)
        return result


def _decode(body: bytes, ctype: str) -> str:
    match = re.search(r"charset=([\w-]+)", ctype, re.I) or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.I)
    charset = match.group(1) if match else "utf-8"
    if isinstance(charset, bytes):
        charset = charset.decode("ascii", "ignore")
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def create_plugin() -> QQCompanionLinksPlugin:
    return QQCompanionLinksPlugin()
