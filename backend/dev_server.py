#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""开发用后端启动器：文件指纹变化 -> 强制重启（替代 uvicorn --reload）。

为什么不用 `uvicorn --reload`：本项目启动时会拉起 KB 预热、AI 批改等后台线程，
Windows 上 uvicorn 的 reload 子进程关闭时会被这些线程拖住，日志停在
"Reloading..."，端口不再监听，所有请求超时。这里改为收到变更就 kill 旧进程再拉起，
既保证改完代码自动生效，也不会留下僵死 worker。

用法：
    python backend/dev_server.py              # 默认 8086
    $env:SMARTKB_PORT=8087; python scripts/dev_backend.py
额外参数：SMARTKB_UVICORN_ARGS="--log-level warning"
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = os.environ.get("SMARTKB_PORT", "8086")
SKIP_DIRS = {"__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"}


def snapshot() -> dict:
    """backend/ 下所有 .py 的 mtime 指纹。"""
    out = {}
    for dp, dns, fs in os.walk(os.path.join(ROOT, "backend")):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for f in fs:
            if f.endswith(".py"):
                p = os.path.join(dp, f)
                try:
                    out[p] = os.path.getmtime(p)
                except OSError:
                    pass
    return out


def spawn():
    cmd = [
        sys.executable, "-m", "uvicorn", "backend.main:app",
        "--host", "0.0.0.0", "--port", str(PORT),
        "--timeout-graceful-shutdown", "3",
    ]
    cmd += [x for x in os.environ.get("SMARTKB_UVICORN_ARGS", "").split() if x]
    print("[dev] 启动后端:", " ".join(cmd), flush=True)
    return subprocess.Popen(cmd, cwd=ROOT)


def main() -> None:
    proc = spawn()
    snap = snapshot()
    try:
        while True:
            time.sleep(1.0)
            cur = snapshot()
            if cur != snap:
                snap = cur
                print("[dev] 检测到 backend 变更，强制重启…", flush=True)
                try:
                    proc.kill()
                    proc.wait(timeout=10)
                except Exception:
                    pass
                proc = spawn()
    except KeyboardInterrupt:
        print("\n[dev] 退出", flush=True)
    finally:
        try:
            proc.kill()
        except Exception:
            pass


if __name__ == "__main__":
    main()
