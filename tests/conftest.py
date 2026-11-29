"""让按路径单独加载的插件模块能找到同目录的 names.py。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life"))
