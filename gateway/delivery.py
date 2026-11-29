"""Turn a finished job into something the chat layer can say (FR-4).

Every terminal job (succeeded, failed, timeout, expired, lost) becomes one notice in the gateway's
outbox (see Store.add_event). MaiBot's qq_companion_tasks plugin pulls the notices and hands each one
to Maisaka as a proactive turn, so she tells him in her own words. The raw DSH report is never
pasted into QQ by the gateway itself.

Long results (> short_result_chars, or with a code block) are also written to task_<job_id>.md and
uploaded through NapCat as a QQ file. If the upload fails, the notice says so, so she can tell him
the file did not go through instead of pretending it did.
"""

from __future__ import annotations

import os
import re
from typing import Any, Awaitable, Callable

import httpx

from .config import Settings

Poster = Callable[[str, dict[str, Any], dict[str, str]], Awaitable[dict[str, Any]]]

STATUS_TEXT = {
    "succeeded": "做完了",
    "failed": "失败了",
    "timeout": "超时被停掉了",
    "expired": "一直没等到本地电脑上线，没执行",
    "lost": "本地电脑执行到一半断线了",
}


async def http_post(url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(url, json=payload, headers=headers)
        response.raise_for_status()
        try:
            data = response.json()
        except ValueError:
            return {}
    # OneBot answers HTTP 200 even when the action failed; the real verdict is in the body.
    if isinstance(data, dict) and data.get("status") == "failed":
        raise RuntimeError(f"NapCat refused: {data.get('message') or data.get('wording') or data.get('retcode')}")
    return data if isinstance(data, dict) else {}


def is_long(job: dict[str, Any], limit: int) -> bool:
    text = job.get("output") or job.get("summary") or ""
    return len(text) > limit or "```" in text


def report_markdown(job: dict[str, Any]) -> str:
    return "\n".join([
        f"# 任务 {job['id']}",
        "",
        f"- 状态：{job['status']}（exit {job.get('exit_code')}）",
        f"- 工作区：{job['workspace']}",
        f"- 指令：{job['instruction']}",
        "",
        "## 输出",
        "",
        job.get("output") or job.get("summary") or "（没有输出）",
        *(["", "## 错误", "", job["error"]] if job.get("error") else []),
        "",
    ])


def _target(chat_id: str) -> tuple[str, str]:
    match = re.fullmatch(r"(private|group):(\d+)", chat_id)
    if not match:
        raise ValueError("chat_id 要写成 private:<QQ号> 或 group:<群号>")
    return match.group(1), match.group(2)


class Deliverer:
    def __init__(self, settings: Settings, post: Poster = http_post) -> None:
        self.settings = settings
        self.post = post

    async def deliver(self, job: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Upload the long report if there is one; return (what was done, the notice for MaiBot)."""
        chat_id = job.get("chat_id") or self.settings.default_chat
        event: dict[str, Any] = {
            "type": "dsh_task_result",
            "chat_id": chat_id,
            "job_id": job["id"],
            "status": job["status"],
            "status_text": STATUS_TEXT.get(job["status"], job["status"]),
            "instruction": job["instruction"],
        }
        how = "event"
        limit = self.settings.short_result_chars
        if job["status"] in {"succeeded", "failed", "timeout"} and is_long(job, limit):
            name = f"task_{job['id']}.md"
            os.makedirs(self.settings.files_dir, exist_ok=True)
            path = os.path.abspath(os.path.join(self.settings.files_dir, name))
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(report_markdown(job))
            event["file_name"] = name
            event["summary"] = (job.get("summary") or "")[:limit]
            if self.settings.napcat_http_url and chat_id:
                try:
                    kind, target = _target(chat_id)
                    action = "upload_private_file" if kind == "private" else "upload_group_file"
                    body = {("user_id" if kind == "private" else "group_id"): int(target), "file": path, "name": name}
                    headers = {"Authorization": "Bearer " + self.settings.napcat_token} if self.settings.napcat_token else {}
                    await self.post(self.settings.napcat_http_url.rstrip("/") + "/" + action, body, headers)
                    event["file_sent"] = True
                    how = "file+event"
                except Exception as error:  # the notice still goes out, saying the file did not
                    event["file_sent"] = False
                    event["file_error"] = str(error)[:200]
                    how = "file-upload-failed+event"
            else:
                event["file_sent"] = False
                event["file_error"] = "没有配置 NapCat，文件只存在服务器上"
                how = "file-saved+event"
        else:
            event["summary"] = (job.get("summary") or job.get("output") or job.get("error") or "")[:limit]
        if job.get("error") and job["status"] != "succeeded":
            event["error"] = job["error"][:300]
        return how, event
