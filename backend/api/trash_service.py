"""回收站（网页 + 文件中心 共用）。

删除不真删：字节挪进 <账号目录>/_resource_trash/<id>/，原路径与来源记进 resource_trash 表，
30 天内可还原；只有「彻底删除」才真正删字节。

scope 区分来源目录：
  html      → <账号>/html       （网页管理）
  downloads → <账号>/downloads  （文件中心）

来源相关的清理（网页的分组引用 / 内容类型标注 / 播客音频；文件的空目录共享）由调用方
通过 cleanup 回调注入，服务本身不认识这两套业务表，避免反向依赖。
"""
import os
import shutil
import uuid
from typing import Callable

from backend.config import STORAGE_DIR
from backend.database import execute_insert_update, execute_query_dict
from backend.logger import logger
from backend.utils import get_account_html_dir, path_within

TRASH_DIRNAME = "_resource_trash"
RETENTION_DAYS = 30

SCOPE_HTML = "html"
SCOPE_FILES = "downloads"

# cleanup(username, row, trash_path)：彻底删除前调用，用于清理来源相关的引用/缓存
Cleanup = Callable[[str, dict, str], None]


class TrashError(Exception):
    """带 HTTP 语义的业务错误，由路由层转成 HTTPException。"""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def account_dir(username: str) -> str:
    return os.path.dirname(os.path.abspath(get_account_html_dir(username)))


def scope_base_dir(username: str, scope: str) -> str:
    base = account_dir(username)
    return os.path.join(base, "html") if scope == SCOPE_HTML else os.path.join(base, "downloads")


def trash_root(username: str) -> str:
    return os.path.join(account_dir(username), TRASH_DIRNAME)


def path_size(target: str) -> int:
    if os.path.isfile(target):
        try:
            return os.path.getsize(target)
        except OSError:
            return 0
    total = 0
    for root, _dirs, fnames in os.walk(target):
        for fn in fnames:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                continue
    return total


def fmt_size(n: int) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{n} B"
    if n < 1048576:
        return f"{n / 1024:.1f} KB"
    if n < 1073741824:
        return f"{n / 1048576:.1f} MB"
    return f"{n / 1073741824:.2f} GB"


def move_to_trash(username: str, *, scope: str, abs_path: str, rel_path: str,
                  deleted_by: str = "") -> dict:
    """把已校验过的路径移进回收站并记账。调用方负责前置校验与「断共享」。"""
    size = path_size(abs_path)
    was_dir = os.path.isdir(abs_path)
    item_id = uuid.uuid4().hex[:12]
    dest_dir = os.path.join(trash_root(username), item_id)
    dest = os.path.join(dest_dir, os.path.basename(abs_path))
    try:
        os.makedirs(dest_dir, exist_ok=True)
        shutil.move(abs_path, dest)
    except Exception as e:
        logger.error(f"移入回收站失败 {abs_path}: {e}")
        raise TrashError(500, f"移入回收站失败: {e}")

    execute_insert_update(
        "INSERT INTO resource_trash"
        " (username, scope, rel_path, trash_rel, is_dir, size, deleted_at, deleted_by)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (username, scope, rel_path, f"{item_id}/{os.path.basename(abs_path)}",
         1 if was_dir else 0, size,
         __import__("time").strftime("%Y-%m-%d %H:%M:%S"), deleted_by or username),
    )
    logger.info(f"回收站新增: {username} scope={scope} rel={rel_path} size={size}")
    return {"item_id": item_id, "size": size, "was_dir": was_dir}


def _row(username: str, item_id: int) -> dict:
    rows = execute_query_dict(
        "SELECT * FROM resource_trash WHERE id=? AND username=?", (item_id, username)
    )
    if not rows:
        raise TrashError(404, "回收站里没有这一项（可能已被清理）")
    return rows[0]


def fetch(username: str, item_id: int) -> dict:
    """取一条完整记录（含 trash_rel/is_dir），彻底删除时用。"""
    return _row(username, item_id)


def list_items(username: str, cleanup: Cleanup | None = None) -> dict:
    purge_expired(username, cleanup)
    rows = execute_query_dict(
        "SELECT id, scope, rel_path, is_dir, size, deleted_at FROM resource_trash"
        " WHERE username=? ORDER BY deleted_at DESC, id DESC", (username,),
    )
    for r in rows:
        r["name"] = str(r["rel_path"]).split("/")[-1]
        r["size_str"] = "-" if r["is_dir"] else fmt_size(r["size"])
        r["scope"] = r["scope"] or SCOPE_HTML
    total = sum(int(r["size"] or 0) for r in rows)
    return {
        "items": rows, "count": len(rows), "total_str": fmt_size(total),
        "retention_days": RETENTION_DAYS,
    }


def restore(username: str, item_id: int) -> dict:
    row = _row(username, item_id)
    scope = row.get("scope") or SCOPE_HTML
    src = os.path.join(trash_root(username), *str(row["trash_rel"]).split("/"))
    if not os.path.exists(src):
        execute_insert_update("DELETE FROM resource_trash WHERE id=?", (item_id,))
        raise TrashError(404, "回收站文件已丢失，已清理该条目")

    base = scope_base_dir(username, scope)
    dest = os.path.join(base, *str(row["rel_path"]).split("/"))
    if not path_within(base, dest):
        raise TrashError(400, "目标路径越界，已拒绝")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest):
        import time
        stem, ext = os.path.splitext(dest)
        dest = f"{stem}_{time.strftime('%Y%m%d_%H%M%S')}{ext}"
    try:
        shutil.move(src, dest)
    except Exception as e:
        raise TrashError(500, f"还原失败: {e}")

    execute_insert_update("DELETE FROM resource_trash WHERE id=?", (item_id,))
    try:
        src_dir = os.path.dirname(src)
        if os.path.isdir(src_dir) and not os.listdir(src_dir):
            os.rmdir(src_dir)
    except OSError:
        pass
    rel_posix = os.path.relpath(dest, base).replace("\\", "/")
    logger.info(f"回收站还原: {username} scope={scope} rel={rel_posix}")
    return {"path": rel_posix, "scope": scope}


def purge(username: str, row: dict, cleanup: Cleanup | None = None) -> None:
    trash_path = os.path.join(trash_root(username), *str(row["trash_rel"]).split("/"))
    scope = row.get("scope") or SCOPE_HTML
    try:
        if cleanup:
            cleanup(username, row, trash_path)
    except Exception as e:
        logger.warning(f"回收站清理引用失败（继续删字节）: {e}")
    try:
        if os.path.isfile(trash_path):
            os.remove(trash_path)
        elif os.path.isdir(trash_path):
            shutil.rmtree(trash_path)
    except Exception as e:
        logger.error(f"彻底删除失败 {trash_path}: {e}")
        raise TrashError(500, f"彻底删除失败: {e}")
    try:
        parent = os.path.dirname(trash_path)
        if os.path.isdir(parent) and not os.listdir(parent):
            os.rmdir(parent)
    except OSError:
        pass
    execute_insert_update("DELETE FROM resource_trash WHERE id=?", (row["id"],))
    logger.info(f"回收站彻底删除: {username} scope={scope} rel={row['rel_path']}")


def purge_expired(username: str, cleanup: Cleanup | None = None) -> int:
    import time
    try:
        cutoff = time.strftime("%Y-%m-%d %H:%M:%S",
                               time.localtime(time.time() - RETENTION_DAYS * 86400))
        rows = execute_query_dict(
            "SELECT * FROM resource_trash WHERE username=? AND deleted_at < ?", (username, cutoff)
        )
        for row in rows:
            purge(username, row, cleanup)
        if rows:
            logger.info(f"回收站过期清理: user={username} 条数={len(rows)}")
        return len(rows)
    except Exception as e:
        logger.warning(f"回收站过期清理失败: {e}")
        return 0
