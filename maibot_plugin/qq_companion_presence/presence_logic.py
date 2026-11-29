"""在线感插件里不依赖 maibot_sdk 的部分：表情 ID、从最近消息认出聊天对象、限频。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 贴表情用的 QQ 系统表情 ID（QSid）。11-25 从 NapCat 里 QQ 自带的 face_config.json 核对过。
REACTIONS: dict[str, int] = {
    "赞": 76,
    "爱心": 66,
    "笑哭": 182,
    "doge": 179,
    "吃瓜": 271,
    "捂脸": 264,
    "问号脸": 268,
    "委屈": 106,
    "OK": 124,
    "暗中观察": 269,
    "抱抱": 222,
    "鼓掌": 99,
    "哈欠": 104,
    "我酸了": 273,
    "偷笑": 20,
    "666": 356,
}


@dataclass
class Peer:
    user_id: str | None   # 私聊对方的 QQ 号；群聊为 None
    is_group: bool


def peer_from_streams(streams: list[dict[str, Any]], session_id: str) -> Peer | None:
    """从 chat.get_all_streams 的结果里找这个会话：群聊，或者私聊对方的 QQ 号。找不到返回 None。
    （不用 message.get_recent：MaiBot 1.4.8 里它按时间筛的窗口不对，11-25 实测私聊一条也取不到。）"""
    for stream in streams or []:
        if str(stream.get("session_id") or stream.get("stream_id") or "") != session_id:
            continue
        if stream.get("is_group_session") or str(stream.get("group_id") or "").strip():
            return Peer(None, True)
        user_id = str(stream.get("user_id") or "").strip()
        return Peer(user_id, False) if user_id else None
    return None


def peer_from_messages(messages: list[dict[str, Any]], bot_user_id: str) -> Peer | None:
    """从 message.get_recent 的结果认出这个会话是谁：群聊，或者私聊里对方的 QQ 号。认不出返回 None。"""
    for message in messages or []:
        info = message.get("message_info") or {}
        group = info.get("group_info") or {}
        if isinstance(group, dict) and str(group.get("group_id") or "").strip():  # 私聊可能带一个空的 group_info
            return Peer(None, True)
        user_id = str((info.get("user_info") or {}).get("user_id") or "").strip()
        if user_id and user_id != bot_user_id:
            return Peer(user_id, False)
    return None


@dataclass
class Limiter:
    """同一个键在 gap 秒内只放行一次。"""
    gap: float
    last: dict[str, float] = field(default_factory=dict)

    def allow(self, key: str, now: float) -> bool:
        if now - self.last.get(key, -1e18) < self.gap:
            return False
        self.last[key] = now
        return True


@dataclass
class ReactionPolicy:
    """贴表情的克制：同一条消息只贴一次；私聊两次之间至少 30 秒，群里至少 120 秒；每个会话每天最多 20 次。"""
    private_gap: float = 30.0
    group_gap: float = 120.0
    daily_cap: int = 20
    reacted: set[str] = field(default_factory=set)
    last: dict[str, float] = field(default_factory=dict)
    today: dict[str, tuple[str, int]] = field(default_factory=dict)  # session -> (日期, 次数)

    def check(self, session: str, message_id: str, is_group: bool, now: float, day: str) -> str:
        """返回空字符串表示可以贴；否则是不贴的原因（给模型看）。"""
        if message_id in self.reacted:
            return "这条消息已经贴过表情了。"
        gap = self.group_gap if is_group else self.private_gap
        if now - self.last.get(session, -1e18) < gap:
            return "刚贴过表情，别连着贴，这次直接回话或者不理就行。"
        date, count = self.today.get(session, (day, 0))
        if date == day and count >= self.daily_cap:
            return "今天在这里贴的表情够多了。"
        return ""

    def record(self, session: str, message_id: str, now: float, day: str) -> None:
        self.reacted.add(message_id)
        self.last[session] = now
        date, count = self.today.get(session, (day, 0))
        self.today[session] = (day, count + 1 if date == day else 1)
