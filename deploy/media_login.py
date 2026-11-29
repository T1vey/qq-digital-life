"""可选登录凭据助手：把 B站 扫码登录或网易云 MUSIC_U 写入 qq_companion_life/secrets.json（chmod 600）。

用法（在服务器上跑）：
  python3 deploy/media_login.py bili-qr      # 打印 B站 登录二维码链接并等待扫码完成
  python3 deploy/media_login.py set-ncm      # 从标准输入读网易云 Cookie（含 MUSIC_U），写入 secrets.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36"
# 默认写到当前目录下的插件目录；服务器上用 --secrets 指到 runtime/maibot/bots/<id>/plugins/qq_companion_life/secrets.json
DEFAULT_LIFE_SECRETS = Path("maibot_plugin/qq_companion_life/secrets.json")


def save_secret(path: Path, key: str, value: str) -> None:
    data: dict[str, Any] = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    data[key] = value.strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def bili_qr_login(secrets_path: Path, qr_out: Path | None = None, timeout_sec: int = 180) -> None:
    with httpx.Client(trust_env=False, timeout=15.0, headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"}) as c:
        gen = c.get("https://passport.bilibili.com/x/passport-login/web/qrcode/generate").json()
        if gen.get("code") != 0:
            raise RuntimeError(f"获取 B站 二维码失败：{gen}")
        qdata = gen["data"]
        url, key = qdata["url"], qdata["qrcode_key"]
        print(f"QR_URL={url}")
        if qr_out is not None:
            qr_out.write_text(url, encoding="utf-8")
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            res = c.get("https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                        params={"qrcode_key": key}).json()
            code = (res.get("data") or {}).get("code")
            if code == 0:
                cookie = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
                save_secret(secrets_path, "bili_cookie", cookie)
                print(f"B站 登录成功，已写入 {secrets_path}（mode=600）")
                return
            if code == 86038:
                raise RuntimeError("二维码已过期，请重新生成")
            time.sleep(2.0)
        raise RuntimeError("扫码超时")


def set_ncm_cookie(secrets_path: Path) -> None:
    raw = sys.stdin.read().strip()
    if not raw:
        raise RuntimeError("标准输入为空")
    cookie = raw if "=" in raw else f"MUSIC_U={raw}"
    save_secret(secrets_path, "ncm_cookie", cookie)
    print(f"网易云 Cookie 已写入 {secrets_path}（mode=600）")


def main() -> None:
    parser = argparse.ArgumentParser(description="qq-digital-life 媒体登录凭据助手")
    parser.add_argument("--secrets", type=Path, default=DEFAULT_LIFE_SECRETS)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_qr = sub.add_parser("bili-qr")
    p_qr.add_argument("--qr-out", type=Path, default=None)
    p_qr.add_argument("--timeout", type=int, default=180)
    sub.add_parser("set-ncm")
    args = parser.parse_args()
    if args.cmd == "bili-qr":
        bili_qr_login(args.secrets, args.qr_out, args.timeout)
    elif args.cmd == "set-ncm":
        set_ncm_cookie(args.secrets)


if __name__ == "__main__":
    main()
