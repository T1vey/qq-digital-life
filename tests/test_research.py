"""上网查资料：联网工具只给他私聊；功课 kind=read 挑文章、拼材料、按网址去重和分享。"""

import importlib.util
import sys
from datetime import datetime
from pathlib import Path

_DIR = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


R = _load("research_logic")
H = _load("homework_logic")
NOW = datetime(2026, 11, 28, 15, 0)


def defs():
    return [
        {"type": "function", "function": {"name": "reply", "description": "回复"}},
        {"type": "function", "function": {"name": "web_search", "description": "搜索互联网"}},
        {"name": "web_fetch", "description": "读网页"},
    ]


def test_web_tools_removed_outside_owner_chat():
    new, changed = R.scope_web_tools(defs(), is_owner=False)
    assert changed
    assert [(t.get("function") or t)["name"] for t in new] == ["reply"]
    plain = [defs()[0]]
    assert R.scope_web_tools(plain, is_owner=False) == (plain, False)


def test_owner_chat_keeps_tools_and_gets_research_hint():
    original = defs()
    new, changed = R.scope_web_tools(original, is_owner=True)
    assert changed and len(new) == 3
    assert new[1]["function"]["description"] == R.WEB_SEARCH_HINT
    assert original[1]["function"]["description"] == "搜索互联网"
    again, changed2 = R.scope_web_tools(new, is_owner=True)
    assert not changed2


def hits():
    return [
        {"title": "示例歌 歌词", "url": "https://www.lyrics.com/lyric/1#1", "summary": "x" * 80},
        {"title": "短", "url": "https://a.com/1", "summary": "太短"},
        {"title": "AI 编曲工具盘点", "url": "https://www.example.com/post/2/#3", "summary": "介绍了几个开源编曲项目" * 5,
         "published_at": "2026-10-10T16:00:00+00:00"},
        {"title": "另一篇", "url": "https://b.org/p", "snippet": "用大模型写 小说 的思路" * 4},
    ]


def test_pick_article_skips_lyrics_short_and_done():
    a = H.pick_article(hits(), set())
    assert a["url"] == "https://www.example.com/post/2" and a["site"] == "example.com"
    assert a["published_at"] == "2026-10-10"
    b = H.pick_article(hits(), {"https://www.example.com/post/2"})
    assert b["url"] == "https://b.org/p"
    assert H.pick_article(hits()[:2], set()) is None


def test_article_material_has_body_source_and_other_results():
    a = H.pick_article(hits(), set())
    m = H.article_material(a, "正文" * 3000, hits())
    assert "example.com" in m and "正文摘录" in m
    assert m.count("正文") < 2700  # 正文截断
    assert "另一篇" in m and "AI 编曲工具盘点（" not in m.split("同一次搜索")[1]
    assert a["snippet"] in H.article_material(a, "", [])


def test_read_homework_entry_share_and_prompts():
    st = H.HomeworkState()
    task = H.Task(kind="read", query="记账 开源", why="他在写记账工具", origin="interest")
    art = H.pick_article(hits(), set())
    prompt = H.note_prompt(task, art, "材料", False, "关于他", [], None, NOW)
    assert "上网搜了「记账 开源」" in prompt and "B站" not in prompt
    note = {"note": "读到一个开源编曲项目，挺适合他。", "mood": "有点兴奋", "mood_why": "能帮上他",
            "share": True, "say": ["我刚看到个开源编曲项目"]}
    entry = H.make_entry(task, art, False, "材料", note, NOW)
    assert entry["bvid"] == "" and entry["url"] == art["url"]
    H.record_done(st, entry, note, NOW)
    assert H.share_ref(st.done[0]) == art["url"]
    share = H.live_share(st, NOW)
    assert share["url"] == art["url"]
    assert "share_bilibili_video" not in H.share_intent(share, NOW, 3)
    assert art["url"] in H.share_intent(share, NOW, 3)
    hp = H.homework_prompt(st, NOW)
    assert "上网读了" in hp and "网址 https://www.example.com/post/2" in hp
    assert "上网搜了" in H.memory_text(entry)
    assert H.already_mentioned_in_chat(share, [(NOW.timestamp() + 5, f"看这个 {art['url']}")])
    assert H.consume_share(st, H.share_ref(share)) is True
    assert H.live_shares(st, NOW) == []


def test_bili_shares_still_keyed_by_bvid():
    st = H.HomeworkState()
    note = {"note": "这首编曲很妙的歌。", "mood": "", "mood_why": "", "share": True, "say": ["听这个"]}
    for bv in ("BV1111111111", "BV2222222222"):
        t = H.Task(kind="music", query=bv, why="w", origin="interest")
        v = {"bvid": bv, "title": bv, "author": "a"}
        H.record_done(st, H.make_entry(t, v, True, "m", note, NOW), note, NOW)
    assert [H.share_ref(s) for s in st.pending_shares] == ["BV1111111111", "BV2222222222"]
    assert H.consume_share(st, "BV2222222222")
    assert [s["bvid"] for s in st.pending_shares] == ["BV1111111111"]


def test_mentions_accept_read_kind():
    raw = '[{"what": "水彩 上色 技巧", "kind": "read", "his_words": "想画水彩"}, {"what": "示例歌", "kind": "x"}]'
    found = H.parse_mentions(raw, NOW)
    assert [m.kind for m in found] == ["read", "video"]


def test_choose_task_kind_filter_for_manual_trigger():
    st = H.HomeworkState(mentions=[{"what": "晴天 周杰伦", "kind": "music", "his_words": ""}])
    t = H.choose_task(H.DEFAULT_INTERESTS, st, kind="read")
    assert t.kind == "read" and t.origin == "interest"
    assert H.choose_task(H.DEFAULT_INTERESTS, st).origin == "mention"
    no_read = {"topics": [{"name": "歌", "kind": "music", "weight": 1, "queries": ["a"]}]}
    assert H.choose_task(no_read, H.HomeworkState(), kind="read").kind == "read"
