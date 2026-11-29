"""一键生成配置。需要 tomlkit：`uv run --with tomlkit python scripts/setup.py …`（服务器上通常要 sudo）。

    python scripts/setup.py init                 # 第一次启动前：生成口令、NapCat 配置、网关环境变量
    docker compose up -d                         # 起服务，在 MaiBot WebUI 里新建一个 Bot、装 QQ 适配器
    python scripts/setup.py apply --bot-id <id>  # 装插件、写插件设置、合并模型和人设配置
    docker compose restart maibot

可以反复运行：口令只生成一次；改过的配置先备份成 *.bak-setup；插件运行状态（state.json）和你改过的 interests.json 不动。
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ids import person_id, private_session_id  # noqa: E402

try:
    import tomlkit
except ImportError:  # pragma: no cover
    raise SystemExit("缺少 tomlkit：uv run --with tomlkit python scripts/setup.py …（或 pip install tomlkit）")

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ["qq_companion_life", "qq_companion_links", "qq_companion_presence", "qq_companion_share"]
ADAPTER_ID = "maibot-team.snowluma-adapter"


def load_local(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"没有 {path}：先复制 config/local.example.toml 填好")
    local = tomllib.loads(path.read_text(encoding="utf-8"))
    for section, key in (("owner", "qq"), ("bot", "qq"), ("keys", "deepseek"), ("keys", "bailian")):
        if not str(local.get(section, {}).get(key) or "").strip():
            raise SystemExit(f"{path} 里 [{section}] {key} 还没填")
    for section in ("owner", "bot"):
        if not str(local[section]["qq"]).strip().isdigit():
            raise SystemExit(f"[{section}] qq 应该是纯数字")
    return local


def has_voice(local: dict) -> bool:
    keys = local.get("keys", {})
    return bool(keys.get("breeze") and keys.get("breeze_voice_id"))


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def write_json(path: Path, data: dict) -> None:
    write_private(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def backup(path: Path) -> None:
    bak = path.with_name(path.name + ".bak-setup")
    if path.exists() and not bak.exists():
        shutil.copy2(path, bak)


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)
    return {k: v for k, v in pairs}


# ── init ──────────────────────────────────────────────────────────────────
def init(local: dict, runtime: Path) -> None:
    owner, bot = str(local["owner"]["qq"]), str(local["bot"]["qq"])
    proxy = str(local.get("features", {}).get("proxy_url") or "")
    env_path = runtime / "secrets" / "gateway.env"
    old = read_env(env_path)
    env = {name: old.get(name) or secrets.token_urlsafe(32)
           for name in ("GATEWAY_WORKER_TOKEN", "GATEWAY_MCP_TOKEN", "GATEWAY_NAPCAT_TOKEN")}
    env.update({
        "GATEWAY_DB": "/data/gateway.db", "GATEWAY_FILES_DIR": "/task_files",
        "GATEWAY_NAPCAT_HTTP_URL": "http://napcat:3000",
        "GATEWAY_DEFAULT_CHAT": f"private:{owner}", "GATEWAY_ALLOWED_CHATS": f"private:{owner}",
        "GATEWAY_WATCH_PROXY": proxy,
    })
    write_private(env_path, "".join(f"{k}={v}\n" for k, v in env.items()))

    onebot = runtime / "napcat" / "config" / f"onebot11_{bot}.json"
    if onebot.exists():
        ws_token = json.loads(onebot.read_text(encoding="utf-8"))["network"]["websocketServers"][0]["token"]
    else:
        ws_token = secrets.token_urlsafe(32)
    write_json(onebot, {
        "network": {
            "httpServers": [{"name": "gateway-http", "enable": True, "port": 3000, "host": "0.0.0.0", "enableCors": False,
                             "enableWebsocket": False, "messagePostFormat": "array",
                             "token": env["GATEWAY_NAPCAT_TOKEN"], "debug": False}],
            "httpSseServers": [], "httpClients": [],
            "websocketServers": [{"name": "maibot", "enable": True, "host": "0.0.0.0", "port": 3001,
                                  "messagePostFormat": "array", "reportSelfMessage": False, "token": ws_token,
                                  "enableForcePushEvent": True, "debug": False, "heartInterval": 30000}],
            "websocketClients": [], "plugins": [],
        },
        "musicSignUrl": "", "enableLocalFile2Url": False, "parseMultMsg": False,
    })
    write_private(runtime / "secrets" / "napcat_ws_token", ws_token + "\n")
    if proxy:
        write_private(ROOT / ".env", f"OUTBOUND_PROXY={proxy}\n")

    for sub in ("gateway/data", "task_files", "napcat/qq", "maibot/config", "maibot/data", "maibot/plugin-data",
                "maibot/host", "maibot/bots", "maibot/depends-data"):
        (runtime / sub).mkdir(parents=True, exist_ok=True)
    try:  # 网关容器用 uid 10001 跑
        os.chown(runtime / "gateway" / "data", 10001, 10001)
    except (AttributeError, PermissionError, OSError):
        print("提示：请让 uid 10001 能写 runtime/gateway/data（sudo chown 10001:10001 …）")
    print("init 完成。下一步：docker compose up -d，然后按 docs/setup.md 建 Bot、装适配器。")


# ── apply ─────────────────────────────────────────────────────────────────
def merge(target, source) -> None:
    """把 source 里列出的键写进 tomlkit 文档，表递归合并，其余保持原样。"""
    for key, value in source.items():
        if isinstance(value, dict):
            if key not in target:
                target[key] = tomlkit.table()
            merge(target[key], value)
        else:
            target[key] = value


def patch_toml(path: Path, overrides: dict) -> None:
    if not path.exists():
        raise SystemExit(f"没有 {path}：先启动 MaiBot、在 WebUI 里建好这个 Bot")
    backup(path)
    doc = tomlkit.parse(path.read_text(encoding="utf-8"))
    merge(doc, overrides)
    path.write_text(tomlkit.dumps(doc), encoding="utf-8", newline="\n")


def fill(value, mapping: dict[str, str]):
    if isinstance(value, dict):
        return {k: fill(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, mapping) for v in value]
    if isinstance(value, str):
        for key, real in mapping.items():
            value = value.replace("${" + key + "}", real)
    return value


def merge_catalog(path: Path, local: dict) -> None:
    keys = local["keys"]
    template = tomllib.loads((ROOT / "config" / "model_catalog.toml").read_text(encoding="utf-8"))
    template = fill(template, {"DEEPSEEK_API_KEY": keys["deepseek"], "BAILIAN_API_KEY": keys["bailian"],
                               "BREEZE_VOICE_ID": keys.get("breeze_voice_id", "")})
    if not has_voice(local):
        template["api_providers"] = [p for p in template["api_providers"] if p["name"] != "BreezeVoice"]
        template["models"] = [m for m in template["models"] if m["api_provider"] != "BreezeVoice"]
    current = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {"inner": {"version": "3.0.0"}}
    for section in ("api_providers", "models"):
        names = {item["name"] for item in template[section]}
        current[section] = [i for i in current.get(section, []) if i.get("name") not in names] + template[section]
    web = current.setdefault("web", {}).setdefault("services", {})
    web.update(template["web"]["services"])
    backup(path)
    write_private(path, tomlkit.dumps(current))


def find_adapter(plugins: Path) -> Path | None:
    """插件市场装的 QQ 适配器目录名不固定，按 manifest 的 id 找它的 config.toml。"""
    for manifest in plugins.glob("*/_manifest.json"):
        try:
            if json.loads(manifest.read_text(encoding="utf-8")).get("id") == ADAPTER_ID:
                config = manifest.parent / "config.toml"
                return config if config.exists() else None
        except (OSError, ValueError):
            continue
    return None


def apply(local: dict, runtime: Path, bot_id: str) -> None:
    owner, bot = str(local["owner"]["qq"]), str(local["bot"]["qq"])
    features = local.get("features", {})
    proxy = str(features.get("proxy_url") or "")
    env = read_env(runtime / "secrets" / "gateway.env")
    if not env:
        raise SystemExit("先跑一次 init")
    instance = runtime / "maibot" / "bots" / bot_id
    if not (instance / "config" / "bot_config.toml").exists():
        found = [p.name for p in (runtime / "maibot" / "bots").glob("*") if p.is_dir()]
        raise SystemExit(f"找不到 Bot 实例 {bot_id}。现有：{found or '还没有，先在 WebUI 里新建'}")

    # 模型目录、任务分配、非人设设置、人设
    merge_catalog(runtime / "maibot" / "host" / "model_catalog.toml", local)
    models = tomllib.loads((ROOT / "config" / "model_config.toml").read_text(encoding="utf-8"))
    if not has_voice(local):
        models["model_task_config"]["tts"]["model_list"] = []
    patch_toml(instance / "config" / "model_config.toml", models)
    settings = tomllib.loads((ROOT / "config" / "bot_config.toml").read_text(encoding="utf-8"))
    settings["bot"]["qq_account"] = bot
    patch_toml(instance / "config" / "bot_config.toml", settings)
    persona_path = ROOT / local["bot"].get("persona", "persona/elaina/persona.toml")
    patch_toml(instance / "config" / "bot_config.toml", tomllib.loads(persona_path.read_text(encoding="utf-8")))
    typo = instance / "config" / "builtin_plugins" / "chinese_typo" / "config.toml"
    if typo.exists():  # 故意打错字的内置插件会把她自己的名字打错
        patch_toml(typo, {"plugin": {"enabled": False}, "typo": {"enabled": False}})

    # 插件
    wanted = list(PLUGINS)
    if has_voice(local):
        wanted.append("qq_companion_voice")
    if features.get("local_tasks"):
        wanted.append("qq_companion_tasks")
    for name in wanted:
        shutil.copytree(ROOT / "maibot_plugin" / name, instance / "plugins" / name, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "settings.json", "secrets.json", "state.json"))

    session = private_session_id(bot, owner)
    owner_name = local["owner"].get("name") or "主人"
    bot_name = local["bot"].get("name") or "伊蕾娜"
    plugins = instance / "plugins"
    write_json(plugins / "qq_companion_life" / "settings.json", {
        "owner_session": session, "owner_qq": owner, "owner_person_id": person_id(owner), "bot_user_id": bot,
        "bot_id": bot_id, "memory_chat_id": session, "owner_name": owner_name, "bot_name": bot_name,
        "persona_brief": local["bot"].get("persona_brief", ""),
        "monthly_budget_yuan": local.get("budget", {}).get("monthly_yuan", 30), "proxy": proxy,
        "rules": {"active_start": "00:00", "active_end": "24:00"}, "homework_rules": {}, "followup_rules": {},
    })
    for example, real in (("secrets.example.json", "secrets.json"), ("interests.example.json", "interests.json")):
        target = plugins / "qq_companion_life" / real
        if not target.exists():
            shutil.copy(ROOT / "maibot_plugin" / "qq_companion_life" / example, target)
    write_json(plugins / "qq_companion_presence" / "settings.json",
               {"bot_user_id": bot, "known_sessions": {session: owner}})
    write_json(plugins / "qq_companion_share" / "settings.json", {"owner_session": session, "owner_qq": owner})
    write_json(plugins / "qq_companion_links" / "secrets.json", {
        "gateway_url": "http://gateway:8787", "token": env["GATEWAY_MCP_TOKEN"], "owner_session": session, "proxy": proxy})
    if has_voice(local):
        write_json(plugins / "qq_companion_voice" / "settings.json", {
            "api_key": local["keys"]["breeze"], "owner_session": session, "owner_qq": owner, "guidance_scale": 1.5,
            "moods": {}, "voices": {"breeze-tts-2": {local["keys"]["breeze_voice_id"]: bot_name}}})
    if features.get("local_tasks"):
        write_json(plugins / "qq_companion_tasks" / "secrets.json", {
            "gateway_url": "http://gateway:8787", "token": env["GATEWAY_MCP_TOKEN"], "owner_session": session,
            "owner_chat": f"private:{owner}"})

    # QQ 适配器（从插件市场装好以后才有目录）
    adapter = find_adapter(plugins)
    token_file = runtime / "secrets" / "napcat_ws_token"
    if adapter:
        patch_toml(adapter, {"plugin": {"enabled": True},
                             "client": {"client_type": "napcat", "server": "napcat", "port": 3001,
                                        "token": token_file.read_text(encoding="utf-8").strip()},
                             "filters": {"ban_qq_bot": True}})
    else:
        print("还没找到 QQ 适配器：在 WebUI 插件市场装 maibot-team.snowluma-adapter（实测 1.3.3），启用一次后再跑一遍 apply。")

    # 健康检查
    write_json(ROOT / "health" / "config.json", {
        "owner_label": f"{local['owner'].get('chat_name') or owner_name}的私聊",
        "owner_name": local["owner"].get("chat_name") or owner_name, "bot_name": bot_name,
        "container": "qq-digital-life-maibot-1", "gateway_url": "http://127.0.0.1:8787",
        "token_file": str((runtime / "secrets" / "gateway.env").resolve()),
    })
    print(f"apply 完成：装了 {len(wanted)} 个插件。现在 docker compose restart maibot，看日志里有没有「加载插件失败」。")


def main() -> None:
    parser = argparse.ArgumentParser(description="qq-digital-life 配置生成")
    parser.add_argument("command", choices=["init", "apply"])
    parser.add_argument("--bot-id", default="")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "local.toml")
    parser.add_argument("--runtime", type=Path, default=ROOT / "runtime")
    args = parser.parse_args()
    local = load_local(args.config)
    if args.command == "init":
        init(local, args.runtime)
    else:
        if not args.bot_id:
            raise SystemExit("apply 需要 --bot-id")
        apply(local, args.runtime, args.bot_id)


if __name__ == "__main__":
    main()
