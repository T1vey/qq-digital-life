#!/usr/bin/env python3
"""每天打包各 Bot 的记忆、表情、聊天记录和配置（不含任何密钥文件）。

    sudo python3 deploy/backup/make_backup.py            # 输出到 backups/，保留 7 份

SQLite 用在线备份 API 拷贝，运行中打包也一致。模型目录（有 key）、插件的 settings/secrets.json、
QQ 适配器配置（有口令）都不打包。系统里有 qqbackup 组的话，备份文件给这个组读
（配合只能读 latest.tar.gz 的 SSH 账号拉到本地，见 docs/operations.md）。
"""
import os
import shutil
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOTS = ROOT / "runtime" / "maibot" / "bots"
GATEWAY_DATA = ROOT / "runtime" / "gateway" / "data"
OUT = ROOT / "backups"
KEEP = 7
SKIP_NAMES = {"secrets.json", "settings.json"}
SKIP_SUFFIX = ("-wal", "-shm", "-journal")
SQLITE_SUFFIX = (".db", ".sqlite", ".sqlite3")


def copy_tree(src: Path, dst: Path) -> None:
    for path in src.rglob("*"):
        rel = path.relative_to(src)
        target = dst / rel
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if path.name in SKIP_NAMES or path.name.endswith(SKIP_SUFFIX) or "__pycache__" in rel.parts:
            continue
        if "onebot_adapter" in path.parts and path.name.startswith("config.toml"):
            continue
        if ".bak" in path.name and path.suffix != ".db":
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix in SQLITE_SUFFIX:
            source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            copy = sqlite3.connect(target)
            with copy:
                source.backup(copy)
            source.close()
            copy.close()
        else:
            shutil.copy2(path, target)


def main() -> None:
    OUT.mkdir(mode=0o750, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / f"maibot-data-{stamp}"
        for bot in (p for p in BOTS.glob("*") if p.is_dir()):
            for sub in ("data", "config"):
                if (bot / sub).exists():
                    copy_tree(bot / sub, root / bot.name / sub)
        if GATEWAY_DATA.exists():
            copy_tree(GATEWAY_DATA, root / "gateway")
        final = OUT / f"{root.name}.tar.gz"
        partial = final.with_suffix(".partial")
        with tarfile.open(partial, "w:gz") as tar:
            tar.add(root, arcname=root.name)
        os.chmod(partial, 0o640)
        try:
            import grp
            os.chown(partial, 0, grp.getgrnam("qqbackup").gr_gid)
        except (ImportError, KeyError, PermissionError):
            pass
        partial.rename(final)
    link = OUT / ".latest.tmp"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(final.name)
    link.replace(OUT / "latest.tar.gz")
    for old in sorted(OUT.glob("maibot-data-*.tar.gz"))[:-KEEP]:
        old.unlink()
    print(final, final.stat().st_size)


if __name__ == "__main__":
    main()
