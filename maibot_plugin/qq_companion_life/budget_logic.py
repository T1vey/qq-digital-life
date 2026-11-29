"""每月花销：按真实单价算这个月花了多少，超过预算就一级一级省着用。

花销 = MaiBot 记的每次模型调用（llm_usage 表，按 token 自己算钱，单价分高峰/空闲）
     + 插件自己直连的听/看模型（插件自己记）
     + 联网搜索/读网页（每次 0.005 元）。

单价（2026-11-28 查的官方价，用之前请自己核对，改 OFFPEAK_PRICES）：
  DeepSeek deepseek-flash：空闲 输入 1 元/M、缓存命中 0.02、输出 4；高峰（工作日 9–12、14–18）翻倍。
  百炼 qwen3.8-omni-flash：输入 0.8 元/M（音视频同价）、缓存 0.1、输出 2.7。
  百炼其他模型：页面没标价的按 qwen3.8-omni-flash 估（用量很小）。
语音合成（Breeze）不在账里。
"""

from __future__ import annotations

import calendar
import sqlite3
from datetime import datetime
from typing import Any

# (provider, model_identifier) -> (输入, 缓存命中, 输出)，元 / 百万 token，空闲价
OFFPEAK_PRICES: dict[tuple[str, str], tuple[float, float, float]] = {
    ("DeepSeek", "deepseek-flash"): (1.0, 0.02, 4.0),
    ("DeepSeek", "deepseek-v4-pro"): (4.5, 0.15, 13.5),
    ("Bailian", "qwen3.8-omni-flash"): (0.8, 0.1, 2.7),
}
PEAK_PROVIDERS = {"DeepSeek"}          # 只有 DeepSeek 分高峰
FALLBACK_PRICE = (0.8, 0.1, 2.7)       # 没标价的百炼模型
FREE_PROVIDERS = {"Google", "BreezeVoice"}
SEARCH_PRICE = 0.005                   # DeepSeek Search / Fetch，每次

BUDGET_RULES: dict[str, Any] = {
    "monthly_yuan": 30.0,
    "saving_at": 0.75,     # 花到预算的 75%（或比进度快 30%）：省着用
    "tight_at": 0.92,      # 92%：只留聊天
    "pace_slack": 1.3,
}
LEVELS = ("normal", "saving", "tight", "over")


def is_peak(ts: datetime) -> bool:
    """DeepSeek 高峰：北京时间周一到周五 9–12、14–18（法定节假日不分，按高峰算，宁可多算）。"""
    if ts.weekday() >= 5:
        return False
    return 9 <= ts.hour < 12 or 14 <= ts.hour < 18


def price_of(provider: str, identifier: str, ts: datetime) -> tuple[float, float, float]:
    if provider in FREE_PROVIDERS:
        return (0.0, 0.0, 0.0)
    base = OFFPEAK_PRICES.get((provider, identifier), FALLBACK_PRICE)
    if provider in PEAK_PROVIDERS and is_peak(ts):
        return tuple(p * 2 for p in base)  # type: ignore[return-value]
    return base


def call_cost(provider: str, identifier: str, ts: datetime, prompt: int, hit: int, miss: int,
              completion: int) -> float:
    p_in, p_hit, p_out = price_of(provider, identifier, ts)
    if hit or miss:
        cost_in = hit * p_hit + miss * p_in
    else:
        cost_in = prompt * p_in
    return (cost_in + completion * p_out) / 1_000_000


def _parse_ts(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("T", " ")[:26])
    except ValueError:
        return None


def month_model_spend(db_path: str, now: datetime, identifiers: dict[str, tuple[str, str]]) -> dict[str, float]:
    """这个月 MaiBot 自己记下的模型花销，按 model_assign_name 分。identifiers：名字 -> (provider, model_identifier)。"""
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        rows = con.execute(
            "select timestamp, model_assign_name, model_api_provider_name, prompt_tokens, prompt_cache_hit_tokens, "
            "prompt_cache_miss_tokens, completion_tokens from llm_usage where timestamp >= ?", (start,)).fetchall()
    finally:
        con.close()
    out: dict[str, float] = {}
    for ts_raw, name, provider, prompt, hit, miss, completion in rows:
        ts = _parse_ts(ts_raw)
        if ts is None:
            continue
        prov, ident = identifiers.get(name, (provider or "", name or ""))
        cost = call_cost(prov or provider or "", ident, ts, int(prompt or 0), int(hit or 0), int(miss or 0),
                         int(completion or 0))
        out[name] = out.get(name, 0.0) + cost
    return out


def month_search_count(db_path: str, now: datetime) -> int:
    """这个月 web_search / web_fetch 调用次数（MaiBot 的工具统计表）。表结构不对就返回 0。"""
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        cols = [r[1] for r in con.execute("pragma table_info(statistics_tool_hourly)")]
        name_col = next((c for c in cols if c in ("tool_name", "name")), "")
        count_col = next((c for c in cols if c in ("call_count", "count", "request_count", "success_count")), "")
        time_col = next((c for c in cols if "time" in c or "bucket" in c), "")
        if not (name_col and count_col and time_col):
            return 0
        row = con.execute(f"select sum({count_col}) from statistics_tool_hourly where {name_col} in "
                          f"('web_search','web_fetch') and {time_col} >= ?", (start,)).fetchone()
        return int((row or [0])[0] or 0)
    except sqlite3.Error:
        return 0
    finally:
        con.close()


def budget_level(spent: float, now: datetime, rules: dict[str, Any] | None = None) -> str:
    r = {**BUDGET_RULES, **(rules or {})}
    budget = float(r["monthly_yuan"])
    if spent >= budget:
        return "over"
    if spent >= budget * float(r["tight_at"]):
        return "tight"
    days = calendar.monthrange(now.year, now.month)[1]
    pace = budget * (now.day - 1 + now.hour / 24) / days
    if spent >= budget * float(r["saving_at"]) or (pace > 1.0 and spent > pace * float(r["pace_slack"])):
        return "saving"
    return "normal"


def allows(level: str, feature: str) -> bool:
    """各档位还能做什么。feature：homework / listen / watch / web / surprise / habits / ping / reflect。"""
    table = {
        "normal": {"homework", "listen", "watch", "web", "surprise", "habits", "ping", "reflect"},
        "saving": {"homework", "listen", "web", "habits", "ping", "reflect"},
        "tight": {"listen", "ping", "reflect"},
        "over": set(),
    }
    return feature in table.get(level, set())


def omni_cost(usage: dict[str, Any]) -> float:
    p_in, p_hit, p_out = OFFPEAK_PRICES[("Bailian", "qwen3.8-omni-flash")]
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    cached = int(((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
    return ((prompt - cached) * p_in + cached * p_hit + completion * p_out) / 1_000_000


def budget_note(level: str, spent: float, budget: float) -> str:
    """回复时给她的一句（只在省钱档位）：别主动提议要花钱的事。"""
    if level == "normal":
        return ""
    if level == "saving":
        return (f"【这个月的预算】已经用了 {spent:.1f}/{budget:.0f} 元，省着点：别主动去听歌看视频上网，他要你做再做。"
                "别跟他提钱和预算，除非他问。")
    return (f"【这个月的预算】已经用了 {spent:.1f}/{budget:.0f} 元，快见底了：听歌之外的工具先别用（看视频、上网都不行），"
            "他要你做就照实说这个月的额度快用完了，下个月再来。")
