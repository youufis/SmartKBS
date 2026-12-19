"""
文件下载管理 API 路由（重构版）
从 backend/downloads_api.py 迁移，保持功能完全一致
"""
import os
import shutil
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from starlette.datastructures import UploadFile

from backend.config import STORAGE_DIR
from backend.utils import get_user_base_dir
from backend.logger import logger
from backend.database import execute_query
from backend.api.config_router import get_config_value
from backend.api import trash_service

router = APIRouter()

# ── 常量 ──

ADMIN_QUOTA = 0
EXCLUDE = {"index.html"}

# M2: 文件中心上传白名单（旧实现无任何类型限制, 学生可传可执行脚本）
DOWNLOAD_ALLOWED_EXTENSIONS = {
    '.txt', '.md', '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
    '.csv', '.json', '.html', '.htm',
    '.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.svg',
    '.zip', '.rar', '.7z', '.tar', '.gz',
    '.mp3', '.wav', '.ogg', '.m4a', '.mp4', '.webm', '.mov',
}


# ── 内部工具（原 downloads_api.py 直接迁移）──

def _get_user_downloads_dir(username: str) -> str:
    """获取用户个人的 downloads 目录路径"""
    base = get_user_base_dir(username)
    return os.path.join(str(STORAGE_DIR), base, "downloads")


def _get_user_quota(username: str) -> int:
    """获取用户的配额上限（字节），0 表示无限制"""
    if username == "root":
        return ADMIN_QUOTA
    rows = execute_query("SELECT role FROM users WHERE username=?", (username,))
    if rows:
        role = rows[0][0]
        if role in (0,):
            return ADMIN_QUOTA
    quota_gb = get_config_value("TEACHER_DOWNLOAD_QUOTA_GB", 5)
    return int(quota_gb) * 1024 * 1024 * 1024


def _get_user_usage(username: str) -> int:
    """计算用户 downloads 目录的当前使用量（字节）"""
    dldir = _get_user_downloads_dir(username)
    if not os.path.exists(dldir):
        return 0
    total = 0
    for dirpath, _, filenames in os.walk(dldir):
        for f in filenames:
            fp = os.path.join(dirpath, f)
            try:
                total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def _format_size(size: int) -> str:
    """格式化文件大小"""
    if size < 1024:
        return f"{size} B"
    elif size < 1048576:
        return f"{size / 1024:.1f} KB"
    elif size < 1073741824:
        return f"{size / 1048576:.1f} MB"
    else:
        return f"{size / 1073741824:.2f} GB"


def _safe_rel_path(rel_path: str) -> str:
    """规范化相对路径，防止路径穿越"""
    rel_path = rel_path.replace("\\", "/").strip("/")
    norm = os.path.normpath(rel_path).replace("\\", "/")
    if norm.startswith("..") or norm.startswith("/"):
        return ""
    return norm


def _scan_dir(dirpath: str, base_rel: str) -> list[dict[str, Any]]:
    """递归扫描目录，返回 [{name, path, size, mtime}]"""
    entries = []
    for name in sorted(os.listdir(dirpath), key=str.lower):
        full = os.path.join(dirpath, name)
        rel = (base_rel + "/" + name) if base_rel else name
        if name in EXCLUDE and not base_rel:
            continue
        if os.path.isfile(full):
            stat = os.stat(full)
            entries.append({
                "name": name,
                "path": _safe_rel_path(rel),
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
        elif os.path.isdir(full):
            entries.append({
                "name": name,
                "path": _safe_rel_path(rel) + "/",
                "size": 0,
                "mtime": "",
                "is_dir": True,
            })
            entries.extend(_scan_dir(full, rel))
    return entries


# ── API 端点 ──


@router.get("/list", summary="文件列表")
async def api_list_files(request: Request):
    """动态递归扫描当前用户的 downloads 目录，返回文件列表 + 配额信息"""
    user = getattr(request.state, "user", None)
    if not user:
        return {"files": [], "error": "未登录"}
    username = user["username"]
    dldir = _get_user_downloads_dir(username)
    if not os.path.isdir(dldir):
        return {"files": [], "usage": 0, "quota": _get_user_quota(username)}
    entries = _scan_dir(dldir, "")
    usage = _get_user_usage(username)
    quota = _get_user_quota(username)
    return {
        "files": entries,
        "usage": usage,
        "usage_str": _format_size(usage),
        "quota": quota,
        "quota_str": "无限制" if quota == 0 else _format_size(quota),
    }


@router.get("/ping", summary="诊断端点")
async def api_ping(request: Request):
    """诊断端点"""
    user = getattr(request.state, "user", None)
    if not user:
        return {"status": "error", "error": "未登录"}
    username = user["username"]
    dldir = _get_user_downloads_dir(username)
    count = 0
    if os.path.isdir(dldir):
        for root, dirs, files in os.walk(dldir):
            for f in files:
                if f not in EXCLUDE or root != dldir:
                    count += 1
    return {
        "status": "ok",
        "downloads_dir": dldir,
        "exists": os.path.isdir(dldir),
        "file_count": count,
    }


@router.post("/upload", summary="上传文件")
async def api_upload(request: Request):
    """上传文件到当前用户的 downloads 目录，含配额检查"""
    user = getattr(request.state, "user", None)
    if not user:
        return {"success": False, "files": [], "errors": ["未登录，请重新登录"]}
    username = user["username"]
    # M2: 上传仅限教师/管理员（学生端 UI 本就无上传入口; 旧 API 无角色校验, 学生可传 5GB 任意文件）
    from backend.auth import can_manage_html_files
    if not can_manage_html_files(username):
        return {"success": False, "files": [], "errors": ["权限不足：仅管理员和教师可以上传文件"]}
    dldir = _get_user_downloads_dir(username)
    os.makedirs(dldir, exist_ok=True)

    quota = _get_user_quota(username)
    current_usage = _get_user_usage(username)

    form = await request.form()
    uploaded = []
    errors = []

    file_map = {}
    for key in form.keys():
        if key.startswith("file"):
            idx = key[4:]
            item = form[key]
            if isinstance(item, UploadFile) and item.filename:
                file_map[idx] = [item, ""]
    for key in form.keys():
        if key.startswith("path"):
            idx = key[4:]
            if idx in file_map:
                file_map[idx][1] = form[key]

    for idx, (item, rel_path) in file_map.items():
        raw_filename = ""
        try:
            if isinstance(item, UploadFile):
                raw_filename = item.filename or ""
            else:
                raw_filename = str(item) if item else ""
            if not raw_filename:
                continue
            # M2: 扩展名白名单
            _ext = os.path.splitext(raw_filename.lower())[1]
            if _ext not in DOWNLOAD_ALLOWED_EXTENSIONS:
                errors.append(f"{raw_filename}: 不支持的文件类型 {_ext}")
                continue
            # M6: 先按声明大小判配额, 超限不全量读入内存
            if item.size is not None and quota != 0 and current_usage + item.size > quota:
                errors.append(f"{raw_filename}: 存储空间不足（配额 {_format_size(quota)}）")
                continue
            content = await item.read()
            file_size = len(content)

            # 配额检查
            if quota != 0 and current_usage + file_size > quota:
                errors.append(
                    f"{raw_filename}: 存储空间不足（已用 {_format_size(current_usage)}，配额 {_format_size(quota)}）"
                )
                continue

            rel = _safe_rel_path(rel_path)
            if not rel and rel_path:
                errors.append(f"{raw_filename}: 非法路径")
                continue
            if rel:
                full_rel = os.path.join(rel, os.path.basename(raw_filename))
            else:
                full_rel = os.path.basename(raw_filename)
            full_rel = _safe_rel_path(full_rel)
            if not full_rel:
                errors.append(f"{raw_filename}: 非法路径")
                continue

            if os.path.basename(full_rel) in EXCLUDE and not os.path.dirname(full_rel):
                errors.append(f"{full_rel}: 不允许上传此文件")
                continue

            dest = os.path.join(dldir, full_rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(content)
            uploaded.append(full_rel)
            current_usage += file_size
        except Exception as e:
            errors.append(f"{raw_filename if 'raw_filename' in locals() else '?'}: {str(e)}")

    return {"success": len(uploaded) > 0, "files": uploaded, "errors": errors}


@router.post("/delete", summary="删除文件")
async def api_delete(request: Request):
    """删除当前用户 downloads 目录中的文件或空目录"""
    user = getattr(request.state, "user", None)
    if not user:
        return {"success": False, "error": "未登录，请重新登录"}
    username = user["username"]
    dldir = _get_user_downloads_dir(username)

    body = await request.json()
    filename = body.get("filename", "")
    if not filename:
        return {"success": False, "error": "未指定文件名"}
    # 默认进回收站（与「网页管理」共用同一个抽屉，30 天内可还原）；hard=true 才是真删
    if body.get("hard"):
        return _delete_download_one(username, filename, dldir)
    return _trash_download(username, filename, dldir)


def _detach_download_shares(username: str, rel: str, was_dir: bool) -> int:
    """把该文件/目录从共享、课程绑定、浏览日志里摘掉，返回摘掉条数。

    软删除（进回收站）与硬删除共用：删除后学生端不能还挂着一条打不开的共享。
    """
    from backend.database import execute_insert_update, execute_query_dict
    from backend import resource_kind
    try:
        canon = resource_kind.canon_path(username, rel, "download")
        rows = execute_query_dict(
            "SELECT id, file_path FROM shared_resources WHERE owner_username=? AND resource_type='download'",
            (username,))
        hit = []
        for r in rows:
            c = resource_kind.canon_path(username, str(r["file_path"] or ""), "download")
            if c == canon or (was_dir and c.startswith(canon.rstrip("/") + "/")):
                hit.append(r)
        for row in hit:
            sid = row["id"]
            execute_insert_update(
                "DELETE FROM curriculum_bindings WHERE resource_type='download' AND resource_id=?", (sid,))
            try:
                execute_insert_update("DELETE FROM resource_view_logs WHERE resource_id=?", (sid,))
            except Exception:
                pass
            execute_insert_update("DELETE FROM shared_resources WHERE id=?", (sid,))
        if hit:
            logger.info(f"已同步清理 {len(hit)} 条下载共享记录及关联绑定")
        return len(hit)
    except Exception as e:
        logger.warning(f"清理下载共享记录失败: {e}")
        return 0


def _trash_download(username: str, filename: str, dldir: str) -> dict:
    """软删除：进回收站（与网页共用一套），返回 {success, ...}。"""
    rel = _safe_rel_path(filename)
    if not rel:
        return {"success": False, "error": "非法路径"}
    if rel == "index.html":
        return {"success": False, "error": "不允许删除此文件"}
    filepath = os.path.join(dldir, rel)
    if not os.path.exists(filepath):
        return {"success": False, "error": "文件或目录不存在"}

    was_dir = os.path.isdir(filepath)
    detached = _detach_download_shares(username, rel, was_dir)
    try:
        moved = trash_service.move_to_trash(
            username, scope=trash_service.SCOPE_FILES, abs_path=filepath, rel_path=rel,
        )
    except trash_service.TrashError as e:
        return {"success": False, "error": e.detail}

    name = os.path.basename(rel)
    msg = f"{'目录' if moved['was_dir'] else '文件'} {name} 已移入回收站"
    if detached:
        msg += f"（同时取消 {detached} 处分享）"
    return {"success": True, "filename": rel, "was_dir": moved["was_dir"], "message": msg}


def _delete_download_one(username: str, filename: str, dldir: str,
                         clean_dir_shares: bool = True) -> dict:
    """单删核心：校验 → 删除（含向上清理空目录）→ 清共享/课程绑定/浏览日志。

    clean_dir_shares=False 时跳过 cleanup_empty_dir_shares（批量删除整批结束后统一跑一次）。
    失败返回 {"success": False, "error": ...}，不抛 HTTPException（与端点旧口径一致）。
    """
    rel = _safe_rel_path(filename)
    if not rel:
        return {"success": False, "error": "非法路径"}
    if rel == "index.html":
        return {"success": False, "error": "不允许删除此文件"}
    filepath = os.path.join(dldir, rel)
    if not os.path.exists(filepath):
        return {"success": False, "error": "文件或目录不存在"}

    def _rm_and_clean(path):
        if os.path.isfile(path):
            os.remove(path)
            parent = os.path.dirname(path)
            while parent and os.path.isdir(parent) and parent != dldir:
                try:
                    os.rmdir(parent)
                except OSError:
                    break
                parent = os.path.dirname(parent)
        elif os.path.isdir(path):
            shutil.rmtree(path)
            parent = os.path.dirname(path)
            while parent and os.path.isdir(parent) and parent != dldir:
                try:
                    os.rmdir(parent)
                except OSError:
                    break
                parent = os.path.dirname(parent)
        else:
            raise FileNotFoundError()

    _del_was_dir = os.path.isdir(filepath)   # G3: 删除前先捕获目录态
    try:
        _rm_and_clean(filepath)
        if clean_dir_shares:
            # 文件删除后清理空目录共享记录（批量删除批后统一跑一次）
            try:
                from backend.api.sharing_router import cleanup_empty_dir_shares
                cleanup_empty_dir_shares(username)
            except Exception:
                pass
        # 清理该文件的共享记录和关联的课程绑定
        try:
            from backend.database import execute_insert_update, execute_query_dict
            from backend import resource_kind
            # G3: 按规范化物理路径精确匹配 + resource_type 过滤
            # （旧 LIKE '%/rel' 无类型过滤, 会误删不同子目录的同名文件共享）
            _del_canon = resource_kind.canon_path(username, rel, "download")
            _all_rows = execute_query_dict(
                "SELECT id, file_path FROM shared_resources WHERE owner_username=? AND resource_type='download'",
                (username,))
            share_rows = []
            for _r in _all_rows:
                _c = resource_kind.canon_path(username, str(_r["file_path"] or ""), "download")
                if _c == _del_canon or (_del_was_dir and _c.startswith(_del_canon.rstrip("/") + "/")):
                    share_rows.append(_r)
            for row in share_rows:
                sid = row["id"]
                # 先清理关联的课程绑定
                execute_insert_update(
                    "DELETE FROM curriculum_bindings WHERE resource_type='download' AND resource_id=?",
                    (sid,),
                )
                # 浏览日志跟着清（与资源管理删除同口径）
                execute_insert_update("DELETE FROM resource_view_logs WHERE resource_id=?", (sid,))
                # 再删除共享记录
                execute_insert_update("DELETE FROM shared_resources WHERE id=?", (sid,))
            if share_rows:
                logger.info(f"已同步清理 {len(share_rows)} 条下载共享记录及关联绑定")
        except Exception:
            pass
        return {"success": True, "filename": rel, "was_dir": _del_was_dir}
    except Exception as e:
        return {"success": False, "error": str(e)}



@router.post("/batch-delete", summary="批量删除文件")
async def api_batch_delete(request: Request):
    """批量删除我的文件：逐项执行、逐项报告；空目录共享记录批后统一清理一次。"""
    user = getattr(request.state, "user", None)
    if not user:
        return {"success": False, "error": "未登录，请重新登录"}
    username = user["username"]
    dldir = _get_user_downloads_dir(username)

    body = await request.json()
    hard = bool(body.get("hard"))
    raw = body.get("filenames") or []
    if not isinstance(raw, list) or not raw:
        return {"success": False, "error": "未选择要删除的文件"}
    if len(raw) > 200:
        return {"success": False, "error": "单次最多删除 200 项"}

    cleaned: list[str] = []
    seen: set[str] = set()
    for _p in raw:
        s = str(_p or "").replace("\\", "/").strip("/")
        if not s or s in seen:
            continue
        seen.add(s)
        cleaned.append(s)
    # 浅路径在前：父目录先删，其后子项直接标记"已随所在目录删除"
    cleaned.sort(key=lambda s: (s.count("/"), s))

    results: list[dict] = []
    deleted_dirs: list[str] = []
    ok_n = fail_n = 0
    for s in cleaned:
        if any(s == d or s.startswith(d + "/") for d in deleted_dirs):
            results.append({"path": s, "ok": True, "message": "已随所在目录删除"})
            ok_n += 1
            continue
        r = (_delete_download_one(username, s, dldir, clean_dir_shares=False)
             if hard else _trash_download(username, s, dldir))
        if r.get("success"):
            if r.get("was_dir"):
                deleted_dirs.append(s)
            results.append({"path": s, "ok": True,
                            "message": r.get("message") or ("已删除" if hard else "已移入回收站")})
            ok_n += 1
        else:
            results.append({"path": s, "ok": False, "error": r.get("error", "删除失败")})
            fail_n += 1

    try:
        from backend.api.sharing_router import cleanup_empty_dir_shares
        cleanup_empty_dir_shares(username)
    except Exception:
        pass

    logger.info(f"[batch-delete] 文件中心批量删除 user={username} hard={hard} 成功={ok_n} 失败={fail_n}")
    return {"results": results, "deleted": ok_n, "failed": fail_n}


@router.get("/shared-list", summary="浏览共享目录内容")
async def api_shared_list(request: Request, owner: str = "", dir_path: str = ""):
    """浏览共享给当前用户的目录内容

    接收方点击共享的目录卡片后，调用此接口列出该目录下的文件。
    需要验证该目录确实已共享给当前用户。
    """
    user = getattr(request.state, "user", None)
    if not user:
        return {"files": [], "error": "未登录"}
    username = user["username"]
    viewer_role = user.get("role", 2)

    if not owner or not dir_path:
        return {"files": [], "error": "缺少 owner 或 dir_path"}

    # 检查共享权限：该目录是否对当前用户可见
    from backend.api.sharing_router import is_file_shared_with_user
    clean_dir = dir_path.strip("/")
    # M1: 拒绝 .. / . 段与反斜杠（旧实现父目录匹配会把 shared/../.. 判为可见, 列出属主任意目录）
    if "\\" in clean_dir or any(seg in ("..", ".") for seg in clean_dir.split("/")):
        return {"files": [], "error": "非法路径"}
    if not is_file_shared_with_user(clean_dir, "download", owner, username):
        return {"files": [], "error": "无权访问该目录"}

    # 构建实际目录路径（M1: realpath 后必须仍在该属主 downloads 目录内, 顺带收敛符号链接）
    from backend.utils import get_user_base_dir, path_within
    base = get_user_base_dir(owner)
    dl_root = os.path.realpath(os.path.join(str(STORAGE_DIR), base, "downloads"))
    full_dir = os.path.realpath(os.path.join(dl_root, clean_dir))
    if not path_within(dl_root, full_dir):
        return {"files": [], "error": "非法路径"}

    if not os.path.isdir(full_dir):
        return {"files": [], "error": "目录不存在"}

    entries = _scan_dir(full_dir, clean_dir)
    # 过滤掉目录项（只保留文件），因为接收方只需看到可下载的文件
    files_only = [e for e in entries if not e.get("is_dir")]
    return {"files": files_only, "dir_path": clean_dir, "owner": owner}


@router.get("/check", summary="诊断用户状态")
async def api_check(request: Request):
    """检查当前用户状态"""
    user = getattr(request.state, "user", None)
    return {
        "has_user": user is not None,
        "username": user["username"] if user else None,
    }
