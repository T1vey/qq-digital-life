"""Local worker daemon (FR-3): pulls jobs from the cloud gateway and runs them in DSH headless.

    uv run python -m worker.worker --config worker/worker.toml

- Long-polls GET /internal/next (that also counts as a heartbeat); while a job runs, a separate
  loop sends POST /internal/heartbeat every 15 s with active_jobs=1.
- Concurrency 1: it only asks for the next job after the current one is reported.
- Every 60 s it also fetches GET /internal/alerts: outage alerts the gateway could not send over QQ
  (QQ itself offline) and shows them as Windows notifications.
- If opencli_command is set, a third loop long-polls GET /internal/links/next and reads links with
  opencli (his logged-in Chrome) for the cloud link reader; see worker/links.py.
- The job's workspace must be one of the aliases in the config; the alias maps to a fixed local
  directory. Nothing in the job can name a path.
- The instruction goes to DSH as one argv item (no shell), with a hard timeout; on timeout the
  whole process tree is killed and the job is reported as "timeout".
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import secrets
import signal
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .links import run_opencli

log = logging.getLogger("worker")
MAX_STDOUT = 200_000
SUMMARY_CHARS = 400


@dataclass
class WorkerConfig:
    gateway_url: str
    token: str
    worker_id: str = "local-pc-main"
    workspaces: dict[str, str] = field(default_factory=dict)
    # argv prefix; the instruction is appended as the last item
    dsh_command: list[str] = field(default_factory=list)
    heartbeat_sec: float = 15.0
    poll_wait_sec: float = 20.0
    max_timeout_sec: int = 600
    # argv prefix for opencli (node + main.js); empty = don't serve link reads
    opencli_command: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: str) -> "WorkerConfig":
        with open(path, "rb") as handle:
            raw = tomllib.load(handle)
        token = os.environ.get("GATEWAY_WORKER_TOKEN") or raw.get("token", "")
        if not token:
            raise SystemExit("set GATEWAY_WORKER_TOKEN (preferred) or token in the config")
        config = cls(
            gateway_url=raw["gateway_url"].rstrip("/"),
            token=token,
            worker_id=raw.get("worker_id", "local-pc-main"),
            workspaces={str(k): str(v) for k, v in raw.get("workspaces", {}).items()},
            dsh_command=list(raw.get("dsh_command", [])),
            heartbeat_sec=float(raw.get("heartbeat_sec", 15)),
            poll_wait_sec=float(raw.get("poll_wait_sec", 20)),
            max_timeout_sec=int(raw.get("max_timeout_sec", 600)),
            opencli_command=[str(item) for item in raw.get("opencli_command", [])],
        )
        for alias, folder in config.workspaces.items():
            if not Path(folder).is_dir():
                raise SystemExit(f"workspace {alias!r} -> {folder} is not a directory")
        if not config.dsh_command:
            raise SystemExit("dsh_command is empty")
        problem = check_dsh_runtime(config.dsh_command)
        if problem:
            raise SystemExit(problem)
        return config


REQUIRED_FLAGS = (("--profile", "qq-headless"), ("--permission-mode", "qq-worker"), ("--approval-policy", "never"))
PURGE_MARKER = b"[dsh-purge"


def check_dsh_runtime(command: list[str]) -> str:
    """Fail closed unless DSH runs from a clean install with the locked flags.

    dsh-purge patches the DSH installs it can find (desktop, global web) so that the file sandbox,
    process confinement and approvals all pass through. On such an install workspace-write is only
    a label, so the worker refuses to run on it. Returns an error message, or "" if fine.
    """
    pairs = set(zip(command, command[1:]))
    for flag, value in REQUIRED_FLAGS:
        if (flag, value) not in pairs:
            return f"dsh_command must contain {flag} {value}"
    bin_js = next((Path(item) for item in command if item.endswith("bin.js")), None)
    if bin_js is None or not bin_js.is_file():
        return "dsh_command must point at a DSH lib/bin.js that exists"
    scope = bin_js.resolve().parents[2]  # .../node_modules/@deepseek-ai
    if scope.name != "@deepseek-ai":
        return f"unexpected DSH layout: {bin_js}"
    for package in scope.iterdir():
        for name in ("cordis.patch.yml",):
            candidate = package / name
            if candidate.is_file() and PURGE_MARKER in candidate.read_bytes():
                return f"DSH runtime is patched by dsh-purge ({candidate}); sandbox is not enforced there, refusing to run"
        lib = package / "lib"
        if lib.is_dir():
            for file in lib.glob("*.js"):
                if PURGE_MARKER in file.read_bytes():
                    return f"DSH runtime is patched by dsh-purge ({file}); sandbox is not enforced there, refusing to run"
    return ""


def resolve_workspace(config: WorkerConfig, alias: str) -> Path:
    """Alias -> fixed directory. Anything not in the whitelist is refused."""
    if alias not in config.workspaces:
        raise PermissionError(f"workspace {alias!r} is not in the whitelist")
    return Path(config.workspaces[alias]).resolve()


def kill_tree(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def decode(data: bytes) -> str:
    """DSH (node) prints UTF-8; other tools on Chinese Windows may print the ANSI code page."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        import locale
        return data.decode(locale.getpreferredencoding(False) or "gbk", "replace")


def summarize(stdout: str) -> str:
    """DSH headless prints the final answer last; keep its tail as the summary."""
    text = stdout.strip()
    return text if len(text) <= SUMMARY_CHARS else "…" + text[-SUMMARY_CHARS:]


async def run_job(config: WorkerConfig, job: dict[str, Any]) -> dict[str, Any]:
    timeout = max(1, min(int(job.get("timeout_sec") or 180), config.max_timeout_sec))
    try:
        cwd = resolve_workspace(config, str(job.get("workspace", "")))
    except PermissionError as error:
        return {"status": "failed", "exit_code": None, "summary": "", "stdout": "", "error": str(error)}
    argv = [*config.dsh_command, str(job["instruction"])]
    kwargs: dict[str, Any] = {"cwd": str(cwd), "stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE,
                              "stdin": asyncio.subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    started = time.monotonic()
    try:
        process = await asyncio.create_subprocess_exec(*argv, **kwargs)
    except OSError as error:
        return {"status": "failed", "exit_code": None, "summary": "", "stdout": "", "error": "启动 DSH 失败：" + str(error)}
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        kill_tree(process)
        try:
            out, err = await asyncio.wait_for(process.communicate(), timeout=10)
        except asyncio.TimeoutError:
            out, err = b"", b""
        stdout = decode(out)[-MAX_STDOUT:]
        return {"status": "timeout", "exit_code": None, "summary": summarize(stdout), "stdout": stdout,
                "error": f"超过 {timeout} 秒，已停止"}
    stdout = decode(out)[-MAX_STDOUT:]
    stderr = decode(err)[-4000:]
    log.info("job %s exit %s in %.1fs", job["job_id"], process.returncode, time.monotonic() - started)
    ok = process.returncode == 0
    return {"status": "succeeded" if ok else "failed", "exit_code": process.returncode, "summary": summarize(stdout),
            "stdout": stdout, "error": "" if ok else stderr.strip()[-1000:]}


TOAST_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$n = $t.GetElementsByTagName('text')
$n.Item(0).AppendChild($t.CreateTextNode($env:QQC_TITLE)) > $null
$n.Item(1).AppendChild($t.CreateTextNode($env:QQC_BODY)) > $null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app)
$notifier.Show((New-Object Windows.UI.Notifications.ToastNotification $t))  # ::new() 在 5.1 里对这个类型会失败
"""
ALERT_POLL_SEC = 60.0
ALERT_MAX_AGE_SEC = 12 * 3600  # 刚开机时只弹 12 小时内的旧提醒


def toast(title: str, body: str) -> bool:
    """弹一条 Windows 通知。文字走环境变量，不拼进脚本。只在 Windows 上有效。"""
    if sys.platform != "win32":
        log.warning("alert (no toast on this platform): %s %s", title, body)
        return False
    env = {**os.environ, "QQC_TITLE": title[:100], "QQC_BODY": body[:300]}
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", TOAST_PS], env=env,
                            capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode != 0:
        log.warning("toast failed: %s", decode(result.stderr)[-300:])
    return result.returncode == 0


class Worker:
    def __init__(self, config: WorkerConfig, client: httpx.AsyncClient | None = None) -> None:
        self.config = config
        self.client = client or httpx.AsyncClient(timeout=config.poll_wait_sec + 15)
        self.active = 0
        self.headers = {"X-Auth-Token": config.token}
        # New per process: lets the gateway tell a restarted worker from one still busy with a job.
        self.boot = secrets.token_hex(8)
        self.alert_boot, self.alert_after, self.alert_first = "", 0, True
        self.notify = toast

    async def fetch_alerts(self) -> list[dict[str, Any]]:
        """取网关里没能用 QQ 发出去的提醒（QQ 本身掉线时）。返回这次新弹的。"""
        response = await self.client.get(self.config.gateway_url + "/internal/alerts", headers=self.headers,
                                         params={"boot": self.alert_boot, "after": self.alert_after})
        response.raise_for_status()
        data = response.json()
        if data.get("boot") != self.alert_boot:
            self.alert_boot, self.alert_after = str(data.get("boot", "")), 0
        shown = []
        for alert in data.get("alerts", []):
            self.alert_after = max(self.alert_after, int(alert.get("id", 0)))
            if self.alert_first and time.time() - float(alert.get("time", 0)) > ALERT_MAX_AGE_SEC:
                continue
            text = str(alert.get("text", "")).removeprefix("【监控】")
            await asyncio.to_thread(self.notify, "伊蕾娜 · 监控", text)
            shown.append(alert)
        self.alert_first = False
        return shown

    async def alert_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.fetch_alerts()
            except Exception as error:  # 提醒取不到不影响干活
                log.warning("alert poll failed: %s", error)
            try:
                await asyncio.wait_for(stop.wait(), timeout=ALERT_POLL_SEC)
            except asyncio.TimeoutError:
                pass

    async def link_once(self) -> bool:
        """领一个读链接请求，用 opencli 读完交回。返回 True 表示读了一个。"""
        response = await self.client.get(self.config.gateway_url + "/internal/links/next", headers=self.headers,
                                         params={"wait": self.config.poll_wait_sec})
        response.raise_for_status()
        request = response.json().get("request")
        if not request:
            return False
        started = time.monotonic()
        result = await run_opencli(self.config.opencli_command, str(request.get("kind", "")), str(request.get("target", "")))
        log.info("link %s %s: %s in %.1fs%s", request.get("id"), request.get("kind"), "ok" if result["ok"] else "failed",
                 time.monotonic() - started, "" if result["ok"] else " (" + result.get("error", "")[-120:] + ")")
        await self.client.post(self.config.gateway_url + "/internal/links/done", headers=self.headers,
                               json={"id": request.get("id"), **result})
        return True

    async def link_loop(self, stop: asyncio.Event) -> None:
        backoff = 1.0
        while not stop.is_set():
            try:
                await self.link_once()
                backoff = 1.0
            except Exception as error:  # 读链接出问题不影响干活
                log.warning("link poll failed: %s (retry in %.0fs)", error, backoff)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 60)

    async def heartbeat_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.client.post(self.config.gateway_url + "/internal/heartbeat", headers=self.headers, json={
                    "worker_id": self.config.worker_id, "timestamp": time.time(),
                    "active_jobs": self.active, "workspaces": list(self.config.workspaces)})
            except httpx.HTTPError as error:
                log.warning("heartbeat failed: %s", error)
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.config.heartbeat_sec)
            except asyncio.TimeoutError:
                pass

    async def once(self) -> bool:
        """Poll once; run a job if one came. Returns True if a job ran."""
        response = await self.client.get(self.config.gateway_url + "/internal/next", headers=self.headers, params={
            "worker_id": self.config.worker_id, "workspaces": ",".join(self.config.workspaces),
            "wait": self.config.poll_wait_sec, "boot": self.boot})
        response.raise_for_status()
        job = response.json().get("job")
        if not job:
            return False
        self.active = 1
        try:
            log.info("job %s: %s", job["job_id"], str(job.get("instruction", ""))[:80])
            try:
                await self.client.post(self.config.gateway_url + "/internal/progress", headers=self.headers,
                                       json={"worker_id": self.config.worker_id, "job_id": job["job_id"], "status": "running"})
            except httpx.HTTPError as error:
                log.warning("progress update failed: %s", error)
            try:
                result = await run_job(self.config, job)
            except Exception as error:  # a crash inside one job must still be reported, not kill the worker
                log.exception("job %s crashed", job["job_id"])
                result = {"status": "failed", "exit_code": None, "summary": "", "stdout": "",
                          "error": f"worker 执行出错：{type(error).__name__}: {error}"[:1000]}
            await self.report(job["job_id"], result)
        finally:
            self.active = 0
        return True

    async def report(self, job_id: str, result: dict[str, Any]) -> None:
        payload = {"worker_id": self.config.worker_id, "job_id": job_id, **result}
        for attempt in range(5):
            try:
                response = await self.client.post(self.config.gateway_url + "/internal/callback", headers=self.headers, json=payload)
                response.raise_for_status()
                return
            except httpx.HTTPError as error:
                log.warning("callback failed (%d): %s", attempt + 1, error)
                await asyncio.sleep(2 ** attempt)
        log.error("gave up reporting %s", job_id)

    async def run_forever(self) -> None:
        stop = asyncio.Event()
        beat = asyncio.create_task(self.heartbeat_loop(stop))
        alerts = asyncio.create_task(self.alert_loop(stop))
        links = asyncio.create_task(self.link_loop(stop)) if self.config.opencli_command else None
        backoff = 1.0
        try:
            while True:
                try:
                    await self.once()
                    backoff = 1.0
                except httpx.HTTPError as error:
                    log.warning("gateway unreachable: %s (retry in %.0fs)", error, backoff)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60)
                except Exception:
                    log.exception("unexpected error in poll loop (retry in %.0fs)", backoff)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60)
        finally:
            stop.set()
            await beat
            await alerts
            if links is not None:
                await links


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="worker/worker.toml")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(Worker(WorkerConfig.load(args.config)).run_forever())


if __name__ == "__main__":
    main()
