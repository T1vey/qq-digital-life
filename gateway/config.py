"""Gateway settings, read from environment variables (secrets never live in files in this repo)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


@dataclass
class Settings:
    # Shared secret for local worker <-> gateway calls (X-Auth-Token).
    worker_token: str = ""
    # Bearer token MaiBot uses for the MCP endpoint.
    mcp_token: str = ""
    db_path: str = "gateway.db"
    files_dir: str = "task_files"
    heartbeat_timeout_sec: float = 35.0
    default_timeout_sec: int = 180
    # Queued jobs nobody picked up within this many seconds expire as "offline".
    queue_ttl_sec: int = 1800
    short_result_chars: int = 400
    # Only these chats may receive results / be named as requester (defense in depth;
    # the real gate is that MaiBot exposes the tools only in the owner's private chat).
    allowed_chats: list[str] = field(default_factory=list)
    default_chat: str = ""
    # Long reports are uploaded as QQ files through NapCat's HTTP API. Notices for MaiBot sit in the
    # outbox (GET /api/events) until its plugin acks them; nothing is pushed into MaiBot.
    napcat_http_url: str = ""
    napcat_token: str = ""
    # 掉线提醒（watchdog.py）：多少秒查一次，0 = 不开（测试里默认不开）。
    watchdog_interval_sec: float = 0.0
    watch_proxy_url: str = ""
    # 提醒发给谁；不写就用 default_chat 里的 QQ 号（只认 private:<QQ号>）。
    alert_qq: str = ""
    disk_path: str = "/"

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        return cls(
            worker_token=env("GATEWAY_WORKER_TOKEN", ""),
            mcp_token=env("GATEWAY_MCP_TOKEN", ""),
            db_path=env("GATEWAY_DB", "gateway.db"),
            files_dir=env("GATEWAY_FILES_DIR", "task_files"),
            heartbeat_timeout_sec=float(env("GATEWAY_HEARTBEAT_TIMEOUT", "35")),
            default_timeout_sec=int(env("GATEWAY_TASK_TIMEOUT", "180")),
            queue_ttl_sec=int(env("GATEWAY_QUEUE_TTL", "1800")),
            short_result_chars=int(env("GATEWAY_SHORT_RESULT_CHARS", "400")),
            allowed_chats=_list("GATEWAY_ALLOWED_CHATS"),
            default_chat=env("GATEWAY_DEFAULT_CHAT", ""),
            napcat_http_url=env("GATEWAY_NAPCAT_HTTP_URL", ""),
            napcat_token=env("GATEWAY_NAPCAT_TOKEN", ""),
            watchdog_interval_sec=float(env("GATEWAY_WATCHDOG_INTERVAL", "60")),
            watch_proxy_url=env("GATEWAY_WATCH_PROXY", ""),
            alert_qq=env("GATEWAY_ALERT_QQ", ""),
            disk_path=env("GATEWAY_DISK_PATH", "/"),
        )
