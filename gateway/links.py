"""读链接的中转：MaiBot 的读链接插件要用他电脑上的 opencli 读需要登录的网站（小红书、知乎、微博、B站 AI 总结/字幕），
网关把请求排队，他电脑上的 Worker 长轮询取走、跑完交回。

- 只在内存里排队，不落库：读链接是即时的，等不到就算了（插件那边会退回云上自己读）。
- 网关只认几种固定的读法（KINDS），目标格式先在这里校验一遍；Worker 那边还会再按自己的白名单校验，真正决定跑什么。
- 请求最多等 timeout 秒（不超过 40）；Worker 15 秒内没来取，就当它这会儿忙不过来。
"""

from __future__ import annotations

import asyncio
import itertools
import re
import time
from dataclasses import dataclass, field
from typing import Any

# 读法 → 目标格式。和 worker/links.py 的 OPENCLI 一一对应。
KINDS: dict[str, re.Pattern[str]] = {
    "bili_summary": re.compile(r"^BV[0-9A-Za-z]{10}$"),
    "bili_subtitle": re.compile(r"^BV[0-9A-Za-z]{10}$"),
    "xhs_note": re.compile(r"^https://www\.xiaohongshu\.com/(?:explore|discovery/item)/[0-9a-f]{24}(?:\?[\w=&%.\-]*)?$"),
    "zhihu_question": re.compile(r"^\d{1,20}$"),
    "zhihu_answer": re.compile(r"^\d{1,20}$"),
    "weibo_post": re.compile(r"^[0-9A-Za-z]{6,20}$"),
}
MAX_WAIT = 40.0
CLAIM_WITHIN = 15.0  # 这么久没被 Worker 取走就放弃
MAX_TEXT = 12_000
MAX_QUEUE = 8


def valid(kind: str, target: str) -> bool:
    pattern = KINDS.get(kind)
    return bool(pattern and pattern.match(target or ""))


@dataclass
class LinkRequest:
    id: int
    kind: str
    target: str
    created: float
    claimed: bool = False
    done: asyncio.Future[dict[str, Any]] = field(default_factory=lambda: asyncio.get_running_loop().create_future())


class LinkBroker:
    def __init__(self, clock: Any = time.monotonic) -> None:
        self._clock = clock
        self._ids = itertools.count(1)
        self._queue: list[LinkRequest] = []
        self._waiting: dict[int, LinkRequest] = {}
        self._arrived = asyncio.Event()

    def _drop_stale(self) -> None:
        now = self._clock()
        for request in list(self._queue):
            if now - request.created > CLAIM_WITHIN:
                self._queue.remove(request)
                self._waiting.pop(request.id, None)
                if not request.done.done():
                    request.done.set_result({"ok": False, "error": "电脑这会儿没来取"})

    async def read(self, kind: str, target: str, timeout: float = 30.0) -> dict[str, Any]:
        """排一个请求，等 Worker 交回。返回 {"ok": bool, "text"/"error": str}。"""
        if not valid(kind, target):
            return {"ok": False, "error": "不支持的读法或目标"}
        self._drop_stale()
        if len(self._queue) >= MAX_QUEUE:
            return {"ok": False, "error": "排队的太多了"}
        request = LinkRequest(next(self._ids), kind, target, self._clock())
        self._queue.append(request)
        self._waiting[request.id] = request
        self._arrived.set()
        try:
            return await asyncio.wait_for(asyncio.shield(request.done), timeout=max(1.0, min(timeout, MAX_WAIT)))
        except asyncio.TimeoutError:
            return {"ok": False, "error": "电脑那边读太久了"}
        finally:
            if request in self._queue:
                self._queue.remove(request)
            self._waiting.pop(request.id, None)

    async def next(self, wait: float = 20.0) -> dict[str, Any] | None:
        """Worker 长轮询：有请求就领走一个。"""
        deadline = asyncio.get_running_loop().time() + max(0.0, min(wait, 25.0))
        while True:
            self._drop_stale()
            if self._queue:
                request = self._queue.pop(0)
                request.claimed = True
                return {"id": request.id, "kind": request.kind, "target": request.target}
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return None
            self._arrived.clear()
            try:
                await asyncio.wait_for(self._arrived.wait(), timeout=min(remaining, 1.0))
            except asyncio.TimeoutError:
                pass

    def finish(self, request_id: int, ok: bool, text: str = "", error: str = "") -> bool:
        request = self._waiting.get(request_id)
        if request is None or request.done.done():
            return False
        request.done.set_result({"ok": bool(ok), "text": str(text)[:MAX_TEXT], "error": str(error)[:500]})
        return True
