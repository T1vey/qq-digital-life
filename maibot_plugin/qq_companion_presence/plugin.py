"""在线感：私聊里的已读和「正在输入…」，以及给消息贴表情。

- 已读与正在输入：maisaka.planner.before_request（她开始看这段聊天）时，私聊里标记已读并开始显示「正在输入…」。
- 正在输入刷新：maisaka.replyer.before_request（她开始写回复）时，私聊里再次刷新输入状态。群里 QQ 没有这个。
- 贴表情：工具 react_to_message，私聊和群里都能用。同一条只贴一次；私聊两次之间至少 30 秒、群里至少 120 秒；
  每个会话每天最多 20 次。表情只能从 presence_logic.REACTIONS 里选（QQ 系统表情 ID，核对过）。
- 都通过 SnowLuma 适配器公开的 API（adapter.napcat.*）调 NapCat，不另外连 NapCat，也不需要它的 token。
- 状态调用都放后台做，Hook 立刻返回，不拖慢她回消息；调失败只记日志。

配置在同目录 settings.json（不进仓库）：{"bot_user_id": "<她的 QQ 号>", "known_sessions": {"<会话 ID>": "<对方 QQ 号>"}}
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from maibot_sdk import HookHandler, MaiBotPlugin, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType

from .presence_logic import REACTIONS, Limiter, Peer, ReactionPolicy, peer_from_messages

log = logging.getLogger("plugin.qq_companion_presence")
HERE = Path(__file__).resolve().parent
SETTINGS = json.loads((HERE / "settings.json").read_text(encoding="utf-8"))
BOT_USER_ID = str(SETTINGS["bot_user_id"]).strip()
# 会话 ID → 私聊对方 QQ 号（至少写主人私聊）
KNOWN_SESSIONS: dict[str, str] = {str(k): str(v) for k, v in (SETTINGS.get("known_sessions") or {}).items()}
PEER_TTL = 600.0  # 会话是谁，缓存 10 分钟
TYPING = 1        # NapCat set_input_status 的 event_type：1 正在输入，0 正在说话


class QQCompanionPresencePlugin(MaiBotPlugin):
    def __init__(self) -> None:
        super().__init__()
        self._peers: dict[str, tuple[float, Peer | None]] = {}
        self._read = Limiter(5.0)
        self._typing = Limiter(2.0)
        self._reactions = ReactionPolicy()
        self._tasks: set[asyncio.Task[Any]] = set()

    async def on_load(self) -> None:
        """Nothing to start: everything runs from hooks and the tool."""

    async def on_unload(self) -> None:
        for task in list(self._tasks):
            task.cancel()

    async def on_config_update(self, scope: str, config_data: dict[str, Any], version: str) -> None:
        """No plugin config of its own (settings.json); nothing to reload."""
        del scope, config_data, version

    # ── helpers ───────────────────────────────────────────────────────────
    async def _peer(self, session_id: str) -> Peer | None:
        now = time.monotonic()
        cached = self._peers.get(session_id)
        if cached and now - cached[0] < PEER_TTL:
            return cached[1]
        # 1) settings.json 里写死的会话（主人私聊）；MaiBot 的查询在插件进程里不可靠：
        #    message.get_recent 的时间窗对不上，chat.get_all_streams 返回 0 个聊天流（11-25 实测）。
        known = KNOWN_SESSIONS.get(session_id)
        if known:
            peer: Peer | None = Peer(known, False)
        else:
            # 2) 其他会话：取最近几条消息认（时间窗放很宽，绕开时区问题）
            try:
                wall = time.time()
                result = await self.ctx.call_capability("message.get_by_time_in_chat", chat_id=session_id,
                                                        start_time=wall - 30 * 86400, end_time=wall + 2 * 86400,
                                                        limit=10, limit_mode="latest")
                # 1.4.8 直接返回消息列表，不是 {"messages": [...]}（11-26 查到，之前按字典取永远是 0 条）
                if isinstance(result, dict):
                    messages = result.get("messages") or []
                else:
                    messages = [m for m in result if isinstance(m, dict)] if isinstance(result, list) else []
                peer = peer_from_messages(messages, BOT_USER_ID)
                log.info("会话 %s：取到 %d 条消息，认作 %s", session_id[:8], len(messages),
                         "认不出" if peer is None else ("群聊" if peer.is_group else f"私聊 {peer.user_id}"))
            except Exception as error:
                log.warning("认不出会话 %s 是谁：%s", session_id[:8], error)
                peer = None
        self._peers[session_id] = (now, peer)
        return peer

    async def _adapter(self, api: str, **kwargs: Any) -> Any:
        return await asyncio.wait_for(self.ctx.api.call(f"adapter.napcat.{api}", **kwargs), timeout=8)

    def _background(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _private_action(self, session_id: str, limiter: Limiter, api: str, extra: dict[str, Any], what: str) -> None:
        peer = await self._peer(session_id)
        if peer is None or peer.is_group or not peer.user_id:
            return
        if not limiter.allow(session_id, time.monotonic()):
            return
        try:
            result = await self._adapter(api, params={"user_id": int(peer.user_id), **extra})
        except Exception as error:
            log.warning("%s失败：%s: %s", what, type(error).__name__, error)
            return
        log.info("%s（%s）：%s", what, peer.user_id, str(result)[:120])

    # ── read / typing ─────────────────────────────────────────────────────
    @HookHandler("maisaka.planner.before_request", name="mark_read", description="她开始看私聊时标记已读并显示正在输入",
                 timeout_ms=1000)
    async def mark_read(self, session_id: str = "", **kwargs: Any) -> dict[str, Any]:
        if session_id:
            self._background(self._private_action(session_id, self._read, "message.mark_private_msg_as_read", {},
                                                  "标记已读"))
            self._background(self._private_action(session_id, self._typing, "system.set_input_status",
                                                  {"event_type": TYPING}, "设置正在输入"))
        return {"action": "continue"}

    @HookHandler("maisaka.replyer.before_request", name="show_typing", description="她开始写私聊回复时显示正在输入",
                 timeout_ms=1000)
    async def show_typing(self, session_id: str = "", **kwargs: Any) -> dict[str, Any]:
        if session_id:
            self._background(self._private_action(session_id, self._typing, "system.set_input_status",
                                                  {"event_type": TYPING}, "设置正在输入"))
        return {"action": "continue"}

    # ── reactions ─────────────────────────────────────────────────────────
    @Tool(
        "react_to_message",
        description=(
            "给聊天里的某条消息贴一个表情回应（QQ 的贴表情）。适合：觉得好笑、赞同、看到了但没什么要说、"
            "群里别人的事不想插话但想表个态。可以代替回复，也可以配合回复。别每条都贴，大多数时候不用。"
        ),
        parameters=[
            ToolParameterInfo(name="msg_id", param_type=ToolParamType.STRING, required=True,
                              description="要贴表情的那条真实聊天消息的 msg_id（和 reply 用的一样）。"),
            ToolParameterInfo(name="emoji", param_type=ToolParamType.STRING, required=True,
                              description="贴哪个表情。", enum_values=list(REACTIONS)),
        ],
        platforms="qq",
        visibility="visible",
    )
    async def react_to_message(self, msg_id: str = "", emoji: str = "", stream_id: str = "",
                               **kwargs: Any) -> dict[str, Any]:
        message_id = str(msg_id or "").strip()
        if not message_id:
            return {"success": False, "content": "没给 msg_id，这次就不贴了。"}
        face = REACTIONS.get(str(emoji or "").strip())
        if face is None:
            return {"success": False, "content": f"没有「{emoji}」这个表情，只能选：{'、'.join(REACTIONS)}。"}
        session = stream_id or "?"
        peer = await self._peer(session) if stream_id else None
        now, day = time.time(), datetime.now().strftime("%Y-%m-%d")
        reason = self._reactions.check(session, message_id, bool(peer and peer.is_group), now, day)
        if reason:
            return {"success": False, "content": reason}
        try:
            result = await self._adapter("message.set_msg_emoji_like", message_id=message_id, emoji_id=face)
        except Exception as error:
            log.warning("贴表情失败（%s → %s）：%s: %s", message_id, emoji, type(error).__name__, error)
            return {"success": False, "content": "表情没贴上，算了，别再试。"}
        if isinstance(result, dict) and str(result.get("status", "ok")) not in {"ok", "success"}:
            log.warning("贴表情被拒（%s → %s）：%s", message_id, emoji, str(result)[:200])
            return {"success": False, "content": "表情没贴上，算了，别再试。"}
        self._reactions.record(session, message_id, now, day)
        log.info("给消息 %s 贴了「%s」", message_id, emoji)
        return {"success": True, "content": f"已经给那条消息贴了「{emoji}」。不想说话的话这轮就可以结束了。"}


def create_plugin() -> QQCompanionPresencePlugin:
    return QQCompanionPresencePlugin()
