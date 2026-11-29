"""称呼：主人叫什么、她叫什么、一句话人设。settings.json 里的 owner_name / bot_name / persona_brief，插件加载时 configure()。

各模块在拼提示词时读 names.OWNER / names.BOT / names.BRIEF（运行时读，不要在模块顶层拼进常量）。
"""

from __future__ import annotations

from typing import Any

OWNER = "主人"
BOT = "伊蕾娜"
BRIEF = "性子像《魔女之旅》的伊蕾娜（聪明、嘴上不饶人、爱钱会算账）"


def configure(settings: dict[str, Any]) -> None:
    global OWNER, BOT, BRIEF
    OWNER = str(settings.get("owner_name") or OWNER)
    BOT = str(settings.get("bot_name") or BOT)
    BRIEF = str(settings.get("persona_brief") or BRIEF)
