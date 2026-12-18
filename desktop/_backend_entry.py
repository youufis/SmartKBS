"""
SmartKBS Desktop - Python 后端入口

PyInstaller 入口点。
将 FastAPI 后端打包为独立可执行文件，供 Electron 桌面应用调用。

路径说明（PyInstaller --onedir 模式下）：
  smartkb-backend.exe
  └─ _internal/              ← Python 运行时 + 第三方包 + backend 包
      └─ backend/            ← backend Python 包（自动收集）
      └─ locales/            ← i18n 数据（通过 --add-data）
      └─ skills/             ← 技能引擎数据（通过 --add-data）
      └─ version.json        ← 版本信息（通过 --add-data）

BASE_DIR 解析：
  config.py 中 BASE_DIR = Path(__file__).parent.parent
  → __file__ = <_internal>/backend/config.py
  → BASE_DIR = <_internal>/   （即 sys._MEIPASS 目录）
"""
import os
import sys
from pathlib import Path


# ── 关键：在导入 backend 模块之前，先把项目根目录加入 sys.path ──
# 这样 PyInstaller 静态分析时能正确找到 backend 包

_THIS_FILE = Path(__file__).resolve()
_THIS_DIR = _THIS_FILE.parent

if getattr(sys, 'frozen', False):
    # PyInstaller 打包模式：项目根目录就是 sys._MEIPASS
    _PROJECT_ROOT = Path(sys._MEIPASS)
else:
    # 开发模式：_backend_entry.py 位于 desktop/，项目根目录是其父目录
    _PROJECT_ROOT = _THIS_DIR.parent

sys.path.insert(0, str(_PROJECT_ROOT))
os.chdir(str(_PROJECT_ROOT))


# ── 冻结态兜底：数据目录绝不能退回安装目录 ──
# 正常路径是 Electron main.js 传 SMARTKB_DATA_DIR=app.getPath('userData')。
# 但有人直接双击 resources\backend\_internal\smartkb-backend.exe、或用计划任务/
# 崩溃自启脚本拉起时，没有这个环境变量 —— 数据根就会退回安装目录，于是
#   · 用户看到的是"新装完变成空系统"（真实数据还在 %APPDATA%，只是没读到）；
#   · 新产生的数据又写进安装目录，下一次覆盖安装直接被删。
# 这里按 Electron 的规则自己算一遍同样的路径，作为该 exe 的固有属性。
def _default_user_data_dir() -> str:
    app_name = "smartkbs-desktop"        # 与 desktop/package.json 的 name 一致
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return str(Path(base) / app_name)
    if sys.platform == "darwin":
        return str(Path.home() / "Library" / "Application Support" / app_name)
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return str(Path(xdg) / app_name)


if getattr(sys, 'frozen', False):
    if not os.environ.get("SMARTKB_DATA_DIR", "").strip():
        os.environ["SMARTKB_DATA_DIR"] = _default_user_data_dir()
    # 部署形态也自己兜上：即便父进程没传，升级检测/备份路径也得按桌面版走
    os.environ.setdefault("SMARTKB_DESKTOP", "1")


# ── 启动 FastAPI 服务 ──
from backend.main import app
from backend.config import SERVER_PORT
import uvicorn


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",          # 监听所有网卡，支持局域网访问（与 Web 版一致）
        port=SERVER_PORT,
        reload=False,            # 桌面版禁用热重载
        log_level="info",
        access_log=True,
        use_colors=False,        # 日志输出到文件时禁用颜色
    )
