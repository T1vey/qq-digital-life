"""按 MaiBot 1.4.8 的算法算主人私聊的 session_id 和 person_id（插件设置里要用）。

    python scripts/ids.py <她的 QQ> <主人 QQ>
"""

import hashlib
import sys


def private_session_id(bot_qq: str, owner_qq: str, platform: str = "qq") -> str:
    # MaiBot src/common/utils/utils_session.py：platform_account:<bot>_<user>_private
    return hashlib.md5(f"{platform}_account:{bot_qq}_{owner_qq}_private".encode()).hexdigest()


def person_id(user_qq: str, platform: str = "qq") -> str:
    # MaiBot src/person_info/identity.py
    return hashlib.md5(f"{platform}_{user_qq}".encode()).hexdigest()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    bot, owner = sys.argv[1], sys.argv[2]
    print("owner_session  ", private_session_id(bot, owner))
    print("owner_person_id", person_id(owner))
