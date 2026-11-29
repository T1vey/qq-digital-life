"""掉线和故障提醒：网关里每分钟查一遍，出事和恢复时告诉他。

查的东西（都在 compose 内网里，网关不需要 docker 权限）：
  qq       NapCat get_status：她的 QQ 还在不在线
  maibot   MaiBot 的任务插件一直在长轮询 GET /api/events；超过 3 分钟没来，就当 MaiBot 挂了
  proxy    经代理访问语音合成服务（只有配了 GATEWAY_WATCH_PROXY 才查）
  deepseek 直连 DeepSeek（回复、规划、杂活）
  disk     服务器磁盘

怎么提醒：
  - QQ 在线时，用她的号给他私聊发一条「【监控】…」。
  - 发不出去（QQ 本身掉了），记进提醒列表；他电脑上的 Worker 会取走，弹 Windows 通知。
  - 连续失败 2 次才算出事（偶尔一次超时不吵他）；出事以后每 6 小时提醒一次还没好；恢复时说一声。
  - 夜里 01:00–08:00 只报 QQ 掉线和 MaiBot 挂了；代理、DeepSeek、磁盘这些等到 8 点还没好再报。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import httpx

log = logging.getLogger("gateway.watchdog")
TZ = timezone(timedelta(hours=8))  # 北京时间；不用 zoneinfo，Windows 上没有时区库

FAIL_THRESHOLD = 2
REMIND_SEC = 6 * 3600
MAIBOT_SILENT_SEC = 180
DISK_LIMIT = 0.90
QUIET = (1, 8)  # 01:00–08:00
URGENT = {"qq", "maibot"}  # 夜里也报

LABELS = {
    "qq": ("她的 QQ 掉线了", "QQ 又在线了"),
    "maibot": ("MaiBot 没动静了（她不会回消息）", "MaiBot 恢复了"),
    "proxy": ("代理连不上外网：语音可能发不出", "代理恢复了"),
    "deepseek": ("连不上 DeepSeek：会换备用模型，可能变慢", "DeepSeek 恢复了"),
    "disk": ("服务器磁盘快满了", "服务器磁盘空间恢复了"),
}


@dataclass
class CheckState:
    fails: int = 0
    down: bool = False          # 已经判定出事（连续失败够了）
    notified: bool = False      # 出事这件事已经告诉过他
    last_notice: float = 0.0
    detail: str = ""


@dataclass
class Notice:
    check: str
    kind: str   # down | still_down | up
    text: str


@dataclass
class AlertBook:
    """纯逻辑：喂每轮的检查结果，吐出该发的提醒。"""
    states: dict[str, CheckState] = field(default_factory=dict)

    def update(self, results: dict[str, tuple[bool, str]], now: float, hour: int) -> list[Notice]:
        quiet = QUIET[0] <= hour < QUIET[1]
        out: list[Notice] = []
        for name, (ok, detail) in results.items():
            st = self.states.setdefault(name, CheckState())
            bad_text, good_text = LABELS.get(name, (f"{name} 出问题了", f"{name} 恢复了"))
            if ok:
                if st.down and st.notified:
                    out.append(Notice(name, "up", f"【监控】{good_text}"))
                self.states[name] = CheckState()
                continue
            st.fails += 1
            st.detail = detail
            if st.fails >= FAIL_THRESHOLD:
                st.down = True
            if not st.down or (quiet and name not in URGENT):
                continue
            if not st.notified:
                out.append(Notice(name, "down", f"【监控】{bad_text}。{detail}".rstrip("。") + "。"))
                st.notified, st.last_notice = True, now
            elif now - st.last_notice >= REMIND_SEC:
                out.append(Notice(name, "still_down", f"【监控】还没好：{bad_text}。{detail}".rstrip("。") + "。"))
                st.last_notice = now
        return out

    def snapshot(self) -> dict[str, Any]:
        return {name: {"ok": not st.down and st.fails == 0, "down": st.down, "fails": st.fails, "detail": st.detail}
                for name, st in self.states.items()}


# ── checks ────────────────────────────────────────────────────────────────
async def check_qq(client: httpx.AsyncClient, napcat_url: str, headers: dict[str, str]) -> tuple[bool, str]:
    try:
        r = await client.post(napcat_url.rstrip("/") + "/get_status", json={}, headers=headers, timeout=8)
        data = (r.json() or {}).get("data") or {}
    except Exception as error:
        return False, f"NapCat 连不上（{type(error).__name__}）"
    if data.get("online") is False:
        return False, "NapCat 说 QQ 不在线，可能要重新扫码登录"
    return True, ""


async def check_url(client: httpx.AsyncClient, url: str, what: str) -> tuple[bool, str]:
    try:
        r = await client.get(url, timeout=12)
    except Exception as error:
        return False, f"{what}：{type(error).__name__}"
    if r.status_code >= 500:
        return False, f"{what}：HTTP {r.status_code}"
    return True, ""  # 401/404 也说明连得上


def check_disk(path: str) -> tuple[bool, str]:
    try:
        usage = shutil.disk_usage(path)
    except OSError as error:
        return True, f"查不了：{error}"  # 查不了不算出事
    used = usage.used / usage.total
    return (used < DISK_LIMIT), f"已用 {used:.0%}"


class Watchdog:
    def __init__(self, *, napcat_url: str, napcat_token: str, owner_qq: str, proxy_url: str,
                 disk_path: str, maibot_last_seen: Callable[[], float], interval: float = 60.0,
                 send: Callable[[str], Awaitable[bool]] | None = None) -> None:
        self.napcat_url, self.owner_qq, self.disk_path = napcat_url, owner_qq, disk_path
        self.headers = {"Authorization": "Bearer " + napcat_token} if napcat_token else {}
        self.maibot_last_seen, self.interval = maibot_last_seen, interval
        self.book = AlertBook()
        self.direct = httpx.AsyncClient(trust_env=False)
        self.proxied = httpx.AsyncClient(proxy=proxy_url, trust_env=False) if proxy_url else self.direct
        self.send = send or self._send_qq
        self.alerts: deque[dict[str, Any]] = deque(maxlen=50)  # 没能用 QQ 发出去的，给 Worker 取
        self.next_id = 1
        self.boot = str(int(time.time()))
        self.last_run = 0.0

    async def _send_qq(self, text: str) -> bool:
        if not (self.napcat_url and self.owner_qq):
            return False
        try:
            r = await self.direct.post(self.napcat_url.rstrip("/") + "/send_private_msg", headers=self.headers, timeout=15,
                                       json={"user_id": int(self.owner_qq), "message": [{"type": "text", "data": {"text": text}}]})
            return (r.json() or {}).get("status") == "ok"
        except Exception as error:
            log.warning("QQ 提醒没发出去：%s", error)
            return False

    def hour(self) -> int:
        """现在几点（北京时间）；单测里换成固定值，免得半夜跑测试撞上夜间静默。"""
        return datetime.now(TZ).hour

    async def run_checks(self) -> dict[str, tuple[bool, str]]:
        qq, deepseek = await asyncio.gather(
            check_qq(self.direct, self.napcat_url, self.headers),
            check_url(self.direct, "https://api.deepseek.com/", "直连 DeepSeek"),
        )
        silent = time.time() - self.maibot_last_seen()
        maibot = (silent < MAIBOT_SILENT_SEC, f"已经 {silent / 60:.0f} 分钟没来取通知")
        results = {"qq": qq, "maibot": maibot, "deepseek": deepseek, "disk": check_disk(self.disk_path)}
        if self.proxied is not self.direct:  # 配了代理才查
            results["proxy"] = await check_url(self.proxied, "https://api.breeze.blue/", "经代理访问外网")
        return results

    async def tick(self) -> list[Notice]:
        results = await self.run_checks()
        now = time.time()
        notices = self.book.update(results, now, self.hour())
        qq_ok = results["qq"][0]
        for notice in notices:
            sent = qq_ok and await self.send(notice.text)
            log.warning("%s（QQ %s）", notice.text, "已发" if sent else "没发出去")
            if not sent:
                self.alerts.append({"id": self.next_id, "time": now, "check": notice.check, "kind": notice.kind,
                                    "text": notice.text})
                self.next_id += 1
        self.last_run = now
        return notices

    async def notify(self, text: str, check: str = "health") -> bool:
        """别处（服务器上的健康检查）要发给他的话：先用 QQ 发，发不出去就排给 Worker 弹通知。返回 QQ 发没发出去。"""
        sent = await self.send(text)
        if not sent:
            self.alerts.append({"id": self.next_id, "time": time.time(), "check": check, "kind": "notice", "text": text})
            self.next_id += 1
        return sent

    async def loop(self, stop: asyncio.Event) -> None:
        await asyncio.sleep(min(self.interval, 30))  # 刚启动时给 MaiBot 一点时间来轮询
        while not stop.is_set():
            try:
                await self.tick()
            except Exception:
                log.exception("watchdog 这一轮出错")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    def pending_for_worker(self, boot: str, after: int) -> dict[str, Any]:
        """Worker 用 boot+after 取新提醒；网关重启后 boot 变了，就从头给。"""
        start = after if boot == self.boot else 0
        return {"boot": self.boot, "alerts": [a for a in self.alerts if a["id"] > start]}

    def status(self) -> dict[str, Any]:
        return {"last_run": self.last_run, "checks": self.book.snapshot()}
