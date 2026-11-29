"""Manual check from the VPS, the way MaiBot will call the gateway:

    docker compose exec -T gateway python /app/deploy/try_task.py "指令" [workspace] [chat_id]

Prints check_local_worker, the submit result, every status change, and the final status.
"""

import asyncio
import os
import sys
import time

from fastmcp import Client


async def main() -> None:
    instruction = sys.argv[1]
    workspace = sys.argv[2] if len(sys.argv) > 2 else "default"
    chat_id = sys.argv[3] if len(sys.argv) > 3 else ""
    async with Client("http://127.0.0.1:8787/mcp/", auth=os.environ["GATEWAY_MCP_TOKEN"]) as client:
        print("check:", (await client.call_tool("check_local_worker", {})).structured_content)
        started = time.monotonic()
        submitted = (await client.call_tool("submit_dsh_task", {"instruction": instruction, "workspace": workspace,
                                                                  "chat_id": chat_id})).structured_content
        print(f"submit ({time.monotonic() - started:.2f}s):", submitted)
        if submitted.get("status") != "queued":
            return
        last = None
        while time.monotonic() - started < 660:
            status = (await client.call_tool("get_dsh_task_status", {"job_id": submitted["job_id"]})).structured_content
            if status["status"] != last:
                print(f"{time.monotonic() - started:5.0f}s", status["status"])
                last = status["status"]
            if status["status"] not in ("queued", "dispatched", "running"):
                break
            await asyncio.sleep(2)
        print("final:", status)


asyncio.run(main())
