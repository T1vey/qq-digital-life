"""budget_logic：分时单价、按 token 算钱、读 llm_usage、预算档位和各档能做的事。"""

import importlib.util
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life" / "budget_logic.py"
_spec = importlib.util.spec_from_file_location("budget_logic", _PATH)
B = importlib.util.module_from_spec(_spec)
sys.modules["budget_logic"] = B
_spec.loader.exec_module(B)


def test_peak_hours():
    assert B.is_peak(datetime(2026, 11, 27, 10, 0))       # 周五上午
    assert not B.is_peak(datetime(2026, 11, 27, 12, 30))
    assert B.is_peak(datetime(2026, 11, 27, 17, 59))
    assert not B.is_peak(datetime(2026, 11, 27, 18, 0))
    assert not B.is_peak(datetime(2026, 11, 28, 10, 0))   # 周六


def test_call_cost():
    night = datetime(2026, 11, 28, 2, 0)
    peak = datetime(2026, 11, 27, 10, 0)
    # 100 万命中 + 100 万未命中 + 100 万输出
    assert B.call_cost("DeepSeek", "deepseek-flash", night, 0, 1_000_000, 1_000_000, 1_000_000) == pytest.approx(5.02)
    assert B.call_cost("DeepSeek", "deepseek-flash", peak, 0, 1_000_000, 1_000_000, 1_000_000) == pytest.approx(10.04)
    assert B.call_cost("DeepSeek", "deepseek-v4-pro", night, 1_000_000, 0, 0, 0) == pytest.approx(4.5)
    assert B.call_cost("Google", "gemini-4-hydrogen", night, 10**6, 0, 0, 10**6) == 0
    assert B.call_cost("Bailian", "qwen3.8-omni-flash", peak, 1_000_000, 0, 0, 0) == pytest.approx(0.8)  # 百炼不分高峰
    assert B.call_cost("Bailian", "qwen3.7-flash", night, 1_000_000, 0, 0, 0) == pytest.approx(0.8)     # 没标价按估


def test_omni_cost():
    usage = {"prompt_tokens": 10000, "completion_tokens": 1000, "prompt_tokens_details": {"cached_tokens": 2000}}
    assert B.omni_cost(usage) == pytest.approx((8000 * 0.8 + 2000 * 0.1 + 1000 * 2.7) / 1e6)
    assert B.omni_cost({}) == 0


def test_month_spend_from_db(tmp_path):
    db = tmp_path / "m.db"
    con = sqlite3.connect(db)
    con.execute("create table llm_usage (timestamp text, model_assign_name text, model_api_provider_name text, "
                "prompt_tokens int, prompt_cache_hit_tokens int, prompt_cache_miss_tokens int, completion_tokens int)")
    con.execute("create table statistics_tool_hourly (id int, bucket_time text, tool_name text, call_count int)")
    rows = [("2026-10-31 23:00:00.000000", "deepseek-flash-think", "DeepSeek", 0, 0, 1_000_000, 0),
            ("2026-11-28 02:00:00.000000", "deepseek-flash-think", "DeepSeek", 0, 0, 1_000_000, 0),
            ("2026-11-28 02:00:00.000000", "gemini-4-hydrogen-low", "Google", 10**6, 0, 0, 10**6)]
    con.executemany("insert into llm_usage values (?,?,?,?,?,?,?)", rows)
    con.executemany("insert into statistics_tool_hourly values (?,?,?,?)",
                    [(1, "2026-11-28 02:00:00", "web_search", 3), (2, "2026-11-28 02:00:00", "web_fetch", 1),
                     (3, "2026-11-28 02:00:00", "reply", 9), (4, "2026-10-30 02:00:00", "web_search", 5)])
    con.commit()
    con.close()
    ids = {"deepseek-flash-think": ("DeepSeek", "deepseek-flash"), "gemini-4-hydrogen-low": ("Google", "gemini-4-hydrogen")}
    spend = B.month_model_spend(str(db), datetime(2026, 11, 28, 20, 0), ids)
    assert spend["deepseek-flash-think"] == pytest.approx(1.0) and spend["gemini-4-hydrogen-low"] == 0
    assert B.month_search_count(str(db), datetime(2026, 11, 28, 20, 0)) == 4


def test_levels_and_allows():
    now = datetime(2026, 11, 15, 12, 0)   # 月中，进度约 14.5 元
    assert B.budget_level(5, now) == "normal"
    assert B.budget_level(20, now) == "saving"      # 比进度快 30% 以上
    assert B.budget_level(23, datetime(2026, 11, 29, 12)) == "saving"  # 75%
    assert B.budget_level(28, now) == "tight"
    assert B.budget_level(30, now) == "over"
    assert B.budget_level(1, datetime(2026, 11, 1, 0, 5)) == "normal"
    assert B.allows("normal", "watch") and not B.allows("saving", "watch") and B.allows("saving", "listen")
    assert B.allows("tight", "listen") and not B.allows("tight", "homework") and not B.allows("over", "ping")
    assert B.budget_note("normal", 1, 30) == ""
    assert "省着点" in B.budget_note("saving", 23, 30) and "快见底" in B.budget_note("tight", 28, 30)
