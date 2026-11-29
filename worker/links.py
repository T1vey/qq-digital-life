"""Worker 这边的读链接：从网关领一个读链接请求，用他电脑上的 opencli（走他 Chrome 里已登录的账号）读，交回原始输出。

- 只跑白名单里的只读命令（OPENCLI），目标按格式再校验一遍；argv 直接传给进程，不经过 shell。
- opencli 要他的 Chrome 开着、OpenCLI 扩展连上；没连上 opencli 会报错，原样交回，云上那边会退回自己读。
- 每次最多 25 秒，超时就杀掉。窗口用 background，不抢他的焦点。
"""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import sys
from typing import Any

log = logging.getLogger("worker.links")
RUN_TIMEOUT = 25.0
MAX_OUT = 12_000

# 读法 → (目标格式, opencli 参数；{t} 是目标)。和 gateway/links.py 的 KINDS 一一对应，这里是最后一道关。
OPENCLI: dict[str, tuple[re.Pattern[str], list[str]]] = {
    "bili_summary": (re.compile(r"^BV[0-9A-Za-z]{10}$"), ["bilibili", "summary", "{t}"]),
    "bili_subtitle": (re.compile(r"^BV[0-9A-Za-z]{10}$"), ["bilibili", "subtitle", "{t}"]),
    "xhs_note": (re.compile(r"^https://www\.xiaohongshu\.com/(?:explore|discovery/item)/[0-9a-f]{24}(?:\?[\w=&%.\-]*)?$"),
                 ["xiaohongshu", "note", "{t}"]),
    "zhihu_question": (re.compile(r"^\d{1,20}$"), ["zhihu", "question", "{t}", "--limit", "3"]),
    "zhihu_answer": (re.compile(r"^\d{1,20}$"), ["zhihu", "answer-detail", "{t}", "--max-content", "4000"]),
    "weibo_post": (re.compile(r"^[0-9A-Za-z]{6,20}$"), ["weibo", "post", "{t}"]),
}


def build_argv(opencli: list[str], kind: str, target: str) -> list[str] | None:
    """白名单里的读法、目标格式对得上才返回 argv；否则 None。"""
    entry = OPENCLI.get(kind)
    if not opencli or entry is None or not entry[0].match(target or ""):
        return None
    pattern, args = entry
    del pattern
    return [*opencli, *(target if a == "{t}" else a for a in args), "-f", "json", "--window", "background"]


def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


async def run_opencli(opencli: list[str], kind: str, target: str, timeout: float = RUN_TIMEOUT) -> dict[str, Any]:
    argv = build_argv(opencli, kind, target)
    if argv is None:
        return {"ok": False, "error": "不在白名单里"}
    kwargs: dict[str, Any] = {"stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE,
                              "stdin": asyncio.subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        process = await asyncio.create_subprocess_exec(*argv, **kwargs)
    except OSError as error:
        return {"ok": False, "error": f"启动 opencli 失败：{error}"}
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return {"ok": False, "error": f"opencli 超过 {timeout:.0f} 秒"}
    stdout, stderr = _decode(out).strip(), _decode(err).strip()
    if process.returncode != 0 or not stdout:
        return {"ok": False, "error": (stderr or stdout or f"exit {process.returncode}")[-400:]}
    return {"ok": True, "text": stdout[:MAX_OUT]}
