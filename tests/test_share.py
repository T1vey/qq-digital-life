"""分享插件的纯逻辑：清理 B站 结果、挑视频、限频。"""

import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_share" / "share_logic.py"
_spec = importlib.util.spec_from_file_location("share_logic", _PATH)
S = importlib.util.module_from_spec(_spec)
sys.modules["share_logic"] = S
_spec.loader.exec_module(S)


def search_item(bvid, title, play=50000, duration="3:20", pic="//i0.hdslb.com/x.jpg"):
    return {"bvid": bvid, "title": title, "author": "UP", "play": play, "duration": duration, "pic": pic,
            "description": "简介"}


def test_clean_and_urls():
    assert S.clean('超萌<em class="keyword">猫咪</em> &amp; 狗') == "超萌猫咪 & 狗"
    assert S.full_url("//i0.hdslb.com/a.jpg") == "https://i0.hdslb.com/a.jpg"
    assert S.full_url("http://x/a.jpg") == "https://x/a.jpg"
    assert S.duration_seconds("1:02:03") == 3723 and S.duration_seconds("3:20") == 200
    assert S.duration_seconds(95) == 95 and S.duration_seconds("abc") == 0


def test_pick_skips_junk_and_recent():
    items = [search_item("BV1", "发过的"), search_item("BV2", "播放太少", play=10),
             search_item("BV3", "太长", duration="45:00"), search_item("BV4", "<em>好</em>视频")]
    v = S.pick(items, recent={"BV1"})
    assert v.bvid == "BV4" and v.title == "好视频" and v.url == "https://www.bilibili.com/video/BV4"
    assert v.mini_path == "pages/video/video?bvid=BV4"
    assert v.pic.startswith("https://")


def test_pick_falls_back_and_handles_popular_shape():
    assert S.pick([search_item("BV2", "播放太少", play=10)], set()).bvid == "BV2"
    popular = [{"bvid": "BV9", "title": "热门", "owner": {"name": "某UP"}, "stat": {"view": 123456},
                "duration": 300, "pic": "http://i1.hdslb.com/p.jpg", "desc": "d"}]
    v = S.pick(popular, set())
    assert v.author == "某UP" and v.play == 123456 and v.seconds == 300
    assert S.pick([], set()) is None and S.pick([search_item("BV1", "x")], {"BV1"}) is None


def test_share_limiter():
    lim = S.ShareLimiter(gap=60, daily_cap=2)
    assert lim.check(0, "d1") == ""
    lim.record("BV1", 0, "d1")
    assert "别连着发" in lim.check(30, "d1")
    lim.record("BV2", 61, "d1")
    assert "够多" in lim.check(200, "d1") and lim.check(200, "d2") == ""
    assert lim.recent(100) == {"BV1", "BV2"} and lim.recent(8 * 86400) == set()
    lim.record("ncm:2000000001", 201, "d2")
    assert "ncm:2000000001" in lim.recent(202)


def test_to_song_and_pick_song():
    items = [
        {"id": 111, "name": "太短", "artists": [{"name": "A"}], "duration": 10000, "album": {"picUrl": "http://p/1.jpg"}},
        {"id": 222, "name": "已发过", "artists": [{"name": "B"}], "duration": 200000, "album": {"picUrl": "http://p/2.jpg"}},
        {"id": 2000000001, "name": "Moonlight", "artists": [{"name": "Alex Rivera"}, {"name": "Harbor"}],
         "duration": 165000, "album": {"picUrl": "//p1.music.126.net/a.jpg"}},
    ]
    s = S.pick_song(items, recent={"ncm:222"})
    assert s is not None
    assert s.song_id == "2000000001" and s.title == "Moonlight"
    assert s.artist == "Alex Rivera / Harbor" and s.seconds == 165
    assert s.url == "https://music.163.com/song?id=2000000001"
    assert s.pic == "https://p1.music.126.net/a.jpg"
