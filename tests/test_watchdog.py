import asyncio

import httpx
import pytest

import gateway.watchdog as W
from gateway.app import create_app
from gateway.config import Settings
from gateway.watchdog import REMIND_SEC, AlertBook, Watchdog
from worker.worker import Worker, WorkerConfig

OK, BAD = (True, ""), (False, "连不上")
DAY = 14  # 白天的小时
NIGHT = 3


def kinds(notices):
    return [(n.check, n.kind) for n in notices]


def test_needs_two_failures_then_alerts_once():
    book = AlertBook()
    assert book.update({"proxy": BAD}, 0, DAY) == []           # 一次失败不吵
    assert kinds(book.update({"proxy": BAD}, 60, DAY)) == [("proxy", "down")]
    assert book.update({"proxy": BAD}, 120, DAY) == []         # 不重复
    assert kinds(book.update({"proxy": OK}, 180, DAY)) == [("proxy", "up")]
    assert book.update({"proxy": OK}, 240, DAY) == []


def test_single_blip_never_alerts_or_recovers():
    book = AlertBook()
    assert book.update({"qq": BAD}, 0, DAY) == []
    assert book.update({"qq": OK}, 60, DAY) == []


def test_reminds_every_six_hours():
    book = AlertBook()
    book.update({"deepseek": BAD}, 0, DAY)
    book.update({"deepseek": BAD}, 60, DAY)
    assert book.update({"deepseek": BAD}, 60 + REMIND_SEC - 1, DAY) == []
    assert kinds(book.update({"deepseek": BAD}, 60 + REMIND_SEC, DAY)) == [("deepseek", "still_down")]


def test_quiet_hours_hold_minor_but_not_urgent():
    book = AlertBook()
    book.update({"proxy": BAD, "qq": BAD}, 0, NIGHT)
    assert kinds(book.update({"proxy": BAD, "qq": BAD}, 60, NIGHT)) == [("qq", "down")]
    # 夜里修好了的代理：从没报过，也不报恢复
    assert kinds(book.update({"proxy": OK, "qq": BAD}, 120, NIGHT)) == []
    # 8 点还没好的才报
    book.update({"proxy": BAD}, 200, NIGHT)
    book.update({"proxy": BAD}, 260, NIGHT)
    assert kinds(book.update({"proxy": BAD}, 300, 8)) == [("proxy", "down")]


class FakeWatchdog(Watchdog):
    def __init__(self, results, send_ok=True):
        super().__init__(napcat_url="http://napcat", napcat_token="", owner_qq="1", proxy_url="",
                         disk_path=".", maibot_last_seen=lambda: 0.0, send=self._fake_send)
        self.results, self.send_ok, self.sent = results, send_ok, []

    async def _fake_send(self, text):
        self.sent.append(text)
        return self.send_ok

    async def run_checks(self):
        return dict(self.results)

    def hour(self):
        return 14  # 白天，不在夜间静默


@pytest.mark.asyncio
async def test_alert_goes_to_qq_when_qq_is_up():
    dog = FakeWatchdog({"qq": OK, "proxy": BAD})
    await dog.tick()
    await dog.tick()
    assert len(dog.sent) == 1 and dog.sent[0].startswith("【监控】代理")
    assert dog.pending_for_worker("", 0)["alerts"] == []


@pytest.mark.asyncio
async def test_alert_queued_for_worker_when_qq_is_down():
    dog = FakeWatchdog({"qq": BAD, "proxy": OK})
    await dog.tick()
    await dog.tick()
    assert dog.sent == []  # QQ 掉了就不试着用 QQ 发
    pending = dog.pending_for_worker("", 0)
    assert [a["check"] for a in pending["alerts"]] == ["qq"]
    assert dog.pending_for_worker(pending["boot"], pending["alerts"][-1]["id"])["alerts"] == []


@pytest.mark.asyncio
async def test_failed_qq_send_falls_back_to_worker():
    dog = FakeWatchdog({"qq": OK, "disk": BAD}, send_ok=False)
    await dog.tick()
    await dog.tick()
    assert len(dog.sent) == 1 and len(dog.pending_for_worker("", 0)["alerts"]) == 1


def test_gateway_alerts_endpoint_needs_worker_token(tmp_path):
    from fastapi.testclient import TestClient
    settings = Settings(worker_token="w", mcp_token="m", db_path=str(tmp_path / "g.db"), watchdog_interval_sec=3600,
                        default_chat="private:123", napcat_http_url="http://napcat")
    app = create_app(settings)
    client = TestClient(app)
    assert client.get("/internal/alerts").status_code == 401
    body = client.get("/internal/alerts", headers={"X-Auth-Token": "w"}).json()
    assert body["alerts"] == [] and body["boot"]
    assert app.state.watchdog.owner_qq == "123"  # 从 default_chat 推出来
    before = app.state.maibot_seen["at"]
    client.get("/api/events", params={"wait": 0}, headers={"Authorization": "Bearer m"})
    assert app.state.maibot_seen["at"] >= before  # MaiBot 来取通知就算活着


@pytest.mark.asyncio
async def test_worker_shows_new_alerts_once():
    served = {"boot": "b1", "alerts": [{"id": 1, "time": 9e9, "check": "qq", "kind": "down", "text": "【监控】她的 QQ 掉线了。"}]}

    def handler(request):
        after = int(request.url.params.get("after", 0))
        return httpx.Response(200, json={"boot": "b1", "alerts": [a for a in served["alerts"] if a["id"] > after]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    worker = Worker(WorkerConfig(gateway_url="http://gw", token="w"), client=client)
    shown = []
    worker.notify = lambda title, body: shown.append(body) or True
    await worker.fetch_alerts()
    await worker.fetch_alerts()
    assert shown == ["她的 QQ 掉线了。"]


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy, expected", [("", False), ("http://127.0.0.1:9", True)])
async def test_proxy_check_only_when_configured(monkeypatch, proxy, expected):
    async def ok(*args, **kwargs):
        return True, ""

    monkeypatch.setattr(W, "check_qq", ok)
    monkeypatch.setattr(W, "check_url", ok)
    dog = Watchdog(napcat_url="http://napcat", napcat_token="", owner_qq="1", proxy_url=proxy,
                   disk_path=".", maibot_last_seen=lambda: 0.0)
    assert ("proxy" in await dog.run_checks()) is expected
