"""分享：在主人私聊里给他发 B站 视频（QQ 小程序卡片）。

- 工具 share_bilibili_video：按她写的 query 搜 B站，不写就从热门里挑；挑一个像样的（播放够、不太长、一周内没发过），
  用 NapCat 的 get_mini_app_ark（type=bili）生成小程序卡片，私聊发给他。卡片生成失败就发标题加链接。
- B站 是国内站，直连（trust_env=False，不走代理）。匿名搜索要先拿首页给的 buvid3 cookie。
- 卡片经 SnowLuma 适配器公开的 API 发（adapter.napcat.account.get_mini_app_ark / message.send_private_msg），
  不经过 MaiBot 的发送服务，所以她的聊天记录里没有这张卡；工具结果里告诉她发了什么，她自己接一句。
- 限频：两次之间至少 60 秒，每天最多 10 次。

配置在同目录 settings.json（不进仓库）：{"owner_session": "<主人私聊 session_id>", "owner_qq": "<主人 QQ 号>"}
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from maibot_sdk import MaiBotPlugin, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType

from .share_logic import ShareLimiter, Song, Video, pick, pick_song, to_song, to_video

log = logging.getLogger("plugin.qq_companion_share")
HERE = Path(__file__).resolve().parent
SETTINGS = json.loads((HERE / "settings.json").read_text(encoding="utf-8"))
OWNER_SESSION = str(SETTINGS["owner_session"]).strip()
OWNER_QQ = int(str(SETTINGS["owner_qq"]).strip())
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0 Safari/537.36")


class QQCompanionSharePlugin(MaiBotPlugin):
    def __init__(self) -> None:
        super().__init__()
        self._bili = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=True,
                                       headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"})
        self._ncm = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=True,
                                      headers={"User-Agent": UA, "Referer": "https://music.163.com/"})
        self._limit = ShareLimiter()
        self._cookie_at = 0.0

    async def on_load(self) -> None:
        """Nothing to start: the tool runs on demand."""

    async def on_unload(self) -> None:
        await self._bili.aclose()
        await self._ncm.aclose()

    async def on_config_update(self, scope: str, config_data: dict[str, Any], version: str) -> None:
        """No plugin config of its own (settings.json); nothing to reload."""
        del scope, config_data, version

    # ── B站 ────────────────────────────────────────────────────────────────
    async def _ensure_cookie(self) -> None:
        if "buvid3" in self._bili.cookies and time.monotonic() - self._cookie_at < 6 * 3600:
            return
        await self._bili.get("https://www.bilibili.com/")
        self._cookie_at = time.monotonic()

    async def _search(self, query: str) -> list[dict[str, Any]]:
        await self._ensure_cookie()
        if query:
            r = await self._bili.get("https://api.bilibili.com/x/web-interface/search/type",
                                     params={"search_type": "video", "keyword": query, "page": 1})
            data = r.json()
            if data.get("code") != 0:
                raise RuntimeError(f"B站搜索返回 {data.get('code')} {data.get('message')}")
            return list((data.get("data") or {}).get("result") or [])
        r = await self._bili.get("https://api.bilibili.com/x/web-interface/popular", params={"ps": 30})
        data = r.json()
        if data.get("code") != 0:
            raise RuntimeError(f"B站热门返回 {data.get('code')} {data.get('message')}")
        items = list((data.get("data") or {}).get("list") or [])
        random.shuffle(items)  # 热门每次挑不一样的
        return items

    # ── QQ ────────────────────────────────────────────────────────────────
    async def _adapter(self, api: str, params: dict[str, Any]) -> dict[str, Any]:
        result = await asyncio.wait_for(self.ctx.api.call(f"adapter.napcat.{api}", params=params), timeout=40)
        return result if isinstance(result, dict) else {}

    async def _send_card(self, video: Video) -> str:
        """发小程序卡片；不行就发链接。返回实际发了哪种：card / link。"""
        try:
            ark = await self._adapter("account.get_mini_app_ark", {
                "type": "bili", "title": video.title[:60], "desc": (video.desc or video.title)[:60],
                "picUrl": video.pic, "jumpUrl": video.mini_path})
            card = (ark.get("data") or {}).get("data")
            if not isinstance(card, dict) or not card.get("app"):
                raise RuntimeError(f"没拿到卡片：{str(ark)[:160]}")
            sent = await self._adapter("message.send_private_msg", {
                "user_id": OWNER_QQ, "message": [{"type": "json", "data": {"data": json.dumps(card, ensure_ascii=False)}}]})
            if sent.get("status") != "ok":
                raise RuntimeError(f"卡片没发出去：{str(sent)[:160]}")
            return "card"
        except Exception as error:
            log.warning("B站卡片不行，改发链接：%s: %s", type(error).__name__, error)
        sent = await self._adapter("message.send_private_msg", {
            "user_id": OWNER_QQ, "message": [{"type": "text", "data": {"text": f"{video.title}\n{video.url}"}}]})
        if sent.get("status") != "ok":
            raise RuntimeError(f"链接也没发出去：{str(sent)[:160]}")
        return "link"

    async def _by_bvid(self, bvid: str) -> Video | None:
        await self._ensure_cookie()
        data = (await self._bili.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid})).json()
        if data.get("code") != 0:
            raise RuntimeError(f"B站视频信息返回 {data.get('code')} {data.get('message')}")
        return to_video(data.get("data") or {})

    @Tool(
        "share_bilibili_video",
        description=(
            "给他发一个 B站 视频（QQ 小程序卡片）。他想看视频、让你发点好看的、或者聊到某个东西你想甩个视频给他时用。"
            "工具会自己搜、自己挑、自己发，发完告诉你发了什么。不要自己编链接或标题。"
        ),
        parameters=[
            ToolParameterInfo(name="query", param_type=ToolParamType.STRING, required=False,
                              description="想找什么样的视频，写成 B站 搜索词（比如「猫 搞笑」「魔女之旅 剪辑」）。"
                                          "不写就从最近热门里随便挑一个。"),
            ToolParameterInfo(name="bvid", param_type=ToolParamType.STRING, required=False,
                              description="要发的那个视频的 BV 号（比如你做功课时听过、看过的那个）。填了就直接发它，不用写 query。"),
        ],
        platforms="qq",
        chat_scope="private",
        allowed_session=[OWNER_SESSION],
        visibility="visible",
    )
    async def share_bilibili_video(self, query: str = "", bvid: str = "", stream_id: str = "",
                                   **kwargs: Any) -> dict[str, Any]:
        if stream_id and stream_id != OWNER_SESSION:
            return {"success": False, "content": "这个只能在他私聊里用。"}
        now, day = time.time(), datetime.now().strftime("%Y-%m-%d")
        reason = self._limit.check(now, day)
        if reason:
            return {"success": False, "content": reason}
        text = str(query or "").strip()[:40]
        bv = str(bvid or "").strip()
        if bv and not re.fullmatch(r"BV[0-9A-Za-z]{10}", bv):
            return {"success": False, "content": "BV 号格式不对，不填 bvid、改写 query 再试一次。"}
        try:
            video = await self._by_bvid(bv) if bv else pick(await self._search(text), self._limit.recent(now))
        except Exception as error:
            log.warning("B站搜索失败（%s）：%s: %s", text or "热门", type(error).__name__, error)
            return {"success": False, "content": "B站这会儿搜不了，直接跟他说一声就行，别提技术上的事。"}
        if video is None:
            return {"success": False, "content": f"B站上没搜到合适的{('「' + text + '」') if text else ''}，换个说法或者直接告诉他没找到。"}
        try:
            how = await self._send_card(video)
        except Exception as error:
            log.warning("发 B站 视频失败：%s: %s", type(error).__name__, error)
            return {"success": False, "content": "视频没发出去，跟他说一声就行，别提技术上的事。"}
        self._limit.record(video.bvid, now, day)
        log.info("给他发了 B站 视频（%s）：%s %s", how, video.bvid, video.title)
        minutes = f"{video.seconds // 60} 分钟" if video.seconds >= 60 else f"{video.seconds} 秒"
        return {"success": True, "content": (
            f"已经{'用小程序卡片' if how == 'card' else '用链接'}发给他了：《{video.title}》，UP 主 {video.author or '未知'}，"
            f"播放 {video.play}，{minutes}。这是刚搜到的，你没看过，别说成自己看过。"
            "现在随口接一句就行（比如为什么发这个），不要复述标题，不要再贴链接。")}

    # ── 网易云音乐分享 ────────────────────────────────────────────────────
    async def _ncm_search(self, query: str) -> list[dict[str, Any]]:
        r = await self._ncm.post("https://music.163.com/api/search/get/web",
                                 data={"s": query, "type": 1, "limit": 8})
        r.raise_for_status()
        return list(((r.json() or {}).get("result") or {}).get("songs") or [])

    async def _ncm_by_id(self, song_id: str) -> Song | None:
        r = await self._ncm.get("https://music.163.com/api/song/detail/",
                                params={"id": song_id, "ids": f"[{song_id}]"})
        r.raise_for_status()
        songs = (r.json() or {}).get("songs") or []
        return to_song(songs[0]) if songs else None

    async def _send_music(self, song: Song) -> str:
        """先尝试 QQ 原生音乐卡片（163），不行就发歌名+网易云链接。"""
        try:
            sent = await self._adapter("message.send_private_msg", {
                "user_id": OWNER_QQ,
                "message": [{"type": "music", "data": {"type": "163", "id": song.song_id}}],
            })
            if sent.get("status") == "ok":
                return "card"
            raise RuntimeError(f"音乐卡片被拒：{str(sent)[:160]}")
        except Exception as error:
            log.warning("网易云音乐卡片不行，改发链接：%s: %s", type(error).__name__, error)
        sent = await self._adapter("message.send_private_msg", {
            "user_id": OWNER_QQ,
            "message": [{"type": "text", "data": {"text": f"《{song.title}》- {song.artist}\n{song.url}"}}],
        })
        if sent.get("status") != "ok":
            raise RuntimeError(f"音乐链接也没发出去：{str(sent)[:160]}")
        return "link"

    @Tool(
        "share_netease_music",
        description=(
            "给他分享一首网易云音乐（QQ 音乐卡片或直链）。他让你推首歌、问你喜欢听什么歌、聊音乐想甩一首给他时用。"
            "工具会自己搜网易云、自己发出去，发完告诉你发了哪首。不要自己编链接或 ID。"
        ),
        parameters=[
            ToolParameterInfo(name="query", param_type=ToolParamType.STRING, required=False,
                              description="想分享的歌名（最好带歌手，比如「晴天 周杰伦」）。"),
            ToolParameterInfo(name="song_id", param_type=ToolParamType.STRING, required=False,
                              description="知道网易云歌曲数字 ID 就填。"),
        ],
        platforms="qq",
        chat_scope="private",
        allowed_session=[OWNER_SESSION],
        visibility="visible",
    )
    async def share_netease_music(self, query: str = "", song_id: str = "", stream_id: str = "",
                                  **kwargs: Any) -> dict[str, Any]:
        if stream_id and stream_id != OWNER_SESSION:
            return {"success": False, "content": "这个只能在他私聊里用。"}
        now, day = time.time(), datetime.now().strftime("%Y-%m-%d")
        reason = self._limit.check(now, day)
        if reason:
            return {"success": False, "content": reason}
        text = str(query or "").strip()[:50]
        sid = str(song_id or "").strip()
        if sid and not sid.isdigit():
            return {"success": False, "content": "song_id 格式不对，不填 song_id、改写 query 再试一次。"}
        if not sid and not text:
            return {"success": False, "content": "要告诉我要搜哪首歌，写个歌名再试。"}
        try:
            song = await self._ncm_by_id(sid) if sid else pick_song(await self._ncm_search(text), self._limit.recent(now))
        except Exception as error:
            log.warning("网易云搜歌失败（%s）：%s: %s", text or sid, type(error).__name__, error)
            return {"success": False, "content": "网易云这会儿搜不了，直接跟他说一声就行，别提技术上的事。"}
        if song is None:
            return {"success": False, "content": f"网易云上没搜到合适的「{text or sid}」，换个歌名再试试。"}
        try:
            how = await self._send_music(song)
        except Exception as error:
            log.warning("发网易云音乐失败：%s: %s", type(error).__name__, error)
            return {"success": False, "content": "这首歌没发出去，跟他说一声就行，别提技术上的事。"}
        self._limit.record(f"ncm:{song.song_id}", now, day)
        log.info("给他发了网易云音乐（%s）：%s 《%s》", how, song.song_id, song.title)
        return {"success": True, "content": (
            f"已经{'用音乐卡片' if how == 'card' else '用链接'}发给他了：《{song.title}》- {song.artist}。"
            "现在随口接一句就行（1 句短话，别再贴链接，也别长篇大论）。")}


def create_plugin() -> QQCompanionSharePlugin:
    return QQCompanionSharePlugin()
