"""语音插件里不依赖 maibot_sdk 的部分：清理要念的正文、在非主人会话里拿掉 reply 的 voice 参数。"""

from __future__ import annotations

import json
import re
from typing import Any

# reply 工具里语音参数的名字。MaiBot 1.4.8 叫 attach_voice（builtin_tool/reply.py）；
# 第一版写成了 voice，结果什么都没匹配上：私聊限制和说明都没生效（11-25 18:50 发现）。
VOICE_KEYS = ("attach_voice", "voice")

# 每句语音按情绪选一条 TTS 指令。日常那条是试听挑出来的；其余都在 C 的基础上改。
# 只写正面的说话方式，不写任何声学、场景、角色的词（写了会引出混响或腔调，见 plugin.py 说明）。
MOODS: dict[str, str] = {
    "日常": "像跟很熟的朋友聊天，语气温和放松，声音软一点，句尾轻轻带过。",
    "开心": "像跟很熟的朋友聊天，心情很好，语气轻快上扬，带点笑意。",
    # 第一版「开玩笑…带点坏笑」三次都有混响（220–290 ms），改成更平的说法
    "调侃": "像跟很熟的朋友随口逗一句，语气轻松随意，带一点笑意，句尾轻轻带过。",
    "关心": "像在关心很熟的朋友，语气温柔，语速放慢，声音轻一点。",
    "不耐烦": "像跟很熟的朋友有点不耐烦地抱怨，语气直一点，语速稍快，但不凶。",
    "委屈": "像有点委屈地跟很熟的朋友说话，语气低一点，慢一点，声音轻一点。",
    "困": "像困了跟很熟的朋友说话，语气懒懒的，慢一点，带点倦意。",
    "害羞": "像被夸了有点不好意思，声音小一点，语速稍快，句尾含糊带过。",
}
DEFAULT_MOOD = "日常"


def mood_prompt(text: str) -> str:
    names = "、".join(MOODS)
    return (f"下面是一个女生要用语音发给熟人朋友的一句话。判断她说这句话时的情绪，只能从这些里选一个：{names}。\n"
            f"拿不准就选{DEFAULT_MOOD}。只回答情绪的名字，不要别的字。\n\n这句话：{text}")


def parse_mood(response: str) -> str:
    """从模型回答里找出情绪名；找不到就是日常。较长的名字先匹配。"""
    response = (response or "").strip()
    for name in sorted(MOODS, key=len, reverse=True):
        if name in response:
            return name
    return DEFAULT_MOOD


_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")
_BRACKETS = re.compile(r"\[[^\]]{0,20}\]|【[^】]{0,20}】|（[^）]{0,20}）|\([^)]{0,20}\)")


def speakable(text: str) -> str:
    """去掉表情、括号里的旁白和破折号，换行变成停顿。"""
    text = _BRACKETS.sub("", _EMOJI.sub("", text or ""))
    text = text.replace("——", "，").replace("—", "，").replace("~", "").replace("～", "")
    text = re.sub(r"\s*\n+\s*", "，", text)
    return re.sub(r"[，,]{2,}", "，", text).strip(" ，,")


def _edit_voice_param(tool_definitions: list[Any], description: str | None,
                      enum: list[str] | None = None) -> tuple[list[Any], bool]:
    """改 reply 工具的 voice 参数：description 为 None 时删掉它，否则换掉它的说明（给了 enum 就连可选值一起换）。
    兼容 {"type":"function","function":{...}} 和裸 {...} 两种写法。"""
    changed = False
    result = []
    for tool in tool_definitions:
        wrapped = isinstance(tool, dict) and isinstance(tool.get("function"), dict)
        fn = tool["function"] if wrapped else tool
        if isinstance(fn, dict) and fn.get("name") == "reply":
            params = fn.get("parameters") or {}
            props = params.get("properties") or {}
            keys = [k for k in VOICE_KEYS if k in props]
            if keys:
                if description is None:
                    params = {**params, "properties": {k: v for k, v in props.items() if k not in keys}}
                    if isinstance(params.get("required"), list):
                        params["required"] = [k for k in params["required"] if k not in keys]
                else:
                    extra = {"enum": list(enum)} if enum else {}
                    params = {**params, "properties": {
                        **props, **{k: {**props[k], "description": description, **extra} for k in keys}}}
                fn = {**fn, "parameters": params}
                tool = {**tool, "function": fn} if wrapped else fn
                changed = True
        result.append(tool)
    return result, changed


def strip_voice_param(tool_definitions: list[Any]) -> tuple[list[Any], bool]:
    """从 reply 工具定义里删掉 voice 参数。"""
    return _edit_voice_param(tool_definitions, None)


def describe_voice_param(tool_definitions: list[Any], description: str,
                         enum: list[str] | None = None) -> tuple[list[Any], bool]:
    """换掉 reply 工具 voice 参数的说明（MaiBot 自带的是「平时省略」，她就从来不用）。"""
    return _edit_voice_param(tool_definitions, description, enum)


def force_voice_only(output_items: list[Any]) -> tuple[list[Any], int]:
    """把 planner 输出里 reply 的 attach_voice=with_text 改成 voice_only。返回 (新列表, 改了几处)。
    实测她每次发语音都选 with_text（同一句话文字和语音各发一遍），说明里写了 voice_only 也没用。"""
    changed = 0
    result = []
    for item in output_items or []:
        call = item.get("tool_call") if isinstance(item, dict) else None
        if isinstance(call, dict) and (call.get("func_name") or call.get("name")) == "reply":
            key = "args" if "args" in call else "arguments"
            args = call.get(key)
            as_text = isinstance(args, str)
            if as_text:
                try:
                    args = json.loads(args)
                except ValueError:
                    args = None
            if isinstance(args, dict):
                hits = [k for k in VOICE_KEYS if args.get(k) == "with_text"]
                if hits:
                    args = {**args, **{k: "voice_only" for k in hits}}
                    call = {**call, key: json.dumps(args, ensure_ascii=False) if as_text else args}
                    item = {**item, "tool_call": call}
                    changed += len(hits)
        result.append(item)
    return result, changed
