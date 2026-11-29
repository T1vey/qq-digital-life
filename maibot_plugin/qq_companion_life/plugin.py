"""她的日子：每天一张围着他转的日程表，到了「功课」时段真的替他去听/看他喜欢的东西，偶尔主动找他说两句。

- 日程：每天早上 6 点后第一次检查时，用 utils 任务（DeepSeek flash）排一张 00:00–24:00 的日程，里面有 1–2 段功课；失败就用兜底模板。
- 功课（homework_logic.py / homework.py）：进了功课时段，挑一个他最近提过的、或者他兴趣里的东西，去 B站 找；
  歌就把音频交给多模态模型听编曲，视频就读简介和热评；然后用她自己的口气写两三句笔记、此刻的心情、要不要告诉他。
  笔记写进长期记忆（只在他私聊里想得起来），回复时也带上；觉得他会喜欢，下一次主动搭话就拿它当话题，并可以把视频发给他。
- 回复时：replyer.before_request Hook 追加「此刻在做什么、今天早些时候做了什么、最近做的功课、现在的心情」。
- 主动：约每分钟检查一次，满足 life_logic.should_ping 的门槛才发起一轮主动任务；有想跟他说的功课时概率调高一点。
- 聊天里听歌：工具 listen_to_song（只在他私聊），他发歌、问她听没听过、让她听时，当场把音频交给多模态模型听，返回听歌笔记。
- 关于他：每 30 分钟从记忆读一次他的人物画像、从 QQ 读一次她自己的昵称和签名，回复时在他私聊里带上。
- 看视频：工具 watch_video（只在他私聊），B站（YouTube 打不开，改读文字）。先返回「开始看了」让她回一句，后台把画面和声音交给多模态模型看，
  看完发起一次主动任务，把看到的交给她跟他聊（watch_logic.py）。
- 读懂他、说得有趣（style_logic.py，只在他私聊）：planner 的 reply 工具里 chat_anlyze 的说明换成「先读他话底下的意思、
  带上记得的关于他的事、写想怎么接」；replyer 收到「简短表达」时换成「正常回复」，长短交给 bot_config 的 reply_style。
- 上网（research_logic.py）：MaiBot 自带的 web_search / web_fetch 只在他私聊里直接给她用；功课多一类「上网读」。
- 小助理（assistant_logic.py）：有时间的事用 MaiBot 自带的 schedule（他私聊里换了说明），没时间的用工具 notebook 记；
  回复时带上没办完的几条，主动搭话时可能顺嘴问一条记了好几天的待办。
- 她和他之间（bond_logic.py）：每天清早整理一次对他的画像、亲近程度（每次最多 ±8，可以变冷）和此刻的感觉，写进记忆；
  回复时带上，外加时间感（几点、这段聊天从什么时候开始、隔了多久、认识第几天）。
- 别老套、偶尔惊喜（fresh_logic.py）：回复时告诉她最近的口头禅和套路（utils 模型每 30 分钟挑一次）、这段聊天提过作息就别再提；
  约 1/7 的回复抽一个「来点意外」的接法；白天主动搭话一天最多一次换成惊喜（自己挑歌、语音、网络那边的小事、好奇的问题……）。

手动开关（在插件目录 touch，下一次检查生效，文件随即删除）：
  force_ping     跳过门槛主动找他一次
  replan         重排今天
  homework_now   马上做一次功课（不管是不是功课时段；不算今天的次数上限）；文件里写 music / video / read 就只做这一类
  reflect_now    马上整理一次对他的印象和感觉（平时每天清早一次）

配置在同目录 settings.json（不进仓库）：
  见 settings.example.json。
他的兴趣在同目录 interests.json（可选，改了下一次功课就生效）；运行状态在 state.json。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import fields
from datetime import datetime
from pathlib import Path
from typing import Any

from maibot_sdk import HookHandler, MaiBotPlugin, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType

from .followup_logic import (
    FollowupState,
    already_followed_up,
    due_followups,
    followup_extract_prompt,
    followup_intent,
    followup_reply_prompt,
    mark_followup_asked,
    merge_followups,
    parse_followups,
    should_scan_followups,
)
from . import names
from .homework import HomeworkIO
from .homework_logic import (
    CHAT_LISTEN_MAX_SECONDS,
    DEFAULT_INTERESTS,
    HomeworkState,
    about_him_prompt,
    already_mentioned_in_chat,
    article_material,
    bvid_from,
    chat_listen_prompt,
    choose_task,
    consume_share,
    fallback_queries,
    find_recent_song_url,
    homework_due,
    homework_prompt,
    is_ncm_short_link,
    listen_prompt,
    listen_result,
    live_share,
    live_shares,
    make_entry,
    memory_text,
    mentions_prompt,
    ncm_song_id,
    note_prompt,
    parse_focus_timestamp,
    parse_mentions,
    parse_note,
    pick_article,
    pick_music_match,
    pick_video,
    profile_lines,
    queue_mentions,
    record_done,
    share_intent,
    share_ref,
    skip_mention,
    video_digest,
)
from .assistant_logic import (
    NotebookState,
    add_item,
    find_item,
    finish_item,
    item_line,
    memory_line,
    notebook_prompt,
    open_items,
    remove_item,
    rewrite_schedule_desc,
    stale_item,
)
from .budget_logic import (
    SEARCH_PRICE,
    allows,
    budget_level,
    budget_note,
    month_model_spend,
    month_search_count,
)
from .bond_logic import (
    BondState,
    apply_reflection,
    bond_prompt,
    parse_reflection,
    portrait_memory_text,
    reflect_due,
    reflect_prompt,
    session_shape,
    time_prompt,
)
from .fresh_logic import (
    fresh_prompt,
    habits,
    habits_prompt,
    parse_habits,
    pick_surprise,
    surprise_due,
    surprise_hint,
    surprise_intent,
)
from .research_logic import drop_web_calls, scope_web_tools, strip_web_reminder
from .style_logic import loosen_reply_style, rewrite_analyze_param
from .watch_logic import (
    WATCH_RULES,
    estimate_seconds,
    is_short_link,
    parse_target,
    pick_page,
    pick_streams,
    stream_urls,
    watch_failed_intent,
    watch_intent,
    watch_prompt,
    watch_started,
)
from .life_logic import (
    PingState,
    Slot,
    current_slot,
    fallback_plan,
    hm,
    life_prompt,
    next_plan_due,
    night_hint,
    parse_plan,
    ping_intent,
    plan_prompt,
    record_ping,
    should_ping,
    unanswered_hint,
)

log = logging.getLogger("plugin.qq_companion_life")
HERE = Path(__file__).resolve().parent
SETTINGS = json.loads((HERE / "settings.json").read_text(encoding="utf-8"))
try:
    _SECRETS = json.loads((HERE / "secrets.json").read_text(encoding="utf-8"))
except FileNotFoundError:
    _SECRETS = {}
except Exception:
    _SECRETS = {}
names.configure(SETTINGS)
OWNER_SESSION = str(SETTINGS["owner_session"]).strip()
BOT_USER_ID = str(SETTINGS["bot_user_id"]).strip()
OWNER_QQ = str(SETTINGS.get("owner_qq") or "").strip()
OWNER_PERSON = str(SETTINGS.get("owner_person_id") or "").strip()
RULES: dict[str, Any] = dict(SETTINGS.get("rules") or {})
HW_RULES: dict[str, Any] = dict(SETTINGS.get("homework_rules") or {})
FOLLOWUP_RULES: dict[str, Any] = dict(SETTINGS.get("followup_rules") or {})
STATE_FILE = HERE / "state.json"
INTERESTS_FILE = HERE / "interests.json"
FORCE_FILE = HERE / "force_ping"
REPLAN_FILE = HERE / "replan"
HOMEWORK_FILE = HERE / "homework_now"
FOLLOWUP_FILE = HERE / "followup_now"
REFLECT_FILE = HERE / "reflect_now"
DEBUG_FILE = HERE / "debug_messages"
TICK_SECONDS = 60
ABOUT_REFRESH_SECONDS = 30 * 60
LISTEN_DAILY_CAP = 30
BUDGET_RULES_OVERRIDE: dict[str, Any] = {"monthly_yuan": float(SETTINGS.get("monthly_budget_yuan") or 30.0)}
BUDGET_REFRESH_SECONDS = 600
DB_PATH = f"/MaiMBot/bots/{SETTINGS.get('bot_id') or ''}/data/MaiBot.db"
CATALOG_PATH = Path("/MaiMBot/host/model_catalog.toml")


def load_interests() -> dict[str, Any]:
    try:
        data = json.loads(INTERESTS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("topics"):
            return data
    except FileNotFoundError:
        pass
    except Exception as error:
        log.warning("interests.json 读不了，用默认的：%s", error)
    return DEFAULT_INTERESTS


def _text_of(message: dict[str, Any]) -> str:
    for key in ("processed_plain_text", "display_message", "plain_text", "text"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    return ""


def _timestamp(value: Any) -> float | None:
    """消息时间：秒数，或「2026-11-25 15:13:47(.000000)」这种本地时间字符串。"""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text.replace("T", " ")).timestamp()
    except ValueError:
        return None


def _sender(message: dict[str, Any]) -> str:
    user = ((message.get("message_info") or {}).get("user_info") or {})
    return str(user.get("user_id") or message.get("user_id") or "")


def _load_dc(cls: type[Any], raw: Any) -> Any:
    if not isinstance(raw, dict):
        return cls()
    valid = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in raw.items() if k in valid})


class QQCompanionLifePlugin(MaiBotPlugin):
    def __init__(self) -> None:
        super().__init__()
        self._task: asyncio.Task[None] | None = None
        self._hw_task: asyncio.Task[None] | None = None
        self._followup_task: asyncio.Task[None] | None = None
        self._plan: list[Slot] = []
        self._plan_day = ""
        self._plan_source = ""
        self._recent_days: list[list[str]] = []
        self._ping = PingState()
        self._hw = HomeworkState()
        self._followups = FollowupState()
        self._io = HomeworkIO(bot_id=str(SETTINGS.get("bot_id") or ""),
                              owner_chat=str(SETTINGS.get("memory_chat_id") or OWNER_SESSION),
                              proxy=str(SETTINGS.get("proxy") or ""),
                              bili_cookie=str(_SECRETS.get("bili_cookie") or ""),
                              ncm_cookie=str(_SECRETS.get("ncm_cookie") or ""),
                              on_cost=self._record_cost)
        self._about: list[str] = []
        self._me: dict[str, str] = {}
        self._about_at = 0.0
        self._listen_lock = asyncio.Lock()
        self._listen_day, self._listen_count = "", 0
        self._watch_task: asyncio.Task[None] | None = None
        self._watch_day, self._watch_count = "", 0
        self._bond = BondState()
        self._notes = NotebookState()
        self._reflect_task: asyncio.Task[None] | None = None
        self._session_start: float | None = None
        self._gap_before: float | None = None
        self._last_his_ts: float | None = None
        self._habits: dict[str, Any] = {}
        self._noticed: list[str] = []
        self._noticed_at = 0.0
        self._noticed_count = -1
        self._habit_task: asyncio.Task[None] | None = None
        self._budget: dict[str, Any] = {"month": "", "plugin_yuan": 0.0, "items": {}}
        self._budget_level = "normal"
        self._budget_spent = 0.0
        self._budget_at = 0.0
        self._load_state()

    # ── state ─────────────────────────────────────────────────────────────
    def _load_state(self) -> None:
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as error:
            log.warning("state.json 读不了，从头开始：%s", error)
            return
        self._plan = [_load_dc(Slot, s) for s in data.get("plan", [])]
        self._plan_day = data.get("plan_day", "")
        self._plan_source = data.get("plan_source", "")
        self._recent_days = data.get("recent_days", [])
        self._ping = _load_dc(PingState, data.get("ping"))
        self._hw = _load_dc(HomeworkState, data.get("homework"))
        self._followups = _load_dc(FollowupState, data.get("followups"))
        self._bond = _load_dc(BondState, data.get("bond"))
        self._notes = _load_dc(NotebookState, data.get("notebook"))
        if isinstance(data.get("budget"), dict):
            self._budget = {**self._budget, **data["budget"]}

    def _save_state(self) -> None:
        data = {
            "plan_day": self._plan_day,
            "plan_source": self._plan_source,
            "plan": [s.to_dict() for s in self._plan],
            "recent_days": self._recent_days[-3:],
            "ping": self._ping.__dict__,
            "homework": self._hw.__dict__,
            "followups": self._followups.__dict__,
            "bond": self._bond.__dict__,
            "notebook": self._notes.__dict__,
            "budget": self._budget,
        }
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, STATE_FILE)

    # ── lifecycle ─────────────────────────────────────────────────────────
    async def on_load(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="qq-companion-life")

    async def on_unload(self) -> None:
        for task in (self._habit_task, self._reflect_task, self._watch_task, self._followup_task, self._hw_task, self._task):
            if task:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        await self._io.aclose()

    async def on_config_update(self, scope: str, config_data: dict[str, Any], version: str) -> None:
        """No plugin config of its own (settings.json); nothing to reload."""
        del scope, config_data, version

    async def _loop(self) -> None:
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.warning("生活循环出错：%s", error)
            await asyncio.sleep(TICK_SECONDS)

    async def _tick(self) -> None:
        now = datetime.now()
        replan = REPLAN_FILE.exists()
        if replan:
            REPLAN_FILE.unlink(missing_ok=True)
        if replan or next_plan_due(self._plan_day, now):
            await self._make_plan(now, keep_history=not replan)
        slot = current_slot(self._plan, now)
        if time.time() - self._about_at > ABOUT_REFRESH_SECONDS:
            await self._refresh_about()
        last_ts, last_from_bot = await self._last_message()
        if not last_from_bot and self._ping.consecutive_unanswered > 0:
            self._ping.consecutive_unanswered = 0
            self._save_state()

        # 这个月花了多少，决定今天能做哪些花钱的事
        if time.time() - self._budget_at >= BUDGET_REFRESH_SECONDS:
            await self._refresh_budget(now)

        # 时间感：这段聊天从什么时候开始、之前隔了多久、他上一句什么时候
        await self._refresh_time_context()

        # 每天整理一次对他的印象和感觉
        reflect_forced = REFLECT_FILE.exists()
        if reflect_forced:
            REFLECT_FILE.unlink(missing_ok=True)
        if not (self._reflect_task and not self._reflect_task.done()):
            due, why = (True, "手动触发") if reflect_forced else reflect_due(now, self._bond, last_ts)
            if due and not reflect_forced and not allows(self._budget_level, "reflect"):
                due = False
            if due:
                log.info("开始整理对他的印象（%s）", why)
                self._reflect_task = asyncio.create_task(self._reflect(), name="qq-companion-reflect")

        # 功课
        homework_forced, forced_kind = HOMEWORK_FILE.exists(), ""
        if homework_forced:
            try:  # 文件里写 music / video / read 就只做这一类
                forced_kind = HOMEWORK_FILE.read_text(encoding="utf-8").strip().lower()
            except OSError:
                forced_kind = ""
            forced_kind = forced_kind if forced_kind in ("music", "video", "read") else ""
            HOMEWORK_FILE.unlink(missing_ok=True)
        if not (self._hw_task and not self._hw_task.done()):
            if homework_forced:
                due, why = True, "手动触发"
            else:
                due, why = homework_due(now, slot, hm(slot.end) if slot else None, self._hw, last_ts, HW_RULES)
                if due and (not allows(self._budget_level, "homework")
                            or (self._budget_level == "saving" and self._hw.count_today >= 1)):
                    due = False
                    if (slot.start if slot else "") not in self._hw.slots_done:
                        log.info("这个月预算吃紧（%s），这段功课不做了", self._budget_level)
                        self._hw.slots_done.append((slot.start if slot else ""))
                        self._save_state()
            if due:
                log.info("开始做功课（%s）", why)
                self._hw_task = asyncio.create_task(
                    self._do_homework(slot, forced=homework_forced, kind=forced_kind), name="qq-companion-homework")

        # 挂念扫描（未完待续）
        followup_forced = FOLLOWUP_FILE.exists()
        if followup_forced:
            FOLLOWUP_FILE.unlink(missing_ok=True)
        if not (self._followup_task and not self._followup_task.done()):
            scan_gap = float(FOLLOWUP_RULES.get("scan_interval_hours", 4.0)) * 3600
            if followup_forced or (last_ts is not None and time.time() - self._followups.last_scan_ts >= scan_gap):
                his_ts = await self._latest_his_ts()
                scan_ok = followup_forced or should_scan_followups(now, self._followups, his_ts, last_ts, FOLLOWUP_RULES)[0]
                if scan_ok:
                    self._followup_task = asyncio.create_task(self._scan_followups(his_ts),
                                                              name="qq-companion-followups")

        # 主动搭话
        forced = FORCE_FILE.exists()
        if forced:
            FORCE_FILE.unlink(missing_ok=True)
        due_fups = due_followups(self._followups, now)
        share = live_share(self._hw, now, HW_RULES)
        rules = dict(RULES)
        if due_fups or share:
            rules["chance_per_tick"] = max(
                float(rules.get("chance_per_tick", 0.03)),
                float(HW_RULES.get("share_chance_per_tick", 0.08)),
            )
        if forced:
            ok, why = (slot is not None), "手动触发"
        elif not allows(self._budget_level, "ping"):
            ok, why = False, "预算用完"
        else:
            ok, why = should_ping(now, slot, self._ping, last_ts, last_from_bot, rules)
        if not ok:
            if forced:
                log.info("手动触发被拦下：日程还没排好")
            return

        bot_msgs = await self._bot_messages_recent(48, 120)
        dirty = False
        chosen_followup: dict[str, Any] | None = None
        for fup in due_fups:
            if already_followed_up(fup, bot_msgs):
                mark_followup_asked(self._followups, fup.get("key", ""))
                dirty = True
            elif chosen_followup is None:
                chosen_followup = fup
        chosen_share: dict[str, Any] | None = None
        for item in live_shares(self._hw, now, HW_RULES):
            if already_mentioned_in_chat(item, bot_msgs):
                consume_share(self._hw, share_ref(item))
                dirty = True
            elif chosen_share is None:
                chosen_share = item
        if dirty:
            self._save_state()

        hours = (time.time() - last_ts) / 3600 if last_ts else None
        chosen_surprise = ""
        if chosen_followup:
            intent = followup_intent(chosen_followup, now, hours)
            reason = "她记着他的事想顺嘴问一句"
            doing_label = f"问候《{chosen_followup['topic']}》"
        elif chosen_share:
            intent = share_intent(chosen_share, now, hours)
            reason = "她做功课找到了想跟他说的东西"
            doing_label = f"分享《{chosen_share['title']}》"
        elif allows(self._budget_level, "surprise") and surprise_due(now, self._bond.surprise_day):
            kind = pick_surprise(self._bond.surprise_kind)
            day_count = ((now.date() - datetime.fromtimestamp(self._bond.met_ts).date()).days + 1
                         if self._bond.met_ts else 0)
            intent = surprise_intent(kind, now, hours, day_count)
            reason = "她想给他一点小惊喜"
            doing_label = f"惊喜（{kind}）"
            chosen_surprise = kind
        else:
            intent = ping_intent(self._plan, now, hours)
            reason = "她自己想找他说两句"
            doing_label = slot.doing if slot else ""

        stale = stale_item(self._notes, now)
        if stale and not chosen_followup:
            intent = (f"{intent}\n他之前让你记着要做：{stale['text']}（{stale['at']} 记的），还没标办完；"
                      "合适就顺嘴问一句进度，不合适就别提。")
        if 9 <= now.hour < 23:
            intent = f"{intent}\n想用语音说也行，看你此刻的心情（reply 的语音参数），一两句短的。"
        unanswered = unanswered_hint(self._ping.consecutive_unanswered)
        if unanswered:
            intent = f"{intent}\n{unanswered}"
        hint = night_hint(now)
        if hint:
            intent = f"{intent}\n{hint}"
        result = await self.ctx.maisaka.proactive.trigger(
            OWNER_SESSION,
            intent,
            reason=reason,
            metadata={
                "source": "life",
                "forced": forced,
                "share": bool(chosen_share),
                "followup": bool(chosen_followup),
            },
        )
        if isinstance(result, dict) and result.get("success"):
            record_ping(self._ping, now, doing_label)
            if chosen_followup:
                mark_followup_asked(self._followups, chosen_followup.get("key", ""))
            elif chosen_share:
                consume_share(self._hw, share_ref(chosen_share))
            elif chosen_surprise:
                self._bond.surprise_day, self._bond.surprise_kind = now.strftime("%Y-%m-%d"), chosen_surprise
                log.info("这次主动搭话是个小惊喜：%s", chosen_surprise)
            self._save_state()
            tag = "，带着挂念" if chosen_followup else ("，带着功课" if chosen_share else "")
            log.info("主动搭话已交给 Maisaka（%s%s；今天第 %d 次）", why, tag, self._ping.count_today)
        else:
            log.warning("主动搭话没交出去：%s", result)

    async def _make_plan(self, now: datetime, keep_history: bool = True) -> None:
        if keep_history and self._plan and self._plan_day and self._plan_day != now.strftime("%Y-%m-%d"):
            self._recent_days = (self._recent_days + [[s.doing for s in self._plan]])[-3:]
        plan, source = None, "模型"
        about_him = str(load_interests().get("about_him") or "")
        for attempt in (1, 2):
            try:
                result = await self.ctx.llm.generate(plan_prompt(now, self._recent_days, about_him), task_name="utils")
                if not result.get("success"):
                    raise RuntimeError(result.get("error") or "模型调用失败")
                plan = parse_plan(str(result.get("response") or ""))
                break
            except Exception as error:
                log.warning("日程第 %d 次没排成：%s", attempt, error)
        if plan is None:
            plan, source = fallback_plan(now), "兜底模板"
        self._plan, self._plan_day, self._plan_source = plan, now.strftime("%Y-%m-%d"), source
        self._save_state()
        log.info("今天的日程排好了（%s）：%s", source,
                 " | ".join(f"{s.start} {'[功课] ' if s.homework else ''}{s.doing}" for s in plan))

    # ── 关于他 / 她自己的资料 ─────────────────────────────────────────────
    async def _refresh_about(self) -> None:
        self._about_at = time.time()
        if OWNER_PERSON:
            try:
                self._about = profile_lines(await self._io.profile_text(OWNER_PERSON))
            except Exception as error:
                log.warning("读他的人物画像失败：%s", error)
        try:
            result = await asyncio.wait_for(self.ctx.api.call(
                "adapter.napcat.account.get_stranger_info",
                user_id=int(BOT_USER_ID), no_cache=True), timeout=20)
            data = result if isinstance(result, dict) else {}
            for _ in range(2):  # 可能包了一层或两层 data
                if isinstance(data.get("data"), dict):
                    data = data["data"]
            nick = str(data.get("nickname") or data.get("nick") or "").strip()
            sign = str(data.get("long_nick") or data.get("longNick") or data.get("sign") or "").strip()
            if nick or sign:
                self._me = {"nickname": nick, "sign": sign}
            else:
                log.info("没取到她自己的 QQ 资料：%s", str(result)[:160])
        except Exception as error:
            log.warning("读她自己的 QQ 资料失败：%s: %s", type(error).__name__, error)
        if not (self._about and self._me):  # 刚重载时适配器可能还没连上，2 分钟后再试
            self._about_at = time.time() - ABOUT_REFRESH_SECONDS + 120
        log.info("关于他：画像 %d 条；她自己的 QQ 资料%s", len(self._about), "已取到" if self._me else "没取到")

    # ── 私聊记录 ──────────────────────────────────────────────────────────
    async def _private_messages(self, hours: float, limit: int) -> list[dict[str, Any]]:
        # 不用 message.get_recent：MaiBot 1.4.8 里它按时间筛的窗口对不上（库里存的是本地时间），11-25 实测一条也取不到。
        # 改成时间窗放到很宽、取最近 limit 条，自己按时间过滤。
        now = time.time()
        result = await self.ctx.call_capability("message.get_by_time_in_chat", chat_id=OWNER_SESSION,
                                                start_time=now - 30 * 86400, end_time=now + 2 * 86400,
                                                limit=limit, limit_mode="latest")
        # 1.4.8 的这个能力直接返回消息列表（不是 {"messages": [...]}）。11-26 才发现：之前一直按字典取，永远是 0 条，
        # 「他刚说过话」「最后一条是她发的」两道门槛其实一直没生效。两种形状都接。
        if isinstance(result, dict):
            messages = result.get("messages") or result.get("data") or []
        else:
            messages = result if isinstance(result, list) else []
        messages = [m for m in messages if isinstance(m, dict)]
        if DEBUG_FILE.exists():
            sample = messages[-1] if messages else {}
            log.info("调试：取到 %d 条；最后一条字段 %s；timestamp=%r；文字=%r", len(messages), sorted(sample.keys()),
                     sample.get("timestamp"), _text_of(sample)[:20])
        out = []
        for message in messages:
            ts = _timestamp(message.get("timestamp"))
            if ts is None:
                continue
            if now - ts <= hours * 3600 + 8 * 3600:  # 时间可能按本地时间存，多留 8 小时余量
                out.append({**message, "_ts": ts})
        out.sort(key=lambda m: m["_ts"])
        return out

    async def _last_message(self) -> tuple[float | None, bool]:
        """私聊里最后一条消息的时间，以及是不是她发的。"""
        try:
            messages = await self._private_messages(72, 5)
        except Exception as error:
            log.warning("读私聊最近消息失败：%s", error)
            return time.time(), True  # 读不到就当刚聊过，宁可不发
        if not messages:
            return None, False
        last = messages[-1]
        return last["_ts"], _sender(last) == BOT_USER_ID

    async def _chat_context(self) -> tuple[list[str], list[str], float | None]:
        """(他最近 48 小时的消息, 最近 10 句来回, 他上次说话是几小时前)。"""
        try:
            messages = await self._private_messages(48, 80)
        except Exception as error:
            log.warning("读私聊记录失败：%s", error)
            return [], [], None
        his, both, his_last = [], [], None
        if messages and not any(_text_of(m) for m in messages):
            log.warning("私聊消息里找不到文字字段，字段有：%s", sorted(messages[-1].keys()))
        for m in messages:
            text = _text_of(m)
            if not text:
                continue
            mine = _sender(m) == BOT_USER_ID
            stamp = datetime.fromtimestamp(m["_ts"]).strftime("%m-%d %H:%M")
            both.append(f"{'我' if mine else '他'}：{text[:80]}")
            if not mine:
                his.append(f"[{stamp}] {text[:160]}")
                his_last = m["_ts"]
        hours = (time.time() - his_last) / 3600 if his_last else None
        return his[-40:], both[-10:], hours

    def _record_cost(self, yuan: float, label: str) -> None:
        """插件自己直连花的钱（omni 听/看、功课里的搜索），按月累计。"""
        month = datetime.now().strftime("%Y-%m")
        if self._budget.get("month") != month:
            self._budget = {"month": month, "plugin_yuan": 0.0, "items": {}}
        self._budget["plugin_yuan"] = float(self._budget.get("plugin_yuan") or 0.0) + float(yuan)
        items = self._budget.setdefault("items", {})
        items[label] = round(float(items.get(label) or 0.0) + float(yuan), 5)
        self._budget_spent += float(yuan)
        log.info("花了 %.4f 元（%s）；这个月插件直连共 %.3f 元", yuan, label, self._budget["plugin_yuan"])
        self._save_state()

    async def _refresh_budget(self, now: datetime) -> None:
        self._budget_at = time.time()
        try:
            import tomllib
            catalog = tomllib.loads(CATALOG_PATH.read_text(encoding="utf-8"))
            identifiers = {m["name"]: (m.get("api_provider", ""), m.get("model_identifier", ""))
                           for m in catalog.get("models") or []}
            models = await asyncio.to_thread(month_model_spend, DB_PATH, now, identifiers)
            searches = await asyncio.to_thread(month_search_count, DB_PATH, now)
        except Exception as error:
            log.warning("这个月花销没算出来：%s", error)
            return
        if self._budget.get("month") != now.strftime("%Y-%m"):
            self._budget = {"month": now.strftime("%Y-%m"), "plugin_yuan": 0.0, "items": {}}
        spent = sum(models.values()) + float(self._budget.get("plugin_yuan") or 0.0) + searches * SEARCH_PRICE
        level = budget_level(spent, now, BUDGET_RULES_OVERRIDE)
        if level != self._budget_level or abs(spent - self._budget_spent) >= 0.5:
            top = "、".join(f"{k} {v:.2f}" for k, v in sorted(models.items(), key=lambda kv: -kv[1])[:3] if v >= 0.01)
            log.info("这个月花了 %.2f / %.0f 元（%s；插件直连 %.2f；搜索 %d 次）→ %s", spent,
                     BUDGET_RULES_OVERRIDE["monthly_yuan"], top or "没有", float(self._budget.get("plugin_yuan") or 0.0),
                     searches, level)
        self._budget_spent, self._budget_level = spent, level

    async def _refresh_time_context(self) -> None:
        try:
            messages = await self._private_messages(48, 120)
            stamps = [m["_ts"] for m in messages]
            self._session_start, self._gap_before = session_shape(stamps)
            his = [m["_ts"] for m in messages if _sender(m) != BOT_USER_ID]
            self._last_his_ts = his[-1] if his else self._last_his_ts
            mine = [(m["_ts"], _text_of(m)) for m in messages if _sender(m) == BOT_USER_ID and _text_of(m)]
            self._habits = habits(mine, self._session_start)
            # 每 30 分钟、她又多说了几条时，让 utils 模型挑一次口头禅和套路
            if (allows(self._budget_level, "habits") and len(mine) >= 15 and len(mine) != self._noticed_count
                    and time.time() - self._noticed_at >= 1800
                    and not (self._habit_task and not self._habit_task.done())):
                self._noticed_at, self._noticed_count = time.time(), len(mine)
                self._habit_task = asyncio.create_task(self._notice_habits([t for _, t in mine]),
                                                       name="qq-companion-habits")
            if not self._bond.met_ts:
                result = await self.ctx.call_capability("message.get_by_time_in_chat", chat_id=OWNER_SESSION,
                                                        start_time=0, end_time=time.time() + 86400,
                                                        limit=1, limit_mode="earliest")
                first = result if isinstance(result, list) else (result or {}).get("messages") or []
                ts = _timestamp(first[0].get("timestamp")) if first and isinstance(first[0], dict) else None
                if ts:
                    self._bond.met_ts = ts
                    self._save_state()
                    log.info("你们第一次说话是 %s", datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M"))
        except Exception as error:
            log.warning("时间感没更新：%s", error)

    async def _notice_habits(self, texts: list[str]) -> None:
        try:
            found = parse_habits(await self._llm(habits_prompt(texts), ("utils",)))
            self._noticed = found
            log.info("她最近的口头禅和套路：%s", " / ".join(found) or "没有")
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("没挑出口头禅：%s", error)

    async def _reflect(self) -> None:
        now = datetime.now()
        try:
            messages = await self._private_messages(26, 300)
            lines = []
            for m in messages:
                text = _text_of(m)
                if text:
                    who = "我" if _sender(m) == BOT_USER_ID else "他"
                    lines.append(f"[{datetime.fromtimestamp(m['_ts']):%m-%d %H:%M}] {who}：{text[:120]}")
            notes = [f"{d.get('at', '')[5:]} 《{d.get('title', '')}》：{d.get('note', '')}"
                     for d in self._hw.done if float(d.get("ts") or 0) >= now.timestamp() - 30 * 3600]
            prompt = reflect_prompt(lines, self._bond, str(load_interests().get("about_him") or ""), self._about,
                                    notes, [item_line(i) for i in open_items(self._notes)], now)
            refl = None
            for tasks in (("replyer",), ("planner",), ("utils",)):
                try:
                    refl = parse_reflection(await self._llm(prompt, tasks))
                    break
                except Exception as error:
                    log.warning("印象没整理成（%s）：%s", tasks[0], error)
            if refl is None:
                self._bond.updated_ts = now.timestamp() - 14 * 3600  # 隔几个小时再试
                self._save_state()
                return
            before = self._bond.closeness
            apply_reflection(self._bond, refl, now)
            self._save_state()
            log.info("整理完对他的印象：亲近 %d→%d｜感觉：%s（%s）｜想法：%s", before, self._bond.closeness,
                     self._bond.feeling, self._bond.feeling_why, self._bond.thought)
            try:
                task_id = await self._io.remember(portrait_memory_text(self._bond, now), name=f"impression_{now:%m%d}.md")
                log.info("印象写进记忆了（导入任务 %s）", task_id[:8])
            except Exception as error:
                log.warning("印象没写进记忆：%s", error)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("整理印象出错：%s: %s", type(error).__name__, error)

    async def _bot_messages_recent(self, hours: float = 48.0, limit: int = 120) -> list[tuple[float, str]]:
        try:
            messages = await self._private_messages(hours, limit)
        except Exception as error:
            log.warning("读她最近发的消息失败：%s", error)
            return []
        return [(m["_ts"], _text_of(m)) for m in messages if _sender(m) == BOT_USER_ID and _text_of(m)]

    async def _his_messages_recent(self, hours: float = 1.0, limit: int = 10) -> list[tuple[float, str]]:
        try:
            messages = await self._private_messages(hours, limit)
        except Exception as error:
            log.warning("读他最近发的消息失败：%s", error)
            return []
        return [(m["_ts"], _text_of(m)) for m in messages if _sender(m) != BOT_USER_ID and _text_of(m)]

    async def _latest_his_ts(self) -> float | None:
        try:
            messages = await self._private_messages(48, 30)
        except Exception as error:
            log.warning("读他最近发言时间失败：%s", error)
            return None
        his_ts = [m["_ts"] for m in messages if _sender(m) != BOT_USER_ID]
        return max(his_ts) if his_ts else None

    async def _scan_followups(self, latest_his_ts: float | None) -> None:
        now = datetime.now()
        try:
            _, both, _ = await self._chat_context()
            self._followups.last_scan_ts = time.time()
            if latest_his_ts:
                self._followups.last_his_ts = max(self._followups.last_his_ts, latest_his_ts)
            if both:
                existing = [str(i.get("topic") or "") for i in self._followups.items]
                raw = await self._llm(followup_extract_prompt(both, existing, now), ("utils",))
                found = parse_followups(raw, now, FOLLOWUP_RULES)
                added = merge_followups(self._followups, found, now, FOLLOWUP_RULES)
                log.info("挂念扫描完成：识别 %d 条，新记 %d 条（当前共 %d 条）",
                         len(found), added, len(self._followups.items))
            self._save_state()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("挂念扫描出错：%s: %s", type(error).__name__, error)

    # ── 功课 ──────────────────────────────────────────────────────────────
    async def _llm(self, prompt: str, tasks: tuple[str, ...]) -> str:
        last = ""
        for task in tasks:
            try:
                result = await self.ctx.llm.generate(prompt, task_name=task)
                if result.get("success") and str(result.get("response") or "").strip():
                    return str(result["response"])
                last = str(result.get("error") or "空回复")
            except Exception as error:
                last = f"{type(error).__name__}: {error}"
        raise RuntimeError(last)

    async def _find_article(self, query: str, done_refs: set[str]) -> dict[str, Any] | None:
        """网上搜一次（MaiBot 统一联网服务），挑一篇没读过的；别的结果留着当旁证。"""
        found = await self.ctx.web.search(query[:120], max_results=6)
        self._record_cost(SEARCH_PRICE, "功课搜索")
        hits = list((found or {}).get("results") or [])
        article = pick_article(hits, done_refs)
        log.info("功课上网搜「%s」：%d 条结果，挑了 %s", query, len(hits),
                 f"《{article['title']}》（{article['site']}）" if article else "没有合适的")
        if article:
            article["_hits"] = hits
        return article

    async def _read_article(self, article: dict[str, Any]) -> str:
        page = ""
        try:
            got = await self.ctx.web.fetch(article["url"])
            self._record_cost(SEARCH_PRICE, "功课读网页")
            page = str((got or {}).get("content") or "")
            log.info("读了《%s》正文 %d 字", article["title"], len(page))
        except Exception as error:
            log.warning("网页正文没读到（%s），只用摘要：%s", article["url"], error)
        return article_material(article, page, article.pop("_hits", []))

    async def _do_homework(self, slot: Slot | None, forced: bool = False, kind: str = "") -> None:
        now = datetime.now()
        slot_start = slot.start if (slot is not None and slot.homework and not forced) else ""
        interests = load_interests()
        try:
            his, both, hours_since_him = await self._chat_context()
            log.info("功课前读私聊：他最近 48 小时 %d 条，来回 %d 句", len(his), len(both))
            if his:
                try:
                    found = parse_mentions(await self._llm(mentions_prompt(his), ("utils",)), now)
                    added = queue_mentions(self._hw, found)
                    log.info("从他的消息里找到：%s（新排进 %d 个）", " / ".join(m.what for m in found) or "没有", added)
                    if added:
                        log.info("他最近提过、还没去听/看的：%s", " / ".join(m["what"] for m in self._hw.mentions))
                except Exception as error:
                    log.warning("没整理出他提过的东西：%s", error)

            done_refs = {share_ref(d) for d in self._hw.done}
            task, video = None, None
            for _ in range(3):
                task = choose_task(interests, self._hw, kind=kind)
                try:
                    if task.kind == "read":
                        video = await self._find_article(task.query, done_refs)
                    elif task.origin == "mention" and task.kind == "music":
                        # 他点名的歌：标题必须对得上，不能随便拿首热门的顶替
                        video = pick_music_match(await self._io.search(task.query), task.query, done_refs)
                    else:
                        video = pick_video(await self._io.search(task.query), task.kind, done_refs)
                except Exception as error:
                    log.warning("功课搜索失败（%s）：%s", task.query, error)
                    video = None
                if video:
                    break
                if task.origin == "mention":
                    log.info("他提过的「%s」没搜到合适的，先放下", task.query)
                    skip_mention(self._hw)
            if not (task and video):
                log.warning("这次功课没找到东西")
                if slot_start:
                    self._hw.slots_done.append(slot_start)
                self._save_state()
                return

            material, listened = "", False
            if task.kind == "read":
                material = await self._read_article(video)
            else:
                view = await self._io.view(video["bvid"])
            if task.kind == "music":
                try:
                    audio, mime = await self._io.audio_with_mime(video["bvid"], int(view["cid"]))
                    material = await self._io.listen(audio, listen_prompt(video["title"], task.his_words),
                                                     mime_type=mime)
                    listened = not material.strip().startswith("不是歌")
                    log.info("听完了《%s》（音频 %d KB）", video["title"], len(audio) // 1024)
                except Exception as error:
                    log.warning("听歌没成（%s），改看简介和热评：%s", video["bvid"], error)
            if not listened and task.kind != "read":
                material = video_digest(view, await self._io.hot_comments(int(view.get("aid") or 0)))

            about_him = str(interests.get("about_him") or "")
            prompt = note_prompt(task, video, material, listened, about_him, both, hours_since_him, now)
            note = None
            for tasks in (("replyer",), ("utils",)):
                try:
                    note = parse_note(await self._llm(prompt, tasks))
                    break
                except Exception as error:
                    log.warning("功课笔记没写成（%s）：%s", tasks[0], error)
            if note is None:
                if slot_start:
                    self._hw.slots_done.append(slot_start)
                self._save_state()
                return

            entry = make_entry(task, video, listened, material, note, now)
            record_done(self._hw, entry, note, now, slot_start)
            if forced:
                self._hw.count_today = max(0, self._hw.count_today - 1)  # 手动的不占今天的次数
            verb = "读" if task.kind == "read" else ("听" if listened else "看")
            if slot is not None and slot.homework:
                slot.doing = f"做功课：{verb}了《{video['title'][:30]}》"
            self._save_state()
            log.info("功课做完：%s《%s》｜笔记：%s｜心情：%s｜想告诉他：%s",
                     verb, video["title"], note["note"], note.get("mood"),
                     " / ".join(note["say"]) if note["share"] else "不了")
            if task.kind == "music" and not listened:
                log.info("这首没真听到，只看了简介热评，不写进长期记忆")
                return
            try:
                task_id = await self._io.remember(memory_text(entry), name=f"homework_{now:%m%d_%H%M}.md")
                log.info("功课笔记写进记忆了（导入任务 %s）", task_id[:8])
            except Exception as error:
                log.warning("功课笔记没写进记忆：%s", error)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("功课出错：%s: %s", type(error).__name__, error)
            if slot_start and slot_start not in self._hw.slots_done:
                self._hw.slots_done.append(slot_start)
            self._save_state()

    # ── reply hook ────────────────────────────────────────────────────────
    @HookHandler(
        "maisaka.replyer.before_request",
        name="inject_life_state",
        description="把她此刻在做什么、最近做的功课、心情追加到回复要求里",
        timeout_ms=2000,
    )
    async def inject_life_state(self, extra_prompt: str = "", session_id: str = "", **kwargs: Any) -> dict[str, Any]:
        now = datetime.now()
        parts = [life_prompt(self._plan, now) if self._plan else ""]
        if session_id == OWNER_SESSION:  # 功课、挂念、心情、关于他只在他私聊里带上
            parts.append(homework_prompt(self._hw, now, HW_RULES))
            parts.append(followup_reply_prompt(self._followups, now))
            parts.append(about_him_prompt(str(load_interests().get("about_him") or ""), self._about, self._me))
            parts.append(bond_prompt(self._bond))
            parts.append(notebook_prompt(self._notes))
            parts.append(time_prompt(now, self._session_start, self._gap_before, self._last_his_ts, self._bond.met_ts))
            parts.append(fresh_prompt(self._habits, self._noticed))
            parts.append(budget_note(self._budget_level, self._budget_spent,
                                     float(BUDGET_RULES_OVERRIDE["monthly_yuan"])))
            surprise = surprise_hint() if allows(self._budget_level, "surprise") else ""
            if surprise:
                log.info("这条回复抽到了意外：%s", surprise[:40])
                parts.append(surprise)
        prompt = "\n".join(p for p in parts if p)
        out: dict[str, Any] = {**kwargs, "session_id": session_id, "extra_prompt": extra_prompt}
        changed = False
        if prompt:
            out["extra_prompt"] = f"{extra_prompt}\n{prompt}" if extra_prompt.strip() else prompt
            changed = True
        if session_id == OWNER_SESSION and isinstance(kwargs.get("reply_tool_args"), dict):
            args, loosened = loosen_reply_style(kwargs["reply_tool_args"])
            if loosened:
                out["reply_tool_args"] = args
                changed = True
        if not changed:
            return {"action": "continue"}
        return {"action": "continue", "modified_kwargs": out}

    @HookHandler(
        "maisaka.planner.before_request",
        name="read_him_first",
        description="他私聊里，让 planner 写 chat_anlyze 时先读他话底下的意思；联网工具只留给他私聊",
        timeout_ms=2000,
    )
    async def read_him_first(self, session_id: str = "", tool_definitions: list[Any] | None = None,
                             **kwargs: Any) -> dict[str, Any]:
        if not tool_definitions:
            return {"action": "continue"}
        is_owner = session_id == OWNER_SESSION
        web_ok = is_owner and allows(self._budget_level, "web")
        new_defs, scoped = scope_web_tools(tool_definitions, web_ok)  # 联网工具只给他私聊（预算够时），且直接放进列表
        analyzed = scheduled = False
        if is_owner:
            new_defs, analyzed = rewrite_analyze_param(new_defs)
            new_defs, scheduled = rewrite_schedule_desc(new_defs)
        out: dict[str, Any] = {**kwargs, "session_id": session_id, "tool_definitions": new_defs}
        items = kwargs.get("items")
        stripped = False
        if isinstance(items, list):
            new_items, stripped = strip_web_reminder(items)
            if stripped:
                out["items"] = new_items
        if not (scoped or analyzed or scheduled or stripped):
            return {"action": "continue"}
        return {"action": "continue", "modified_kwargs": out}

    @HookHandler(
        "maisaka.planner.after_response",
        name="no_web_outside_owner",
        description="不是他私聊时，planner 调联网工具就拿掉",
        timeout_ms=2000,
    )
    async def no_web_outside_owner(self, session_id: str = "", output_items: list[Any] | None = None,
                                   **kwargs: Any) -> dict[str, Any]:
        if session_id == OWNER_SESSION or not output_items:
            return {"action": "continue"}
        new_items, dropped = drop_web_calls(output_items)
        if not dropped:
            return {"action": "continue"}
        log.info("非他私聊里想上网，拿掉了 %d 个联网调用", dropped)
        return {"action": "continue",
                "modified_kwargs": {**kwargs, "session_id": session_id, "output_items": new_items}}

    # ── 小本子 ────────────────────────────────────────────────────────────
    @Tool(
        "notebook",
        description=(
            "你的小本子，帮他记没有具体时间的事：他说「记一下」「帮我记着」「我想买…」「有个想法…」、交代你别忘了的事，"
            "或者你觉得他以后会想翻出来的东西，就 add；他问你记了什么就 list；办完了就 done；不要了就 remove。"
            "有具体时间、要到点提醒的用 schedule。记完随口跟他说一声记下了就行。"
        ),
        parameters=[
            ToolParameterInfo(name="action", param_type=ToolParamType.STRING, required=True,
                              description="add / list / done / remove"),
            ToolParameterInfo(name="text", param_type=ToolParamType.STRING, required=False,
                              description="add 时写要记的内容（写清楚，以后看得懂）；done/remove 时也可以写关键词来找"),
            ToolParameterInfo(name="kind", param_type=ToolParamType.STRING, required=False,
                              description="todo（要做的事）/ note（记着的信息）/ idea（想法）/ want（想要的东西），默认 note"),
            ToolParameterInfo(name="item_id", param_type=ToolParamType.STRING, required=False,
                              description="done/remove 时填 list 里的编号（#后面的数字）"),
        ],
        platforms="qq",
        chat_scope="private",
        allowed_session=[OWNER_SESSION],
        visibility="visible",
        timeout_ms=20000,
    )
    async def notebook(self, action: str = "", text: str = "", kind: str = "", item_id: str = "",
                       stream_id: str = "", **kwargs: Any) -> dict[str, Any]:
        if stream_id and stream_id != OWNER_SESSION:
            return {"success": False, "content": "这个只能在他私聊里用。"}
        now = datetime.now()
        action = str(action or "").strip().lower()
        try:
            if action == "add":
                item, new = add_item(self._notes, text, str(kind or "").strip().lower(), now)
                self._save_state()
                if new:
                    log.info("小本子记下：%s", item_line(item))
                    try:
                        await self._io.remember(memory_line(item, now), name=f"note_{now:%m%d_%H%M%S}.md")
                    except Exception as error:
                        log.warning("小本子这条没写进记忆：%s", error)
                return {"success": True, "content": ("记下了：" if new else "本子里已经有这条了：") + item_line(item)}
            if action == "list":
                items = open_items(self._notes)
                if not items:
                    return {"success": True, "content": "本子里没有没办完的事。"}
                return {"success": True, "content": "\n".join(item_line(i) for i in items[-20:])}
            if action in ("done", "remove"):
                item = find_item(self._notes, item_id, text)
                if item is None:
                    return {"success": False, "content": "本子里没找到这条，先 list 看看编号。"}
                if action == "done":
                    finish_item(self._notes, item, now)
                else:
                    remove_item(self._notes, item)
                self._save_state()
                log.info("小本子%s：%s", "办完" if action == "done" else "删掉", item_line(item))
                return {"success": True, "content": ("标成办完了：" if action == "done" else "删掉了：") + item_line(item)}
        except ValueError as error:
            return {"success": False, "content": str(error)}
        return {"success": False, "content": "action 只能是 add / list / done / remove"}


    # ── 聊天里听歌 ────────────────────────────────────────────────────────
    @Tool(
        "listen_to_song",
        description=(
            "真的去听一首歌：把网易云音乐或 B站 上这首歌的音频交给你的听觉（能直接听音频的大模型），听完给你一份听歌笔记"
            "（结构、乐器、编曲、氛围，不含歌词）。你是能听歌的，别说自己听不了。"
            "支持网易云音乐链接（music.163.com / y.music.163.com / 163cn.tv）、B站链接（bilibili.com / b23.tv），"
            "也可以直接写歌名+歌手去搜。他发了歌或歌的链接、问你听没听过、让你听听、问你某段编曲怎么样时用。要半分钟左右。"
        ),
        parameters=[
            ToolParameterInfo(name="url", param_type=ToolParamType.STRING, required=False,
                              description="【优先填】他发了网易云音乐或 B站 链接时必须原样抄这里（y.music.163.com、music.163.com、163cn.tv、b23.tv 都行），别丢掉链接只填 query。"),
            ToolParameterInfo(name="query", param_type=ToolParamType.STRING, required=False,
                              description="歌名，最好带歌手，简洁些更容易搜到（比如「晴天 周杰伦」）。"),
            ToolParameterInfo(name="bvid", param_type=ToolParamType.STRING, required=False,
                              description="知道 B站 BV 号就填（比如功课里听过的那首）。"),
            ToolParameterInfo(name="focus", param_type=ToolParamType.STRING, required=False,
                              description="他特别想知道的地方，比如「4:45 每轨音色」「副歌前叠了几层」。"),
        ],
        platforms="qq",
        chat_scope="private",
        allowed_session=[OWNER_SESSION],
        visibility="visible",
        timeout_ms=120000,
    )
    async def listen_to_song(self, query: str = "", url: str = "", bvid: str = "", focus: str = "",
                             stream_id: str = "", **kwargs: Any) -> dict[str, Any]:
        if stream_id and stream_id != OWNER_SESSION:
            return {"success": False, "content": "这个只能在他私聊里用。"}
        day = datetime.now().strftime("%Y-%m-%d")
        if self._listen_day != day:
            self._listen_day, self._listen_count = day, 0
        if not allows(self._budget_level, "listen"):
            return {"success": False, "content": "这个月的额度用完了（他定的每月预算），这首先聊你已经知道的，照实说下个月再听。"}
        if self._listen_count >= LISTEN_DAILY_CAP:
            return {"success": False, "content": "今天听得够多了，这首先聊你已经知道的，别说自己听不了。"}
        if self._listen_lock.locked():
            return {"success": False, "content": "上一首还在听，等它听完再说。"}
        async with self._listen_lock:
            return await self._listen(str(query or "").strip()[:60], str(url or "").strip(),
                                      str(bvid or "").strip(), str(focus or "").strip()[:80])

    async def _listen_audio(self, audio: bytes, mime: str, title: str, focus: str, source: str) -> str:
        target_sec = parse_focus_timestamp(focus)
        clip_window = ""
        if target_sec is not None:
            sliced = await self._io.slice_audio_clip(audio, target_sec, mime)
            if sliced is not None:
                audio, mime, clip_window = sliced
                log.info("已精确截取音频片段 %s（%d KB）", clip_window, len(audio) // 1024)
        return await self._io.listen(
            audio,
            chat_listen_prompt(title, focus, source=source, clip_window=clip_window),
            timeout=90, attempts=2, mime_type=mime,
        )

    async def _listen(self, query: str, url: str, bvid: str, focus: str) -> dict[str, Any]:
        bv = bvid_from(bvid) or bvid_from(url)
        if not bv and not url:
            his_msgs = await self._his_messages_recent(1.0, 10)
            auto_url = find_recent_song_url(query, his_msgs, time.time())
            if auto_url:
                url = auto_url
                bv = bvid_from(url)
                log.info("自动从他最近消息补全听歌链接：%s", url[:100])
        if not bv and url:
            resolved_url = url
            try:
                if is_ncm_short_link(resolved_url):
                    resolved_url = await self._io.resolve_ncm(resolved_url)
            except Exception as error:
                log.warning("网易云短链解析失败：%s", error)
            song_id = ncm_song_id(resolved_url)
            if song_id:
                try:
                    detail = await self._io.ncm_detail(song_id)
                except Exception as error:
                    log.warning("网易云读歌曲信息失败（%s）：%s", song_id, error)
                    return {"success": False, "content": "网易云这会儿没读到这首歌的信息，换个歌名再试试，别说自己听不了。"}
                if detail["seconds"] > CHAT_LISTEN_MAX_SECONDS:
                    return {"success": True, "content": f"《{detail['title']}》有 {detail['seconds'] // 60} 分钟，太长了没整个听。"}
                got: tuple[bytes, str] | None = None
                try:
                    got = await self._io.ncm_audio(song_id)
                except Exception as error:
                    log.warning("网易云拉音频失败（%s）：%s", song_id, error)
                if got is not None:
                    audio, mime = got
                    try:
                        notes = await self._listen_audio(audio, mime, detail["title"], focus, "网易云音乐")
                    except Exception as error:
                        log.warning("聊天里听网易云没成（%s）：%s", song_id, error)
                        return {"success": False, "content": "这次听歌时网络超时了，跟他说一声等会儿再听，别说自己听不了。"}
                    self._listen_count += 1
                    log.info("聊天里听了网易云《%s》（id=%s，音频 %d KB）", detail["title"], song_id, len(audio) // 1024)
                    if notes.strip().startswith("不是歌"):
                        return {"success": True, "content": f"你听了《{detail['title']}》，但这不是一首歌：\n{notes.strip()}\n照实跟他说。"}
                    return {"success": True, "content": listen_result(detail, notes)}
                # VIP / 无外链直下，转去 B站 搜歌名+主唱
                query = f"{detail['title']} {detail['first_artist']}".strip() or query
                url = ""
                log.info("网易云无直链音频（%s），改去 B站 搜「%s」", song_id, query)

        try:
            if not bv and url:
                host = url.split("//", 1)[-1].split("/", 1)[0].lower()
                if host == "b23.tv" or host.endswith(".b23.tv"):
                    bv = bvid_from(await self._io.resolve(url))
                elif not (host == "bilibili.com" or host.endswith(".bilibili.com")):
                    return {"success": False, "content": "这个工具支持网易云音乐和 B站；别的链接就写 query（歌名加歌手）再试。"}
            video: dict[str, Any] | None = None
            if bv:
                v = await self._io.view(bv)
                video = {"bvid": bv, "title": str(v.get("title") or ""), "author": (v.get("owner") or {}).get("name", ""),
                         "seconds": int(v.get("duration") or 0), "cid": int(v.get("cid") or 0), "view": v}
            elif query:
                found: dict[str, Any] | None = None
                for q in fallback_queries(query):
                    items = await self._io.search(q)
                    found = pick_music_match(items, q, set())
                    if found:
                        break
                if found:
                    v = await self._io.view(found["bvid"])
                    video = {**found, "cid": int(v.get("cid") or 0), "view": v}
            if not video:
                return {"success": False, "content": f"B站上没找到{('「' + query + '」') if query else '这首歌'}的原版音频，"
                                                     "把链接发我或者换个歌名再试试，别硬猜。"}
        except Exception as error:
            log.warning("听歌前找歌失败：%s: %s", type(error).__name__, error)
            return {"success": False, "content": "这会儿找歌连不上，跟他说一声等会儿再听，别说自己听不了。"}

        if video["seconds"] > CHAT_LISTEN_MAX_SECONDS:
            comments = await self._io.hot_comments(int(video["view"].get("aid") or 0))
            return {"success": True, "content": (
                f"《{video['title']}》有 {video['seconds'] // 60} 分钟，太长了没整个听，只看了简介和热评：\n"
                + video_digest(video["view"], comments)
                + "\n这次你没听到声音，别说成听过；想听的话让他给你具体哪一首歌。")}
        try:
            audio, mime = await self._io.audio_with_mime(video["bvid"], video["cid"])
        except Exception as error:
            log.warning("B站拉音频失败（%s）：%s", video["bvid"], error)
            return {"success": False, "content": "这首歌刚才没拉到音频，换个链接或者换个歌名写法再试试，别说自己听不了。"}
        try:
            notes = await self._listen_audio(audio, mime, video["title"], focus, "B站")
        except Exception as error:
            log.warning("聊天里听歌没成（%s）：%s", video["bvid"], error)
            return {"success": False, "content": "这次听歌时网络超时了，跟他说一声等会儿再听，别说自己听不了。"}
        self._listen_count += 1
        log.info("聊天里听了《%s》（%s，音频 %d KB）", video["title"], video["bvid"], len(audio) // 1024)
        if notes.strip().startswith("不是歌"):
            return {"success": True, "content": f"你听了《{video['title']}》，但这不是一首歌：\n{notes.strip()}\n照实跟他说。"}
        return {"success": True, "content": listen_result(video, notes)}


    # ── 看视频 ────────────────────────────────────────────────────────────
    @Tool(
        "watch_video",
        description=(
            "真的去看一个视频：画面和声音一起交给你的眼睛和耳朵（能看视频的大模型）。支持 B站（12 分钟以内）和 YouTube。"
            "他发了视频链接或卡片、想让你看看、问你看没看过时用。看要一分钟左右：工具会马上告诉你开始看了，"
            "你先随口回他一句；看完会把你看到的交给你，再跟他细聊。只想知道大概讲什么、或者视频太长，就用 read_link 读文字。"
        ),
        parameters=[
            ToolParameterInfo(name="url", param_type=ToolParamType.STRING, required=False,
                              description="视频网址，原样抄聊天里的（b23.tv 短链、卡片里「链接:」后面的都行）。"),
            ToolParameterInfo(name="bvid", param_type=ToolParamType.STRING, required=False,
                              description="知道 B站 的 BV 号就填。"),
            ToolParameterInfo(name="focus", param_type=ToolParamType.STRING, required=False,
                              description="他特别想让你看的地方，比如「第三分钟那个操作」「这人说得对不对」。"),
        ],
        platforms="qq",
        chat_scope="private",
        allowed_session=[OWNER_SESSION],
        visibility="visible",
        timeout_ms=60000,
    )
    async def watch_video(self, url: str = "", bvid: str = "", focus: str = "", stream_id: str = "",
                          **kwargs: Any) -> dict[str, Any]:
        if stream_id and stream_id != OWNER_SESSION:
            return {"success": False, "content": "这个只能在他私聊里用。"}
        day = datetime.now().strftime("%Y-%m-%d")
        if self._watch_day != day:
            self._watch_day, self._watch_count = day, 0
        if not allows(self._budget_level, "watch"):
            return {"success": False, "content": "这个月看视频的额度用完了（他定的每月预算），先用 read_link 读读文字，照实跟他说。"}
        if self._watch_count >= int(WATCH_RULES["daily_cap"]):
            return {"success": False, "content": "今天看的视频够多了，这个先用 read_link 读读文字，跟他说明天再细看。"}
        if self._watch_task and not self._watch_task.done():
            return {"success": False, "content": "上一个视频还在看，等它看完再说。"}
        raw, focus = str(bvid or url or "").strip(), str(focus or "").strip()[:80]
        try:
            if is_short_link(raw):
                raw = await self._io.resolve(raw if "//" in raw else "https://" + raw)
            target = parse_target(raw)
            if target is None:
                return {"success": False, "content": "这个工具只能看 B站 的视频；别的链接用 read_link 读文字。"}
            if target.site == "youtube":
                return {"success": False, "content": "YouTube 视频现在看不了（换了更省钱的看视频方式，它打不开 YouTube），"
                                                     "用 read_link 读读标题和简介，照实跟他说。"}
            view = await self._io.view(target.ref)
            cid, seconds, part = pick_page(view, target.page)
            title = str(view.get("title") or "") + (f"（{part}）" if part and len(view.get("pages") or []) > 1 else "")
            if seconds > int(WATCH_RULES["max_seconds"]):
                return {"success": False, "content": (
                    f"《{title}》有 {seconds // 60} 分钟，太长了没法整个看。用 read_link 读读简介和评论，"
                    "或者问他想让你看哪一段。")}
            meta_parts = []
            owner_name = str((view.get("owner") or {}).get("name") or "").strip()
            if owner_name:
                meta_parts.append(f"UP 主 {owner_name}")
            desc = " ".join(str(view.get("desc") or "").split())[:150]
            if desc and desc != "-":
                meta_parts.append(f"简介：{desc}")
            meta_hint = "；".join(meta_parts)
            video_track, audio_track = None, None
            try:
                video_track, audio_track = pick_streams(await self._io.dash(target.ref, cid))
            except Exception:
                video_track, audio_track = None, None
            if video_track is not None:
                size = int(((video_track.get("bandwidth") or 0) + ((audio_track or {}).get("bandwidth") or 0)) * seconds / 8)
                wait = estimate_seconds(size)
                job = self._watch_bili(target.ref, cid, title, video_track, audio_track, focus, meta_hint)
            else:
                durl_urls = await self._io.durl_video(target.ref, cid)
                if not durl_urls:
                    return {"success": False, "content": "这个视频拿不到画面，用 read_link 读读文字吧。"}
                wait = 45
                job = self._watch_bili_durl(target.ref, cid, title, durl_urls, focus, meta_hint)
        except Exception as error:
            log.warning("看视频前准备失败：%s: %s", type(error).__name__, error)
            return {"success": False, "content": "视频这会儿打不开，跟他说一声等会儿再看，别编里面的内容。"}
        self._watch_count += 1
        self._watch_task = asyncio.create_task(self._watch_then_tell(job, title, focus), name="qq-companion-watch")
        log.info("开始看视频《%s》（%s 秒，预计 %s 秒看完）", title, seconds, wait)
        return {"success": True, "content": watch_started(title, seconds, wait)}

    async def _watch_bili(self, bvid: str, cid: int, title: str, video_track: dict[str, Any],
                          audio_track: dict[str, Any] | None, focus: str, meta_hint: str = "") -> str:
        cap = int(WATCH_RULES["max_bytes"])
        jobs: list[Any] = [self._io.fetch(stream_urls(video_track), cap)]
        if audio_track:
            jobs.append(self._io.fetch(stream_urls(audio_track), cap))
        jobs.append(self._io.bili_subtitle_snippet(bvid, cid, 450))
        got = await asyncio.gather(*jobs)
        video = got[0]
        audio = got[1] if audio_track else b""
        sub = got[-1] if isinstance(got[-1], str) else ""
        hint = f"{meta_hint}；字幕节选：{sub}" if sub else meta_hint
        log.info("视频下好了：画面 %d KB，声音 %d KB", len(video) // 1024, len(audio) // 1024)
        return await self._io.watch(watch_prompt(title, focus, bool(audio), hint), video=video, audio=audio, name=bvid)

    async def _watch_bili_durl(self, bvid: str, cid: int, title: str, urls: list[str], focus: str,
                               meta_hint: str = "") -> str:
        cap = int(WATCH_RULES["max_bytes"])
        video, sub = await asyncio.gather(
            self._io.fetch(urls, cap),
            self._io.bili_subtitle_snippet(bvid, cid, 450),
        )
        hint = f"{meta_hint}；字幕节选：{sub}" if sub else meta_hint
        log.info("视频下好了（合流）：%d KB", len(video) // 1024)
        return await self._io.watch(watch_prompt(title, focus, False, hint), video=video, audio=b"", name=bvid)

    async def _watch_then_tell(self, job: Any, title: str, focus: str) -> None:
        started = time.monotonic()
        try:
            notes = await job
            intent, reason = watch_intent(title, notes, focus), "她看完了他发的视频"
            log.info("视频看完了《%s》（%.0f 秒）：%s", title, time.monotonic() - started, notes[:80].replace("\n", " "))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("看视频没成《%s》：%s: %s", title, type(error).__name__, error)
            intent, reason = watch_failed_intent(title), "她没看成他发的视频"
        try:
            result = await self.ctx.maisaka.proactive.trigger(OWNER_SESSION, intent, reason=reason,
                                                              metadata={"source": "watch_video"})
            if not (isinstance(result, dict) and result.get("success")):
                log.warning("看完视频的话没交出去：%s", result)
        except Exception as error:
            log.warning("看完视频的话没交出去：%s: %s", type(error).__name__, error)


def create_plugin() -> QQCompanionLifePlugin:
    return QQCompanionLifePlugin()
