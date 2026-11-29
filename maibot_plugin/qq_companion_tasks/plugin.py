"""本地电脑任务：三个只在主人私聊里出现的工具，加上任务结果的回报。

- 工具（chat_scope=private + allowed_session=主人私聊）：
  submit_local_task / get_local_task_status / check_local_computer，
  背后调网关的 POST /api/tools/<name>。chat_id 由插件填，不让模型填。
- 回报：后台循环长轮询网关 GET /api/events（做完、失败、超时、中断、过期、文件没发出去），
  每条交给 Maisaka 当一轮主动任务，让她按人设用自己的话说；交出去成功才 ack，
  MaiBot 或网关重启都不会丢。

连接信息在同目录的 secrets.json（不进仓库，chmod 600）：
  {"gateway_url": "http://gateway:8787", "token": "<GATEWAY_MCP_TOKEN>",
   "owner_session": "<主人私聊的 session_id>", "owner_chat": "private:<主人 QQ>"}
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from maibot_sdk import MaiBotPlugin, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType

log = logging.getLogger("plugin.qq_companion_tasks")
HERE = Path(__file__).resolve().parent


def _load_secrets() -> dict[str, str]:
    data = json.loads((HERE / "secrets.json").read_text(encoding="utf-8"))
    for key in ("gateway_url", "token", "owner_session", "owner_chat"):
        if not str(data.get(key) or "").strip():
            raise ValueError(f"secrets.json 缺少 {key}")
    return {k: str(v).strip() for k, v in data.items()}


SECRETS = _load_secrets()
OWNER_SESSION = SECRETS["owner_session"]

STATUS_WORDS = {
    "succeeded": "做完了",
    "failed": "失败了",
    "timeout": "超时，被停掉了",
    "expired": "他电脑一直没上线，没执行",
    "lost": "他电脑执行到一半断线了",
}


def render_notice(event: dict[str, Any]) -> str:
    """把网关的结果通知写成给 Maisaka 的主动任务意图。原始输出不给她，只给结论材料。"""
    lines = [
        "你之前替他派到他电脑上的活有结果了，用你自己平时说话的口气告诉他一声：做了什么、结果怎样。",
        "只说结论和他需要知道的；不要贴原始输出、路径、命令或任务编号，不要用汇报腔，一两条短消息就够。",
        f"他让做的事：{str(event.get('instruction') or '')[:300]}",
        f"结果：{STATUS_WORDS.get(str(event.get('status')), str(event.get('status')))}",
    ]
    summary = str(event.get("summary") or "").strip()
    if summary:
        lines.append(f"结果摘要（给你看的材料，别照抄）：{summary[:400]}")
    error = str(event.get("error") or "").strip()
    if error and event.get("status") != "succeeded":
        lines.append(f"出错原因（材料）：{error[:200]}")
    if event.get("file_name"):
        if event.get("file_sent"):
            lines.append("完整报告已经作为 QQ 文件发给他了，可以提一句让他看文件。")
        else:
            lines.append("完整报告本来要作为文件发给他，但文件没发出去；告诉他文件没发成功，结果先存在服务器上了。")
    return "\n".join(lines)


class QQCompanionTasksPlugin(MaiBotPlugin):
    def __init__(self) -> None:
        super().__init__()
        self._pump_task: asyncio.Task[None] | None = None
        self._recent_submits: dict[str, tuple[float, str]] = {}  # instruction -> (time, job_id)
        self._failed_submits: list[float] = []
        self._client = httpx.AsyncClient(
            base_url=SECRETS["gateway_url"].rstrip("/"),
            headers={"Authorization": "Bearer " + SECRETS["token"]},
            timeout=httpx.Timeout(40.0, connect=5.0),
            trust_env=False,  # gateway is inside the compose network; never via the proxy
        )

    # ── lifecycle ─────────────────────────────────────────────────────────
    async def on_load(self) -> None:
        self._pump_task = asyncio.create_task(self._pump(), name="qq-companion-task-notices")

    async def on_unload(self) -> None:
        if self._pump_task:
            self._pump_task.cancel()
            try:
                await self._pump_task
            except (asyncio.CancelledError, Exception):
                pass
        await self._client.aclose()

    async def on_config_update(self, scope: str, config_data: dict[str, Any], version: str) -> None:
        """No plugin config of its own (connection details live in secrets.json); nothing to reload."""
        del scope, config_data, version

    async def _pump(self) -> None:
        backoff = 2.0
        while True:
            try:
                response = await self._client.get("/api/events", params={"wait": 20})
                response.raise_for_status()
                for event in response.json().get("events", []):
                    if not await self._hand_over(event):
                        raise RuntimeError("Maisaka 暂时没接住这条通知")
                backoff = 2.0
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.warning("任务通知轮询出错：%s（%.0f 秒后重试）", error, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    async def _hand_over(self, event: dict[str, Any]) -> bool:
        event_id = event.get("event_id")
        if event.get("chat_id") != SECRETS["owner_chat"]:
            log.warning("丢弃不属于主人私聊的通知 %s（chat_id=%s）", event_id, event.get("chat_id"))
            await self._client.post(f"/api/events/{event_id}/ack")
            return True
        result = await self.ctx.maisaka.proactive.trigger(
            OWNER_SESSION,
            render_notice(event),
            reason="本地电脑任务有结果了",
            metadata={"job_id": event.get("job_id"), "status": event.get("status")},
        )
        if not (isinstance(result, dict) and result.get("success")):
            log.warning("主动任务没有交出去：%s", result)
            return False
        await self._client.post(f"/api/events/{event_id}/ack")
        log.info("任务 %s 的结果已交给 Maisaka", event.get("job_id"))
        return True

    # ── tools (owner's private chat only) ─────────────────────────────────
    async def _call(self, name: str, stream_id: str, **args: Any) -> dict[str, Any]:
        if stream_id and stream_id != OWNER_SESSION:  # allowed_session already hides it elsewhere; belt and braces
            return {"success": False, "content": "这个工具只能在主人私聊里用。"}
        try:
            response = await self._client.post(f"/api/tools/{name}", json=args)
            response.raise_for_status()
            return {"success": True, **response.json()}
        except Exception as error:
            log.warning("调用网关 %s 失败：%s", name, error)
            return {"success": False, "content": f"任务网关连不上：{type(error).__name__}"}

    @Tool(
        "submit_local_task",
        description=(
            "把一件要在他本地电脑上做的事派给他电脑后台的 DSH 去跑：看代码、跑测试、整理文件、查东西写进文件。"
            "立刻返回，不用等；做完会自动通知你，你再告诉他。只有他明确要你在他电脑上做事时才用，聊天不用。"
        ),
        parameters=[
            ToolParameterInfo(name="instruction", param_type=ToolParamType.STRING, required=True,
                              description="要做的事，写清楚、具体，像交代给一个助手。"),
            ToolParameterInfo(name="workspace", param_type=ToolParamType.STRING, required=False,
                              description="在哪个文件夹做：worker.toml 里配的别名，比如 default（默认工作区）。不确定就用 default。"),
        ],
        platforms="qq",
        chat_scope="private",
        allowed_session=[OWNER_SESSION],
        visibility="visible",
    )
    async def tool_submit_local_task(self, instruction: str = "", workspace: str = "default", stream_id: str = "",
                                     **kwargs: Any) -> dict[str, Any]:
        now = time.monotonic()
        text = (instruction or "").strip()
        self._failed_submits = [t for t in self._failed_submits if now - t < 120]
        if len(self._failed_submits) >= 2:
            return {"success": False, "content": "刚才连着两次没派出去。别再调用这个工具了，直接跟他说这次没派成。"}
        if not text:
            self._failed_submits.append(now)
            return {"success": False, "content": "instruction 是空的：要把他让做的事写进 instruction 参数里再调用一次；还是不行就直接跟他说没派成。"}
        last = self._recent_submits.get(text)
        if last and now - last[0] < 120:
            return {"success": True, "status": "queued", "job_id": last[1],
                    "content": f"这件事刚派过了（任务 {last[1]}），不用再派，等结果就行。"}
        result = await self._call("submit_dsh_task", stream_id, instruction=text,
                                  workspace=(workspace or "default").strip(), chat_id=SECRETS["owner_chat"])
        if result.get("success"):
            status = result.get("status")
            if status == "queued":
                self._recent_submits[text] = (now, str(result.get("job_id")))
            else:
                self._failed_submits.append(now)
            result["content"] = {
                "queued": f"已派给他电脑后台（任务 {result.get('job_id')}），做完会自动通知。现在先回他一句，不要再派一次。",
                "offline": "他电脑现在不在线（没开机或没联网），派不了。直接告诉他，别再试。",
            }.get(status, f"没派出去：{result.get('reason', status)}。不要原样重试。")
        else:
            self._failed_submits.append(now)
        return result

    @Tool(
        "get_local_task_status",
        description="查一个已经派到他电脑上的任务现在怎样了（只给简短摘要）。一般不用查，结果会自己回来。",
        parameters=[ToolParameterInfo(name="job_id", param_type=ToolParamType.STRING, required=True,
                                      description="派任务时拿到的任务编号。")],
        platforms="qq",
        chat_scope="private",
        allowed_session=[OWNER_SESSION],
        visibility="visible",
    )
    async def tool_get_local_task_status(self, job_id: str = "", stream_id: str = "", **kwargs: Any) -> dict[str, Any]:
        result = await self._call("get_dsh_task_status", stream_id, job_id=job_id)
        if result.get("success"):
            result["content"] = f"任务状态：{STATUS_WORDS.get(str(result.get('status')), result.get('status'))}" + (
                f"；摘要：{result['summary']}" if result.get("summary") else "")
        return result

    @Tool(
        "check_local_computer",
        description="看他的电脑现在在不在线、能不能接活。",
        platforms="qq",
        chat_scope="private",
        allowed_session=[OWNER_SESSION],
        visibility="visible",
    )
    async def tool_check_local_computer(self, stream_id: str = "", **kwargs: Any) -> dict[str, Any]:
        result = await self._call("check_local_worker", stream_id)
        if result.get("success"):
            result["content"] = ("他电脑在线，" + ("正在忙一个任务。" if result.get("active_jobs") else "空着。")) \
                if result.get("online") else "他电脑现在不在线。"
        return result


def create_plugin() -> QQCompanionTasksPlugin:
    return QQCompanionTasksPlugin()
