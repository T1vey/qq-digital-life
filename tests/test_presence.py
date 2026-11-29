"""在线感插件的纯逻辑：认出会话、限频、贴表情的克制。"""

import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_presence" / "presence_logic.py"
_spec = importlib.util.spec_from_file_location("presence_logic", _PATH)
P = importlib.util.module_from_spec(_spec)
sys.modules["presence_logic"] = P
_spec.loader.exec_module(P)

BOT = "20002"


def msg(user, group=None):
    info = {"user_info": {"user_id": user}}
    if group:
        info["group_info"] = {"group_id": group}
    return {"message_info": info}


def test_peer_private_skips_her_own_messages():
    peer = P.peer_from_messages([msg(BOT), msg("10001")], BOT)
    assert peer == P.Peer("10001", False)


def test_peer_group_and_unknown():
    assert P.peer_from_messages([msg("1", group="99")], BOT) == P.Peer(None, True)
    assert P.peer_from_messages([msg(BOT)], BOT) is None
    assert P.peer_from_messages([], BOT) is None


def test_limiter():
    lim = P.Limiter(5)
    assert lim.allow("s", 0) and not lim.allow("s", 4) and lim.allow("s", 5) and lim.allow("t", 5)


def test_reaction_policy():
    pol = P.ReactionPolicy()
    day = "2026-11-25"
    assert pol.check("s", "m1", False, 0, day) == ""
    pol.record("s", "m1", 0, day)
    assert "贴过" in pol.check("s", "m1", False, 100, day)      # 同一条只贴一次
    assert "别连着贴" in pol.check("s", "m2", False, 10, day)   # 私聊 30 秒内
    assert pol.check("s", "m2", False, 31, day) == ""
    pol.record("g", "x", 0, day)
    assert "别连着贴" in pol.check("g", "y", True, 100, day)    # 群里 120 秒内
    assert pol.check("g", "y", True, 121, day) == ""


def test_reaction_daily_cap_resets_next_day():
    pol = P.ReactionPolicy(private_gap=0, daily_cap=2)
    for i in range(2):
        pol.record("s", f"m{i}", i, "d1")
    assert "够多" in pol.check("s", "m9", False, 10, "d1")
    assert pol.check("s", "m9", False, 10, "d2") == ""


def test_reaction_ids_are_positive_ints():
    assert P.REACTIONS["赞"] == 76 and P.REACTIONS["吃瓜"] == 271
    assert all(isinstance(v, int) and v > 0 for v in P.REACTIONS.values())


def test_empty_group_info_is_still_private():
    m = {"message_info": {"user_info": {"user_id": "10001"}, "group_info": {"group_id": None, "group_name": ""}}}
    assert P.peer_from_messages([m], BOT) == P.Peer("10001", False)


def test_peer_from_streams():
    streams = [{"session_id": "g1", "is_group_session": True, "group_id": "99", "user_id": ""},
               {"session_id": "p1", "is_group_session": False, "group_id": None, "user_id": "10001"}]
    assert P.peer_from_streams(streams, "p1") == P.Peer("10001", False)
    assert P.peer_from_streams(streams, "g1") == P.Peer(None, True)
    assert P.peer_from_streams(streams, "zz") is None
