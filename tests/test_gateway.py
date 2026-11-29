import asyncio
import time

import httpx
import pytest
from fastmcp import Client

from gateway.app import create_app
from gateway.config import Settings
from gateway.delivery import Deliverer
from gateway.store import Store

TOKENS = dict(worker_token="w-secret", mcp_token="m-secret")


class Clock:
    def __init__(self) -> None:
        self.now = 1_764_038_100.0

    def __call__(self) -> float:
        return self.now


class RecordingPoster:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fail = fail

    async def __call__(self, url, payload, headers):
        self.calls.append((url, payload))
        if self.fail:
            raise RuntimeError("All connection attempts failed")
        return {}


def make(tmp_path, fail_upload=False, **overrides):
    clock = Clock()
    settings = Settings(**TOKENS, db_path=str(tmp_path / "g.db"), files_dir=str(tmp_path / "files"),
                        default_chat="private:10001", napcat_http_url="http://napcat", **overrides)
    poster = RecordingPoster(fail=fail_upload)
    store = Store(settings.db_path, clock=clock)
    app = create_app(settings, store, Deliverer(settings, poster))
    return app, store, clock, poster


async def call(app, name, **args):
    async with Client(app.state.mcp) as client:
        result = await client.call_tool(name, args)
        return result.data if result.data is not None else result.structured_content


def worker_client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw", headers={"X-Auth-Token": "w-secret"})


async def test_offline_submit_returns_fast(tmp_path):
    app, *_ = make(tmp_path)
    async with Client(app.state.mcp) as client:
        await client.list_tools()  # warm the session; the 1 s budget is for the tool call itself
        started = time.monotonic()
        result = (await client.call_tool("submit_dsh_task", {"instruction": "跑测试"})).structured_content
        assert time.monotonic() - started < 1.0
    assert result["status"] == "offline" and result["job_id"] is None
    assert (await call(app, "check_local_worker"))["online"] is False


async def test_heartbeat_then_queue_dispatch_and_offline_after_35s(tmp_path):
    app, store, clock, _ = make(tmp_path)
    async with worker_client(app) as w:
        r = await w.post("/internal/heartbeat", json={"worker_id": "pc", "active_jobs": 0, "workspaces": ["default", "sorting"]})
        assert r.json() == {"ok": True}
        queued = await call(app, "submit_dsh_task", instruction="git status", workspace="default")
        assert queued["status"] == "queued" and queued["job_id"].startswith("job_")
        assert (await call(app, "get_dsh_task_status", job_id=queued["job_id"]))["status"] == "queued"
        job = (await w.get("/internal/next", params={"worker_id": "pc", "workspaces": "default,sorting", "wait": 0})).json()["job"]
        assert job["job_id"] == queued["job_id"] and job["timeout_sec"] == 180
        # concurrency 1: second job is not handed out while the first is in flight
        second = await call(app, "submit_dsh_task", instruction="pytest", workspace="default")
        assert (await w.get("/internal/next", params={"worker_id": "pc", "workspaces": "default", "wait": 0})).json()["job"] is None
        assert store.get(second["job_id"])["status"] == "queued"
    clock.now += 36
    assert (await call(app, "check_local_worker"))["online"] is False
    assert (await call(app, "submit_dsh_task", instruction="x"))["status"] == "offline"


async def test_rejects_unknown_workspace_and_path_like_alias(tmp_path):
    app, *_ = make(tmp_path)
    async with worker_client(app) as w:
        await w.post("/internal/heartbeat", json={"worker_id": "pc", "workspaces": ["default"]})
    assert (await call(app, "submit_dsh_task", instruction="x", workspace="C:/Windows"))["status"] == "rejected"
    assert (await call(app, "submit_dsh_task", instruction="x", workspace="modeling"))["status"] == "rejected"


async def test_allowed_chats(tmp_path):
    app, *_ = make(tmp_path, allowed_chats=["private:10001"])
    async with worker_client(app) as w:
        await w.post("/internal/heartbeat", json={"worker_id": "pc", "workspaces": ["default"]})
    assert (await call(app, "submit_dsh_task", instruction="x", chat_id="group:123"))["status"] == "rejected"
    assert (await call(app, "submit_dsh_task", instruction="x", chat_id="private:10001"))["status"] == "queued"


async def test_auth_required(tmp_path):
    app, *_ = make(tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as anon:
        assert (await anon.post("/internal/heartbeat", json={"worker_id": "pc"})).status_code == 401
        assert (await anon.post("/internal/heartbeat", json={"worker_id": "pc"}, headers={"X-Auth-Token": "nope"})).status_code == 401
        assert (await anon.post("/mcp/", json={})).status_code == 401
        assert (await anon.post("/mcp/", json={}, headers={"Authorization": "Bearer nope"})).status_code == 401


async def run_to_callback(app, store, result):
    async with worker_client(app) as w:
        await w.post("/internal/heartbeat", json={"worker_id": "pc", "workspaces": ["default"]})
        job_id = (await call(app, "submit_dsh_task", instruction="做点事"))["job_id"]
        await w.get("/internal/next", params={"worker_id": "pc", "workspaces": "default", "wait": 0})
        assert (await w.post("/internal/progress", json={"worker_id": "pc", "job_id": job_id})).json()["ok"]
        r = await w.post("/internal/callback", json={"worker_id": "pc", "job_id": job_id, **result})
        assert r.json()["ok"]
    for _ in range(50):
        if store.get(job_id)["delivered_at"]:
            break
        await asyncio.sleep(0.02)
    return job_id


def api_client(app, token="m-secret"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw",
                             headers={"Authorization": "Bearer " + token} if token else {})


async def events(app):
    async with api_client(app) as c:
        return (await c.get("/api/events", params={"wait": 0})).json()["events"]


async def test_short_result_becomes_outbox_notice(tmp_path):
    app, store, _, poster = make(tmp_path)
    job_id = await run_to_callback(app, store, {"status": "succeeded", "exit_code": 0, "summary": "3 个测试全过", "stdout": "3 passed"})
    assert poster.calls == []  # nothing pushed anywhere; MaiBot pulls
    [event] = await events(app)
    assert event["type"] == "dsh_task_result" and event["job_id"] == job_id and event["chat_id"] == "private:10001"
    assert event["summary"] == "3 个测试全过" and "file_name" not in event
    status = await call(app, "get_dsh_task_status", job_id=job_id)
    assert status["status"] == "succeeded" and "file_name" not in status


async def test_long_result_becomes_qq_file_plus_notice(tmp_path):
    app, store, _, poster = make(tmp_path)
    long_out = "```\n" + "FAILED tests/test_x.py::test_y\n" * 40 + "```"
    job_id = await run_to_callback(app, store, {"status": "failed", "exit_code": 1, "summary": "2 个失败", "stdout": long_out})
    assert [url for url, _ in poster.calls] == ["http://napcat/upload_private_file"]
    upload = poster.calls[0][1]
    assert upload["user_id"] == 10001 and upload["name"] == f"task_{job_id}.md"
    assert (tmp_path / "files" / f"task_{job_id}.md").read_text(encoding="utf-8").count("FAILED") == 40
    [event] = await events(app)
    assert event["file_name"] == f"task_{job_id}.md" and event["file_sent"] is True
    assert (await call(app, "get_dsh_task_status", job_id=job_id))["file_name"] == f"task_{job_id}.md"


async def test_failed_upload_still_notifies_and_says_so(tmp_path):
    """11-25: QQ was not logged in, the upload failed and MaiBot heard nothing. Now the notice goes out."""
    app, store, _, poster = make(tmp_path, fail_upload=True)
    long_out = "x" * 1000
    job_id = await run_to_callback(app, store, {"status": "succeeded", "exit_code": 0, "summary": "整理完了", "stdout": long_out})
    [event] = await events(app)
    assert event["job_id"] == job_id and event["file_sent"] is False and "connection" in event["file_error"]
    assert store.get(job_id)["delivery"] == "file-upload-failed+event"


async def test_outbox_ack_and_no_duplicates(tmp_path):
    app, store, _, _ = make(tmp_path)
    job_id = await run_to_callback(app, store, {"status": "succeeded", "exit_code": 0, "summary": "ok"})
    [event] = await events(app)
    assert [e["job_id"] for e in await events(app)] == [job_id]  # still pending until acked
    async with api_client(app) as c:
        assert (await c.post(f"/api/events/{event['event_id']}/ack")).json() == {"ok": True}
        assert (await c.post(f"/api/events/{event['event_id']}/ack")).json() == {"ok": False}
    assert await events(app) == []


async def test_plugin_api_tools_and_auth(tmp_path):
    app, *_ = make(tmp_path, allowed_chats=["private:10001"])
    async with api_client(app, token="") as anon:
        assert (await anon.post("/api/tools/check_local_worker", json={})).status_code == 401
        assert (await anon.get("/api/events", params={"wait": 0})).status_code == 401
    async with api_client(app, token="nope") as bad:
        assert (await bad.post("/api/tools/check_local_worker", json={})).status_code == 401
    async with worker_client(app) as w:
        await w.post("/internal/heartbeat", json={"worker_id": "pc", "workspaces": ["default"]})
    async with api_client(app) as c:
        assert (await c.post("/api/tools/check_local_worker", json={})).json()["online"] is True
        r = (await c.post("/api/tools/submit_dsh_task", json={"instruction": "git status", "chat_id": "private:10001",
                                                              "unexpected": "ignored"})).json()
        assert r["status"] == "queued"
        assert (await c.post("/api/tools/get_dsh_task_status", json={"job_id": r["job_id"]})).json()["status"] == "queued"
        assert (await c.post("/api/tools/submit_dsh_task", json={"instruction": "x", "chat_id": "group:1"})).json()["status"] == "rejected"
        assert (await c.post("/api/tools/rm_rf", json={})).status_code == 404


async def test_callback_from_wrong_worker_is_ignored(tmp_path):
    app, store, _, poster = make(tmp_path)
    async with worker_client(app) as w:
        await w.post("/internal/heartbeat", json={"worker_id": "pc", "workspaces": ["default"]})
        job_id = (await call(app, "submit_dsh_task", instruction="x"))["job_id"]
        await w.get("/internal/next", params={"worker_id": "pc", "workspaces": "default", "wait": 0})
        r = await w.post("/internal/callback", json={"worker_id": "other", "job_id": job_id, "status": "succeeded"})
        assert r.json()["ok"] is False
    assert store.get(job_id)["status"] == "dispatched" and poster.calls == []


async def test_lost_and_expired_jobs(tmp_path):
    app, store, clock, _ = make(tmp_path, queue_ttl_sec=600)
    async with worker_client(app) as w:
        await w.post("/internal/heartbeat", json={"worker_id": "pc", "workspaces": ["default"]})
        running = (await call(app, "submit_dsh_task", instruction="a"))["job_id"]
        await w.get("/internal/next", params={"worker_id": "pc", "workspaces": "default", "wait": 0})
        waiting = (await call(app, "submit_dsh_task", instruction="b"))["job_id"]
    clock.now += 700  # worker silent, past timeout+grace and queue ttl
    assert (await call(app, "get_dsh_task_status", job_id=running))["status"] == "lost"
    assert (await call(app, "get_dsh_task_status", job_id=waiting))["status"] == "expired"
    for _ in range(50):
        found = {e["job_id"]: e for e in await events(app)}
        if len(found) == 2:
            break
        await asyncio.sleep(0.02)
    assert found[running]["status"] == "lost" and "断线" in found[running]["status_text"]
    assert found[waiting]["status"] == "expired" and found[waiting]["error"]


async def test_restarted_worker_releases_abandoned_job(tmp_path):
    """A worker process that dies mid-job must not block the next one forever (11-25 live bug)."""
    app, store, _, _ = make(tmp_path)
    async with worker_client(app) as w:
        await w.post("/internal/heartbeat", json={"worker_id": "pc", "workspaces": ["default"]})
        first = (await call(app, "submit_dsh_task", instruction="a"))["job_id"]
        second = (await call(app, "submit_dsh_task", instruction="b"))["job_id"]
        params = {"worker_id": "pc", "workspaces": "default", "wait": 0}
        assert (await w.get("/internal/next", params={**params, "boot": "boot-1"})).json()["job"]["job_id"] == first
        # same process polling again: still gated (concurrency 1)
        assert (await w.get("/internal/next", params={**params, "boot": "boot-1"})).json()["job"] is None
        # new process: the old job is given up, the queue moves on
        assert (await w.get("/internal/next", params={**params, "boot": "boot-2"})).json()["job"]["job_id"] == second
    assert store.get(first)["status"] == "lost" and "重启" in store.get(first)["error"]
    for _ in range(50):
        if await events(app):
            break
        await asyncio.sleep(0.02)
    assert [e["job_id"] for e in await events(app)] == [first]


def test_old_database_gets_boot_column(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE jobs (id TEXT PRIMARY KEY, instruction TEXT NOT NULL, workspace TEXT NOT NULL, "
                     "chat_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, timeout_sec INTEGER NOT NULL, "
                     "worker_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, dispatched_at REAL, finished_at REAL, "
                     "exit_code INTEGER, summary TEXT NOT NULL DEFAULT '', output TEXT NOT NULL DEFAULT '', "
                     "error TEXT NOT NULL DEFAULT '', delivered_at REAL, delivery TEXT NOT NULL DEFAULT '');")
    db.close()
    store = Store(str(path))
    job_id = store.new_job("x", "default", "", 60)
    assert store.claim_next("pc", ["default"], "b")["worker_boot"] == "b" and store.get(job_id)["status"] == "dispatched"
