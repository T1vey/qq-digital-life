"""Cloud task gateway (FR-2): three MCP tools for MaiBot + internal HTTP for the local worker.

Run:  uv run uvicorn gateway.app:app --host 0.0.0.0 --port 8787   (in the compose network)
  MCP:            POST /mcp                         Authorization: Bearer $GATEWAY_MCP_TOKEN
  MaiBot plugin:  POST /api/tools/<tool name>       same three tools as plain JSON, same token
                  GET  /api/events?wait=20          notices for finished/lost/expired jobs (long poll)
                  POST /api/events/<id>/ack
                  POST /api/links/read              read a link with opencli on his PC (see links.py)
  Worker:         POST /internal/heartbeat, GET /internal/next, POST /internal/progress,
                  POST /internal/callback, GET /internal/links/next, POST /internal/links/done,
                  POST /internal/notify (server health check → QQ)
                                                    X-Auth-Token: $GATEWAY_WORKER_TOKEN

Deviation from PRD 4.2: instead of the cloud POSTing to /worker/execute on the PC, the worker
long-polls /internal/next. Nothing listens on the PC, so no port opens there, and it keeps working
behind NAT and after sleep/wake. Each poll also counts as a heartbeat.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastmcp import FastMCP
from pydantic import BaseModel, Field

from .config import Settings
from .delivery import Deliverer
from .links import LinkBroker
from .store import TERMINAL, Store
from .watchdog import Watchdog

log = logging.getLogger("gateway")
MAX_INSTRUCTION = 4000
WORKSPACE_ALIAS = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class Heartbeat(BaseModel):
    worker_id: str
    timestamp: float | None = None
    active_jobs: int = 0
    workspaces: list[str] = Field(default_factory=list)


class Progress(BaseModel):
    worker_id: str
    job_id: str
    status: str = "running"


class Callback(BaseModel):
    worker_id: str
    job_id: str
    status: str  # succeeded | failed | timeout
    exit_code: int | None = None
    summary: str = ""
    stdout: str = ""
    error: str = ""


class LinkRead(BaseModel):
    kind: str
    target: str
    timeout: float = 30.0


class Notify(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    check: str = "health"


class LinkDone(BaseModel):
    id: int
    ok: bool
    text: str = ""
    error: str = ""


def _same(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def create_app(settings: Settings, store: Store | None = None, deliverer: Deliverer | None = None) -> FastAPI:
    if not settings.worker_token or not settings.mcp_token:
        raise RuntimeError("GATEWAY_WORKER_TOKEN and GATEWAY_MCP_TOKEN must both be set")
    store = store or Store(settings.db_path)
    deliverer = deliverer or Deliverer(settings)
    pending: set[asyncio.Task[Any]] = set()

    # ── MCP tools (what MaiBot sees; keep schemas tiny) ───────────────────
    mcp = FastMCP("dsh-gateway", instructions="把需要在他电脑上做的事派给本地电脑后台去跑。派完就继续聊天，结果会自己回来。")

    def worker_view() -> dict[str, Any]:
        state = store.worker(settings.heartbeat_timeout_sec)
        return {"online": state.online, "workspaces": state.workspaces if state.online else [], "active_jobs": state.active_jobs}

    # ── notices: every terminal job ends up as one outbox event ────────────
    async def notify(job_id: str) -> None:
        job = store.get(job_id)
        if job is None:
            return
        try:
            how, event = await deliverer.deliver(job)
        except Exception as error:  # never lose the notice because of a delivery problem
            log.warning("delivery failed for %s: %s", job_id, error)
            how = "failed: " + str(error)[:200]
            event = {"type": "dsh_task_result", "chat_id": job["chat_id"] or settings.default_chat, "job_id": job_id,
                     "status": job["status"], "instruction": job["instruction"],
                     "summary": (job["summary"] or job["error"])[: settings.short_result_chars],
                     "delivery_error": str(error)[:200]}
        store.add_event(job_id, event.get("chat_id", ""), event)
        store.mark_delivered(job_id, how)

    notifying: set[str] = set()  # a job being delivered must not be uploaded twice by the catch-up pass

    def schedule_notify(job_ids: list[str]) -> None:
        for job_id in job_ids:
            if job_id in notifying:
                continue
            notifying.add(job_id)
            task = asyncio.create_task(notify(job_id))
            pending.add(task)
            task.add_done_callback(pending.discard)
            task.add_done_callback(lambda _t, j=job_id: notifying.discard(j))

    def sweep() -> None:
        schedule_notify(store.sweep(settings.queue_ttl_sec, settings.heartbeat_timeout_sec))

    async def submit_dsh_task(instruction: str, workspace: str = "default", chat_id: str = "") -> dict[str, Any]:
        """把一件要在他本地电脑上做的事（看代码、跑测试、整理文件）派给后台。立刻返回，不用等结果；做完会自动通知。"""
        sweep()
        text = (instruction or "").strip()
        if not text:
            return {"status": "rejected", "job_id": None, "reason": "没说要做什么"}
        if len(text) > MAX_INSTRUCTION:
            return {"status": "rejected", "job_id": None, "reason": f"指令太长，{MAX_INSTRUCTION} 字以内"}
        if not WORKSPACE_ALIAS.match(workspace or ""):
            return {"status": "rejected", "job_id": None, "reason": "workspace 只能是预设的别名"}
        chat = (chat_id or "").strip()
        if chat and settings.allowed_chats and chat not in settings.allowed_chats:
            return {"status": "rejected", "job_id": None, "reason": "这个会话不能派本地任务"}
        state = store.worker(settings.heartbeat_timeout_sec)
        if not state.online:
            return {"status": "offline", "job_id": None, "reason": "本地电脑当前离线，无法执行本地任务", "message": "本地电脑未开机或未联网"}
        if workspace not in state.workspaces:
            return {"status": "rejected", "job_id": None, "reason": "本地没有这个工作区", "workspaces": state.workspaces}
        job_id = store.new_job(text, workspace, chat or settings.default_chat, settings.default_timeout_sec)
        return {"status": "queued", "job_id": job_id, "estimated_hint": "任务已发往本地电脑后台运行，完成后会自动通知"}

    async def get_dsh_task_status(job_id: str) -> dict[str, Any]:
        """查一个已派出任务的进度或结果（只给简短摘要）。"""
        sweep()
        job = store.get((job_id or "").strip())
        if job is None:
            return {"job_id": job_id, "status": "unknown", "reason": "没有这个任务"}
        out: dict[str, Any] = {"job_id": job["id"], "status": job["status"]}
        if job["status"] in TERMINAL:
            out["summary"] = (job["summary"] or job["error"])[: settings.short_result_chars]
            if job["delivery"].startswith("file"):
                out["file_name"] = f"task_{job['id']}.md"
        return out

    async def check_local_worker() -> dict[str, Any]:
        """看他的本地电脑现在在不在线、有哪些工作区可用。"""
        return worker_view()

    tools = {fn.__name__: fn for fn in (submit_dsh_task, get_dsh_task_status, check_local_worker)}
    for fn in tools.values():
        mcp.tool(fn)

    mcp_app = mcp.http_app(path="/")

    # ── 掉线提醒 ──────────────────────────────────────────────────────────
    maibot_seen = {"at": time.time()}  # MaiBot 任务插件最近一次来取通知的时间
    watchdog: Watchdog | None = None
    if settings.watchdog_interval_sec > 0:
        owner = settings.alert_qq
        if not owner and settings.default_chat.startswith("private:"):
            owner = settings.default_chat.removeprefix("private:")
        watchdog = Watchdog(napcat_url=settings.napcat_http_url, napcat_token=settings.napcat_token, owner_qq=owner,
                            proxy_url=settings.watch_proxy_url, disk_path=settings.disk_path,
                            maibot_last_seen=lambda: maibot_seen["at"], interval=settings.watchdog_interval_sec)

    @asynccontextmanager
    async def lifespan(the_app: FastAPI):  # type: ignore[no-untyped-def]
        async with mcp_app.lifespan(the_app):
            stop = asyncio.Event()
            loop_task = asyncio.create_task(watchdog.loop(stop)) if watchdog else None
            try:
                yield
            finally:
                stop.set()
                if loop_task:
                    await loop_task

    app = FastAPI(title="qq-digital-life gateway", lifespan=lifespan)

    @app.middleware("http")
    async def guard_mcp(request: Request, call_next):  # type: ignore[no-untyped-def]
        if request.url.path.startswith(("/mcp", "/api/")):
            auth = request.headers.get("authorization", "")
            if not _same(auth.removeprefix("Bearer ").strip(), settings.mcp_token):
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return await call_next(request)

    app.mount("/mcp", mcp_app)

    # ── the same three tools as plain JSON, plus the notice outbox (MaiBot plugin side) ──
    @app.post("/api/tools/{name}")
    async def call_tool(name: str, request: Request) -> dict[str, Any]:
        fn = tools.get(name)
        if fn is None:
            raise HTTPException(status_code=404, detail="no such tool")
        try:
            args = await request.json()
        except ValueError:
            args = {}
        if not isinstance(args, dict):
            raise HTTPException(status_code=400, detail="arguments must be an object")
        allowed = set(fn.__code__.co_varnames[: fn.__code__.co_argcount])
        return await fn(**{k: v for k, v in args.items() if k in allowed})

    @app.get("/api/events")
    async def events(wait: float = 20) -> dict[str, Any]:
        maibot_seen["at"] = time.time()
        deadline = asyncio.get_running_loop().time() + max(0.0, min(wait, 25.0))
        schedule_notify(store.undelivered_terminal())
        while True:
            sweep()
            found = store.pending_events()
            if found or asyncio.get_running_loop().time() >= deadline:
                return {"events": found}
            await asyncio.sleep(0.5)

    # ── 读链接：交给他电脑上的 opencli（links.py） ──────────────────────────
    links = LinkBroker()

    @app.post("/api/links/read")
    async def read_link(body: LinkRead) -> dict[str, Any]:
        if not store.worker(settings.heartbeat_timeout_sec).online:
            return {"ok": False, "error": "offline"}
        return await links.read(body.kind, body.target, body.timeout)

    @app.post("/api/events/{event_id}/ack")
    async def ack(event_id: int) -> dict[str, Any]:
        return {"ok": store.ack_event(event_id)}

    # ── worker side ───────────────────────────────────────────────────────
    def check_worker(token: str | None) -> None:
        if not _same(token or "", settings.worker_token):
            raise HTTPException(status_code=401, detail="unauthorized")

    @app.post("/internal/heartbeat")
    async def heartbeat(body: Heartbeat, x_auth_token: str | None = Header(default=None)) -> dict[str, Any]:
        check_worker(x_auth_token)
        store.heartbeat(body.worker_id, body.active_jobs, body.workspaces)
        return {"ok": True}

    @app.get("/internal/next")
    async def next_job(worker_id: str, workspaces: str = "", wait: float = 20, boot: str = "",
                       x_auth_token: str | None = Header(default=None)) -> dict[str, Any]:
        check_worker(x_auth_token)
        spaces = [item for item in workspaces.split(",") if WORKSPACE_ALIAS.match(item)]
        deadline = asyncio.get_running_loop().time() + max(0.0, min(wait, 25.0))
        abandoned = store.release_abandoned(worker_id, boot[:64])
        for job_id in abandoned:
            log.warning("worker %s restarted while %s was in flight; marked lost", worker_id, job_id)
        schedule_notify(abandoned)
        while True:
            store.heartbeat(worker_id, 0, spaces)
            sweep()
            job = store.claim_next(worker_id, spaces, boot[:64])
            if job is not None:
                return {"job": {"job_id": job["id"], "instruction": job["instruction"], "workspace": job["workspace"], "timeout_sec": job["timeout_sec"]}}
            if asyncio.get_running_loop().time() >= deadline:
                return {"job": None}
            await asyncio.sleep(0.5)

    @app.post("/internal/progress")
    async def progress(body: Progress, x_auth_token: str | None = Header(default=None)) -> dict[str, Any]:
        check_worker(x_auth_token)
        return {"ok": store.mark_running(body.job_id, body.worker_id)}

    @app.post("/internal/callback")
    async def callback(body: Callback, x_auth_token: str | None = Header(default=None)) -> dict[str, Any]:
        check_worker(x_auth_token)
        if body.status not in {"succeeded", "failed", "timeout"}:
            raise HTTPException(status_code=400, detail="bad status")
        if not store.finish(body.job_id, body.worker_id, body.status, body.exit_code, body.summary, body.stdout, body.error):
            return {"ok": False, "reason": "job not in flight for this worker"}
        schedule_notify([body.job_id])
        return {"ok": True}

    @app.post("/internal/notify")
    async def health_notify(body: Notify, x_auth_token: str | None = Header(default=None)) -> dict[str, Any]:
        """服务器上的健康检查（health/healthcheck.py）要发给他的提醒和日报。"""
        check_worker(x_auth_token)
        if watchdog is None:
            raise HTTPException(status_code=503, detail="watchdog off")
        return {"ok": True, "sent": await watchdog.notify(body.text, body.check[:32])}

    @app.get("/internal/links/next")
    async def link_next(wait: float = 20, x_auth_token: str | None = Header(default=None)) -> dict[str, Any]:
        check_worker(x_auth_token)
        return {"request": await links.next(wait)}

    @app.post("/internal/links/done")
    async def link_done(body: LinkDone, x_auth_token: str | None = Header(default=None)) -> dict[str, Any]:
        check_worker(x_auth_token)
        return {"ok": links.finish(body.id, body.ok, body.text, body.error)}

    @app.get("/internal/alerts")
    async def alerts(boot: str = "", after: int = 0, x_auth_token: str | None = Header(default=None)) -> dict[str, Any]:
        """没能用 QQ 发出去的提醒（比如 QQ 本身掉了），他电脑上的 Worker 取走弹通知。"""
        check_worker(x_auth_token)
        if watchdog is None:
            return {"boot": "", "alerts": []}
        return watchdog.pending_for_worker(boot, after)

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        out: dict[str, Any] = {"ok": True, "worker": worker_view()}
        if watchdog is not None:
            out["watchdog"] = watchdog.status()
        return out

    app.state.store = store
    app.state.watchdog = watchdog
    app.state.maibot_seen = maibot_seen
    app.state.links = links
    app.state.mcp = mcp
    return app


def _default_app() -> FastAPI:
    return create_app(Settings.from_env())


# uvicorn gateway.app:app  (reads settings from environment)
def __getattr__(name: str) -> Any:
    if name == "app":
        return _default_app()
    raise AttributeError(name)
