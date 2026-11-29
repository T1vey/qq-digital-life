"""服务器上每 10 分钟跑一次的健康检查（cron，root）。只用标准库。

    python3 /opt/qq-digital-life/health/healthcheck.py tick              # 读新日志、判断、发提醒；过了 9 点补发昨天的日报
    python3 /opt/qq-digital-life/health/healthcheck.py report --dry-run  # 只打印昨天的日报，不发
    python3 /opt/qq-digital-life/health/healthcheck.py tick --dry-run    # 只打印要发的提醒，不发、不存状态

- 日志：`docker logs -t --since <上次读到的时间> qq-digital-life-maibot-1`，计数按天存在 state.json，
  所以日志轮转（3×20 MB）也不丢一天的数。
- 电脑在不在线：每次看一眼网关的 /healthz，在线就记 10 分钟。
- 发消息：POST 网关 /internal/notify（Worker 令牌，从 secrets/gateway.env 读），网关用她的号私聊他；
  QQ 本身掉了就排给他电脑弹 Windows 通知。和掉线提醒走同一条路。
- 配置：同目录 config.json（见 config.example.json）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from health_logic import (TZ, Alert, State, Who, attach_reasons, daily_report, due, evaluate, ingest,  # noqa: E402
                          local_day, parse_line)

HERE = Path(__file__).resolve().parent
TICK_MINUTES = 10
REPORT_HOUR = 9
KEEP_DAYS = 14


def load_config() -> dict:
    config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    config.setdefault("container", "qq-digital-life-maibot-1")
    config.setdefault("gateway_url", "http://127.0.0.1:8787")
    config.setdefault("token_file", "/opt/qq-digital-life/runtime/secrets/gateway.env")
    return config


def read_token(path: str) -> str:
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("GATEWAY_WORKER_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit(f"{path} 里没有 GATEWAY_WORKER_TOKEN")


def http_json(url: str, payload: dict | None = None, token: str = "", timeout: float = 20) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                     headers={"Content-Type": "application/json", **({"X-Auth-Token": token} if token else {})})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 网关在本机，不走代理
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def read_logs(container: str, since: float) -> list[str]:
    result = subprocess.run(["docker", "logs", "-t", "--since", f"{since:.3f}", container],
                            capture_output=True, timeout=120)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode(errors="replace")[-300:])
    text = result.stdout.decode(errors="replace") + result.stderr.decode(errors="replace")
    return text.splitlines()


def load_state() -> State:
    path = HERE / "state.json"
    if not path.exists():
        return State()
    try:
        return State.load(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        print(f"state.json 读不了，从头开始：{error}", file=sys.stderr)
        return State()


def save_state(state: State) -> None:
    path = HERE / "state.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state.dump(), ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Sender:
    def __init__(self, config: dict, dry_run: bool) -> None:
        self.url = config["gateway_url"].rstrip("/") + "/internal/notify"
        self.token = "" if dry_run else read_token(config["token_file"])
        self.dry_run = dry_run

    def __call__(self, text: str, check: str) -> bool:
        if self.dry_run:
            print("（不发）" + text)
            return True
        try:
            result = http_json(self.url, {"text": text, "check": check}, self.token)
        except Exception as error:
            print(f"{datetime.now(TZ):%m-%d %H:%M} 没发出去：{error}｜{text}", file=sys.stderr)
            return False
        print(f"{datetime.now(TZ):%m-%d %H:%M} {'发了' if result.get('sent') else '排给电脑了'}：{text.splitlines()[0]}")
        return True


def make_report(state: State, day: str) -> str:
    counts = state.days.get(day, {})
    minutes = counts.get("电脑在线分钟")
    return daily_report(day, counts, worker_hours=(minutes / 60) if minutes is not None else None,
                        memory=state.memory, alerts_sent=int(counts.get("监控提醒", 0)))


def tick(config: dict, dry_run: bool, since_hours: float = 0) -> None:
    state = State() if since_hours else load_state()
    # 重放旧日志时一条都不真发：试跑（--dry-run）只打印；不带 --dry-run 就是用旧日志把状态补起来（--seed 的用法）
    send = Sender(config, True) if since_hours else Sender(config, dry_run)
    now = time.time()
    who = Who(**{k: config[k] for k in ("owner_label", "owner_name", "bot_name") if k in config})
    alerts = []
    since = now - since_hours * 3600 if since_hours else (state.last_ts or now - TICK_MINUTES * 60)
    try:
        events = attach_reasons([e for e in (parse_line(l, who) for l in read_logs(config["container"], since)) if e])
        state.down.pop("checker", None)
    except Exception as error:
        events = []
        state.down["checker"] = str(error)[:200]
        alerts.append(Alert("checker", "checker", f"【监控】健康检查读不了 MaiBot 的日志：{str(error)[:120]}"))
    if since_hours:
        # 试跑：按 10 分钟一段重放，跟真的每 10 分钟跑一次一样判断
        step = TICK_MINUTES * 60
        at = since + step
        while at < now:
            chunk = [e for e in events if at - step <= e.ts < at]
            for alert in due(state, ingest(state, chunk) + evaluate(state, at), at):
                send(alert.text, alert.key.split(":")[0])  # 只打印，不算进「发过几条提醒」
            at += step
        events = [e for e in events if e.ts >= at - step]
    alerts += ingest(state, events)
    alerts += evaluate(state, now)
    try:
        online = bool(http_json(config["gateway_url"].rstrip("/") + "/healthz").get("worker", {}).get("online"))
    except Exception:
        online = None
    if online:
        state.bump(now, "电脑在线分钟", TICK_MINUTES)
    elif online is None:
        state.bump(now, "网关没响应次数")
    for alert in due(state, alerts, now):
        if send(alert.text, alert.key.split(":")[0]):
            state.bump(now, "监控提醒")
    # 过了 9 点补发昨天的日报
    local = datetime.fromtimestamp(now, TZ)
    yesterday = (local - timedelta(days=1)).strftime("%Y-%m-%d")
    if local.hour >= REPORT_HOUR and state.reported < yesterday and yesterday in state.days and not since_hours:
        if send(make_report(state, yesterday), "daily"):
            state.reported = yesterday
    cutoff = (local - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    state.days = {d: v for d, v in state.days.items() if d >= cutoff}
    if not dry_run:
        save_state(state)
    elif since_hours:
        for day in sorted(state.days):
            print()
            print(make_report(state, day))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["tick", "report"])
    parser.add_argument("--day", help="report 用：哪一天（YYYY-MM-DD），默认昨天")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--since-hours", type=float, default=0,
                        help="从空状态重放最近这么多小时的日志，提醒只打印不发。带 --dry-run 只看结果；"
                             "不带就把重放出来的状态存下（第一次装的时候用）")
    args = parser.parse_args()
    config = load_config()
    if args.action == "tick":
        tick(config, args.dry_run, args.since_hours)
        return
    state = load_state()
    day = args.day or local_day(time.time() - 86400)
    text = make_report(state, day)
    if args.dry_run:
        print(text)
    else:
        Sender(config, False)(text, "daily")


if __name__ == "__main__":
    main()
