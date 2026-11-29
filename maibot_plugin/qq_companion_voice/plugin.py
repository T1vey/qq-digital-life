"""她的声音：Breeze TTS 2 的设计音色，语音回复只在主人私聊里开放。

- LLM Provider `breeze_voice`：MaiBot 的语音合成分工（model_task_config.tts）选中用这个 client_type 的模型后，
  reply 工具会多一个 voice 参数（voice_only / with_text）。合成走 Breeze 的 POST /v1/text-to-speech/{voice_id}。
- 去混响：Breeze 每次生成随机会带上混响。每句合成后用 dryness.decay_ms 量短语结尾的衰减，超过阈值就重来，
  最多 3 次，留最干的那次；总耗时超过上限就不再重试。
- 按情绪念：每句先用 utils 分工（DeepSeek flash，约 1 秒）判断情绪（voice_text.MOODS 里 8 种），
  再用那种情绪的指令合成。日常那条是他挑的 C（温和、软一点）；判断失败或超过 4 秒就按日常。
- 合成时在他那边显示「正在说话…」（settings.json 的 owner_qq）。
- 响度：挑完最干的那次，把说话部分提到 -19 dBFS（峰值不超过 -1，最多 +20 dB），只乘增益。
- 指令只写正面的说话方式。在指令里写「没有混响」「电话音质」这类词反而会把它们引出来（实测）。
- Hook `maisaka.planner.before_request`：不是主人私聊的会话，把 reply 的 voice 参数拿掉，群里和别人那里发不了语音；
  主人私聊里换掉 voice 参数的说明（自带的「平时省略」让她收到语音也只打字）。参数名在 1.4.8 里是 attach_voice。
- 失败兜底：MaiBot 里语音附件失败会把整条回复丢掉、重来一轮。所以合成失败后 10 分钟内不再给她语音选项，
  并在回复要求里提醒她打字回、别讲技术细节（18:50 那次代理挂了，她回了「插件一直报错」）。
- 没覆盖到的：planner 不调工具、直接写正文时走的 reply_supplement 自己拼语音参数，Hook 改不到。日志里 6 小时 0 次。
- Breeze 在境外，请求走容器的 HTTPS_PROXY（mihomo），trust_env=True。

配置在同目录 settings.json（不进仓库，chmod 600）：
  {"api_key": "brz_...", "owner_session": "...", "guidance_scale": 1.5, "moods": {"调侃": "...（可选，覆盖某种情绪的指令）"},
   "voices": {"breeze-tts-2": {"<voice_id>": "伊蕾娜"}}}
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from maibot_sdk import HookHandler, LLMProvider, MaiBotPlugin

from .dryness import decay_ms, normalize
from .voice_text import (DEFAULT_MOOD, MOODS, describe_voice_param, force_voice_only, mood_prompt, parse_mood,
                         speakable, strip_voice_param)

log = logging.getLogger("plugin.qq_companion_voice")
HERE = Path(__file__).resolve().parent
SETTINGS = json.loads((HERE / "settings.json").read_text(encoding="utf-8"))
OWNER_SESSION = str(SETTINGS["owner_session"]).strip()
# 情绪 → 指令；settings.json 里的 "moods" 可以覆盖或补充 voice_text.MOODS 的某几条
MOOD_INSTRUCTIONS: dict[str, str] = {**MOODS, **(SETTINGS.get("moods") or {})}
MOOD_TIMEOUT = 4.0  # 秒；判断情绪超时就按日常念
OWNER_QQ = str(SETTINGS.get("owner_qq") or "").strip()  # 合成时给他显示「正在说话…」；不填就不显示
GUIDANCE = float(SETTINGS.get("guidance_scale") or 1.5)
VOICES: dict[str, dict[str, str]] = SETTINGS["voices"]
MAX_CHARS = 200        # 一条语音大约 40 秒以内；更长的不念，让她打字
DRY_MS = 160.0         # 短语结尾衰减超过这个就算带混响
MAX_TRIES = 3
TIME_BUDGET = 25.0     # 秒；超过就用目前最干的那次
BREAKER_SECONDS = 600  # 合成失败后这么久之内不再给她语音选项（MaiBot 里语音失败会把整条回复丢掉）
FALLBACK_HINT = "语音这会儿发不出去，这次打字回就行；别跟他提插件、报错、接口这些技术上的事。"
VOICE_HINT = str(SETTINGS.get("voice_hint") or (
    "他刚发的是语音，或者他让你发语音时，填 voice_only：这条只发语音、不发文字，正文写成一两句短的口语"
    "（念出来十秒以内）；其他时候省略，照常打字。"))


class QQCompanionVoicePlugin(MaiBotPlugin):
    def __init__(self) -> None:
        super().__init__()
        self._client = httpx.AsyncClient(
            base_url="https://api.breeze.blue/v1",
            headers={"xi-api-key": SETTINGS["api_key"], "content-type": "application/json"},
            timeout=httpx.Timeout(30.0, connect=8.0),
            trust_env=True,  # 走容器的 HTTPS_PROXY
        )
        self._failed_at = 0.0  # 上次合成失败的时间（monotonic）
        self._tasks: set[asyncio.Task[Any]] = set()

    def _breaker_open(self) -> bool:
        return self._failed_at > 0 and time.monotonic() - self._failed_at < BREAKER_SECONDS

    async def on_load(self) -> None:
        """Nothing to start: synthesis runs on demand."""

    async def on_unload(self) -> None:
        await self._client.aclose()

    async def on_config_update(self, scope: str, config_data: dict[str, Any], version: str) -> None:
        """No plugin config of its own (settings.json); nothing to reload."""
        del scope, config_data, version

    def _show_speaking(self) -> None:
        """语音只发给主人，合成时在他那边显示「正在说话…」。后台做，失败不影响合成。"""
        if not OWNER_QQ:
            return

        async def run() -> None:
            try:
                await asyncio.wait_for(self.ctx.api.call("adapter.napcat.system.set_input_status",
                                                         params={"user_id": int(OWNER_QQ), "event_type": 0}), 8)
            except Exception as error:
                log.warning("设置正在说话失败：%s: %s", type(error).__name__, error)

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _pick_mood(self, text: str) -> str:
        """用 utils 分工（DeepSeek flash）判断这句的情绪；出错或超时就按日常。"""
        try:
            result = await asyncio.wait_for(self.ctx.llm.generate(mood_prompt(text), task_name="utils"), MOOD_TIMEOUT)
            if not result.get("success"):
                raise RuntimeError(result.get("error") or "模型调用失败")
            mood = parse_mood(str(result.get("response") or ""))
        except Exception as error:
            log.warning("判断情绪失败，按%s念：%s: %s", DEFAULT_MOOD, type(error).__name__, error)
            mood = DEFAULT_MOOD
        return mood if mood in MOOD_INSTRUCTIONS else DEFAULT_MOOD

    async def _synth_once(self, model: str, voice: str, text: str, instructions: str) -> bytes:
        body: dict[str, Any] = {"text": text, "language_code": "zh", "model_id": model,
                                "voice_settings": {"guidance_scale": GUIDANCE}}
        if instructions:
            body["instructions"] = instructions
        response = await self._client.post(f"/text-to-speech/{voice}", params={"output_format": "wav_24000"}, json=body)
        if response.status_code != 200:
            raise RuntimeError(f"Breeze 合成失败 HTTP {response.status_code}: {response.text[:200]}")
        data = response.content
        if data[:4] != b"RIFF":
            raise RuntimeError("Breeze 没有返回 WAV")
        return data

    # ── provider ──────────────────────────────────────────────────────────
    @LLMProvider(
        "breeze_voice",
        name="Breeze 语音",
        description="Breeze TTS 2 合成（设计音色，自动挑干声）",
        formats={"tts": {model: {"label": model, "voices": voices} for model, voices in VOICES.items()}},
    )
    async def breeze_voice(self, operation: str, request: dict[str, Any]) -> dict[str, Any]:
        if operation != "audio_synthesis":
            raise ValueError(f"Breeze 语音只做语音合成，不支持 {operation}")
        model = str(request.get("model_identifier") or "breeze-tts-2")
        voice = str(request.get("voice_id") or "")
        text = speakable(str(request.get("text") or ""))
        if not text:
            raise ValueError("没有能念的正文")
        if len(text) > MAX_CHARS:
            raise ValueError(f"正文 {len(text)} 字，太长了不适合发语音")
        start = time.monotonic()
        self._show_speaking()
        mood = await self._pick_mood(text)
        instructions = MOOD_INSTRUCTIONS[mood]
        best: tuple[float, bytes] | None = None
        tries: list[str] = []
        for _ in range(MAX_TRIES):
            try:
                data = await self._synth_once(model, voice, text, instructions)
            except Exception as error:
                if best is not None:  # 已经有一次能用的，就用它
                    log.warning("重试合成失败，用已有的那次：%s", error)
                    break
                self._failed_at = time.monotonic()
                log.warning("合成失败，%d 分钟内不再给她语音选项：%s: %s", BREAKER_SECONDS // 60,
                            type(error).__name__, error)
                raise
            try:
                d = decay_ms(data)
            except Exception as error:  # 量不了就当不确定，但音频照样能用
                log.warning("混响测量失败：%s", error)
                d = float("inf")
            tries.append("?" if d == float("inf") else f"{d:.0f}")
            if best is None or d < best[0]:
                best = (d, data)
            if d <= DRY_MS or time.monotonic() - start > TIME_BUDGET:
                break
        assert best is not None
        audio, gain = best[1], 0.0
        try:
            audio, gain = normalize(audio)
        except Exception as error:  # 调不了响度就用原样
            log.warning("响度调整失败，用原样：%s", error)
        log.info("合成语音 %d 字，情绪=%s，%d 次（衰减 %s ms），响度 +%.1f dB，用时 %.1fs", len(text), mood, len(tries),
                 "/".join(tries), gain, time.monotonic() - start)
        return {"media_type": "audio/wav", "audio_base64": base64.b64encode(audio).decode("ascii")}

    # ── private-only gate ────────────────────────────────────────────────
    @HookHandler(
        "maisaka.planner.before_request",
        name="voice_private_only",
        description="不是主人私聊时，把 reply 的 voice 参数拿掉",
        timeout_ms=2000,
    )
    async def voice_private_only(self, session_id: str = "", tool_definitions: list[Any] | None = None,
                                 **kwargs: Any) -> dict[str, Any]:
        if not tool_definitions:
            return {"action": "continue"}
        if session_id == OWNER_SESSION and not self._breaker_open():
            # 只留 voice_only：真人发语音不会把同一句再打一遍字
            new_defs, changed = describe_voice_param(tool_definitions, VOICE_HINT, enum=["voice_only"])
        else:
            new_defs, changed = strip_voice_param(tool_definitions)
        if not changed:
            return {"action": "continue"}
        return {"action": "continue",
                "modified_kwargs": {**kwargs, "session_id": session_id, "tool_definitions": new_defs}}

    @HookHandler(
        "maisaka.planner.after_response",
        name="voice_only_no_text",
        description="她选了 with_text 也改成 voice_only（语音不再配一遍文字）",
        timeout_ms=2000,
    )
    async def voice_only_no_text(self, session_id: str = "", output_items: list[Any] | None = None,
                                 **kwargs: Any) -> dict[str, Any]:
        if session_id != OWNER_SESSION or not output_items:
            return {"action": "continue"}
        new_items, changed = force_voice_only(output_items)
        if not changed:
            return {"action": "continue"}
        log.info("她选了语音加文字，改成只发语音")
        return {"action": "continue",
                "modified_kwargs": {**kwargs, "session_id": session_id, "output_items": new_items}}

    @HookHandler(
        "maisaka.replyer.before_request",
        name="voice_fallback_hint",
        description="语音刚合成失败时，提醒她打字回、别讲技术细节",
        timeout_ms=2000,
    )
    async def voice_fallback_hint(self, session_id: str = "", extra_prompt: str = "", **kwargs: Any) -> dict[str, Any]:
        if session_id != OWNER_SESSION or not self._breaker_open():
            return {"action": "continue"}
        merged = f"{extra_prompt}\n{FALLBACK_HINT}" if extra_prompt.strip() else FALLBACK_HINT
        return {"action": "continue",
                "modified_kwargs": {**kwargs, "session_id": session_id, "extra_prompt": merged}}


def create_plugin() -> QQCompanionVoicePlugin:
    return QQCompanionVoicePlugin()
