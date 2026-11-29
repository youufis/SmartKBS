"""
在线增量升级管理 API
利用 Git 增量拉取实现可靠在线升级，支持备份/升级/回滚/数据库迁移
"""
import asyncio
import json
import os
import platform
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from backend.api.dependencies import get_current_user, require_admin
from backend.config import APP_VERSION, BASE_DIR, DB_DIR, STORAGE_DIR
from backend.logger import logger

router = APIRouter()

# ── 常量 ──
REMOTE_VERSION_URL = "https://raw.githubusercontent.com/youufis/SmartKBS/master/version.json"
# GitHub contents API：raw 域名被墙时的权威替代。它按 ref 直接取文件原文，
# 不经过 jsDelivr 那种分支缓存；实测「raw 超时」的机器上它仍然可用。
# 必须带 Accept: application/vnd.github.raw，否则返回的是 base64 包装的 JSON。
VERSION_API_URL = "https://api.github.com/repos/youufis/SmartKBS/contents/version.json?ref=master"

# ── 远程 version.json 权威候选地址（顺序=优先级）──
# 现场最常见的网络形状：github.com 通（管理员手动 git pull 能升级），但
# raw.githubusercontent.com 被 DNS 污染/防火墙掐断。只试 raw 一个域名就会出现
# 「页面说连不上 GitHub、git 却能拉」的矛盾，所以多候选退避 + git 兜底。
REMOTE_VERSION_URLS: list[str] = [
    REMOTE_VERSION_URL,
    "https://github.com/youufis/SmartKBS/raw/master/version.json",
    VERSION_API_URL,
]
# 公共 CDN 镜像排最后才用：边缘节点有缓存，版本回退或同版本号重发时会继续吐旧值。
# 本项目 8.6.0 回退 8.5.0 当天，fastly 节点缓存了二十多分钟的 8.6.0，
# 部署机于是"检测到"一个仓库里根本不存在的版本。
# 2026-10-20 又栽了一次：同版本号重发（8.8.0 只换构建戳），jsDelivr 的 @master
# 缓存继续吐昨天的 version.json，客户端据此显示"已是最新"。注意随机查询参数
# **击不穿**它的缓存（实测两次随机 ?nocache= 仍返回旧副本）。
# 所以镜像只能用来「发现」新版本，不能用来「确认没有新版本」（见 MIRROR_SOURCE_MARK）。
REMOTE_VERSION_MIRRORS: list[str] = [
    "https://cdn.jsdelivr.net/gh/youufis/SmartKBS@master/version.json",
    "https://fastly.jsdelivr.net/gh/youufis/SmartKBS@master/version.json",
    "https://gcore.jsdelivr.net/gh/youufis/SmartKBS@master/version.json",
]
# 镜像命中时给 source 打的标记：客户端据此区分「真的已是最新」与「只是没读到」
MIRROR_SOURCE_MARK = "（CDN 缓存可能滞后）"
VERSION_FETCH_TIMEOUT = 6  # 单个候选的超时：页面要等得起，连不上就快点换下一个
VERSION_CACHE_TTL = 60  # 秒：页面轮询 + 后台自动检查都会调，缓存住别反复打网络
# ── 升级运行期目录：一律派生自 STORAGE_DIR ──
# 为什么不用 BASE_DIR：桌面版 BASE_DIR 就是安装目录（resources\backend\_internal），
# 备份写在那里等于"下一次覆盖安装把救命的备份一起删掉"，装到 Program Files 时标准用户
# 甚至写不进去。Web/源码部署 STORAGE_DIR == BASE_DIR，路径与历史完全一致。
# （.git 相关路径仍按 BASE_DIR：仓库确实跟着代码目录走）
BACKUP_DIR = STORAGE_DIR / ".upgrade_backups"
STATE_FILE = STORAGE_DIR / ".upgrade_state.json"
LOCK_FILE = STORAGE_DIR / ".upgrade_lock"  # 文件锁，防止多 IIS worker 并发升级
MIGRATIONS_DIR = BASE_DIR / "backend" / "migrations"
GIT_DOWNLOAD_URL = "https://git-scm.com/downloads/win"
REMOTE_REPO_URL = "https://github.com/youufis/SmartKBS.git"

# ── 「检测 + 引导下载」型部署（桌面版 / 源码包部署）──
# 这两类部署都没有可用的 git 链路：桌面版是冻结的 exe（连 .git 和源码树都没有，
# git reset 也替换不了正在运行的 exe 与 resources/static/frontend）；源码包部署是
# 解压出来的代码目录，没有提交历史。它们只做「检测 + 引导」：提示有新版本，
# 用户去 Release 页取对应产物（安装包 / 源码包）。
RELEASE_PAGE_URL = "https://github.com/youufis/SmartKBS/releases/latest"

# ── Git 仓库垃圾：中断 fetch 留下的 tmp_* / 孤立 .idx ──
PACK_DIR = BASE_DIR / ".git" / "objects" / "pack"
# 只清理 10 分钟前的残留：并发 fetch 正在写的临时文件绝不能碰
RESIDUE_MIN_AGE_SECONDS = 600

# Git 常见错误 → 中文解决方案
GIT_ERROR_TIPS: dict[str, str] = {
    "not a git repository": (
        "部署目录没有 Git 仓库。重新点击「增量升级」系统将自动初始化。\n"
        "（仅创建 .git 目录和配置远程，不会修改当前运行的文件）"
    ),
    "does not appear to be a git repository": (
        "Git 远程仓库未配置。重新点击「增量升级」系统将自动修复。"
    ),
    "Could not read from remote repository": "无法连接 GitHub，服务器网络可能被防火墙拦截。",
    "Connection refused": "连接 GitHub 被拒绝（端口 443），请检查防火墙设置。",
    "Could not connect to server": "无法连接到 GitHub.com，请检查服务器网络。",
    "Failed to connect": "无法连接到 GitHub.com，请检查服务器网络或代理设置。",
    "Timeout": "连接 GitHub 超时，请检查网络或稍后重试。",
    "Permission denied (publickey)": (
        "SSH 密钥认证失败。请改用 HTTPS 远程地址：\n"
        f"  git remote set-url origin {REMOTE_REPO_URL}"
    ),
    "Authentication failed": "Git 身份验证失败。请检查凭据配置。",
    "filename too long": (
        "文件名过长。请执行一次以下命令后重试：\n"
        "  git config --system core.longpaths true"
    ),
    "Connection was reset": "连接被重置，可能是网络不稳定或防火墙中断了连接。",
}


def _git_setup_repo() -> None:
    """仅初始化 .git 目录 + 配置远程仓库，不修改任何工作文件"""
    git_dir = BASE_DIR / ".git"
    if not git_dir.exists():
        _run_subprocess_sync(["git", "init"], cwd=str(BASE_DIR), timeout=10)

    # 检查并配置 remote（仅当缺失时添加）
    env = os.environ.copy()
    env["GIT_DIR"] = str(git_dir)
    env["GIT_WORK_TREE"] = str(BASE_DIR)
    r = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        capture_output=True, timeout=5, stdin=subprocess.DEVNULL,
        cwd=str(BASE_DIR), env=env,
    )
    if r.returncode != 0:
        _run_subprocess_sync(
            ["git", "remote", "add", "origin", REMOTE_REPO_URL],
            cwd=str(BASE_DIR), timeout=10, env=env,
        )


def _run_subprocess_sync(
    cmd: list[str],
    *,
    cwd: str = str(BASE_DIR),
    timeout: int = 120,
    env: dict[str, str] | None = None,
) -> str:
    """同步执行子进程（不在线程池，用于预检和初始化场景）"""
    kw: dict[str, Any] = dict(
        cwd=cwd, timeout=timeout,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        startupinfo=_make_startupinfo(),
    )
    if platform.system() == "Windows":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    if env:
        kw["env"] = env
    result = subprocess.run(cmd, **kw)
    if result.returncode != 0:
        msg = result.stderr.decode().strip() if result.stderr else "未知错误"
        raise RuntimeError(f"{' '.join(cmd)} 失败: {msg}")
    return result.stdout.decode().strip() if result.stdout else ""


def _check_git_installed() -> bool:
    """检测 Git 是否已安装（在 PATH 中可找到）"""
    try:
        result = subprocess.run(
            ["git", "--version"],
            capture_output=True, timeout=5,
            stdin=subprocess.DEVNULL,
        )
        return result.returncode == 0
    except Exception:
        return False


def _check_git_env() -> list[str]:
    """预检 Git 环境，返回所有问题（空列表=一切正常）"""
    issues: list[str] = []

    # 1. Git 是否安装
    if not _check_git_installed():
        issues.append(
            "未检测到 Git 命令。请先安装 Git：\n"
            f"  下载地址：{GIT_DOWNLOAD_URL}\n"
            "  安装后需回收 IIS 应用池使 PATH 生效。"
        )
        return issues  # 后续检查依赖 git，直接返回

    # 2. .git 目录是否存在
    git_dir = BASE_DIR / ".git"
    if not git_dir.exists():
        issues.append(
            "部署目录没有 Git 仓库，无法执行升级。\n"
            "请先在服务器上执行以下命令初始化：\n"
            f"  cd {BASE_DIR}\n"
            "  git init\n"
            f"  git remote add origin {REMOTE_REPO_URL}\n"
            "  git fetch origin master\n"
            "  git reset --hard origin/master"
        )
        return issues

    # 3. remote origin 是否配置（和 _run_git 一样设置 GIT_DIR/GIT_WORK_TREE）
    try:
        env = os.environ.copy()
        env["GIT_DIR"] = str(BASE_DIR / ".git")
        env["GIT_WORK_TREE"] = str(BASE_DIR)
        r = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True, timeout=5, stdin=subprocess.DEVNULL,
            cwd=str(BASE_DIR), env=env,
        )
        if r.returncode != 0:
            issues.append(
                "Git 远程仓库 (origin) 未配置。请执行：\n"
                f"  cd {BASE_DIR}\n"
                f"  git remote add origin {REMOTE_REPO_URL}"
            )
    except Exception as e:
        issues.append(f"无法检查 Git 远程配置: {e}")

    # 注意：仓库垃圾（中断 fetch 的 tmp_*/孤立 .idx）刻意不进 issues。
    # issues 非空会被 start_upgrade 直接 400 拒绝、并让后台自动检查整轮跳过——
    # 残留只是脏，不是坏；它由 version-check 的 pack_residue 字段单独报给前端。
    return issues

# ═══════════════════════════════════════════════════════
#  Git 仓库垃圾清理
#  被掐断的 git fetch（子进程超时被 kill、IIS 应用池回收、服务重启）会在
#  .git/objects/pack/ 落下 tmp_pack_* / tmp_idx_*。失败几十次就能堆到十几 MB，
#  之后每条 git 命令都要扫一遍这些半截文件并吐警告，fetch 本身也越跑越慢。
#  删除范围刻意很窄：只动"过期 tmp_*"和"找不到同名 .pack 的 .idx/.rev"；
#  *.pack 是对象数据本体，永远不删（缺 .idx 时 git 会自己重建，不算垃圾）。
# ═══════════════════════════════════════════════════════


def _scan_pack_residue(*, min_age: int = RESIDUE_MIN_AGE_SECONDS) -> dict[str, Any]:
    """只读清点 pack 目录里的中断残留，不做任何改动"""
    out: dict[str, Any] = {
        "pack_dir": str(PACK_DIR),
        "count": 0,
        "bytes": 0,
        "mb": 0.0,
        "tmp": [],
        "orphan_idx": [],
        "pack_wo_idx": [],
        "skipped_recent": 0,
        "removable": [],
    }
    if not PACK_DIR.exists():
        return out
    try:
        files = [p for p in PACK_DIR.iterdir() if p.is_file()]
    except OSError as e:
        logger.warning(f"[git] 无法读取 pack 目录: {e}")
        return out

    names = {p.name.lower() for p in files}
    now = time.time()
    for p in files:
        low = p.name.lower()
        try:
            size = p.stat().st_size
            age = now - p.stat().st_mtime
        except OSError:
            continue
        if low.startswith("tmp_"):
            if age < min_age:
                out["skipped_recent"] += 1  # 可能是并发 fetch 正在写的临时包
                continue
            out["tmp"].append(p.name)
        elif low.endswith((".idx", ".rev")):
            if low[:-4] + ".pack" in names:
                continue
            out["orphan_idx"].append(p.name)  # 索引指向不存在的数据包 = 纯垃圾
        elif low.endswith(".pack"):
            if low[:-5] + ".idx" not in names:
                out["pack_wo_idx"].append(p.name)  # 仅提示，git 能重建索引
            continue
        else:
            continue
        out["removable"].append((p.name, size))

    out["count"] = len(out["removable"])
    out["bytes"] = sum(sz for _, sz in out["removable"])
    out["mb"] = round(out["bytes"] / 1024 / 1024, 2)
    return out


def _cleanup_pack_residue(*, dry_run: bool = False, gc_after: bool = False) -> dict[str, Any]:
    """删除中断残留。dry_run 只报告；gc_after 额外跑一次 git gc 重排 pack"""
    residue = _scan_pack_residue()
    try:
        pack_dir = PACK_DIR.resolve()
    except OSError:
        pack_dir = PACK_DIR
    removed: list[str] = []
    failed: list[str] = []
    freed = 0

    for name, size in residue["removable"]:
        target = PACK_DIR / name
        try:
            resolved = target.resolve()
            if resolved.parent != pack_dir:
                logger.warning(f"[git] 残留路径异常，跳过: {name}")
                failed.append(name)
                continue
            if not dry_run:
                resolved.unlink()
            removed.append(name)
            freed += size
        except OSError as e:
            logger.warning(f"[git] 删除残留失败 {name}: {e}")
            failed.append(name)

    gc_msg = ""
    if gc_after and removed and not dry_run:
        try:
            _run_subprocess_sync(
                ["git", "gc", "--quiet"], timeout=900, env=_make_git_env()
            )
            gc_msg = "git gc 完成，pack 已重排"
        except Exception as e:
            gc_msg = f"git gc 失败（已清理的残留不受影响）: {e}"

    result: dict[str, Any] = {
        "dry_run": dry_run,
        "removed": removed,
        "removed_count": len(removed),
        "freed_mb": round(freed / 1024 / 1024, 2),
        "failed": failed,
        "gc": gc_msg,
        "pack_wo_idx": residue["pack_wo_idx"],
        "skipped_recent": residue["skipped_recent"],
    }
    if removed:
        logger.info(
            f"[git] 清理 fetch 残留 {len(removed)} 个文件，释放 {result['freed_mb']:.2f} MB"
            + (f"；{gc_msg}" if gc_msg else "")
        )
    return result


# ── 「数据类路径永不允许被 git 跟踪」的判据 ──
# git reset --hard 只替换**已跟踪**文件，未跟踪的用户数据不受影响；一旦哪天误把
# 配置/库/节点 ID 提交进仓库，每台部署机下一次升级都会被仓库里那份覆盖掉
# （system_config.json 搬回项目根时差点又踩一次），所以升级流水线在 reset 前先查一遍。
_CRITICAL_TRACKED_NAMES = {"system_config.json", "system_config.json.bak", ".node_id"}
_CRITICAL_TRACKED_SUFFIXES = (".db", ".db-wal", ".db-shm", ".db-journal")
_CRITICAL_TRACKED_TOPS = {"root", "stu", "question_media", "temp_uploads",
                          "whiteboard_assets", "db_backups", "ChatHistory",
                          ".upgrade_backups", "LogFiles"}

# ── 运行时状态 ──
_state: dict[str, Any] = {
    "running": False,
    "task_id": None,
    "step": "",
    "progress": 0,
    "message": "",
    "started_at": None,
    "error": None,
}


# ═══════════════════════════════════════════════════════
#  数据模型
# ═══════════════════════════════════════════════════════

class VersionCheckResult(BaseModel):
    current_version: str
    latest_version: str
    has_update: bool
    changelog: list[str]
    breaking_changes: list[str]
    release_date: str
    behind_commits: int = 0
    last_checked: str = ""
    git_available: bool = True
    git_download_url: str = ""  # Git 未安装时提供下载链接
    git_issues: list[str] = []  # Git 环境问题列表（中文提示）
    pack_residue: dict[str, Any] | None = None  # .git 中断 fetch 残留（数量/大小），前端据此显示「清理仓库垃圾」
    version_source: str = ""  # 远程版本的来源（raw/jsdelivr/git 兜底），排查「检测不到新版本」
    remote_errors: list[str] = []  # 各候选地址的失败原因，前端可展开
    mirror_source: bool = False  # 远端版本取自 CDN 镜像（可能滞后）→ 不能据此断言"已是最新"
    remote_fetched: bool = True  # 远端 version.json 是否成功取到（False = 网络不通，而非"已是最新"）
    desktop_mode: bool = False  # 兼容字段：桌面版为 True（等价 deploy_mode == "desktop"）
    deploy_mode: str = "git"  # 部署形态：desktop（桌面版）/ git（克隆）/ source（源码包）
    git_init_available: bool = False  # 源码包部署且已装 Git：可一键转成 Git 部署
    desktop_build: str = ""  # 本机构建标识（打包/发版时写入 version.json）
    latest_desktop_build: str = ""  # 远端 version.json 里的构建标识
    download_url: str = ""  # 引导型部署：去哪个页面取新产物（安装包 / 源码包）
    prefetched: bool = False  # 是否已预缓存代码到本地（升级可跳过网络拉取）


class UpgradeProgress(BaseModel):
    running: bool
    task_id: str | None
    step: str
    progress: int
    message: str
    error: str | None
    started_at: str | None


# ═══════════════════════════════════════════════════════
#  内部工具函数
# ═══════════════════════════════════════════════════════

def _make_startupinfo() -> subprocess.STARTUPINFO | None:
    """Windows 下创建隐藏窗口的 startupinfo（避免弹控制台窗口）"""
    if platform.system() == "Windows":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        return si
    return None


def _run_subprocess(
    cmd: list[str],
    *,
    cwd: str = str(BASE_DIR),
    timeout: int = 120,
    capture_output: bool = True,
    env: dict[str, str] | None = None,
) -> str:
    """同步执行子进程（统一入口）

    - 始终设置 stdin=DEVNULL，避免 IIS 下父进程 stdin 句柄无效导致 [WinError 6]
    - Windows 下使用 STARTUPINFO 隐藏控制台窗口
    - capture_output=True 时用 PIPE 捕获输出，否则用 DEVNULL
    """
    kw: dict[str, Any] = dict(
        cwd=cwd,
        timeout=timeout,
        stdin=subprocess.DEVNULL,  # ← 关键：不继承父进程可能无效的 stdin
        startupinfo=_make_startupinfo(),
    )
    if platform.system() == "Windows":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    if capture_output:
        kw["stdout"] = subprocess.PIPE
        kw["stderr"] = subprocess.PIPE
    else:
        kw["stdout"] = subprocess.DEVNULL
        kw["stderr"] = subprocess.DEVNULL
    if env:
        kw["env"] = env

    result = subprocess.run(cmd, **kw)
    if result.returncode != 0:
        msg = result.stderr.decode().strip() if result.stderr else "未知错误"
        error_msg = f"{' '.join(cmd)} 失败: {msg}"
        # 翻译常见 Git 错误为用户友好的中文提示
        for keyword, tip in GIT_ERROR_TIPS.items():
            if keyword.lower() in msg.lower():
                error_msg += f"\n\n💡 {tip}"
                break
        raise RuntimeError(error_msg)
    return result.stdout.decode().strip() if result.stdout else ""



async def _run_git(args: list[str], timeout: int = 120, capture_output: bool = True) -> str:
    """执行 Git 命令（subprocess.run + asyncio.to_thread）"""
    if args and args[0] == "fetch":
        # 拉取之前先扫掉历史中断留下的 tmp_*/孤立索引：不扫的话垃圾只增不减，
        # 每次 fetch 更慢、警告更多，最后看起来像"GitHub 连不上"。
        try:
            await asyncio.to_thread(_cleanup_pack_residue)
        except Exception as e:
            logger.warning(f"[git] fetch 前清理残留失败（继续执行 fetch）: {e}")

    def _run() -> str:
        return _run_subprocess(
            ["git", *args],
            cwd=str(BASE_DIR),
            timeout=timeout,
            capture_output=capture_output,
            env=_make_git_env(),
        )
    try:
        return await asyncio.to_thread(_run)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Git 命令超时 ({timeout}s): {' '.join(args)}")


async def _run_cmd(cmd: list[str], cwd: str, timeout: int = 120, capture_output: bool = True) -> str:
    """执行任意 shell 命令（subprocess.run + asyncio.to_thread）"""
    def _run() -> str:
        return _run_subprocess(cmd, cwd=cwd, timeout=timeout, capture_output=capture_output)
    try:
        return await asyncio.to_thread(_run)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"命令超时 ({timeout}s): {' '.join(cmd)}")


def _load_state() -> dict[str, Any]:
    """读升级状态文件，并保证 history 一定是列表。

    这里必须兜底：三处 `s["history"].append(...)` 一旦因为文件缺键/半截写入而抛
    KeyError，异常会落进升级流水线的 except 分支 —— 而那个分支会顺手
    `git reset --hard HEAD@{1}`，等于"记录写失败"把一次已经成功的升级回滚掉，
    最后既没有历史也说不清代码处于哪个版本。
    """
    data: Any = None
    for attempt in range(3):
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            data = None
            break
        except Exception:
            # 另一个进程正在 os.replace、或句柄尚未放开：稍后重读，
            # 别把"暂时读不了"误判成"没有历史"
            data = None
            if attempt < 2:
                time.sleep(0.03)
    if not isinstance(data, dict):
        data = {"history": [], "current_backup": None}
    if not isinstance(data.get("history"), list):
        data["history"] = []
    return data


#: 状态文件的读-改-写互斥：升级流水线、自动版本检测线程、自动同步都会写同一份文件
_STATE_LOCK = threading.RLock()


def _save_state(s: dict[str, Any]):
    """原子落盘（临时文件 + os.replace）。

    直接 write_text 时，进程若在写到一半处被 --reload / 应用池回收杀掉，就会留下半截
    JSON，下次 _load_state 解析失败只能当"没有历史"，整份升级记录凭空消失。
    """
    payload = json.dumps(s, ensure_ascii=False, indent=2)
    with _STATE_LOCK:
        # 临时文件必须每次唯一：多个 worker 共用同一个 .tmp 名字时，两边交替写同一个
        # 路径，os.replace 反而会把内容混在一起的半截文件"原子地"发布出去。
        fd, tmp_name = tempfile.mkstemp(
            dir=str(STATE_FILE.parent), prefix=STATE_FILE.name + ".", suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            # Windows 上目标文件只要被别的句柄开着，os.replace 就抛 WinError 5；
            # 不重试就等于把刚要记的账又丢一次。
            for attempt in range(5):
                try:
                    os.replace(tmp_name, STATE_FILE)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        except Exception:
            try:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            except OSError:
                pass
            raise


def _mutate_state(mutator) -> dict[str, Any]:
    """在锁内完成 读->改->写，避免两个写入方互相覆盖对方的键（丢更新）。"""
    with _STATE_LOCK:
        s = _load_state()
        mutator(s)
        _save_state(s)
        return s


def _append_history(entry: dict[str, Any]) -> None:
    def _m(st: dict[str, Any]) -> None:
        st["history"].append(entry)
    _mutate_state(_m)


def _finalize_history(task_id: str, entry: dict[str, Any]) -> None:
    """把升级开始时占位的 in_progress 记录改写成最终状态；没有占位就补一条。"""
    def _m(st: dict[str, Any]) -> None:
        hist = st["history"]
        for i, h in enumerate(hist):
            if isinstance(h, dict) and h.get("task_id") == task_id:
                hist[i] = {**h, **entry}
                return
        hist.append(entry)
    _mutate_state(_m)


def _mark_stage(task_id: str, stage: str, extra: dict[str, Any] | None = None) -> None:
    """给「进行中」占位记录打阶段标记，供被打断后对账判断到底走到了哪一步。

    这只是事后判定的依据，写失败绝不能再把一次已经成功的升级拖进 except 分支
    （那里会顺手 git reset 回滚代码）。
    """
    try:
        entry: dict[str, Any] = {"task_id": task_id, "stage": stage,
                                 "stage_at": datetime.now().isoformat()}
        if extra:
            entry.update(extra)
        _finalize_history(task_id, entry)
    except Exception as e:
        logger.warning(f"[upgrade] 阶段标记 {stage} 写入失败(不影响升级): {e}")


def _history_entry(task_id: str) -> dict[str, Any] | None:
    with _STATE_LOCK:
        st = _load_state()
    for h in st.get("history", []):
        if isinstance(h, dict) and h.get("task_id") == task_id:
            return h
    return None


def _read_disk_version() -> str:
    """读工作区 version.json 的 latest_version（代码同步后它就是新版本号）"""
    try:
        data = json.loads((BASE_DIR / "version.json").read_text(encoding="utf-8"))
        return str(data.get("latest_version") or "")
    except Exception:
        return ""


def _is_desktop_mode() -> bool:
    """是否运行在桌面版（PyInstaller 冻结）里。

    桌面版由 Electron 拉起 backend-dist 里的 exe，没有 .git、也没有源码树；
    IIS/Python 部署的 Web 版始终从源码运行，不会是冻结态。
    本地调试可用环境变量 SMARTKB_DESKTOP=1 强制打开。
    """
    if os.environ.get("SMARTKB_DESKTOP", "").strip().lower() in ("1", "true", "yes"):
        return True
    return bool(getattr(sys, "frozen", False))


def _read_local_version_payload() -> dict[str, Any]:
    """读本机 version.json（桌面版里就是打包时塞进 _internal 的那份）"""
    try:
        return json.loads((BASE_DIR / "version.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _has_git_history() -> bool:
    """`.git` 里是否有真实提交（HEAD 可解析）。

    刚 `git init` 的空仓库不算：没有历史，`rev-list HEAD..origin/master`、
    `HEAD@{1}` 这些判据全都不成立，得先做一次全量同步。
    """
    if not (BASE_DIR / ".git").exists():
        return False
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
            capture_output=True, timeout=5, stdin=subprocess.DEVNULL, cwd=str(BASE_DIR),
            startupinfo=_make_startupinfo(),
            creationflags=subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0,
        )
        return r.returncode == 0
    except Exception:
        return False


def _deploy_mode() -> str:
    """部署形态：desktop（桌面版）/ git（克隆部署，可增量升级）/ source（源码包部署）"""
    if _is_desktop_mode():
        return "desktop"
    if _check_git_installed() and _has_git_history():
        return "git"
    return "source"


def _pid_alive(pid: int) -> bool:
    """进程是否还活着。判断不了就返回 True(交给锁超时兜底)，绝不冒误判后并发升级的险。

    Windows 上不能用 os.kill(pid, 0) —— CPython 在非 CTRL_* 信号分支会 OpenProcess +
    TerminateProcess，那是真的去杀进程。这里用只读的 PROCESS_QUERY_LIMITED_INFORMATION。
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32          # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                kernel32.CloseHandle(handle)
                return True
            return kernel32.GetLastError() != 87        # 87 = ERROR_INVALID_PARAMETER(无此进程)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True


def _sync_git_out(args: list[str], timeout: int = 20) -> str:
    """同步跑一条只读 git 命令；失败/超时一律返回空串（对账路径绝不允许抛异常）"""
    try:
        return _run_subprocess(["git", *args], cwd=str(BASE_DIR), timeout=timeout,
                               capture_output=True, env=_make_git_env()).strip()
    except Exception:
        return ""


def _origin_ref() -> str:
    """当前分支跟踪的远程引用（正常是 origin/master）；查不到才退回硬编码值。"""
    try:
        ref = _sync_git_out(["rev-parse", "--abbrev-ref", "--symbolic-full-name",
                             "@{upstream}"], timeout=10).strip()
    except Exception:
        ref = ""
    return ref if ref and "/" in ref else "origin/master"


def _git_behind_count(origin_ref: str) -> tuple[str, str, str]:
    """(HEAD, origin 引用, 落后提交数)，取不到的一项为空串。"""
    head = _sync_git_out(["rev-parse", "HEAD"])
    origin = _sync_git_out(["rev-parse", origin_ref])
    behind = ""
    if head and origin and head != origin:
        behind = _sync_git_out(["rev-list", "--count", f"HEAD..{origin_ref}"])
    return head, origin, behind


def _code_sync_completed(to_version: str, from_version: str = "",
                         head_before: str = "") -> tuple[bool, str]:
    """判断代码是否已经到位 —— 用来区分"被重启打断但其实成功了"和"真没升上去"。

    版本判据只在它能自证时才用：
      * 跨版本升级：工作区 version.json == 目标版本，说明确实换到了新版本；
      * 同版本热修复（7.6.0 → 7.6.0，升级历史里真有这样的记录）：version.json 前后
        一模一样，代码同步没同步都相等，只能靠"升级前的 HEAD 有没有前进"来证明；
      * 老记录没存 head_before 时，退回 git 判据（HEAD 是否还落后于 origin 引用）。
    """
    disk = _read_disk_version()
    target = str(to_version or "").strip()
    origin_ref = _origin_ref()

    def _git_verdict(prefix: str) -> tuple[bool, str]:
        head, origin, behind = _git_behind_count(origin_ref)
        if not head or not origin:
            return False, f"{prefix}，且无法用 git 佐证"
        if head == origin:
            return True, f"HEAD 已与 {origin_ref} 一致（{head[:8]}）"
        if behind == "0":
            return True, f"HEAD 已不再落后 {origin_ref}"
        return False, f"{prefix}，HEAD 仍落后 {origin_ref} {behind or '?'} 个提交"

    head = _sync_git_out(["rev-parse", "HEAD"]) if head_before else ""

    # 最硬的证据：记了升级前的 HEAD，而 HEAD 一动没动 —— 那 Step 2 根本没跑成
    if head_before and head and head == head_before:
        return False, (f"HEAD 仍是升级前的 {head[:8]}，代码未同步"
                       f"（version.json={disk or '未知'} 恰好等于目标版本 {target} 也说明不了什么）")

    if not target or target == "unknown":
        return _git_verdict(f"version.json={disk or '未知'}，本次目标版本未记录")

    if disk and _compare_versions(disk, target) == 0:
        same_version = bool(from_version) and _compare_versions(target, from_version) == 0
        if same_version and not head_before:
            return _git_verdict(f"同版本热修复（目标 {target} 与当前版本号相同）")
        moved = f"，HEAD 已从 {head_before[:8]} 前进到 {head[:8]}" if (head_before and head) else ""
        return True, f"工作区 version.json 已是目标版本 {disk}{moved}"

    mismatch = f"version.json={disk or '未知'} 与本次目标版本 {target} 不一致"
    if head_before and head and head != head_before:
        # 代码确实动过，只是远端后来又前进了（工作区版本已高于目标版本）：仍算同步完成，
        # 迁移/依赖到不到位另有 stage 标记负责判断，不靠这里兜。
        ok, why = _git_verdict(mismatch)
        if ok:
            return True, f"{mismatch}，但 HEAD 已从 {head_before[:8]} 前进到 {head[:8]}：{why}"
    # 版本对不上且拿不出"HEAD 前进过"的证据：不能只凭 git 一致就宣布成功，
    # 否则"远端后来又前进过"的老遗留记录会被误判成升到目标版本了。
    return False, mismatch


def _live_lock_owner() -> int | None:
    """仍存活且持有升级锁的其它进程 PID；无锁文件 / 持有者已死 / 锁内容损坏 -> None。"""
    if not LOCK_FILE.exists():
        return None
    try:
        pid = int((json.loads(LOCK_FILE.read_text(encoding="utf-8")) or {}).get("pid") or 0)
    except Exception:
        return None
    if pid and pid != os.getpid() and _pid_alive(pid):
        return pid
    return None


#: 历史页会被反复打开/刷新，对账不能每次都重新 spawn 一遍 git
_RECONCILE_MIN_INTERVAL_SECONDS = 60
#: "判不出成败"的记录短期内不再重跑 git（宽限期 30 分钟，5 分钟一轮足够）
_KEEP_RETRY_SECONDS = 300
_RECONCILE_GATE = threading.Lock()      # 同一进程内不允许两次对账并行
_last_reconcile_mono = 0.0
_keep_until_mono: dict[str, float] = {}


def finalize_orphan_upgrades(where: str = "startup", force: bool = False) -> dict[str, Any]:
    """收口"没人认领"的 in_progress 升级记录（带节流与互斥），实现见 _reconcile_orphans。"""
    global _last_reconcile_mono
    out: dict[str, Any] = {"finalized": 0, "interrupted": 0, "left_running": 0}
    now_mono = time.monotonic()
    if not force and now_mono - _last_reconcile_mono < _RECONCILE_MIN_INTERVAL_SECONDS:
        out["skipped"] = "throttled"
        return out
    if not _RECONCILE_GATE.acquire(blocking=False):
        out["skipped"] = "reconciling"
        return out
    try:
        _last_reconcile_mono = now_mono
        return _reconcile_orphans(out, where)
    finally:
        _RECONCILE_GATE.release()


def _reconcile_orphans(out: dict[str, Any], where: str) -> dict[str, Any]:
    """收口"没人认领"的 in_progress 升级记录，并尽量判定它的真实结果。

    现场成因（部署机最常踩）：Step 2 的 git reset --hard 会改写 backend/**.py，
    uvicorn --reload / IIS 应用池回收恰好在那一瞬间重启进程，Step 6 的成功记账永远写不下去
    —— 表现就是"版本明明升上去了，升级历史却一直显示升级中"。

    安全前提：本进程没在跑升级、且没有存活进程持有升级锁，否则一律不动
    （多 worker 部署时另一个进程可能真在升级）。
    判不出成败、且距今未超过 LOCK_TIMEOUT_SECONDS 的记录也先留着，等下一轮再看。

    判成成功只说明"代码到位了"：迁移/依赖有没有跟着跑完看记录里的 stage 标记，
    缺这段证据的记录要标成"迁移待核对"并另外通知管理员，不能混在绿色成功里蒙过去。
    """
    if _state.get("running"):
        return out
    holder = _live_lock_owner()
    if holder:
        logger.debug(f"[upgrade] {where} 对账跳过：PID={holder} 仍持有升级锁")
        return out

    now = datetime.now()
    now_mono = time.monotonic()
    done_list: list[str] = []
    lost_list: list[str] = []

    # 1) 先在锁内读出候选（很快），把 git 判定放到锁外做 —— 不让对账把并发的记账卡住
    with _STATE_LOCK:
        probes = [
            (h.get("task_id"), str(h.get("to_version") or ""), str(h.get("from_version") or ""),
             str(h.get("head_before") or ""), str(h.get("timestamp") or ""))
            for h in _load_state().get("history", [])
            if isinstance(h, dict) and h.get("status") == "in_progress" and h.get("task_id")
        ]
    if not probes:
        return out

    # 2) 锁外判定每条的真实结局
    verdicts: dict[Any, tuple[str, str]] = {}      # task_id -> ("success"|"interrupted"|"keep", 理由)
    for task_id, target, from_version, head_before, ts in probes:
        try:
            age = (now - datetime.fromisoformat(ts)).total_seconds()
        except Exception:
            # 时间戳缺失/带时区/格式怪异，一律按"够老了"处理，而不是让整轮对账崩掉
            age = LOCK_TIMEOUT_SECONDS + 1
        if (task_id in _keep_until_mono and now_mono < _keep_until_mono[task_id]
                and age <= LOCK_TIMEOUT_SECONDS):
            out["left_running"] += 1              # 刚判过"还看不出来"，别反复 spawn git
            continue
        completed, why = _code_sync_completed(target, from_version, head_before)
        if completed:
            verdicts[task_id] = ("success", why)
            _keep_until_mono.pop(task_id, None)
        elif age > LOCK_TIMEOUT_SECONDS:
            verdicts[task_id] = ("interrupted", why)
            _keep_until_mono.pop(task_id, None)
        else:
            verdicts[task_id] = ("keep", why)
            _keep_until_mono[task_id] = now_mono + _KEEP_RETRY_SECONDS
            out["left_running"] += 1

    # 3) 再进锁写回（重新读一遍，套用最新内容）
    unverified_items: list[dict[str, Any]] = []
    with _STATE_LOCK:
        st = _load_state()
        changed = False
        for h in st.get("history", []):
            if not isinstance(h, dict) or h.get("status") != "in_progress":
                continue
            verdict, why = verdicts.get(h.get("task_id"), ("keep", ""))
            if verdict == "success":
                stage = str(h.get("stage") or "")
                # stage 有没有到 migrated，就是"数据库迁移跑没跑完"的直接证据
                migrations_unverified = stage not in ("migrated", "deps_ok")
                h["status"] = "success"
                h["reconciled_from"] = "in_progress"
                h["reconciled_by"] = where
                h["reconciled_at"] = now.isoformat()
                h["stage_reached"] = stage or "unknown"
                h["migrations_unverified"] = migrations_unverified
                h["migrations_ack"] = False
                h["note"] = (
                    "升级流水线在改动代码后被服务重启打断、未能自行收尾；"
                    + why + "，按对账判定代码已同步。"
                    + (f"\n⚠️ 最后阶段只到「{h['stage_reached']}」，数据库迁移/依赖安装未能确认完成，"
                       "请核对库结构后点「已知晓」。" if migrations_unverified
                       else "\n迁移与依赖安装均已记录完成。")
                )
                out["finalized"] += 1
                done_list.append(f"{h.get('from_version')}->{h.get('to_version')}")
                if migrations_unverified:
                    unverified_items.append(dict(h))
                # /status 重启后也要有据可读：只有这条更新时才覆盖既有结果
                last = st.get("_last_upgrade_result") or {}
                if str(last.get("completed_at") or "") < str(h.get("timestamp") or ""):
                    st["_last_upgrade_result"] = {
                        "status": "success",
                        "from_version": h.get("from_version"),
                        "to_version": h.get("to_version"),
                        "commits": h.get("commits", 0),
                        "admin": h.get("admin", ""),
                        "client_ip": h.get("client_ip", ""),
                        "completed_at": h.get("timestamp"),
                        "reconciled_by": where,
                    }
                changed = True
            elif verdict == "interrupted":
                h["status"] = "interrupted"
                h["interrupted_at"] = now.isoformat()
                h["reconciled_by"] = where
                h["stage_reached"] = str(h.get("stage") or "unknown")
                h["note"] = f"升级未走完，且代码未升到目标版本：{why}"
                out["interrupted"] += 1
                lost_list.append(f"{h.get('from_version')}->{h.get('to_version')}")
                changed = True

        if changed:
            _save_state(st)

    if out["finalized"]:
        logger.warning(
            f"[upgrade] {where} 对账: {out['finalized']} 条卡在『升级中』的记录已按版本核对收口为成功"
            f"（{'; '.join(done_list[:3])}）"
        )
    if out["interrupted"]:
        logger.warning(
            f"[upgrade] {where} 对账: {out['interrupted']} 条升级记录未走完且代码未到位，已标记为中断"
            f"（{'; '.join(lost_list[:3])}）；请核对当前版本与数据库迁移是否完整"
        )
    if unverified_items:
        _notify_admins_unverified_migrations(unverified_items)
    return out


def _notify_admins_unverified_migrations(items: list[dict[str, Any]]) -> None:
    """收口成成功、但迁移/依赖未确认的记录，得让管理员真的看见（一个 Tooltip 会被忽略）。"""
    try:
        from backend.database import execute_query as _eq
        rows = _eq("SELECT username FROM users WHERE role=0")
        admins = [r[0] for r in rows] if rows else []
        if not admins:
            return
        lines = "\n".join(
            f"• {it.get('from_version')} → {it.get('to_version')}（{it.get('timestamp')}，"
            f"最后阶段 {it.get('stage_reached')}）" for it in items[:5]
        )
        from backend.api.notification_router import notify_users
        notify_users(
            usernames=admins,
            type_="system",
            title="⚠️ 升级被打断后已按版本收口，数据库迁移待核对",
            content="以下升级在改动代码后被服务重启打断：代码已确认同步到目标版本，"
                    "但数据库迁移/依赖安装未能确认完成。\n" + lines +
                    "\n请到「系统配置 → 版本管理 → 升级历史」核对库结构，确认后点「已知晓」。",
            related_link="/admin/system-config",
        )
    except Exception as e:
        logger.debug(f"[upgrade] 迁移待核对通知发送失败: {e}")


def reconcile_upgrade_state_on_startup() -> dict[str, Any]:
    """启动对账：释放上一代进程遗留的升级锁，并收口上一次"没走完"的升级记录。

    流水线在 git reset 之后被 --reload / 应用池回收打断时，老进程来不及写结尾，
    现场只剩一条 in_progress 记录 + 一个没人认领的锁文件，运维侧的表现就是
    "版本明明变了、历史里却一直显示升级中，再点升级又说有任务在跑"。
    """
    out: dict[str, Any] = {"finalized": 0, "interrupted": 0, "left_running": 0, "lock_released": False}
    # 顺序不能反：先确认锁没有存活持有者，才谈得上判断那条 in_progress 是"孤儿"
    try:
        if LOCK_FILE.exists():
            data = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
            pid = int(data.get("pid") or 0)
            if pid and pid != os.getpid() and not _pid_alive(pid):
                LOCK_FILE.unlink()
                out["lock_released"] = True
                logger.warning(f"[upgrade] 启动对账: 已释放上一代进程(PID={pid})遗留的升级锁")
    except Exception as e:
        logger.debug(f"[upgrade] 启动解锁检查未生效: {e}")

    try:
        out.update(finalize_orphan_upgrades(where="startup", force=True))
    except Exception as e:
        logger.warning(f"[upgrade] 启动对账失败: {e}")
    return out


def _set_progress(step: str, message: str, progress: int):
    _state["step"] = step
    _state["message"] = message
    _state["progress"] = progress


async def _restart_service():
    """升级完成提醒"""
    logger.info("✅ 升级完成，如需加载新代码请手动重启服务")
    _state["message"] = "✅ 升级完成，如需加载新代码请手动重启服务"


# 上一轮远程版本的取值结果：data=内容，source=从哪拿到的，errors=每个候选的失败原因。
# 前端靠 source 解释「为什么检测不到新版本」，靠 errors 给出可操作的排查线索。
_remote_version_cache: dict[str, Any] = {"ts": 0.0, "data": None, "source": "", "errors": []}
_version_url_rotation = 0  # 上轮命中的地址挪到首位，避免每次先撞一遍被墙的域名
_git_fetched_at = 0.0  # git 兜底 fetch 过的时刻：同一轮 behind 计算不再重复 fetch


def _version_url_candidates() -> list[str]:
    """权威地址 + 自定义地址（环境变量 SMARTKBS_VERSION_URLS，逗号分隔，自定义优先）"""
    urls = [u.strip() for u in os.environ.get("SMARTKBS_VERSION_URLS", "").split(",") if u.strip()]
    urls.extend(REMOTE_VERSION_URLS)
    return urls


def _version_mirror_candidates() -> list[str]:
    """公共 CDN 镜像（环境变量 SMARTKBS_VERSION_MIRRORS 可覆盖）——只在 git 也用不上时才试"""
    urls = [u.strip() for u in os.environ.get("SMARTKBS_VERSION_MIRRORS", "").split(",") if u.strip()]
    urls.extend(REMOTE_VERSION_MIRRORS)
    return urls


def _version_request_headers(url: str) -> dict[str, str]:
    """GitHub contents API 必须显式要求 raw，否则拿到的是 base64 包装的 JSON"""
    if "api.github.com" in url:
        return {"Accept": "application/vnd.github.raw", "User-Agent": "SmartKBS-version-check"}
    return {}

async def _fetch_version_http(
    urls: list[str] | None = None, *, rotate: bool = True
) -> tuple[dict[str, Any] | None, str, list[str]]:
    """逐个试地址，返回（数据, 命中来源, 失败原因列表）"""
    global _version_url_rotation
    candidates = urls if urls is not None else _version_url_candidates()
    r = _version_url_rotation % len(candidates) if (rotate and candidates) else 0
    if r:
        candidates = candidates[r:] + candidates[:r]
    errors: list[str] = []
    for idx, url in enumerate(candidates):
        try:
            async with httpx.AsyncClient(timeout=VERSION_FETCH_TIMEOUT, follow_redirects=True) as c:
                resp = await c.get(url, headers=_version_request_headers(url))
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("latest_version"):
                    if rotate:  # 只有权威列表参与"命中地址提前"的轮转
                        _version_url_rotation = (idx + r) % len(candidates)
                    return data, url, errors
                errors.append(f"{url} → 响应里没有 latest_version")
            else:
                errors.append(f"{url} → HTTP {resp.status_code}")
        except httpx.TimeoutException:
            errors.append(f"{url} → 超时 {VERSION_FETCH_TIMEOUT}s")
        except httpx.ConnectError:
            errors.append(f"{url} → 连接失败")
        except Exception as e:
            errors.append(f"{url} → {type(e).__name__}: {e}")
    return None, "", errors


async def _fetch_version_via_git() -> tuple[dict[str, Any] | None, str]:
    """git 兜底：直接从远程仓库的对象里读 version.json。

    传输走 git 智能 HTTP，跟管理员手动执行的 git pull origin master 是同一条路。
    部署机正是这个场景：github.com 通、raw 域名不通，没有这段就只能永远手动升级。
    """
    if not (_check_git_installed() and (BASE_DIR / ".git").exists()):
        return None, ""
    try:
        await _git_fetch_latest(timeout=60)
    except Exception as e:
        logger.warning(f"[upgrade] git 兜底 fetch 失败，改用本地已有对象: {e}")
    for candidate in (_origin_ref(), "origin/master", "FETCH_HEAD"):
        try:
            out = await _run_git(["show", f"{candidate}:version.json"], timeout=20)
            data = json.loads(out)
        except Exception:
            continue
        if isinstance(data, dict) and data.get("latest_version"):
            return data, f"git:{candidate}"
    return None, ""


async def _fetch_remote_version(*, use_cache: bool = True) -> dict[str, Any] | None:
    """获取远程 version.json：HTTP 多镜像 → 全部失败再走 git 兜底（结果缓存 60s）"""
    now = time.time()
    if use_cache and _remote_version_cache["data"] and now - _remote_version_cache["ts"] < VERSION_CACHE_TTL:
        return _remote_version_cache["data"]

    # 顺序＝可信度：① 权威 HTTP（raw / github.com）② git 仓库真值 ③ 公共 CDN 镜像。
    # CDN 必须排在 git 之后：它有边缘缓存，会在版本回退/同版本号重发时吐旧值，
    # 让页面提示一个仓库里不存在的版本；git 读的就是 origin/master，不可能滞后。
    data, source, errors = await _fetch_version_http()
    if data is None:
        data, git_source = await _fetch_version_via_git()
        if data is not None:
            source = git_source
            logger.info("[upgrade] 权威 HTTP 不通，已用 git 读到仓库真值")
    if data is None:
        mirror_data, mirror_url, mirror_errors = await _fetch_version_http(
            _version_mirror_candidates(), rotate=False
        )
        errors.extend(mirror_errors)
        if mirror_data is not None:
            data = mirror_data
            source = f"{mirror_url}{MIRROR_SOURCE_MARK}"
            logger.warning(
                f"[upgrade] git 兜底也不通，退回公共镜像 {mirror_url}；"
                "镜像有缓存，报出的版本可能偏旧或偏新，以 git 恢复后的结果为准"
            )

    _remote_version_cache.update({"ts": now, "data": data, "source": source, "errors": errors})
    if data is None:
        logger.warning("[upgrade] 远程版本获取失败（权威 HTTP / git / CDN 全试）：" + " | ".join(errors[:4]))
        return None
    logger.info(f"[upgrade] 远程版本 {data.get('latest_version')} 来源={source}")
    return data


def _remote_from_mirror() -> bool:
    """本轮远端 version.json 是不是从 CDN 镜像读到的。

    镜像有边缘缓存，同版本号重发时可能继续吐旧值 —— 据此断言"已是最新"就是误报，
    所以引导型面板只把它当作「未确认」。
    """
    return MIRROR_SOURCE_MARK in (_remote_version_cache.get("source") or "")


async def _git_fetch_latest(*, timeout: int = 120) -> str:
    """拉取远程最新代码：只 fetch origin master，不用 --all。

    `git fetch --all` 会把每一个 remote 都拉一遍，任何一个连不上（早期配的
    ssh://github-443 别名、失效镜像、内网备用源）都会让整条命令非零退出。
    表现就是"手动 git pull origin master 能升级，页面升级却报连不上 GitHub"。
    origin/master 才是升级唯一要的东西，坏 remote 不该有权否决升级。
    """
    global _git_fetched_at
    try:
        out = await _run_git(["fetch", "origin", "master", "--quiet"], timeout=timeout)
    except Exception as e:
        logger.warning(f"[upgrade] git fetch origin master 失败，退回 --all 再试一次: {e}")
        out = await _run_git(["fetch", "--all"], timeout=timeout)
    _git_fetched_at = time.time()
    return out


async def _count_behind() -> int:
    """获取远程最新并计算落后 commit 数（用于升级前确认）"""
    try:
        await _git_fetch_latest(timeout=120)
        out = await _run_git(
            ["rev-list", "--count", "HEAD..origin/master"], timeout=30
        )
        return int(out)
    except Exception:
        return -1


# ── 文件锁 ──


LOCK_TIMEOUT_SECONDS = 1800  # 锁超时：30 分钟（升级不可能超过此时间）


def _acquire_lock() -> bool:
    """尝试获取升级锁（原子操作）。返回 True 表示获取成功。"""
    try:
        # 先检查是否存在过期锁
        if LOCK_FILE.exists():
            try:
                data = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
                lock_time = data.get("time", "")
                lock_pid = data.get("pid", 0)
                # 情况 1：锁文件超过超时时间 → 视为过期
                if lock_time:
                    elapsed = (datetime.now() - datetime.fromisoformat(lock_time)).total_seconds()
                    if elapsed > LOCK_TIMEOUT_SECONDS:
                        logger.warning(f"[lock] 发现过期锁文件（{elapsed:.0f}秒前，PID={lock_pid}），已清理")
                        LOCK_FILE.unlink()
                    elif not _pid_alive(int(lock_pid or 0)):
                        # 时间没超但进程已经没了：上一次升级被 --reload / 应用池回收打断
                        logger.warning(f"[lock] 锁记录 PID={lock_pid} 已不存在(上次升级被中断)，清理后继续")
                        LOCK_FILE.unlink()
                    else:
                        return False  # 锁未过期且进程仍在，视为确有升级任务在跑
                else:
                    return False
            except (json.JSONDecodeError, ValueError, OSError):
                # 锁文件损坏 → 清理后重新获取
                try:
                    LOCK_FILE.unlink()
                except Exception:
                    return False

        # 用 os.open 的 O_CREAT|O_EXCL 实现原子创建
        fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
        LOCK_FILE.write_text(
            json.dumps({
                "pid": os.getpid(),
                "host": platform.node(),
                "time": datetime.now().isoformat(),
            }),
            encoding="utf-8",
        )
        return True
    except FileExistsError:
        return False
    except Exception:
        return False


def _release_lock():
    """释放升级锁"""
    try:
        if LOCK_FILE.exists():
            # 只删除自己持有的锁（检查 PID 匹配），避免误删其他 worker 的锁
            try:
                data = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
                if data.get("pid") == os.getpid():
                    LOCK_FILE.unlink()
                # 如果 PID 不匹配，说明是其他 worker 的锁，不删除
            except (json.JSONDecodeError, OSError):
                LOCK_FILE.unlink()  # 损坏的锁文件直接清理
    except Exception as e:
        logger.warning(f"升级锁文件清理失败: {e}")


def _get_client_ip(request: Request) -> str:
    """从请求中提取客户端真实 IP（多层兜底）"""
    # ── 优先级 1：标准代理头 ──
    # X-Forwarded-For: client, proxy1, proxy2
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        ip = forwarded.split(",")[0].strip()
        if ip and ip != "127.0.0.1" and ip != "::1":
            return ip
        # 如果只有 127.0.0.1 说明代理在本地，继续尝试其他方式获取真实 IP

    # ── 优先级 2：其他常见的代理头 ──
    for header in ["X-Real-IP", "CF-Connecting-IP", "True-Client-IP", "Client-IP"]:
        ip = request.headers.get(header, "")
        if ip:
            return ip.strip()

    # ── 优先级 3：FastAPI/Starlette 的 request.client ──
    try:
        client = request.client
        if client is not None and client.host:
            # IIS httpPlatform 场景：request.client 返回的是 127.0.0.1
            # 此时如果 X-Forwarded-For 有值但也是 127.0.0.1，说明没有真实代理头，只能返回这个
            return client.host
    except Exception:
        pass

    # ── 优先级 4：直接读取 ASGI scope ──
    try:
        scope = getattr(request, "scope", None) or {}
        scope_client = scope.get("client")
        if scope_client and isinstance(scope_client, (list, tuple)) and len(scope_client) >= 2:
            ip = str(scope_client[0])
            if ip:
                return ip
    except Exception:
        pass

    # ── 兜底：记录所有请求头便于排查 ──
    logger.warning(
        f"[upgrade] 无法获取客户端 IP！请求头: {dict(request.headers)}, "
        f"scope.client: {getattr(request, 'scope', {}).get('client')}"
    )
    return ""


def _git_home_dir() -> Path:
    """给 git 当 HOME/USERPROFILE 的可写目录。

    Web/源码部署仍是 <项目根>/Temp（与历史一致）；桌面版 BASE_DIR 在安装目录里
    （Program Files 下标准用户不可写，覆盖安装还会被清掉），拿不到可写位就退回系统临时目录。
    """
    for cand in (Path(STORAGE_DIR) / "Temp", Path(tempfile.gettempdir()) / "smartkbs-git"):
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".skb-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return cand
        except OSError:
            continue
    return Path(tempfile.gettempdir())


def _make_git_env() -> dict[str, str]:
    """构建统一的 Git 环境变量"""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    temp_dir = str(_git_home_dir())
    env.setdefault("HOME", temp_dir)
    env.setdefault("USERPROFILE", temp_dir)
    env["GIT_DIR"] = str(BASE_DIR / ".git")
    env["GIT_WORK_TREE"] = str(BASE_DIR)
    return env


def _run_migrations(from_version: str, to_version: str) -> list[str]:
    """按版本顺序执行数据库迁移脚本"""
    applied = []
    if not MIGRATIONS_DIR.exists():
        return applied

    mig_files = sorted(MIGRATIONS_DIR.glob("V*.py"))
    for mig in mig_files:
        ver = mig.stem.lstrip("V").replace("_", ".")
        if _compare_versions(ver, from_version) > 0 and _compare_versions(ver, to_version) <= 0:
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location(
                    f"migrations.{mig.stem}", mig
                )
                if spec is None or spec.loader is None:
                    raise RuntimeError(f"无法加载迁移脚本 {mig.name}")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if hasattr(mod, "migrate"):
                    mod.migrate()
                    applied.append(ver)
                    logger.info(f"数据库迁移 V{ver} 完成")
            except Exception as e:
                logger.error(f"数据库迁移 V{ver} 失败: {e}")
                raise RuntimeError(f"迁移 V{ver} 失败: {e}")
    return applied


def _compare_versions(v1: str, v2: str) -> int:
    """比较两个版本号，>0 表示 v1 > v2
    安全处理非数字后缀（如 "6.7.0-beta" 视为 "6.7.0"）
    """
    def _parse(v: str) -> list[int]:
        parts = []
        for x in v.split("."):
            # 提取数字部分，忽略后缀
            digits = ""
            for ch in x:
                if ch.isdigit():
                    digits += ch
                else:
                    break
            parts.append(int(digits) if digits else 0)
        return parts
    p1 = _parse(v1)
    p2 = _parse(v2)
    for a, b in zip(p1, p2):
        if a != b:
            return a - b
    return len(p1) - len(p2)


async def _check_version_prompt(mode: str, *, git_init_available: bool = False) -> VersionCheckResult:
    """引导型版本检测（desktop / source）：只比 version.json，不碰 git。

    这两类部署更新频繁，常常「同一个发布版本号重新打包」，只比版本号会漏报，
    所以再比一个发版时写入的构建标识 desktop_build：版本号或构建标识任一变化
    都算「有更新」，引导用户去 Release 页取新产物。

    Args:
        mode: "desktop"（下载新安装包）或 "source"（下载新源码包）
        git_init_available: 源码包部署且本机已装 Git 时置 True，前端据此显示
            「一键转 Git 部署，以后站内增量升级」入口。
    """
    remote = await _fetch_remote_version()
    local = _read_local_version_payload()
    current = APP_VERSION
    local_build = str(local.get("desktop_build") or "")
    target = "安装包" if mode == "desktop" else "源码包"

    if remote is None:
        hint = (
            "远程版本获取失败（HTTP 镜像与 git 兜底都没通）：\n"
            + "\n".join(_remote_version_cache["errors"][:3])
            + f"\n可直接前往下载页手动取最新{target}。"
        )
        return VersionCheckResult(
            current_version=current,
            latest_version=current,
            has_update=False,
            changelog=[],
            breaking_changes=[],
            release_date="",
            desktop_mode=(mode == "desktop"),
            deploy_mode=mode,
            desktop_build=local_build,
            download_url=RELEASE_PAGE_URL,
            git_init_available=git_init_available,
            remote_fetched=False,
            git_issues=[hint],
            remote_errors=list(_remote_version_cache["errors"]),
        )

    latest = str(remote.get("latest_version") or current)
    latest_build = str(remote.get("desktop_build") or "")
    # 版本号更高 → 有更新；版本号相同但构建标识不同 → 同版本号重打包，也算有更新
    version_changed = _compare_versions(latest, current) > 0
    # 本机没有构建标识（早于该字段的旧包 / 旧源码包）而远端有 → 也算有新产物
    build_changed = bool(latest_build) and latest_build != local_build
    has_update = version_changed or build_changed
    # 镜像源只能「发现」新版本，不能「确认没有新版本」：它的边缘缓存会吐旧值，
    # 而同版本号重发时旧值恰好与本机完全相等 —— 直接说"已是最新"就是误报。
    from_mirror = _remote_from_mirror()

    logger.info(
        f"[version-check] {mode} 当前={current}/{local_build or '未知构建'} "
        f"远端={latest}/{latest_build or '未知构建'} 有更新={has_update} 镜像源={from_mirror}"
    )

    return VersionCheckResult(
        current_version=current,
        latest_version=latest,
        has_update=has_update,
        changelog=remote.get("changelog", []),
        breaking_changes=remote.get("breaking_changes", []),
        release_date=remote.get("release_date", ""),
        behind_commits=0,
        last_checked=datetime.now(timezone.utc).isoformat(),
        desktop_mode=(mode == "desktop"),
        deploy_mode=mode,
        desktop_build=local_build,
        latest_desktop_build=latest_build,
        download_url=RELEASE_PAGE_URL,
        git_init_available=git_init_available,
        version_source=_remote_version_cache["source"],
        mirror_source=from_mirror,
        remote_fetched=True,
    )


# ═══════════════════════════════════════════════════════
#  API 端点
# ═══════════════════════════════════════════════════════

@router.get("/version-check")
async def check_version(request: Request) -> VersionCheckResult:
    """① 检测最新版本（仅 HTTP 获取 version.json，~1KB）"""
    user = get_current_user(request)
    require_admin(user)

    # 引导型部署（桌面版 / 源码包部署）：没有可用的 git 历史，走「检测 + 引导下载」。
    # 源码包部署若本机已装 Git，额外给一个「一键转 Git 部署」入口（转完即可站内增量升级）。
    deploy_mode = _deploy_mode()
    if deploy_mode == "desktop":
        return await _check_version_prompt("desktop")
    if deploy_mode == "source":
        return await _check_version_prompt("source", git_init_available=_check_git_installed())

    git_ok = _check_git_installed()
    if git_ok:
        # 自动初始化 Git 仓库（.git 缺失时 git init + remote add），确保能检测到同版本内新提交
        try:
            _git_setup_repo()
        except Exception:
            pass
    git_issues = _check_git_env() if git_ok else []
    # 仓库垃圾单独回传（不是"错误"，是给前端一个可一键清理的数据）
    residue: dict[str, Any] | None = None
    if git_ok:
        try:
            scan = await asyncio.to_thread(_scan_pack_residue)
            if scan["count"]:
                scan.pop("removable", None)
                residue = scan
        except Exception as e:
            logger.warning(f"[version-check] 扫描 pack 残留失败: {e}")
    remote = await _fetch_remote_version()
    current = APP_VERSION

    if remote is None:
        hint = (
            "远程版本获取失败（HTTP 镜像与 git 兜底都没通）：\n"
            + "\n".join(_remote_version_cache["errors"][:3])
            + "\n若服务器只能访问 github.com，多半已是 git 兜底成功；"
            "仍失败时可设环境变量 SMARTKBS_VERSION_URLS 指向内网可达的镜像地址。"
        )
        return VersionCheckResult(
            current_version=current,
            latest_version=current,
            has_update=False,
            changelog=[],
            breaking_changes=[],
            release_date="",
            git_available=git_ok,
            git_download_url="https://git-scm.com/downloads/win" if not git_ok else "",
            pack_residue=residue,
            remote_fetched=False,
            git_issues=git_issues + [hint],
            remote_errors=list(_remote_version_cache["errors"]),
        )

    latest = remote.get("latest_version", current)

    # 先执行 git fetch 刷新本地 ref，确保能检测到同版本内的新提交
    behind = 0
    if git_ok and not git_issues:
        try:
            # git 兜底刚 fetch 过就别再拉一次：同一轮 fetch 两次只是拖慢页面
            if time.time() - _git_fetched_at > VERSION_CACHE_TTL:
                await _git_fetch_latest(timeout=120)
            out = await _run_git(
                ["rev-list", "--count", "HEAD..origin/master"], timeout=30
            )
            behind = int(out) if out else 0
        except Exception as e:
            logger.warning(f"[version-check] Git fetch/计数失败: {e}")

    # 有更新条件：版本号不同 或 同版本内有新提交（热修复）
    version_changed = latest != current
    # 护栏：版本号不同、但 git 里一个待拉取提交都没有，说明拿到的 version.json 与
    # 仓库 HEAD 不同步（典型成因是 CDN 边缘缓存滞后）。此时不能提示"有更新"——
    # 点下去只会对着同一个 HEAD 空跑一次 reset，还会写进一条假的升级历史。
    stale_remote = bool(git_ok and not git_issues and version_changed and behind == 0)
    if stale_remote:
        logger.warning(
            f"[version-check] 远程版本 {latest} 与本地 HEAD 不同步（落后 0 个提交），"
            f"判定来源滞后：{_remote_version_cache['source']}"
        )
    has_update = (version_changed and not stale_remote) or (behind > 0)

    # 检查是否有预缓存
    prefetched = False
    try:
        state = _load_state()
        cached_ver = state.get(_AUTO_PREFETCH_KEY, "")
        if cached_ver:
            # 验证预缓存的版本是否与当前检测到的一致
            expected_key = f"{latest}:{behind}"
            if cached_ver == expected_key:
                prefetched = True
    except Exception:
        pass

    return VersionCheckResult(
        current_version=current,
        latest_version=latest,
        has_update=has_update,
        changelog=remote.get("changelog", []),
        breaking_changes=remote.get("breaking_changes", []),
        release_date=remote.get("release_date", ""),
        behind_commits=behind,
        last_checked=datetime.now(timezone.utc).isoformat(),
        git_available=git_ok,
        git_download_url="https://git-scm.com/downloads/win" if not git_ok else "",
        git_issues=git_issues,
        prefetched=prefetched,
        pack_residue=residue,
        version_source=_remote_version_cache["source"],
        mirror_source=_remote_from_mirror(),
    )


@router.get("/repo-hygiene")
async def get_repo_hygiene(request: Request) -> dict[str, Any]:
    """①-d 仓库体检（只读）：.git 里堆了多少中断 fetch 的残留"""
    require_admin(get_current_user(request))
    scan = await asyncio.to_thread(_scan_pack_residue)
    scan.pop("removable", None)
    return scan


@router.post("/repo-hygiene/clean")
async def clean_repo_hygiene(request: Request, deep: bool = False) -> dict[str, Any]:
    """①-e 清理仓库垃圾：删中断 fetch 残留；deep=true 再跑一次 git gc 重排 pack

    安全边界：只删 10 分钟没动过的 tmp_* 和没有同名 .pack 的 .idx/.rev。
    正在进行的升级（内存状态或锁文件）会直接拒绝，避免误删并发 fetch 的临时包。
    """
    require_admin(get_current_user(request))
    if _state["running"] or _live_lock_owner():
        raise HTTPException(status_code=409, detail="升级正在进行中，等它结束再清理")
    result = await asyncio.to_thread(_cleanup_pack_residue, gc_after=deep)
    if result["removed_count"]:
        result["message"] = (
            f"已清理 {result['removed_count']} 个残留文件，释放 {result['freed_mb']:.2f} MB"
            + (f"；{result['gc']}" if result["gc"] else "")
        )
    else:
        result["message"] = "没有需要清理的残留（只删过期临时文件与孤立索引，*.pack 不会动）"
    scan = await asyncio.to_thread(_scan_pack_residue)
    scan.pop("removable", None)
    result["remaining"] = {"count": scan["count"], "mb": scan["mb"]}
    return result


# ── 配置守护（升级期） ──
# reset --hard 只动已跟踪文件，配置正常不会被删；但下面两种情况升级后照样"读不到配置"：
#   1) 配置还躺在 backend/ 下，而新代码读 STORAGE_DIR 根，且进程在 Step 2 之后没有重启
#      （IIS 应用池不回收时就是这样），启动期的 data_migration 根本没机会执行；
#   2) 根目录留着上一轮"被重置后又被页面保存"的默认值配置，启动迁移按"目标已存在"跳过。
# 所以在动代码之前先把当前真正生效的那份配置留底，reset 之后校验并回填。

def _config_guard_candidates() -> list[Path]:
    return [
        Path(STORAGE_DIR) / "system_config.json",
        Path(STORAGE_DIR) / "system_config.json.bak",
        BASE_DIR / "backend" / "system_config.json",
        BASE_DIR / "backend" / "system_config.json.bak",
    ]


def _snapshot_config(guard_dir: Path) -> dict[str, Any]:
    """reset 之前留一份"当前生效配置"的底，返回 {src, snap, score}"""
    from backend.data_migration import score_config
    best: tuple[int, Path] | None = None
    for p in _config_guard_candidates():
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict) or not data:
            continue
        s = score_config(data)
        if best is None or s > best[0]:
            best = (s, p)
    if best is None:
        return {}
    try:
        guard_dir.mkdir(parents=True, exist_ok=True)
        snap = guard_dir / "system_config.json"
        shutil.copy2(best[1], snap)
    except Exception as exc:
        logger.warning(f"[upgrade] 配置守护: 留底失败（不影响升级）: {exc}")
        return {}
    logger.info(f"[upgrade] 配置守护: 已留底 {best[1]}（健康分 {best[0]}）→ {snap}")
    return {"src": str(best[1]), "snap": str(snap), "score": best[0]}


def _restore_config_after_sync(snapshot: dict[str, Any]) -> None:
    """reset 之后校验配置目标位；缺失或被重置成默认值就回填（回填前留现场）"""
    if not snapshot:
        return
    from backend.data_migration import looks_like_factory_default, score_config
    target = Path(STORAGE_DIR) / "system_config.json"
    snap = Path(snapshot["snap"])
    if not snap.is_file():
        return
    cur_score = -1
    cur_is_factory = True
    if target.is_file():
        try:
            cur_cfg = json.loads(target.read_text(encoding="utf-8"))
            cur_score = score_config(cur_cfg)
            cur_is_factory = looks_like_factory_default(cur_cfg)
        except Exception:
            cur_score = -1
    # 目标位健康（分数够、且不像出厂默认值）才保持不动；
    # "文件存在但内容已经是默认值"是最阴的一种 —— 看 exists 一切正常，业务却全线异常。
    if not cur_is_factory and cur_score >= max(int(snapshot["score"]) - 1, 3):
        logger.info(f"[upgrade] 配置守护: 目标位配置健康（分 {cur_score}），保持不动")
        return
    try:
        if target.exists():
            keep = target.with_name(
                f"{target.name}.before-upgrade-restore.{datetime.now().strftime('%Y%m%d_%H%M%S')}")
            shutil.copy2(target, keep)
            logger.warning(f"[upgrade] 配置守护: 现场健康分 {cur_score}，已备份为 {keep.name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snap, target)
        os.utime(target, None)          # 让运行中的进程立刻重读（mtime 缓存失效）
        logger.warning(f"[upgrade] 配置守护: 已用升级前留底恢复配置 → {target}（分 {snapshot['score']}）")
    except Exception as exc:
        logger.error(f"[upgrade] 配置守护: 恢复失败，请手工把 {snap} 覆盖到 {target}: {exc}")


def _sqlite_backup_of(live_db: Path, dst: Path) -> str:
    """给正在使用的库拍一份一致性快照，返回方式标记（sqlite / file）

    优先走 SQLite 在线备份（拿写锁、按页复制，WAL 下也一致）；
    万一库被打不开或损坏，退回"主库 + -wal + -shm 整组拷贝"，
    宁可留下一份可能旧的备份，也不要什么都没有。
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        _sqlite_restore(live_db, dst)      # 同一个 API：src -> dst
        return "sqlite"
    except Exception as exc:
        logger.warning("[备份] %s 在线快照失败，改用文件拷贝：%s", live_db.name, exc)
    try:
        if dst.exists():
            dst.unlink()
    except OSError:
        pass
    shutil.copy2(live_db, dst)
    for suffix in ("-wal", "-shm"):
        side = Path(str(live_db) + suffix)
        if side.exists():
            try:
                shutil.copy2(side, Path(str(dst) + suffix))
            except OSError:
                pass
    return "file"


def _write_backup_manifest(backup_dir: Path, payload: dict[str, Any]) -> None:
    """给备份目录留一份清单：里面到底有什么、当时是什么版本、有没有降级警告"""
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        (backup_dir / "manifest.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("[备份] 清单写入失败（不影响备份本身）：%s", exc)


def _read_backup_manifest(backup_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _clear_readonly(path: str) -> None:
    """Windows 上只读文件/目录删不掉（WinError 5 拒绝访问），先把只读位清掉"""
    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass


def _force_rmtree(path: Path) -> None:
    """删目录树，对只读位免疫

    为什么需要：备份副本是从内容目录拷来的，而 `root\\html\\puzzle\\*.swf` 这类老课件素材
    常常带只读属性，一旦被带进备份，裸 `shutil.rmtree` 撞上它就整棵删不掉，管理员只看到
    "删除失败：[WinError 5] 拒绝访问"。清掉只读再重试；仍失败就原样抛出，由调用方报出路径。
    """
    def _onerror(func, failed_path, _exc_info):
        _clear_readonly(failed_path)
        func(failed_path)

    shutil.rmtree(path, onerror=_onerror)


def _force_unlink(path: Path) -> None:
    """删单个文件，同样先清只读"""
    _clear_readonly(str(path))
    path.unlink()


def _content_backup_pairs() -> list[tuple[Path, str]]:
    """整站备份要附带的内容目录（相对 STORAGE_DIR 的名字）

    教师/管理员的用户名目录（root 之外的 youufis 等）不在静态清单里——
    2026-11-29 前它们被整站备份无声漏掉，现按 users 表动态补齐。
    """
    from backend.data_migration import staff_content_dirs
    names = ("root", "stu", "question_media", "temp_uploads", "chat_assets", "ChatHistory", "kb_files") \
        + tuple(staff_content_dirs())
    out: list[tuple[Path, str]] = []
    for name in names:
        d = Path(STORAGE_DIR) / name
        if d.is_dir():
            out.append((d, name))
    return out


def _backup_content_snapshot(backup_dir: Path, records: list[dict[str, Any]]) -> dict[str, Any]:
    """把内容目录整份拷进备份（同一目录名放在 backup/content/ 下）"""
    root = backup_dir / "content"
    summary: dict[str, Any] = {}
    for src, name in _content_backup_pairs():
        dst = root / name
        local: list[dict[str, Any]] = []
        try:
            n = _copy_tree_into(src, dst)
        except Exception as exc:
            logger.warning("[备份] 内容目录 %s 拷贝失败：%s", src, exc)
            summary[name] = {"files": 0, "error": str(exc)}
            continue
        summary[name] = {"files": n}
        records.extend(local)
    if summary:
        total = sum(int(v.get("files") or 0) for v in summary.values())
        logger.info("[备份] 内容目录已附带 %d 个文件", total)
    return summary


def _copy_tree_into(src: Path, dst: Path, limit: int = 200000) -> int:
    """目录整份复制（备份方向：目标是新目录，同名文件以源为准），返回文件数"""
    if not src.is_dir():
        return 0
    copied = 0
    for root, _dirs, files in os.walk(src):
        _dirs[:] = [d for d in _dirs if d != "_tmp"]     # 知识库临时上传区不进备份
        rel = Path(root).relative_to(src)
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for name in files:
            if copied >= limit:
                logger.warning("[备份] %s 文件数超过上限 %d，剩余未拷", src, limit)
                return copied
            src_file = Path(root) / name
            dst_file = dst / rel / name
            try:
                # 不用 copy2：copystat 会把源文件的只读属性一起带进备份，这份备份以后
                # 就删不掉了（WinError 5）。备份只保时间戳，属性一律按新建文件走。
                shutil.copyfile(src_file, dst_file)
                st = src_file.stat()
                os.utime(dst_file, (st.st_atime, st.st_mtime))
                copied += 1
            except Exception as exc:
                logger.warning("[备份] 拷贝 %s 失败：%s", src_file, exc)
    return copied


def _restore_content_missing(backup_dir: Path) -> dict[str, int]:
    """把备份里的内容目录**只补缺失**地并回来（绝不覆盖现有文件）

    数据库回退到升级前、文件却停在升级后，表现就是"记录在、点开 404"。
    只补不覆：即便备份比现在旧，也不会盖掉升级后新产生的文件。
    """
    root = backup_dir / "content"
    out: dict[str, int] = {}
    if not root.is_dir():
        return out
    for sub in sorted(p for p in root.iterdir() if p.is_dir()):
        dst = Path(STORAGE_DIR) / sub.name
        copied = 0
        for base, _dirs, files in os.walk(sub):
            rel = Path(base).relative_to(sub)
            (dst / rel).mkdir(parents=True, exist_ok=True)
            for name in files:
                target = dst / rel / name
                if target.exists():
                    continue
                try:
                    # 同 _copy_tree_into：只取内容与时间戳。用 copy2 会把备份里的只读属性
                    # 带回线上目录，那个文件以后既改不动也删不动。
                    src_file = Path(base) / name
                    shutil.copyfile(src_file, target)
                    st = src_file.stat()
                    os.utime(target, (st.st_atime, st.st_mtime))
                    copied += 1
                except Exception as exc:
                    logger.warning("[备份恢复] 补文件 %s 失败：%s", target, exc)
        if copied:
            out[sub.name] = copied
    return out


#: 只有主库有这个表；题库/schema 不同，不能拿同一把尺子量
_DB_MARKER_TABLES = {"smartkb.db": "users", "questions.db": "question_bank", "local_kb.db": "kb_docs"}


def _db_integrity(db: Path) -> str:
    """恢复后做一次只读体检：把"备份本身是坏的"这件事当场说出来

    判据分三层：SQLite 自身完整性 → 有表 → 主库/题库各自的关键表在不在。
    只查 users 会把正常的 questions.db 误报成"不是本平台数据库"。
    """
    try:
        con = sqlite3.connect(f"file:{str(db).replace(chr(92), '/')}?mode=ro", uri=True, timeout=15)
        try:
            row = con.execute("PRAGMA integrity_check").fetchone()
            verdict = str(row[0]) if row else "unknown"
            if verdict != "ok":
                return f"integrity={verdict}"
            n_tables = con.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()
            if not (n_tables and n_tables[0]):
                return "库里没有任何表（多半不是本平台数据库）"
            marker = _DB_MARKER_TABLES.get(db.name)
            if marker:
                has = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (marker,)).fetchone()
                if not has:
                    return f"缺少关键表 {marker}（可能不是本平台的 {db.name}）"
            return "ok"
        finally:
            con.close()
    except Exception as exc:
        return f"检查失败: {exc}"


async def _local_changes_patch(guard_dir: Path) -> dict[str, Any]:
    """reset 之前把"本机对被跟踪文件的改动"存成补丁

    学校如果改过模板/提示词/构建产物，git reset --hard 会静默丢弃，而且失败回滚也回不来。
    这里不阻断升级（管理员已经明确点了几次确认），但一定留一份可手工 apply 的补丁。
    """
    try:
        status = await _run_git(["status", "--porcelain"], timeout=30)
    except Exception as exc:
        return {"error": str(exc)}
    lines = [ln for ln in (status or "").splitlines() if ln.strip()]
    if not lines:
        return {"modified": 0}
    try:
        guard_dir.mkdir(parents=True, exist_ok=True)
        diff = await _run_git(["diff", "HEAD", "--binary"], timeout=120)
        (guard_dir / "local-changes.patch").write_text(diff or "", encoding="utf-8")
        (guard_dir / "local-changes.txt").write_text("\n".join(lines), encoding="utf-8")
    except Exception as exc:
        logger.warning("[upgrade] 本地改动补丁保存失败：%s", exc)
    logger.warning("[upgrade] 检测到 %d 处本地改动，已留补丁 local-changes.patch", len(lines))
    return {"modified": len(lines), "sample": lines[:20]}


async def _check_tracked_user_data() -> list[str]:
    """列出「被 git 跟踪、但属于运行期数据」的路径；命中即应中止升级"""
    try:
        out = await _run_git(["ls-files"], timeout=60)
    except Exception as exc:
        logger.warning("[upgrade] 读取 git 跟踪清单失败（跳过检查）: %s", exc)
        return []
    hits: list[str] = []
    for line in (out or "").splitlines():
        rel = line.strip().replace("\\", "/")
        if not rel:
            continue
        parts = rel.split("/")
        name = parts[-1]
        if name in _CRITICAL_TRACKED_NAMES or name.endswith(_CRITICAL_TRACKED_SUFFIXES) \
                or parts[0] in _CRITICAL_TRACKED_TOPS:
            hits.append(rel)
    return hits


#: 备份保留策略：每类各留最近 N 份，超出的自动清理（磁盘不会被备份吃满）
BACKUP_KEEP_EACH = 10


def _prune_backups(keep: int = BACKUP_KEEP_EACH) -> list[str]:
    """按前缀分组保留最近 `keep` 份，删掉更早的（连同同名 .tar）。

    为什么需要：一次整站备份可能几百 MB～几 GB，以前只增不减，跑几次就把系统盘吃满，
    反而让"升级前留底"在最需要的时候写不进去。`pre_upgrade_*`（升级/手动备份）与
    `pre_restore_*`（恢复前自动留底）分别计量，避免一次误操作回退把升级留底全挤掉。
    升级进行中的那份永不动。
    """
    removed: list[str] = []
    if not BACKUP_DIR.is_dir():
        return removed
    groups: dict[str, list[Path]] = {}
    for d in BACKUP_DIR.iterdir():
        if not d.is_dir() or d.name.startswith("."):
            continue
        head = d.name.split("_")
        prefix = "_".join(head[:2]) if len(head) > 2 else d.name   # pre_upgrade / pre_restore 分组
        groups.setdefault(prefix, []).append(d)
    current = ""
    try:
        current = Path(str(_load_state().get("current_backup", {}).get("path") or "")).name
    except Exception:
        current = ""
    for prefix, dirs in groups.items():
        # 按修改时间排（历史 hex 命名的留底目录名排序不可比，用 mtime 才不会把最新的时间戳份当旧的清掉）
        dirs.sort(key=lambda x: (x.stat().st_mtime, x.name), reverse=True)
        for old_dir in dirs[keep:]:
            if _state["running"] or old_dir.name == current:
                continue
            try:
                tar = old_dir.with_suffix(".tar")
                _force_rmtree(old_dir)
                if tar.is_file():
                    _force_unlink(tar)
                removed.append(old_dir.name)
            except OSError as exc:
                logger.warning("[备份] 清理 %s 失败：%s", old_dir.name, exc)
    if removed:
        logger.warning(f"[备份] 按保留策略清理 {len(removed)} 份旧备份：{', '.join(removed[:6])}")
    return removed


#: 只认这两种目录名，删除/恢复时用它挡掉路径穿越
#: 时间戳格式是现行规则；[0-9a-f]{12} 兼容 2026-11-03 之前升级流水线留下的
#: `pre_upgrade_<task_id>` 目录 —— 那些目录当时在页面上看得见却点不动（一律 400 非法名称）。
_BACKUP_NAME_RE = re.compile(r"^(pre_upgrade|pre_restore)_([0-9]{8}_[0-9]{6}|[0-9a-f]{12})$")


def _resolve_backup_dir(name: str) -> Path:
    """把备份名解析成目录，并确保没有跑出 .upgrade_backups"""
    if not _BACKUP_NAME_RE.fullmatch(name or ""):
        raise HTTPException(status_code=400, detail="非法的备份名称")
    root = BACKUP_DIR.resolve()
    target = (BACKUP_DIR / name).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=400, detail="非法的备份路径")
    if not target.is_dir():
        raise HTTPException(status_code=404, detail="备份不存在或已被删除")
    return target


def _sqlite_restore(src: Path, dst: Path) -> None:
    """用 SQLite 在线备份 API 覆盖目标库

    比直接 copy 文件稳：直接覆盖正在被读写的 .db 会读到半截页面；
    backup() 走 SQLite 自己的页复制，会拿写锁，WAL 下也能保持一致。
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(src), timeout=30)
    try:
        dst_conn = sqlite3.connect(str(dst), timeout=30)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


@router.get("/backups", summary="列出数据备份（管理员）")
async def list_backups(request: Request,
                       page: int = Query(1, ge=1, description="页码，从 1 开始"),
                       page_size: int = Query(5, ge=1, le=100, description="每页条数")):
    """列出 .upgrade_backups 下的备份：每个备份含数据库、系统配置与上传文件。

    与"配置恢复"放在同一个页面用：先看有没有可用的整机备份，再决定是回退数据还是只恢复配置。
    """
    user = get_current_user(request)
    require_admin(user)

    items: list[dict[str, Any]] = []
    total_bytes = 0
    if BACKUP_DIR.is_dir():
        dirs = [d for d in BACKUP_DIR.iterdir() if d.is_dir() and not d.name.startswith(".")]
        try:
            dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            pass
        for d in dirs:
            total = 0
            files: list[str] = []
            protected = d / "protected"
            if protected.is_dir():
                for f in protected.iterdir():
                    if f.is_file():
                        try:
                            total += f.stat().st_size
                        except OSError:
                            continue
                        files.append(f.name)
            # 内容目录快照（整站备份才有）
            content_dir = d / "content"
            content_files = 0
            if content_dir.is_dir():
                for f in content_dir.rglob("*"):
                    if f.is_file():
                        content_files += 1
                        try:
                            total += f.stat().st_size
                        except OSError:
                            pass
            tar_path = d.with_suffix(".tar")
            has_tar = tar_path.is_file()
            if has_tar:
                try:
                    total += tar_path.stat().st_size
                except OSError:
                    pass
            total_bytes += total
            manifest = _read_backup_manifest(d)
            try:
                created = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(d.stat().st_mtime))
            except OSError:
                created = ""
            dbs = [f for f in files if f.endswith(".db")]
            has_cfg = "system_config.json" in files
            if d.name.startswith("pre_restore"):
                kind = "restore_point"
            elif manifest.get("deploy_mode") or dbs:
                kind = "upgrade"
            else:
                kind = "config_guard"          # 只有配置的留底（旧版流水线产物）
            items.append({
                "name": d.name,
                "kind": kind,
                "created_at": created,
                "size_mb": round(total / 1024 / 1024, 2),
                "files": files,
                "databases": dbs,
                "has_config": has_cfg,
                "has_content": bool(content_files),
                "content_files": content_files,
                "has_source_tar": has_tar,
                "version": str(manifest.get("version") or ""),
                "warnings": manifest.get("warnings") or [],
                "restorable": bool(dbs or has_cfg),
                "path": str(d).replace(str(STORAGE_DIR) + os.sep, "").replace(str(BASE_DIR) + os.sep, ""),
            })
    total_count = len(items)
    start_idx = (page - 1) * page_size
    try:
        disk_free_mb = round(shutil.disk_usage(str(BACKUP_DIR)).free / 1024 / 1024, 1)
    except OSError:
        disk_free_mb = -1
    return {
        "backups": items[start_idx:start_idx + page_size],
        "count": total_count,
        "total": total_count,
        "page": page,
        "page_size": page_size,
        "dir": str(BACKUP_DIR),
        "total_size_mb": round(total_bytes / 1024 / 1024, 2),
        "disk_free_mb": disk_free_mb,
        "storage_dir": str(STORAGE_DIR),
        "deploy_mode": _deploy_mode(),
    }


@router.delete("/backups/{name}", summary="删除数据备份（管理员）")
async def delete_backup(name: str, request: Request):
    """删除一份备份（目录 + 同名源码快照），释放磁盘"""
    user = get_current_user(request)
    require_admin(user)
    if _state["running"]:
        raise HTTPException(status_code=409, detail="升级进行中，暂不能删除备份")

    target = _resolve_backup_dir(name)
    tar_path = target.with_suffix(".tar")
    freed = 0
    for f in target.rglob("*"):
        if f.is_file():
            try:
                freed += f.stat().st_size
            except OSError:
                pass
    if tar_path.is_file():
        try:
            freed += tar_path.stat().st_size
        except OSError:
            pass
    try:
        _force_rmtree(target)          # 只读文件（老课件素材常见）不再挡住整棵删除
        if tar_path.is_file():
            _force_unlink(tar_path)
    except OSError as exc:
        stuck = str(getattr(exc, "filename", "") or "")
        raise HTTPException(status_code=500, detail=(
            f"删除失败：{exc}"
            + (f"（卡在 {stuck}）" if stuck else "")
            + "。只读属性已自动清除，仍删不掉通常是该文件正被其他程序占用"
              "（IIS 静态服务、杀毒实时扫描、资源管理器预览）或当前服务账号对该目录没有删除权限；"
              "可先停掉占用程序再删，或在服务器上手工删除该备份目录。"
        ))
    freed_mb = round(freed / 1024 / 1024, 2)
    remaining = len([d for d in BACKUP_DIR.iterdir() if d.is_dir()]) if BACKUP_DIR.is_dir() else 0
    logger.warning(f"管理员 {user['username']} 删除数据备份 {name}（释放 {freed_mb} MB，剩余 {remaining} 份）")
    hint = "" if remaining else "这已经是最后一份备份，删除后本机没有任何可回退的副本，建议立即再备份一次"
    return {"status": "ok", "name": name, "freed_mb": freed_mb,
            "remaining": remaining, "warning": hint}


@router.post("/backups/{name}/restore", summary="从数据备份恢复数据库与配置（管理员）")
async def restore_backup(name: str, request: Request,
                         restore_content: bool = Query(
                             True, description="顺带把备份里的内容目录缺失文件补回来（绝不覆盖现有文件）")):
    """整站回退：数据库用 SQLite 在线备份覆盖，配置走 config_router.save_config。

    - 恢复前先把当前库与配置另存一份 `pre_restore_<时间>`，误操作还能再退回来；
      留底同样走在线快照 —— 以前用 `copy2` 拷正在写的库会漏掉 -wal 里的近期事务，
      等于"救命的那一份本身可能是残缺的"。
    - 恢复后立刻 `PRAGMA integrity_check`，备份本身是坏的当场说清楚，而不是让用户
      在之后的使用中慢慢撞上。
    - 只回库和配置、不回文件，会出现"记录在、点开 404"，所以内容目录按"只补缺失"并回。
    """
    user = get_current_user(request)
    require_admin(user)
    if _state["running"]:
        raise HTTPException(status_code=409, detail="升级进行中，暂不能恢复备份")

    target = _resolve_backup_dir(name)
    protected = target / "protected"
    dbs = sorted(protected.glob("*.db")) if protected.is_dir() else []
    cfg_file = protected / "system_config.json"
    if not cfg_file.is_file():
        legacy_cfg = next(iter(sorted(protected.glob("system_config*.json"))), None)
        if legacy_cfg is not None:
            cfg_file = legacy_cfg
    if not dbs and not cfg_file.is_file():
        raise HTTPException(status_code=400, detail="该备份里没有可恢复的数据库或配置")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safety = BACKUP_DIR / f"pre_restore_{stamp}"
    (safety / "protected").mkdir(parents=True, exist_ok=True)

    restored: list[str] = []
    integrity: dict[str, str] = {}
    notes: list[str] = []
    for src_db in dbs:
        cur_db = Path(DB_DIR) / src_db.name
        if cur_db.is_file():
            try:
                await asyncio.to_thread(_sqlite_backup_of, cur_db, safety / "protected" / cur_db.name)
            except Exception as exc:
                logger.warning(f"[备份恢复] 回退点留底失败（继续恢复）{cur_db.name}: {exc}")
                notes.append(f"{src_db.name} 回退点留底失败")
        try:
            await asyncio.to_thread(_sqlite_restore, src_db, cur_db)
            restored.append(src_db.name)
        except Exception as exc:
            raise HTTPException(status_code=500,
                                detail=f"恢复 {src_db.name} 失败：{exc}（回退点={safety.name}）")
        verdict = await asyncio.to_thread(_db_integrity, cur_db)
        integrity[src_db.name] = verdict
        if verdict != "ok":
            notes.append(f"{src_db.name} 体检结果：{verdict}")

    cfg_restored = False
    if cfg_file.is_file():
        try:
            from backend.api.config_router import DEFAULT_CONFIG, save_config
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                merged = dict(DEFAULT_CONFIG)
                merged.update(data)
                await asyncio.to_thread(save_config, merged)
                cfg_restored = True
        except Exception as exc:
            logger.error(f"[备份恢复] 配置恢复失败：{exc}")
            notes.append(f"配置恢复失败：{exc}")

    content_restored: dict[str, int] = {}
    if restore_content:
        try:
            content_restored = await asyncio.to_thread(_restore_content_missing, target)
        except Exception as exc:
            logger.warning("[备份恢复] 内容目录补档失败：%s", exc)
            notes.append("内容目录补档失败")

    _write_backup_manifest(safety, {
        "created_at": stamp, "version": APP_VERSION, "deploy_mode": _deploy_mode(),
        "admin": user["username"], "client_ip": _get_client_ip(request),
        "databases": [{"name": n, "bytes": (safety / "protected" / n).stat().st_size}
                      for n in restored if (safety / "protected" / n).is_file()],
        "config": ["system_config.json"] if cfg_restored else [],
        "source_tar": False,
        "warnings": ["由备份恢复前自动生成"],
    })

    total_files = sum(content_restored.values())
    try:
        _prune_backups()
    except Exception as prune_exc:
        logger.debug(f"[备份恢复] 保留策略清理跳过：{prune_exc}")
    logger.warning(
        f"管理员 {user['username']} 从数据备份 {name} 恢复：数据库={restored or '无'}，"
        f"配置={'已恢复' if cfg_restored else '未恢复'}，内容补档 {total_files} 个文件；回退点={safety.name}")
    return {
        "status": "ok",
        "name": name,
        "databases": restored,
        "integrity": integrity,
        "config_restored": cfg_restored,
        "content_restored": content_restored,
        "safety_backup": safety.name,
        "notes": notes,
        "restart_hint": ("数据库已在线恢复，刷新页面即可看到；如有页面仍显示旧数据，请重新登录"
                         + ("；体检未通过，请按提示复核" if notes else "")),
    }


@router.post("/backup", summary="创建数据备份（管理员）")
async def create_backup(request: Request,
                        include_content: bool = Query(
                            False, description="整站备份：附带内容目录（root/stu/上传媒体等），体积会明显变大")):
    """数据备份：两个数据库 + 系统配置（默认），可附带内容目录，Git 部署再附源码快照。

    顺序很重要：**先落数据，再尽力附源码 tar**。桌面版与源码包部署没有可用的 git 链路，
    以前第一步就执行 `git archive`，于是这两类部署点「立即备份」必然 500 ——
    而恰恰是这两类用户没有 git 回滚能力，最需要可用的备份。
    """
    user = get_current_user(request)
    require_admin(user)
    client_ip = _get_client_ip(request)

    if _state["running"]:
        raise HTTPException(status_code=409, detail="已有升级任务运行中")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = BACKUP_DIR / f"pre_upgrade_{timestamp}"
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    try:
        prot_dir = backup_path / "protected"
        prot_dir.mkdir(parents=True, exist_ok=True)

        # ① 数据库：在线一致性快照（正在用也能拍）
        dbs: list[dict[str, Any]] = []
        for name in ("smartkb.db", "questions.db", "local_kb.db"):
            src = Path(DB_DIR) / name
            if not src.exists():
                if name != "local_kb.db":      # 本地文库可能从未启用，缺文件属正常
                    warnings.append(f"未找到 {name}（{src}）")
                continue
            how = await asyncio.to_thread(_sqlite_backup_of, src, prot_dir / name)
            dbs.append({"name": name, "bytes": src.stat().st_size, "via": how})
            if how == "file":
                warnings.append(f"{name} 走了文件拷贝（在线快照失败），恢复后请留意完整性")

        # ② 配置：当前生效的一份 + 旧位置（v9.0.0 及更早）如果还在也带上
        #    注意两份文件的 name 相同，不能按文件名去重（那样旧位置那份永远备不到）
        cfg_names: list[str] = []
        cur_cfg = Path(STORAGE_DIR) / "system_config.json"
        legacy_cfg = BASE_DIR / "backend" / "system_config.json"
        if cur_cfg.is_file():
            shutil.copy2(cur_cfg, prot_dir / "system_config.json")
            cfg_names.append("system_config.json")
        if legacy_cfg.is_file():
            try:
                dup = legacy_cfg.resolve() == cur_cfg.resolve()
            except OSError:
                dup = False
            if not dup:
                shutil.copy2(legacy_cfg, prot_dir / "system_config.legacy.json")
                cfg_names.append("system_config.legacy.json")
        if not cfg_names:
            warnings.append("未找到 system_config.json，本次备份不含配置")
        node = Path(DB_DIR) / ".node_id"
        if node.is_file():
            shutil.copy2(node, prot_dir / node.name)

        # ③ 内容目录（可选）：root / stu / question_media / temp_uploads / ChatHistory
        content: dict[str, Any] = {}
        if include_content:
            content = await asyncio.to_thread(_backup_content_snapshot, backup_path, [])
            total_files = sum(int(v.get("files") or 0) for v in content.values())
            logger.info(f"管理员 {user['username']} 整站备份：内容目录 {total_files} 个文件")
        else:
            kb_files = Path(STORAGE_DIR) / "kb_files"
            if kb_files.is_dir():
                warnings.append("本次未勾选内容目录：本地文库原件（kb_files）未随备份，换机迁移请手工拷贝该目录")

        # ④ 源码快照：只有真的是 git 仓库且有提交时才做，失败不影响数据备份
        has_tar = False
        if _has_git_history():
            try:
                tar_path = backup_path.with_suffix(".tar")
                await _run_git(["archive", "-o", str(tar_path), "HEAD"],
                               timeout=120, capture_output=False)
                has_tar = tar_path.is_file()
            except Exception as tar_err:
                has_tar = False
                warnings.append(f"源码快照未生成：{str(tar_err)[:160]}")
        else:
            warnings.append("本机不是 Git 部署（桌面版/源码包），已跳过源码快照；数据库与配置照常备份")

        manifest = {
            "created_at": timestamp,
            "version": APP_VERSION,
            "desktop_build": str(_read_local_version_payload().get("desktop_build") or ""),
            "deploy_mode": _deploy_mode(),
            "admin": user["username"],
            "client_ip": client_ip,
            "databases": dbs,
            "config": cfg_names,
            "content": content,
            "source_tar": has_tar,
            "warnings": warnings,
        }
        _write_backup_manifest(backup_path, manifest)

        def _m_backup(st: dict[str, Any]) -> None:
            st["current_backup"] = {
                "path": str(backup_path),
                "tar": str(backup_path.with_suffix(".tar")) if has_tar else "",
                "version": APP_VERSION,
                "created_at": timestamp,
                "admin": user["username"],
                "client_ip": client_ip,
                "includes_content": bool(content),
            }
        _mutate_state(_m_backup)

        logger.info(f"升级备份完成: {backup_path}（数据{len(dbs)}库/配置{len(cfg_names)}/内容{bool(content)}）")
        pruned = _prune_backups()
        result = {"status": "ok", "backup_path": str(backup_path), "version": APP_VERSION,
                  "databases": [d["name"] for d in dbs], "config": cfg_names,
                  "content_dirs": list(content.keys()), "source_tar": has_tar,
                  "warnings": warnings}
        if pruned:
            result["pruned"] = pruned
            warnings.append(f"按保留策略（每类 {BACKUP_KEEP_EACH} 份）清理了 {len(pruned)} 份旧备份")
            _write_backup_manifest(backup_path, {**manifest, "warnings": warnings})
        return result

    except Exception as e:
        try:
            if backup_path.is_dir() and not any((backup_path / "protected").glob("*.db")):
                _force_rmtree(backup_path)
        except OSError as cleanup_exc:
            # 半截备份留在盘上既占空间又会出现在备份列表里，必须说出来
            # （以前 ignore_errors=True 是静默的，磁盘没降还以为删干净了）
            logger.warning("[备份] 失败备份清理不彻底：%s（%s 可能残留，可在页面上删除或手工清理）",
                           cleanup_exc, backup_path)
        raise HTTPException(status_code=500, detail=f"备份失败: {str(e)}")


@router.post("/run")
async def start_upgrade(request: Request):
    """③ 启动增量升级（后台异步执行）"""
    user = get_current_user(request)
    require_admin(user)
    client_ip = _get_client_ip(request)

    # ── 内存状态检查 ──
    if _state["running"]:
        raise HTTPException(status_code=409, detail="已有升级任务运行中")

    # ── 预检 Git 环境（先不获取锁，预检是快速操作） ──
    git_issues = _check_git_env()
    if git_issues:
        if _can_auto_setup():
            try:
                _git_setup_repo()
                logger.info("Git 仓库已自动初始化（git init + remote add）")
                # 修复后重新验证
                remaining = _check_git_env()
                if remaining:
                    raise HTTPException(status_code=500,
                        detail="Git 环境自动修复后仍存在问题，请手动处理：\n" + "\n".join(remaining))
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"Git 自动初始化失败: {e}")
        else:
            # 不可自动修复（如 Git 未安装），给用户明确指引
            raise HTTPException(status_code=400, detail="\n\n".join(git_issues))

    # 检查是否有可更新的内容（版本不同 或 同版本内有新提交）
    remote = await _fetch_remote_version()
    if remote is None:
        raise HTTPException(status_code=503, detail="无法连接 GitHub，请稍后重试")
    behind = await _count_behind()
    version_changed = remote.get("latest_version") != APP_VERSION
    # 同版本号重打包（构建标识变了）也算有更新；behind < 0 = 算不出落后数
    # （典型：源码包部署首次转 Git，空仓库还没有 HEAD），交给流水线按全量同步处理。
    build_changed = bool(remote.get("desktop_build")) and str(remote.get("desktop_build")) != str(
        _read_local_version_payload().get("desktop_build") or ""
    )
    if not version_changed and not build_changed and behind <= 0:
        raise HTTPException(status_code=400, detail="已是最新版本，无需升级")

    # ── 文件锁检查（防止 IIS 多 worker 并发升级） ──
    # 所有预检通过后再获取锁，避免锁持有时间过长
    if not _acquire_lock():
        raise HTTPException(status_code=409,
            detail="检测到有其他升级任务正在执行（文件锁被占用），请稍后重试")

    task_id = uuid.uuid4().hex[:12]
    _state["running"] = True
    _state["task_id"] = task_id
    _state["started_at"] = datetime.now().isoformat()
    _state["error"] = None
    _set_progress("init", "初始化...", 5)

    # 传入 behind 避免 pipeline 中再次 _count_behind 导致二次 fetch
    asyncio.create_task(_upgrade_pipeline(task_id, user["username"], client_ip, remote, behind))
    return {"status": "started", "task_id": task_id}


async def _upgrade_pipeline(task_id: str, admin: str, client_ip: str,
                            remote: dict[str, Any], behind: int = 0):
    """升级流水线：全部增量操作（每步单独 try/except 以便精确定位错误）

    Args:
        behind: 预先计算的落后 commit 数（由 start_upgrade 传入，避免二次 fetch）
    """
    to_version = remote.get("latest_version", "unknown")
    reset_done = False        # 是否已经真的动过工作区(Step 2)，决定失败时要不要回滚
    # Step 1d/1e 的产物先在函数头声明：失败分支在 Step 1 之前就退出时也要能安全引用，
    # 否则 except 里那句"可用留底"会变成 NameError，把真正的报错盖掉。
    guard_stamp = ""
    guard_name = ""
    local_changes: dict[str, Any] = {}
    try:
        # ── Step 1: git fetch 增量拉取（如果已预缓存则跳过网络传输）──
        with _STATE_LOCK:
            cached_ver = _load_state().get(_AUTO_PREFETCH_KEY, "")

        if cached_ver:
            _set_progress("fetch", "检测到已预缓存代码，跳过网络拉取...", 12)
            logger.info("[upgrade] Step 1/7: 使用预缓存数据，跳过 git fetch")

            # 清除预缓存标记，避免下次误用
            def _drop_prefetch(st: dict[str, Any]) -> None:
                st.pop(_AUTO_PREFETCH_KEY, None)
            _mutate_state(_drop_prefetch)
        else:
            _set_progress("fetch", "正在获取远程更新（增量传输差异代码）...", 10)
            logger.info("[upgrade] Step 1/7: git fetch origin master")
            await _git_fetch_latest(timeout=180)
            logger.info("[upgrade] Step 1/7: fetch 完成")

        # Step 1b: 如果 start_upgrade 未传入 behind，则重新计算
        if behind <= 0:
            try:
                behind = int(await _run_git(
                    ["rev-list", "--count", "HEAD..origin/master"], timeout=30
                ))
            except Exception as rb_e:
                # 空仓库（源码包部署首次转 Git）没有 HEAD，落后数算不出来：
                # 按 0 处理即可 —— Step 2 的 reset --hard 会把工作区整体对齐到 origin/master。
                logger.info(f"[upgrade] 落后提交数无法计算（多为空仓库首次同步），按 0 处理: {rb_e}")
                behind = 0
        logger.info(f"[upgrade] 落后 {behind} 个提交")

        # 升级前的 HEAD 必须先存进占位记录：进程一旦在 Step 2 之后被打断，对账只能靠
        # "HEAD 有没有前进"证明代码真的同步过。同版本热修复（7.6.0 -> 7.6.0）时
        # version.json 前后完全一样，光比版本号什么也证明不了。
        try:
            head_before = (await _run_git(["rev-parse", "HEAD"], timeout=30)).strip()
        except Exception as hb_e:
            logger.warning(f"[upgrade] Step 1c: 取升级前 HEAD 失败(对账退回 git 判据): {hb_e}")
            head_before = ""

        # ── Step 1c: 动代码之前先落一条「进行中」记录 ──
        # 必须在 git reset 之前：Step 2 会改写 backend/**.py，uvicorn --reload(或 IIS
        # 应用池回收)很可能立刻重启进程，Step 3~6 全部来不及执行 —— 表现就是
        # 「版本确实升上去了，升级历史里却一条记录都没有」。先占位，收尾时就地更新。
        _finalize_history(task_id, {
            "task_id": task_id,
            "from_version": APP_VERSION,
            "to_version": to_version,
            "timestamp": datetime.now().isoformat(),
            "admin": admin,
            "client_ip": client_ip,
            "status": "in_progress",
            "commits": behind,
            "head_before": head_before,
            "stage": "preparing",
        })
        logger.info(f"[upgrade] Step 1c: 已写入进行中占位记录 task={task_id}")

        # ── Step 1d: 升级前留底（配置 + 两个数据库），目录名与手动备份同一套规则 ──
        # 为什么必须在这里做：① 升级后进程未必立刻重启，启动期迁移也就未必跑得到，
        # 先把当前真正生效的配置留底，reset 之后立刻校验回填，避免"代码升上去了、配置变回出厂默认值"；
        # ② Step 3 的数据库迁移是直接改库的，而失败回滚只 `git reset --hard` 退代码 ——
        # 没有库级备份的话，失败后就停在"旧代码 + 迁移了一半的库"，只能人工救。
        # ③ 目录名以前用 task_id（12 位 hex），不匹配备份白名单，页面上看得见却点不动。
        guard_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        auto_backup = _upgrade_auto_backup_enabled()
        # 配置守护快照与「备份」是两件事：
        #   · 守护快照是升级正确性的一环（reset 后校验回填，防配置被打回默认值），任何情况下都要做；
        #   · pre_upgrade_* 备份目录（含两个数据库）按开关决定，默认关，避免每次升级都堆一份全库副本。
        # 因此开关关闭时把守护快照放到 upgrade_guard/，不进备份列表，历史里也不写备份名。
        guard_name = f"pre_upgrade_{guard_stamp}" if auto_backup else ""
        guard_root = BACKUP_DIR / guard_name
        guard_dir = (guard_root / "protected") if auto_backup else (STORAGE_DIR / "upgrade_guard")
        cfg_snapshot: dict[str, Any] = {}
        db_snapshot: list[dict[str, Any]] = []
        local_changes: dict[str, Any] = {}
        try:
            guard_dir.mkdir(parents=True, exist_ok=True)
            cfg_snapshot = _snapshot_config(guard_dir)
            if not cfg_snapshot:
                logger.warning("[upgrade] Step 1d: 未找到可留底的配置文件（新装机器或路径异常）")
            if auto_backup:
                for db_name in ("smartkb.db", "questions.db", "local_kb.db"):
                    live = Path(DB_DIR) / db_name
                    if live.is_file():
                        how = _sqlite_backup_of(live, guard_dir / db_name)
                        db_snapshot.append({"name": db_name, "bytes": live.stat().st_size, "via": how})
                node_file = Path(DB_DIR) / ".node_id"
                if node_file.is_file():
                    shutil.copy2(node_file, guard_dir / node_file.name)
                _write_backup_manifest(guard_root, {
                    "created_at": guard_stamp, "version": APP_VERSION,
                    "desktop_build": str(_read_local_version_payload().get("desktop_build") or ""),
                    "deploy_mode": _deploy_mode(), "admin": admin, "client_ip": client_ip,
                    "databases": db_snapshot,
                    "config": ["system_config.json"] if cfg_snapshot else [],
                    "content": {}, "source_tar": False,
                    "warnings": ["升级流水线自动留底（含配置与数据库，不含内容目录）"],
                })

                def _m_guard_backup(st: dict[str, Any]) -> None:
                    st["current_backup"] = {
                        "path": str(guard_root), "tar": "", "version": APP_VERSION,
                        "created_at": guard_stamp, "admin": admin, "client_ip": client_ip,
                        "includes_content": False,
                    }
                _mutate_state(_m_guard_backup)
                _set_progress("backup", f"升级前已留底（配置 + {len(db_snapshot)} 个数据库）", 18)
            else:
                logger.info("[upgrade] Step 1d: 升级前自动备份已关闭（系统配置 → 存储与安全 → 升级 → "
                            "升级前自动备份），仅保留配置守护快照")
                _set_progress("backup", "已跳过升级前自动备份（可在系统配置中开启）", 18)
        except Exception as snap_e:
            logger.warning(f"[upgrade] Step 1d: 留底异常（不影响升级）: {snap_e}")

        # ── Step 1e: 动工作区之前的两道闸 ──
        # 闸一：本机对被跟踪文件的改动。git reset --hard 会静默丢弃它们，回滚也回不来
        #       （回滚是退回 HEAD@{1}，不是退回"你改过的样子"），所以先存一份可 apply 的补丁。
        # 闸二：仓库里是否混进了运行期数据文件。reset 会用仓库那份覆盖本机数据 ——
        #       backend/.node_id 就真被跟踪过（每台部署机的节点身份都被覆盖成同一份），
        #       system_config.json 搬回项目根时也差点再来一次。命中就中止，不拿全站数据赌。
        try:
            local_changes = await _local_changes_patch(guard_dir)
            if local_changes.get("modified"):
                logger.warning(f"[upgrade] Step 1e: 本机有 {local_changes['modified']} 处被跟踪文件的改动，"
                               f"已存 local-changes.patch（升级后如需保留请手工 apply）")
        except Exception as lc_e:
            logger.warning(f"[upgrade] Step 1e: 本地改动补丁异常（不影响升级）: {lc_e}")

        try:
            bad_tracked = await _check_tracked_user_data()
        except Exception as bt_e:
            logger.warning(f"[upgrade] Step 1e: 跟踪清单检查异常（跳过）: {bt_e}")
            bad_tracked = []
        if bad_tracked:
            raise RuntimeError(
                "仓库中存在被 git 跟踪的运行期数据文件，继续升级会用仓库里那份覆盖本机数据，已中止。\n"
                "请在本机执行后重试（或在仓库侧删除并提交）：\n  "
                + "\n  ".join(f"git rm --cached {f}" for f in bad_tracked[:10])
                + (" ..." if len(bad_tracked) > 10 else "")
                + (f"\n（升级前留底目录：{guard_name}）" if guard_name else "")
            )

        # ── Step 2: git reset 快速同步 ──
        _set_progress("sync", f"正在同步 {behind} 个提交的变更到本地...", 30)
        logger.info("[upgrade] Step 2/7: git reset --hard origin/master")
        await _run_git(["reset", "--hard", "origin/master"], timeout=60)
        reset_done = True
        # 代码已落地 —— 这正是"升级被打断时代码到不到位"的分界点，之后才轮到迁移
        _mark_stage(task_id, "synced")
        logger.info("[upgrade] Step 2/7: reset 完成")

        # ── Step 2b: 配置守护回填（reset 后立刻校验，不等进程重启） ──
        try:
            _restore_config_after_sync(cfg_snapshot)
        except Exception as cfg_e:
            logger.error(f"[upgrade] 配置守护回填异常（不阻断升级，请人工核对配置）: {cfg_e}")

        # Step 2b: 获取变更文件列表
        changed_files = []
        try:
            files_out = await _run_git(
                ["diff", "--name-only", "HEAD@{1}", "HEAD"], timeout=30
            )
            if files_out:
                changed_files = [f.strip() for f in files_out.split("\n") if f.strip()]
        except Exception:
            pass
        logger.info(f"[upgrade] 变更文件: {len(changed_files)} 个")

        # ── Step 3: 数据库迁移（在线程池执行，避免阻塞事件循环） ──
        logger.info("[upgrade] Step 3/7: 数据库迁移")
        applied: list[str] = []
        try:
            loop = asyncio.get_running_loop()
            applied = await loop.run_in_executor(
                None, _run_migrations, APP_VERSION, to_version
            )
        except RuntimeError as e:
            raise RuntimeError(f"数据库迁移失败，将自动回滚: {e}")
        if applied:
            _set_progress("migrate", f"数据库迁移: {', '.join(applied)}", 50)
            logger.info(f"[upgrade] 数据库迁移完成: {', '.join(applied)}")
        else:
            logger.info("[upgrade] Step 3/7: 无数据库迁移，跳过")
        _mark_stage(task_id, "migrated", {"migrations": applied})

        # ── Step 4: pip install（仅 requirements.txt 有变更时才执行）──
        needs_pip = any(f.replace("\\", "/") == "requirements.txt" for f in changed_files)
        if needs_pip:
            _set_progress("pip", "检测到依赖变更，正在安装 Python 依赖...", 65)
            logger.info("[upgrade] Step 4/7: pip install (requirements.txt 已变更)")
            await _run_cmd(
                [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
                cwd=str(BASE_DIR), timeout=600,
            )
            logger.info("[upgrade] Step 4/7: pip 完成")
        else:
            # 进度不变，不刷多余提示
            logger.info("[upgrade] Step 4/7: requirements.txt 无变更，跳过 pip install")

        _mark_stage(task_id, "deps_ok")

        # ── Step 5: 重载模块版本 ──
        try:
            import backend.config as cfg
            cfg.APP_VERSION = to_version
        except Exception:
            pass
        logger.info("[upgrade] Step 5/7: 版本号已更新")

        # ── Step 6: 把占位记录改写为成功 ──
        # 记账本身出错不能把一次已经成功的升级拖进 except 分支(那里会回滚代码)
        success_entry = {
            "task_id": task_id,
            "from_version": APP_VERSION,
            "to_version": to_version,
            "timestamp": datetime.now().isoformat(),
            "admin": admin,
            "client_ip": client_ip,  # 记录来源 IP
            "status": "success",
            "commits": behind,
            "changed_files": changed_files,
            "migrations": applied,
            "changelog": remote.get("changelog", []),
            "pre_upgrade_backup": guard_name,      # 升级前留底（配置 + 两个库）
            "local_changes": local_changes.get("modified", 0),
        }
        try:
            _finalize_history(task_id, success_entry)
            # 回读校验：没落稳就重写一次。不补这一手，记账被并发覆盖时
            # 该记录会一直停在 Step 1c 的 in_progress（前端表现就是"一直升级中"）。
            landed = _history_entry(task_id)
            if landed and landed.get("status") == "success":
                logger.info("[upgrade] Step 6/7: 历史已记录")
            else:
                logger.warning(f"[upgrade] Step 6/7: 历史记录未落稳，重写一次 task={task_id}")
                _finalize_history(task_id, success_entry)

            # ── Step 6b: 重启前持久化完成状态（新进程启动后可读取）──
            def _m_success(st: dict[str, Any]) -> None:
                st["_last_upgrade_result"] = {
                    "status": "success",
                    "from_version": APP_VERSION,
                    "to_version": to_version,
                    "commits": behind,
                    "admin": admin,
                    "client_ip": client_ip,
                    "completed_at": datetime.now().isoformat(),
                    "pre_upgrade_backup": guard_name,
                    "local_changes": local_changes.get("modified", 0),
                }
            _mutate_state(_m_success)
            logger.info("[upgrade] Step 6b/7: 完成状态已持久化")
        except Exception as rec_err:
            logger.error(f"[upgrade] Step 6/7: 历史记录写入失败(不影响已完成的升级): {rec_err}")

        # ── Step 7: 完成 ──
        logger.info("[upgrade] Step 7/7: 升级流程完成")

        # 先将最终进度写入 _state
        _state["step"] = "done"
        _state["message"] = f"✅ 升级完成！{APP_VERSION} → {to_version}（{behind} 个提交），请手动重启服务"
        _state["progress"] = 100
        _state["running"] = False

        # 主动释放锁
        _release_lock()

        await _restart_service()

        logger.info(f"[upgrade] 在线增量升级成功: {APP_VERSION} → {to_version}")

    except Exception as e:
        logger.error(f"升级失败: {e}")
        _state["error"] = str(e)
        _state["running"] = False
        _set_progress("failed", f"❌ 升级失败: {e}"
                      + (f"｜升级前留底：{guard_name}（可在「系统配置 → 备份与恢复」一键退回）"
                         if guard_name else ""), -1)

        # 自动回滚：只有 Step 2 真的动过工作区才需要，也才安全。
        # 早退失败(fetch/迁移之前)时 HEAD 没动过，此时 reset --hard HEAD@{1} 会把
        # 代码退到上一次无关的位置，等于用一个报错制造第二次破坏。
        rolled_back = False
        if reset_done:
            _set_progress("rollback", "升级失败，正在自动回滚...", -1)
            logger.warning("升级失败，自动执行 git reflog 回滚...")
            try:
                await _run_git(["reset", "--hard", "HEAD@{1}"], timeout=60)
                logger.info("git reflog 回滚成功")
                rolled_back = True
                _set_progress("rolled_back", "已自动回滚到升级前状态", -2)
            except Exception as rb_e:
                logger.error(f"自动回滚失败: {rb_e}")
                _set_progress("rollback_failed", f"回滚也失败，请手动处理: {rb_e}", -3)
        else:
            logger.info("升级在改动代码之前就失败了，无需回滚")

        fail_entry = {
            "task_id": task_id,
            "from_version": APP_VERSION,
            "to_version": to_version,
            "timestamp": datetime.now().isoformat(),
            "admin": admin,
            "client_ip": client_ip,  # 记录来源 IP
            "status": "failed",
            "error": str(e),
            "rolled_back": rolled_back,
            # 升级失败最常见的是"代码退回了、库却被迁移到一半"：把可用留底直接写进记录，
            # 管理员在页面上就能定位到「备份与恢复」里的这一份并一键退回。
            "pre_upgrade_backup": guard_name,
            "local_changes": local_changes.get("modified", 0),
        }
        _finalize_history(task_id, fail_entry)

        # 持久化失败状态，重启后仍可看到错误消息
        last_result = {
            "status": "failed",
            "from_version": APP_VERSION,
            "to_version": to_version,
            "error": str(e),
            "rolled_back": rolled_back,
            "completed_at": datetime.now().isoformat(),
        }

        def _m_last(st: dict[str, Any]) -> None:
            st["_last_upgrade_result"] = last_result
        _mutate_state(_m_last)
    finally:
        _release_lock()


@router.get("/status")
async def get_status(request: Request) -> UpgradeProgress:
    """④ 轮询升级进度
    说明：
    - 升级进行中时返回实时进度（从内存 _state 读取）
    - 服务重启后 _state 被重置，但会从持久化文件读取最近一次升级结果
      让前端仍能展示完成状态，而不是空白
    """
    user = get_current_user(request)
    require_admin(user)

    # 如果升级正在运行，返回实时进度
    if _state["running"]:
        return UpgradeProgress(**_state)

    # 如果内存中有错误或完成状态，直接返回
    if _state["error"] or _state["step"]:
        return UpgradeProgress(**_state)

    # 内存状态为空（可能是服务重启后 _state 丢失）
    # 尝试从持久化文件读取最近一次升级结果
    try:
        s = _load_state()
        last_result = s.get("_last_upgrade_result")
        if last_result:
            status = last_result.get("status", "")
            if status == "success":
                return UpgradeProgress(
                    running=False,
                    task_id=None,
                    step="done",
                    progress=100,
                    message=(
                        f"✅ 升级完成！{last_result.get('from_version', '?')} "
                        f"→ {last_result.get('to_version', '?')} "
                        f"（{last_result.get('commits', 0)} 个提交）"
                    ),
                    error=None,
                    started_at=last_result.get("completed_at"),
                )
            else:
                return UpgradeProgress(
                    running=False,
                    task_id=None,
                    step="failed",
                    progress=-1,
                    message=f"❌ 升级失败: {last_result.get('error', '未知错误')}",
                    error=last_result.get("error"),
                    started_at=last_result.get("completed_at"),
                )
        # _last_upgrade_result 持久保留，直到下次升级完成才会被覆盖
        # 这样重启成功/失败的消息不会"闪一下就没"
    except Exception:
        pass

    return UpgradeProgress(**_state)


@router.post("/rollback")
async def rollback(request: Request):
    """⑤ 回滚：利用 git reflog 回到升级前的 HEAD"""
    user = get_current_user(request)
    require_admin(user)
    client_ip = _get_client_ip(request)

    try:
        # HEAD@{1} 是执行 git reset --hard origin/master 之前的位置
        await _run_git(["reset", "--hard", "HEAD@{1}"], timeout=60)
        await _restart_service()
        _set_progress("done", "✅ 已回滚到上一个版本，请手动重启服务", 100)

        _append_history({
            "task_id": f"rollback_{uuid.uuid4().hex[:8]}",
            "action": "rollback",
            "timestamp": datetime.now().isoformat(),
            "admin": user["username"],
            "client_ip": client_ip,
            "status": "rolled_back",
        })
        return {"status": "ok", "message": "回滚完成，服务已重启，请刷新页面"}

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"回滚失败: {str(e)}")


@router.post("/cancel")
async def cancel_upgrade(request: Request):
    """强制重置升级状态（当升级卡死时使用）"""
    user = get_current_user(request)
    require_admin(user)

    was_running = _state["running"]
    old_step = _state["step"]
    _state["running"] = False
    _state["task_id"] = None
    _state["step"] = ""
    _state["progress"] = 0
    _state["message"] = ""
    _state["error"] = None
    _state["started_at"] = None

    # 释放文件锁
    _release_lock()

    # 清除预缓存状态
    try:
        def _m_cancel(st: dict[str, Any]) -> None:
            st.pop(_AUTO_PREFETCH_KEY, None)
            st.pop("_last_upgrade_result", None)   # 也清除持久化升级结果标记
            # 被强制重置时留下的 in_progress 占位记录当场作废，否则历史里会一直挂着"升级中"
            for h in st.get("history", []):
                if isinstance(h, dict) and h.get("status") == "in_progress":
                    h["status"] = "interrupted"
                    h["interrupted_at"] = datetime.now().isoformat()
                    h["reconciled_by"] = "cancel"
                    h["note"] = "管理员强制重置了升级状态，该记录按中断处理。"
        _mutate_state(_m_cancel)
    except Exception:
        pass

    logger.warning(f"管理员 {user['username']} 强制重置了升级状态 (之前: running={was_running}, step={old_step})")

    return {
        "status": "ok",
        "message": "升级状态已重置",
        "was_running": was_running,
    }


def _can_auto_setup() -> bool:
    """判断是否可以一键初始化 Git 仓库（Git 已安装，但 .git 或 remote 缺失）"""
    if not _check_git_installed():
        return False
    git_dir = BASE_DIR / ".git"
    if not git_dir.exists():
        return True
    # .git 存在但 remote 缺失
    try:
        env = os.environ.copy()
        env["GIT_DIR"] = str(git_dir)
        r = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True, timeout=5, stdin=subprocess.DEVNULL,
            cwd=str(BASE_DIR), env=env,
        )
        return r.returncode != 0
    except Exception:
        return False


@router.get("/history")
async def get_upgrade_history(
    request: Request,
    page: int = 1,
    page_size: int = 10,
):
    """⑥ 升级历史记录（支持分页）"""
    user = get_current_user(request)
    require_admin(user)
    # 顺手自愈：卡在"升级中"的孤儿记录，不用等下一次服务重启也能纠正过来。
    # 放线程池跑（对账要起 git 子进程），并受 60s 节流约束，别把事件循环卡住。
    try:
        await asyncio.to_thread(finalize_orphan_upgrades, "history")
    except Exception as e:
        logger.debug(f"[upgrade] 历史对账未生效: {e}")
    s = _load_state()
    all_history = s.get("history", [])
    total = len(all_history)
    # 倒序排列（最新的在前）；用切片而不是 .reverse()，避免就地改动读出来的列表
    all_history = list(reversed(all_history))
    start = (page - 1) * page_size
    end = start + page_size
    items = all_history[start:end]
    return {
        "history": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.delete("/history/{task_id}")
async def delete_history_item(task_id: str, request: Request):
    """删除单条升级历史记录"""
    user = get_current_user(request)
    require_admin(user)
    removed = False

    def _m_delete(st: dict[str, Any]) -> None:
        nonlocal removed
        history = st.get("history", [])
        # 认不出的脏行原样留着，只删要删的那条
        new_history = [h for h in history
                       if not isinstance(h, dict) or h.get("task_id") != task_id]
        removed = len(new_history) != len(history)
        st["history"] = new_history

    _mutate_state(_m_delete)
    if not removed:
        raise HTTPException(status_code=404, detail="记录不存在")
    return {"status": "ok", "message": "已删除"}


@router.delete("/history")
async def delete_history_items(request: Request) -> dict[str, Any]:
    """批量删除升级历史记录。

    只删 .upgrade_state.json 里的记录条目，**不动任何备份文件**，
    所以删掉历史不会让"回滚到某版本"的能力消失（回滚读的是备份目录，不是这张表）。

    进行中的记录（status=in_progress）一律跳过不删：它代表有一次升级还在跑、
    或被打断等待对账，删掉会让 /status 与孤儿对账失去依据。
    """
    user = get_current_user(request)
    require_admin(user)

    body = await request.json() if request.headers.get("content-type") else {}
    raw_ids = (body or {}).get("task_ids") or []
    if not isinstance(raw_ids, list):
        raise HTTPException(status_code=400, detail="task_ids 必须是数组")
    wanted = {str(t) for t in raw_ids if str(t).strip()}
    if not wanted:
        raise HTTPException(status_code=400, detail="请先选择要删除的记录")

    removed = 0
    skipped: list[str] = []

    def _m_batch_delete(st: dict[str, Any]) -> None:
        nonlocal removed
        kept: list[Any] = []
        for h in st.get("history", []):
            # 认不出的脏行原样留着（与单条删除同样的保守策略）
            if isinstance(h, dict) and str(h.get("task_id")) in wanted:
                if h.get("status") == "in_progress":
                    skipped.append(str(h.get("task_id")))
                    kept.append(h)
                    continue
                removed += 1
                continue
            kept.append(h)
        st["history"] = kept

    _mutate_state(_m_batch_delete)
    # 选中的条数里，既没删成也没被跳过的，就是期间已被别处删掉的
    missing = max(0, len(wanted) - removed - len(skipped))
    return {
        "status": "ok",
        "removed": removed,
        "skipped_in_progress": len(skipped),
        "missing": missing,
    }


@router.post("/history/{task_id}/ack-migrations")
async def ack_unverified_migrations(task_id: str, request: Request):
    """⑥b 确认"对账收口的成功记录已经人工核对过数据库迁移"

    被重启打断的升级即使代码到位，迁移/依赖也可能没跑完；这类记录带
    migrations_unverified 标记，前端会一直挂在警示条上，直到管理员在这里落一个确认。
    """
    user = get_current_user(request)
    require_admin(user)

    state_now: dict[str, Any] = {}
    with _STATE_LOCK:
        for h in _load_state().get("history", []):
            if isinstance(h, dict) and h.get("task_id") == task_id:
                state_now.update(h)
                break
    if not state_now:
        raise HTTPException(status_code=404, detail="记录不存在")
    if not state_now.get("migrations_unverified"):
        raise HTTPException(status_code=400, detail="该记录没有待核实的数据库迁移标记")
    if state_now.get("migrations_ack"):
        return {"status": "ok", "message": "此前已确认"}

    def _m_ack_set(st: dict[str, Any]) -> None:
        for h in st.get("history", []):
            if isinstance(h, dict) and h.get("task_id") == task_id:
                h["migrations_ack"] = True
                h["migrations_ack_by"] = user["username"]
                h["migrations_ack_at"] = datetime.now().isoformat()
                return
        raise HTTPException(status_code=404, detail="记录不存在")

    _mutate_state(_m_ack_set)
    logger.info(f"[upgrade] {user['username']} 确认了记录 {task_id} 的数据库迁移")
    return {"status": "ok", "message": "已确认"}


# ═══════════════════════════════════════════════════════
#  后台自动检测新版本
# ═══════════════════════════════════════════════════════

_AUTO_CHECK_INTERVAL = 6 * 3600  # 每 6 小时检测一次
_AUTO_CHECK_STATE_KEY = "_auto_check_last_notified"
_AUTO_PREFETCH_KEY = "_prefetched_version"  # 预缓存标记：记录已预拉取的版本


async def _auto_check_worker():
    """后台循环：定期检测远程是否有新版本，发现更新时通知所有管理员"""
    logger.debug(f"[auto-upgrade] 后台版本检测线程已启动，每 {_AUTO_CHECK_INTERVAL//3600} 小时检测一次")
    while True:
        try:
            await _perform_version_check()
        except Exception as e:
            logger.error(f"[auto-upgrade] 版本检测异常: {e}")

        await asyncio.sleep(_AUTO_CHECK_INTERVAL)


def _auto_pull_enabled() -> bool:
    """自动同步开关(system_config.json 的 auto_pull_enabled, 默认开启)"""
    try:
        from backend.api.config_router import get_config_value
        return bool(get_config_value("auto_pull_enabled", True))
    except Exception:
        return True


def _upgrade_auto_backup_enabled() -> bool:
    """升级前自动留底开关(system_config.json 的 UPGRADE_AUTO_BACKUP, 默认关闭)

    关掉只影响「是否产出 pre_upgrade_* 备份目录」，不影响配置守护：
    升级前仍会取一份当前生效配置的快照，reset 之后照旧校验回填，
    避免代码升上去、配置却被仓库那份打成出厂默认值。
    """
    try:
        from backend.api.config_router import get_config_value
        return bool(get_config_value("UPGRADE_AUTO_BACKUP", False))
    except Exception:
        return False


async def _try_auto_ff_sync(current: str = "", latest: str = "",
                            remote: dict[str, Any] | None = None) -> str | None:
    """安全自动同步: 工作区干净 + 仅快进 + 不涉及迁移/依赖变更，才拉取运行目录。

    成功返回新短哈希并写一条 auto_synced 历史; 任一条件不满足都返回 None, 回退到
    「📥 新版本可用」的人工升级通知。

    这里补掉了两个洞：
    1) 以前同步成功后什么都不记，而这条路径同样会把运行代码升到新版本 —— 部署机
       「升级成功了，但看不到升级历史」就是这么来的。
    2) 以前不看待同步内容直接快进；后台任务不会跑数据库迁移、也不会装依赖，
       新版本一旦带 backend/migrations 或改了 requirements.txt，就会留下
       「代码新、库结构旧」的危险状态。现在这类变更一律退回人工升级。
    """
    try:
        st = await _run_git(["status", "--porcelain"], timeout=30)
        if (st or "").strip():
            logger.debug(f"[auto-upgrade] 工作区存在 {len(st.splitlines())} 处本地改动, 跳过自动同步(转人工确认)")
            return None

        # 待同步范围里只要有迁移脚本或依赖清单，就不能在后台顺手快进
        changed = [ln.strip().replace("\\", "/") for ln in (await _run_git(
            ["diff", "--name-only", "HEAD", "origin/master"], timeout=30) or "").splitlines() if ln.strip()]
        risky = [f for f in changed
                 if f == "requirements.txt" or f.startswith("backend/migrations/")]
        if risky:
            logger.info(f"[auto-upgrade] 待同步内容含迁移/依赖变更({', '.join(risky[:3])}), 转人工升级")
            return None

        await _run_git(["merge", "--ff-only", "origin/master"], timeout=180)
        # 不依赖命令输出判断成败: 复查剩余落后数
        left_s = (await _run_git(["rev-list", "--count", "HEAD..origin/master"], timeout=30) or "").strip()
        try:
            left = int(left_s) if left_s else 0
        except ValueError:
            left = 0
        if left > 0:
            logger.warning(f"[auto-upgrade] 快进未生效(仍落后 {left} 个提交, 可能已分叉), 转人工升级")
            return None
        sha = (await _run_git(["rev-parse", "--short", "HEAD"], timeout=30) or "").strip()
        # 合并后工作区里的 version.json 已经是新版本号，优先用它记账
        to_version = _read_disk_version() or latest or "unknown"
        try:
            n_commits = int((await _run_git(["rev-list", "--count", "HEAD@{1}..HEAD"], timeout=30) or "0").strip() or 0)
        except Exception:
            n_commits = 0
        try:
            _append_history({
                "task_id": f"autosync_{uuid.uuid4().hex[:8]}",
                "action": "auto_sync",
                "from_version": current or APP_VERSION,
                "to_version": to_version,
                "timestamp": datetime.now().isoformat(),
                "admin": "system",
                "client_ip": "",
                "status": "auto_synced",
                "commits": n_commits,
                "head": sha,
                "changed_files": changed,
                "changelog": (remote or {}).get("changelog", []),
            })
            logger.info(f"[auto-upgrade] 自动同步已写入升级历史: {current or APP_VERSION} -> {to_version}")
        except Exception as h_err:
            logger.warning(f"[auto-upgrade] 自动同步历史写入失败: {h_err}")
        try:
            def _m_clear_notified(st: dict[str, Any]) -> None:
                st[_AUTO_CHECK_STATE_KEY] = ""  # 清通知去重位, 后续真正版本更新仍可提醒
            _mutate_state(_m_clear_notified)
        except Exception:
            pass
        try:
            from backend.database import execute_query as _eq
            rows = _eq("SELECT username FROM users WHERE role=0")
            admins = [r[0] for r in rows] if rows else []
            if admins:
                from backend.api.notification_router import notify_users
                notify_users(
                    usernames=admins,
                    type_="system",
                    title="\u2705 已自动同步到最新版",
                    content=f"检测到新提交, 已自动快进同步至 {sha}; uvicorn --reload 将热加载改动, 无需手动升级。",
                    related_link="/admin/system-config",
                )
        except Exception as e:
            logger.debug(f"[auto-upgrade] 自动同步通知发送失败: {e}")
        return sha or "unknown"
    except Exception as e:
        logger.warning(f"[auto-upgrade] 自动同步异常, 回退人工通知模式: {e}")
        return None


async def _perform_version_check():
    """执行一次版本检测，发现新版本则通知管理员"""
    # 持久化记录本次检测时间
    try:
        def _m_last_run(st: dict[str, Any]) -> None:
            st["_auto_check_last_run"] = datetime.now(timezone.utc).isoformat()
        _mutate_state(_m_last_run)
    except Exception:
        pass

    # 先获取远程版本信息，失败不阻断，后续仍尝试 git 检测
    remote = await _fetch_remote_version()

    latest = remote.get("latest_version", "") if remote else ""
    current = APP_VERSION
    has_new_version = bool(remote) and (latest != current)

    # 也检查同版本内的新提交（热修复检测）
    behind = 0
    # 只有真的比过 HEAD..origin/master，才有资格判定"版本与提交不同步"
    git_head_compared = False
    if _check_git_installed():
        # 自动初始化 Git 仓库（.git 缺失时 git init + remote add）
        try:
            _git_setup_repo()
        except Exception as e:
            logger.debug(f"[auto-upgrade] Git 自动初始化失败: {e}")

        git_issues = _check_git_env()
        if git_issues:
            logger.debug(f"[auto-upgrade] Git 环境问题，跳过热修复检查: {'; '.join(git_issues)}")
        else:
            try:
                await _git_fetch_latest(timeout=120)
                out = await _run_git(
                    ["rev-list", "--count", "HEAD..origin/master"], timeout=30
                )
                behind = int(out) if out else 0
                git_head_compared = True
            except Exception as e:
                logger.debug(f"[auto-upgrade] Git 检测落后提交失败（网络或仓库问题）: {e}")
                # 网络异常不阻止后续，behind 保持为 0
    else:
        logger.debug("[auto-upgrade] Git 未安装，跳过热修复提交检测")

    # 滞后护栏（与 version-check 同一判据）：版本号不同却没有任何待拉取提交，
    # 说明拿到的 version.json 与仓库 HEAD 不同步（多为 CDN 边缘缓存滞后），
    # 不能据此给管理员推一个仓库里不存在的版本号。
    if has_new_version and git_head_compared and behind == 0:
        logger.warning(
            f"[auto-upgrade] 远程版本 {latest} 与本地 HEAD 不同步（落后 0 个提交），"
            f"判定来源滞后：{_remote_version_cache['source']}；不发新版本通知"
        )
        has_new_version = False

    has_update = has_new_version or (behind > 0)
    if not has_update:
        logger.debug(f"[auto-upgrade] 当前已是最新 (v{current})，无需通知")
        return

    # ── 自动同步(默认开启; auto_pull_enabled=false 可关): 干净工作区+可快进时直接拉取运行目录 ──
    if behind > 0 and _auto_pull_enabled():
        synced = await _try_auto_ff_sync(current, latest, remote)
        if synced:
            logger.info(f"[auto-upgrade] 已自动快进同步至 {synced}, 无需人工升级")
            return

    # 文案: 区分「新版本」「同版本热修复提交」「未取到远端版本仅按提交检测」
    if has_new_version and latest:
        logger.info(f"[auto-upgrade] 检测到新版本！当前: v{current}, 最新: v{latest}, 落后提交: {behind}")
    elif behind > 0 and remote is None:
        logger.info(f"[auto-upgrade] 检测到 {behind} 个未同步提交(当前 v{current}; 远端版本未取到, 仅按提交检测)")
    else:
        logger.info(f"[auto-upgrade] 检测到 {behind} 个未同步修复提交(当前 v{current}, 版本相同)")

    # 构建通知所需信息
    if remote:
        changelog = remote.get("changelog", [])
        version_label = f"{current} → {latest}" if has_new_version else f"{current}（{behind} 个新提交）"
        content_lines = ["更新内容："] + [f"• {item}" for item in changelog] if changelog else ["有新的代码更新可用，请前往「系统配置 → 版本管理」查看并升级。"]
    else:
        # 远程 version.json 不可达，但 git 检测到有新提交
        version_label = f"{current}（{behind} 个新提交）"
        content_lines = ["检测到有新的代码提交，请前往「系统配置 → 版本管理」查看并升级。"]

    title = f"📥 新版本可用：{version_label}"
    content = "\n".join(content_lines)

    # 检查是否已经通知过，避免重复
    # 去重键仅基于版本号（不含 behind 提交数），防止 behind 变化导致重复通知
    notify_key = latest or current
    with _STATE_LOCK:
        already_notified = _load_state().get(_AUTO_CHECK_STATE_KEY, "") == notify_key
    if already_notified:
        logger.debug(f"[auto-upgrade] 版本 {notify_key} 已通知过，跳过重复通知")
        # 已通知过，只更新预缓存标记
        _update_prefetch_flag(notify_key)
        return

    # 通知所有管理员
    try:
        from backend.database import execute_query
        rows = execute_query("SELECT username FROM users WHERE role=0")
        admins = [row[0] for row in rows] if rows else []
    except Exception as e:
        logger.error(f"[auto-upgrade] 查询管理员列表失败: {e}")
        admins = []

    if admins:
        try:
            from backend.api.notification_router import notify_users
            notify_users(
                usernames=admins,
                type_="system",
                title=title,
                content=content,
                related_link="/admin/system-config",
            )
            logger.info(f"[auto-upgrade] 已向 {len(admins)} 名管理员发送版本更新通知: {version_label}")
        except Exception as e:
            logger.error(f"[auto-upgrade] 发送版本通知失败: {e}")
    else:
        logger.warning("[auto-upgrade] 未找到管理员用户，跳过版本通知")

    # 记录已通知过的版本（用当前磁盘内容改，不用上面那份可能已过期的快照）
    def _m_notified(st: dict[str, Any]) -> None:
        st[_AUTO_CHECK_STATE_KEY] = notify_key
    _mutate_state(_m_notified)
    logger.info(f"[auto-upgrade] 版本通知状态已持久化: {notify_key}")

    # ── 预缓存标记 ──
    _update_prefetch_flag(notify_key)


def _update_prefetch_flag(notify_key: str):
    """标记当前版本已预缓存（git fetch 数据已在 .git/objects/ 中）"""
    if not _check_git_installed():
        return
    try:
        git_issues = _check_git_env()
        if git_issues:
            return
    except Exception:
        return

    with _STATE_LOCK:
        if _load_state().get(_AUTO_PREFETCH_KEY, "") == notify_key:
            return    # 已标记过，不用重复落盘

    def _m_prefetch(st: dict[str, Any]) -> None:
        st[_AUTO_PREFETCH_KEY] = notify_key
    _mutate_state(_m_prefetch)


def start_auto_version_check():
    """在应用启动时调用，启动后台版本检测任务"""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.ensure_future(_auto_check_worker())
        else:
            loop.create_task(_auto_check_worker())
    except Exception:
        pass
