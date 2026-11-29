import asyncio
import socket
import sys
import threading
import time

import httpx
import pytest
import uvicorn
from fastmcp import Client

from gateway.app import create_app
from gateway.config import Settings
from gateway.delivery import Deliverer
from gateway.store import Store
from worker.worker import Worker, WorkerConfig, resolve_workspace, run_job

ECHO = [sys.executable, "-c", "import os,sys; print('cwd=' + os.path.basename(os.getcwd())); print('got=' + sys.argv[1])"]
SLEEP = [sys.executable, "-c", "import time,sys; print('start', flush=True); time.sleep(30)"]
FAIL = [sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"]


def config(tmp_path, command):
    (tmp_path / "proj").mkdir(exist_ok=True)
    return WorkerConfig(gateway_url="http://unused", token="w-secret", workspaces={"default": str(tmp_path / "proj")},
                        dsh_command=command, poll_wait_sec=0.5, heartbeat_sec=0.2)


def test_whitelist_only(tmp_path):
    cfg = config(tmp_path, ECHO)
    assert resolve_workspace(cfg, "default").name == "proj"
    for bad in ["../etc", "C:/Windows", "modeling", ""]:
        with pytest.raises(PermissionError):
            resolve_workspace(cfg, bad)


async def test_instruction_is_one_argv_item_no_shell(tmp_path):
    tricky = 'echo hi & del /q C:\\x; $(rm -rf ~) "quoted"'
    result = await run_job(config(tmp_path, ECHO), {"job_id": "j", "instruction": tricky, "workspace": "default"})
    assert result["status"] == "succeeded" and result["exit_code"] == 0
    assert "cwd=proj" in result["stdout"] and ("got=" + tricky) in result["stdout"]


async def test_timeout_kills_process(tmp_path):
    started = time.monotonic()
    result = await run_job(config(tmp_path, SLEEP), {"job_id": "j", "instruction": "x", "workspace": "default", "timeout_sec": 2})
    assert result["status"] == "timeout" and time.monotonic() - started < 15


async def test_failure_reports_stderr(tmp_path):
    result = await run_job(config(tmp_path, FAIL), {"job_id": "j", "instruction": "x", "workspace": "default"})
    assert result["status"] == "failed" and result["exit_code"] == 3 and "boom" in result["error"]


async def test_bad_workspace_never_spawns(tmp_path):
    result = await run_job(config(tmp_path, ECHO), {"job_id": "j", "instruction": "x", "workspace": "../.."})
    assert result["status"] == "failed" and "whitelist" in result["error"]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_end_to_end_over_real_http(tmp_path):
    """Gateway on a real port, worker polls it, runs a fake DSH, result lands in the outbox for MaiBot."""
    async def poster(url, payload, headers):
        return {}

    settings = Settings(worker_token="w-secret", mcp_token="m-secret", db_path=str(tmp_path / "g.db"),
                        files_dir=str(tmp_path / "files"), default_chat="private:1")
    app = create_app(settings, Store(settings.db_path), Deliverer(settings, poster))
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        cfg = config(tmp_path, ECHO)
        cfg.gateway_url = f"http://127.0.0.1:{port}"
        worker = Worker(cfg)
        await worker.client.post(cfg.gateway_url + "/internal/heartbeat", headers=worker.headers,
                                 json={"worker_id": cfg.worker_id, "workspaces": ["default"]})
        mcp = Client(f"http://127.0.0.1:{port}/mcp/", auth="m-secret")
        async with mcp:
            submitted = (await mcp.call_tool("submit_dsh_task", {"instruction": "看一眼 git status"})).structured_content
            assert submitted["status"] == "queued"
            assert await worker.once() is True
            events = []
            async with httpx.AsyncClient(headers={"Authorization": "Bearer m-secret"}) as plugin:
                for _ in range(50):
                    status = (await mcp.call_tool("get_dsh_task_status", {"job_id": submitted["job_id"]})).structured_content
                    events = (await plugin.get(cfg.gateway_url + "/api/events", params={"wait": 0})).json()["events"]
                    if events:
                        break
                    await asyncio.sleep(0.05)
        assert status["status"] == "succeeded"
        assert events and events[0]["job_id"] == submitted["job_id"] and "got=看一眼 git status" in events[0]["summary"]
        await worker.client.aclose()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


from pathlib import Path as _Path

from worker.worker import check_dsh_runtime

CLEAN_BIN = _Path("D:/dsh/dsh-runtime/node_modules/@deepseek-ai/dsh/lib/bin.js")
DESKTOP_BIN = _Path.home() / "AppData/Local/Programs/DeepSeek Harness/resources/app/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js"
LOCKED = ["--profile", "qq-headless", "--permission-mode", "qq-worker", "--approval-policy", "never"]


@pytest.mark.skipif(not CLEAN_BIN.is_file(), reason="clean DSH runtime not installed")
def test_clean_runtime_with_locked_flags_passes():
    assert check_dsh_runtime(["node", str(CLEAN_BIN), *LOCKED]) == ""


@pytest.mark.skipif(not CLEAN_BIN.is_file(), reason="clean DSH runtime not installed")
def test_missing_lock_flags_refused():
    assert "permission-mode" in check_dsh_runtime(["node", str(CLEAN_BIN), "--profile", "qq-headless"])
    assert "approval-policy" in check_dsh_runtime(["node", str(CLEAN_BIN), "--profile", "qq-headless", "--permission-mode", "qq-worker"])


@pytest.mark.skipif(not DESKTOP_BIN.is_file(), reason="desktop DSH not installed")
def test_purge_patched_desktop_runtime_refused():
    assert "dsh-purge" in check_dsh_runtime(["node", str(DESKTOP_BIN), *LOCKED])


async def test_crash_inside_job_is_reported_not_fatal(tmp_path, monkeypatch):
    import worker.worker as mod
    reported = []

    class FakeResponse:
        def __init__(self, data): self.data = data
        def raise_for_status(self): pass
        def json(self): return self.data

    class FakeClient:
        async def get(self, url, **kw): return FakeResponse({"job": {"job_id": "j1", "instruction": "x", "workspace": "default"}})
        async def post(self, url, **kw):
            if url.endswith("/internal/callback"):
                reported.append(kw["json"])
            return FakeResponse({})

    async def boom(config, job): raise RuntimeError("kaboom")
    monkeypatch.setattr(mod, "run_job", boom)
    w = Worker(config(tmp_path, ECHO), client=FakeClient())
    assert await w.once() is True
    assert reported[0]["status"] == "failed" and "kaboom" in reported[0]["error"] and w.active == 0
