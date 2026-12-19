"""
资源中心 API 路由
HTML 文件列表/上传/删除/导航
"""
import asyncio
import json
import os
import re
import shutil
import sqlite3
import urllib.parse
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request, File, Form, Query
from fastapi.responses import HTMLResponse
from starlette.datastructures import UploadFile

from backend.api import trash_service
from backend.api.auth_guard import unauthorized
from backend.api.dependencies import get_current_user
from backend.auth import can_manage_html_files, is_admin, is_teacher
from backend.config import ROOT_DIR, DEFAULT_LOGGED_IN_NAME, STORAGE_DIR
from backend.prompts.html_generator import build_html_prompt
from backend.utils import (
    normalize_rel_path,
    path_within,
    safe_join,
    get_account_html_dir,
    get_user_base_dir,
    ensure_teacher_html_files,
)
from backend.logger import logger
from backend.ai_budget import budget


router = APIRouter()

ALLOWED_UPLOAD_EXTENSIONS = {
    '.html', '.htm', '.css', '.js', '.txt', '.md', '.json',
    '.jpg', '.jpeg', '.png', '.gif', '.bmp',
    '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
}
# 单文件上限（MB）：系统配置 RESOURCE_MAX_UPLOAD_MB 可调。
# 旧实现硬编码 5MB —— 教案 PPT、课堂录屏根本传不进来，而「文件中心」那边是配额制，
# 同一个平台两套规矩，用户传不上去只会以为功能坏了。
DEFAULT_MAX_UPLOAD_MB = 200

# 回收站实现在 backend/api/trash_service.py（网页与文件中心共用）


def _max_upload_mb() -> int:
    try:
        from backend.api.config_router import get_config_value
        v = int(get_config_value("RESOURCE_MAX_UPLOAD_MB", DEFAULT_MAX_UPLOAD_MB) or DEFAULT_MAX_UPLOAD_MB)
        return max(1, v)
    except Exception:
        return DEFAULT_MAX_UPLOAD_MB


def _fmt_size(n: int) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{n} B"
    if n < 1048576:
        return f"{n / 1024:.1f} KB"
    if n < 1073741824:
        return f"{n / 1048576:.1f} MB"
    return f"{n / 1073741824:.2f} GB"


# ── 文件列表 ──

@router.get("/list")
async def list_resources(request: Request):
    """获取当前用户的 HTML 文件列表"""
    from backend.config import STORAGE_DIR
    user = get_current_user(request)
    username = user["username"]
    html_dir = get_account_html_dir(username)
    os.makedirs(html_dir, exist_ok=True)

    files = []
    try:
        names = [f for f in sorted(os.listdir(html_dir), key=str.lower)
                 if os.path.isfile(os.path.join(html_dir, f)) and not f.endswith((".json", ".js"))]
        # 内容类型：先批量取显式标注，再逐条回落文件名推断（一次查询，不做 N+1）
        rels = {n: os.path.relpath(os.path.join(html_dir, n), str(STORAGE_DIR)).replace("\\", "/")
                for n in names}
        marks = resource_kind.marks_for(rels.values())
        renders = resource_kind.renders_for(rels.values())
        for fname in names:
            fpath = os.path.join(html_dir, fname)
            rel_path = rels[fname]
            mark = marks.get(rel_path)
            files.append({
                "name": fname,
                # T6: 前端用 path 做 key/重命名/删除参数, 只需相对 html 根, 不再泄露服务器绝对路径
                "path": os.path.relpath(fpath, html_dir).replace("\\", "/"),
                "url_path": rel_path,
                "size": os.path.getsize(fpath),
                "display_name": os.path.splitext(fname)[0],
                # 内容类型，以及它是人工标的还是推断来的：前端据此决定给不给「撤销标注」
                "sub_kind": mark[0] if mark else rr.sub_kind_of(fname),
                "sub_kind_set_by": mark[1] if mark else "",
                "render": renders.get(rel_path, ""),
            })
    except Exception as e:
        logger.error(f"获取资源列表失败: {e}")

    return {"files": files, "count": len(files)}


# ── 目录树 ──

_TREE_MAX_DEPTH = 8
_TREE_MAX_ENTRIES = 4000


def _scan_tree(dirpath: str, base_rel: str = "", with_meta: bool = True,
               _depth: int = 0, _budget: list | None = None,
               kind_marks: dict[str, tuple[str, str]] | None = None,
               kind_prefix: str = "", render_marks: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """扫描目录树; 限制深度与条目数, 避免大目录把响应撑到几百 KB 并卡住前端渲染。"""
    if _budget is None:
        _budget = [0, False]        # [剩余条目, 是否截断]
    entries: list[dict[str, Any]] = []
    if _depth >= _TREE_MAX_DEPTH:
        _budget[1] = True
        return entries
    try:
        names = sorted(os.listdir(dirpath), key=str.lower)
    except (PermissionError, OSError):
        return entries
    for name in names:
        if _budget[0] <= 0:
            _budget[1] = True
            break
        _budget[0] -= 1
        full = os.path.join(dirpath, name)
        rel = os.path.join(base_rel, name) if base_rel else name
        if os.path.isfile(full):
            try:
                stat = os.stat(full)
            except OSError:
                continue
            _, ext = os.path.splitext(name.lower())
            rel_posix = rel.replace("\\", "/")
            entry = {"title": name, "key": rel_posix, "isLeaf": True}
            if with_meta:
                entry["size"] = stat.st_size
                entry["mtime"] = __import__("datetime").datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
                entry["ext"] = ext
                # 内容类型只有网页页面这一维；标注键 = 相对项目根的物理路径，前端原样回传即可
                if ext in (".html", ".htm"):
                    _p = f"{kind_prefix}/{rel_posix}" if kind_prefix else rel_posix
                    _m = (kind_marks or {}).get(_p)
                    entry["sub_kind"] = _m[0] if _m else rr.sub_kind_of(name)
                    entry["sub_kind_set_by"] = _m[1] if _m else ""
                    entry["render"] = (render_marks or {}).get(_p, "")
            entries.append(entry)
        elif os.path.isdir(full):
            children = _scan_tree(full, rel, with_meta, _depth + 1, _budget,
                                  kind_marks, kind_prefix, render_marks)
            entries.append({"title": name, "key": rel.replace("\\", "/"), "isLeaf": False, "children": children})
    return entries


@router.get("/tree")
async def get_resource_tree(request: Request):
    """获取用户 HTML 目录的树形结构"""
    user = get_current_user(request)
    username = user["username"]
    html_dir = get_account_html_dir(username)
    if not os.path.exists(html_dir):
        return {"tree": []}
    budget = [_TREE_MAX_ENTRIES, False]
    _root_rel = _html_root_rel(username)
    # 呈现方式（3D 标记）与内容类型同批取：整棵树一次查完，不逐个文件问
    _marks = resource_kind.marks_under(_root_rel)
    tree = _scan_tree(html_dir, with_meta=True, _budget=budget,
                      kind_marks=_marks, kind_prefix=_root_rel,
                      render_marks=resource_kind.renders_under(_root_rel))
    # T6: 不再返回服务器绝对路径(前端未使用)
    return {"tree": tree, "truncated": bool(budget[1])}


# ── 上传文件 ──

@router.post("/upload")
async def upload_resource(request: Request):
    """上传资源文件（仅管理员/教师）"""
    user = get_current_user(request)
    username = user["username"]

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以上传")

    html_dir = get_account_html_dir(username)
    os.makedirs(html_dir, exist_ok=True)

    form = await request.form()
    uploaded = []
    errors = []

    file_items: dict[str, tuple[UploadFile, str]] = {}  # index -> (filename, subpath)
    # 第一轮：收集文件（subpath 初始为空，不依赖字段顺序）
    for key in form.keys():
        if key.startswith("file"):
            idx = key[4:]  # "file0" -> "0"
            item = form[key]
            if not isinstance(item, UploadFile) or not item.filename:
                continue
            file_items[idx] = (item, "")
    # 第二轮：合并子目录路径
    for key in form.keys():
        if key.startswith("path"):
            idx = key[4:]  # "path0" -> "0"
            if idx in file_items:
                _item, _fn = file_items[idx]
                sub_path = form[key] or ""
                assert isinstance(sub_path, str)
                file_items[idx] = (_item, sub_path)

    for idx, (item, subpath) in file_items.items():
        filename = item.filename or ''
        if not filename:
            continue

        # T1: 客户端可传 path<idx> 子目录, 必须规范化并禁止 ../ / 隐藏文件 / 绝对路径逃逸
        raw_rel = os.path.join(subpath, os.path.basename(filename)) if subpath else filename
        rel_path = normalize_rel_path(raw_rel)
        if not rel_path:
            errors.append(f"文件 '{filename}' 路径不合法（禁止上级目录或以 . 开头的名称）")
            continue

        # 检查扩展名
        _, ext = os.path.splitext(rel_path.lower())
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            errors.append(f"文件 '{filename}' 类型不支持")
            continue

        # 检查大小：先看声明大小直接拒，避免白传一趟
        max_mb = _max_upload_mb()
        max_bytes = max_mb * 1024 * 1024
        if item.size is not None and item.size > max_bytes:
            errors.append(f"文件 '{filename}' 超过 {max_mb}MB 限制")
            continue

        # 目标路径（含子目录）—— 必须仍在本次账户 html 目录内
        target_path = safe_join(html_dir, rel_path)
        if not target_path:
            errors.append(f"文件 '{filename}' 目标路径越界，已拒绝")
            continue
        os.makedirs(os.path.dirname(target_path), exist_ok=True)

        # 处理重名
        if os.path.exists(target_path):
            name, ext = os.path.splitext(os.path.basename(rel_path))
            timestamp = __import__("time").strftime("%Y%m%d_%H%M%S")
            new_name = f"{name}_{timestamp}{ext}"
            target_path = os.path.join(os.path.dirname(target_path), new_name)
            rel_path = os.path.join(os.path.dirname(rel_path), new_name)

        try:
            # 分块落盘：上限放宽后不能再把整个文件读进内存
            written = 0
            oversized = False
            with open(target_path, "wb") as f:
                while True:
                    chunk = await item.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        oversized = True
                        break
                    f.write(chunk)
            if oversized:
                try:
                    os.remove(target_path)
                except OSError:
                    pass
                errors.append(f"文件 '{filename}' 超过 {max_mb}MB 限制")
                continue
            uploaded.append(rel_path)
        except Exception as e:
            # 分块写入中途失败会留下半截文件，先删掉再报错，避免资源树里出现打不开的残缺页
            try:
                os.remove(target_path)
            except OSError:
                pass
            errors.append(f"文件 '{filename}' 上传失败: {str(e)}")

    # 刷新教师资源同步
    ensure_teacher_html_files(username)

    msg = f"成功上传 {len(uploaded)} 个文件"
    if errors:
        msg += f"\n失败 {len(errors)} 个: {'; '.join(errors[:5])}"

    logger.info(f"资源上传: {username}, uploaded={len(uploaded)}, errors={len(errors)}")
    return {"message": msg, "uploaded": uploaded, "errors": errors[:10]}


@router.get("/usage", summary="资源占用与单文件上限")
async def get_resource_usage(request: Request):
    """资源占用（html 目录实占）+ 单文件上限。前端用它做上传前预检和提示——
    以前 5MB 上限只写在报错文案里，用户传完才知道规则。"""
    user = get_current_user(request)
    username = user["username"]
    html_dir = os.path.abspath(get_account_html_dir(username))
    used = 0
    files = 0
    if os.path.isdir(html_dir):
        for root, _dirs, fnames in os.walk(html_dir):
            for fn in fnames:
                try:
                    used += os.path.getsize(os.path.join(root, fn))
                    files += 1
                except OSError:
                    continue
    quota_gb = 0
    try:
        from backend.api.config_router import get_config_value
        quota_gb = int(get_config_value("TEACHER_RESOURCE_QUOTA_GB", 0) or 0)
    except Exception:
        quota_gb = 0
    quota = quota_gb * 1024 * 1024 * 1024
    return {
        "used": used, "used_str": _fmt_size(used), "file_count": files,
        "quota": quota, "quota_str": _fmt_size(quota) if quota else "",
        "max_upload_mb": _max_upload_mb(),
    }


@router.post("/mkdir", summary="新建资源目录")
async def create_resource_dir(request: Request):
    """新建空目录。以前只能靠「上传文件夹」反推目录，想先建个空分类做不到。"""
    user = get_current_user(request)
    username = user["username"]
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以创建目录")

    body = await request.json()
    parent = str(body.get("path") or "").strip().strip("/")
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="请输入目录名称")
    if name in (".", "..") or "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(status_code=400, detail="目录名称不能包含 / \\ 或以 . 开头")
    if len(name) > 60:
        raise HTTPException(status_code=400, detail="目录名称过长（最多 60 字）")

    html_dir = os.path.abspath(get_account_html_dir(username))
    rel = normalize_rel_path(f"{parent}/{name}" if parent else name)
    if not rel:
        raise HTTPException(status_code=400, detail="目录路径不合法")
    target = safe_join(html_dir, rel)
    if not target:
        raise HTTPException(status_code=400, detail="目标路径越界，已拒绝")
    if os.path.exists(target):
        raise HTTPException(status_code=409, detail="同名目录或文件已存在")

    try:
        os.makedirs(target, exist_ok=False)
    except FileExistsError:
        raise HTTPException(status_code=409, detail="同名目录或文件已存在")
    rel_posix = os.path.relpath(target, html_dir).replace("\\", "/")
    logger.info(f"资源目录已创建: {username}/{rel_posix}")
    return {"message": f"目录「{name}」已创建", "path": rel_posix}


# ── 删除文件 ──

def _reap_podcast_audio(refs) -> str:
    """回收"只有这些页面引用"的播客音频；返回追加到删除消息里的说明（失败只记日志）。"""
    try:
        from backend import podcast_service
        still_used = podcast_service.referenced_audio_names()
        dropped = podcast_service._delete_audio([n for n in refs if n not in still_used])
        if dropped["deleted"]:
            return f"；已回收 {dropped['deleted']} 个音频（释放 {dropped['bytes'] // 1024} KB）"
    except Exception as reap_err:
        logger.warning(f"回收播客音频失败（不影响文件删除）: {reap_err}")
    return ""


def _delete_resource_core(username: str, path: str,
                          deferred_podcast_refs: set | None = None) -> dict:
    """删除单个资源文件/目录的核心（不含权限检查），返回 {"message", "was_dir", "rel"}。

    失败抛 HTTPException，与单删端点同口径。deferred_podcast_refs 提供时把播客音频引用
    并进去、不立即回收 —— 批量删除整批结束后只扫一次 referenced_audio_names()。
    """
    html_dir = os.path.abspath(get_account_html_dir(username))
    # 如果 path 是相对路径（来自树节点的 key），拼接到 html_dir
    if not os.path.isabs(path):
        target_path = os.path.abspath(os.path.join(html_dir, path))
    else:
        target_path = os.path.abspath(path)

    if not path_within(html_dir, target_path):
        raise HTTPException(status_code=403, detail="只能删除自己 HTML 目录下的文件")

    if not os.path.exists(target_path):
        raise HTTPException(status_code=404, detail="文件不存在")

    # M4/M5: 删除前捕获目录态与内容类型标注（删除后标注会被 purge, 届时取不到）
    _del_rel_early = os.path.relpath(target_path, html_dir).replace("\\", "/")
    _del_canon_early = resource_kind.canon_path(username, _del_rel_early, "html")
    _was_dir = os.path.isdir(target_path)
    _kind_mark = (resource_kind.marks_for([_del_canon_early]).get(_del_canon_early) or ("", ""))[0]

    # AI 播客页面：删除前先记下它引用了哪些音频，删完再回收"只有它引用"的那些
    # （音频是内容寻址缓存，不会被页面带走；不回收就会一直躺在 question_media/tts 里）
    _podcast_refs: set[str] = set()
    if os.path.isfile(target_path) and str(target_path).endswith("_播客.html"):
        try:
            from backend import podcast_service
            _podcast_refs = podcast_service.page_audio_refs(target_path)
        except Exception as e:
            logger.warning(f"读取播客页面音频引用失败（跳过回收）: {e}")

    try:
        if os.path.isfile(target_path):
            os.remove(target_path)
            msg = f"文件 {os.path.basename(target_path)} 已删除"
        elif os.path.isdir(target_path):
            shutil.rmtree(target_path)
            msg = f"目录 {os.path.basename(target_path)} 已删除"
        else:
            raise HTTPException(status_code=400, detail="路径不是文件也不是目录")

        logger.info(f"资源已删除: {target_path}")

        # 播客页面：回收"只有它引用"的音频（被别的播客页面引用的保留）
        if _podcast_refs:
            if deferred_podcast_refs is not None:
                deferred_podcast_refs.update(_podcast_refs)
            else:
                msg += _reap_podcast_audio(_podcast_refs)

        # 同步清理资源分组中的引用
        rel_path = path if not os.path.isabs(path) else os.path.relpath(target_path, html_dir)
        # 统一将路径分隔符转为正斜杠（数据库中用正斜杠）
        db_path = rel_path.replace("\\", "/")
        try:
            # 按统一后的规范路径匹配（含目录删除时的子树），避免旧格式匹配不到而残留引用
            purged = _purge_group_items_for_path(username, target_path)
            if purged:
                logger.info(f"已同步清理 {purged} 条资源分组引用: {db_path}")
            resource_kind.purge_mark(target_path)   # 内容类型标注跟着清（含目录子树）
        except Exception as cleanup_err:
            logger.warning(f"清理资源分组引用失败: {cleanup_err}")

        # 同步清理共享记录和关联的课程绑定
        try:
            from backend.database import execute_insert_update, execute_query_dict
            basename = os.path.basename(target_path)
            # M5: 按规范化物理路径精确匹配（旧 basename LIKE 会误删不同子目录同名文件的共享/绑定/日志）
            _all_share_rows = execute_query_dict(
                "SELECT id, file_path FROM shared_resources WHERE owner_username=? AND resource_type='html'",
                (username,),
            )
            share_rows = []
            for _r in _all_share_rows:
                _c = resource_kind.canon_path(username, str(_r["file_path"] or ""), "html")
                if _c == _del_canon_early or (_was_dir and _c.startswith(_del_canon_early.rstrip("/") + "/")):
                    share_rows.append(_r)
            for row in share_rows:
                sid = row["id"]
                # 清理该共享关联的课程绑定
                execute_insert_update(
                    "DELETE FROM curriculum_bindings WHERE resource_type='html' AND resource_id=?",
                    (sid,),
                )
                # 清理资源查看日志：resource_id 就是 shared_resources.id(跨类型唯一)，不能再按
                # resource_type='html' 过滤 —— 共享页埋点历史上把 HTML 误标成 download 写过记录，
                # 按类型过滤会漏删，留下任何资源级统计都够不着的悬空行
                try:
                    execute_insert_update(
                        "DELETE FROM resource_view_logs WHERE resource_id=?",
                        (sid,),
                    )
                except Exception as vl_err:
                    logger.warning(f"清理资源浏览记录失败 (share id={sid}): {vl_err}")
                # 清理共享记录
                execute_insert_update(
                    "DELETE FROM shared_resources WHERE id=?",
                    (sid,),
                )
            if share_rows:
                logger.info(f"已同步清理 {len(share_rows)} 条共享记录及关联绑定")

            # ── M4: 仅当删除的确为课程练习答题页时才清成绩 ──
            # 判据：落盘定类 course_practice, 或命名匹配且该知识点确有绑定指向本文件。
            # 旧实现只看文件名 —— 把任意文件改名成 123_x_练习.html 再删除即可误清知识点成绩。
            practice_match = re.match(r'^(\d+)_.*_练习\.html$', basename)
            if practice_match:
                kp_id = int(practice_match.group(1))
                _sids = [str(r["id"]) for r in share_rows]
                _bound = False
                if _sids:
                    _ph = ",".join("?" for _ in _sids)
                    _b = execute_query_dict(
                        f"""SELECT 1 AS ok FROM curriculum_bindings
                            WHERE knowledge_point_id=? AND resource_type='html' AND resource_id IN ({_ph}) LIMIT 1""",
                        (kp_id, *_sids),
                    )
                    _bound = bool(_b)
                if _kind_mark == "course_practice" or _bound:
                    from backend.question_db import execute_insert as q_exec_i
                    q_exec_i("DELETE FROM ai_practice_results WHERE kp_id=?", (kp_id,))
                    logger.info(f"已清理知识点 {kp_id} 的 AI 练习成绩记录")
                else:
                    logger.info(f"[M4] 文件名似练习但无定类/绑定佐证, 不清成绩: {basename} (kp={kp_id})")
        except Exception as cleanup_err:
            logger.warning(f"清理共享记录失败: {cleanup_err}")

        return {"message": msg, "was_dir": _was_dir, "rel": db_path}
    except Exception as e:
        logger.error(f"删除资源失败: {e}")
        raise HTTPException(status_code=500, detail=f"删除失败: {str(e)}")


# ── 回收站（软删除，与「文件中心」共用一套） ──
#
# 旧实现点一下删除就是 os.remove / shutil.rmtree，勾错一个目录整棵子树永久消失。
# 现在默认走回收站（backend/api/trash_service.py）：字节挪进 <账号目录>/_resource_trash/<id>/，
# 原路径记在 resource_trash 表里，30 天内可还原；只有「彻底删除」才走硬删链路。
# 回收站按 scope 区分来源：html（这里）/ downloads（文件中心），同一个抽屉里一起看。

def _html_trash_cleanup(username: str, row: dict, trash_path: str) -> None:
    """彻底删除网页前：清分组引用、内容类型标注，回收只被它引用的播客音频。"""
    html_dir = os.path.abspath(get_account_html_dir(username))
    orig_abs = os.path.join(html_dir, *str(row["rel_path"]).split("/"))
    try:
        _purge_group_items_for_path(username, orig_abs)
        resource_kind.purge_mark(orig_abs)
    except Exception as e:
        logger.warning(f"清理网页分组/标注失败: {e}")

    refs: set[str] = set()
    if not row["is_dir"] and str(trash_path).endswith("_播客.html"):
        try:
            from backend import podcast_service
            refs = podcast_service.page_audio_refs(trash_path)
        except Exception as e:
            logger.warning(f"读取回收站播客音频引用失败（跳过回收）: {e}")
    if refs:
        _reap_podcast_audio(refs)


def _detach_shares(username: str, rel_path: str, was_dir: bool) -> int:
    """把网页从「对外可见」的地方摘掉：共享记录 + 课程绑定 + 查看日志。

    回收站只保管内容本身，还原后需要重新分享（提示语里会说明）。
    内容类型标注与分组引用故意不动：标注按路径存，还原后自动复用；分组列表本身会自愈。
    """
    from backend.database import execute_insert_update, execute_query_dict
    try:
        canon = resource_kind.canon_path(username, rel_path, "html")
        rows = execute_query_dict(
            "SELECT id, file_path FROM shared_resources WHERE owner_username=? AND resource_type='html'",
            (username,),
        )
        hit = []
        for r in rows:
            c = resource_kind.canon_path(username, str(r["file_path"] or ""), "html")
            if c == canon or (was_dir and c.startswith(canon.rstrip("/") + "/")):
                hit.append(r)
        for r in hit:
            sid = r["id"]
            execute_insert_update(
                "DELETE FROM curriculum_bindings WHERE resource_type='html' AND resource_id=?", (sid,))
            try:
                execute_insert_update("DELETE FROM resource_view_logs WHERE resource_id=?", (sid,))
            except Exception as vl_err:
                logger.warning(f"清理资源浏览记录失败 (share id={sid}): {vl_err}")
            execute_insert_update("DELETE FROM shared_resources WHERE id=?", (sid,))
        return len(hit)
    except Exception as e:
        logger.warning(f"清理网页共享记录失败: {e}")
        return 0


def _trash_resource(username: str, path: str) -> dict:
    """软删除：断开对外发布 → 字节移进回收站 → 记一行 resource_trash。"""
    html_dir = os.path.abspath(get_account_html_dir(username))
    if not os.path.isabs(path):
        target_path = os.path.abspath(os.path.join(html_dir, path))
    else:
        target_path = os.path.abspath(path)
    if not path_within(html_dir, target_path):
        raise HTTPException(status_code=403, detail="只能删除自己 HTML 目录下的文件")
    if not os.path.exists(target_path):
        raise HTTPException(status_code=404, detail="文件不存在")
    if os.path.normpath(target_path) == os.path.normpath(html_dir):
        raise HTTPException(status_code=400, detail="不能删除资源根目录")

    rel_posix = os.path.relpath(target_path, html_dir).replace("\\", "/")
    was_dir = os.path.isdir(target_path)
    detach_n = _detach_shares(username, rel_posix, was_dir)

    try:
        moved = trash_service.move_to_trash(
            username, scope=trash_service.SCOPE_HTML, abs_path=target_path, rel_path=rel_posix,
        )
    except trash_service.TrashError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)

    name = os.path.basename(target_path)
    msg = f"{'目录' if moved['was_dir'] else '文件'} {name} 已移入回收站"
    if detach_n:
        msg += f"（同时取消 {detach_n} 处分享）"
    return {"message": msg, "rel": rel_posix, "was_dir": moved["was_dir"], "size": moved["size"]}


@router.get("/trash", summary="回收站列表（网页 + 文件中心）")
async def list_trash(request: Request):
    user = get_current_user(request)
    username = user["username"]
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以查看回收站")
    return trash_service.list_items(username, _html_trash_cleanup)


@router.post("/trash/restore", summary="从回收站还原")
async def restore_trash(request: Request):
    user = get_current_user(request)
    username = user["username"]
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以还原")

    body = await request.json()
    try:
        item_id = int(body.get("id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="缺少回收站条目 id")

    try:
        r = trash_service.restore(username, item_id)
    except trash_service.TrashError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)

    if r["scope"] == trash_service.SCOPE_HTML:
        try:
            ensure_teacher_html_files(username)
        except Exception:
            pass
        note = "已还原到 {}（原分享需要重新发起）"
    else:
        note = "已还原到 {}"
    return {"message": note.format(r["path"]), "path": r["path"], "scope": r["scope"]}


@router.delete("/trash/{item_id}", summary="彻底删除回收站条目")
async def purge_trash(item_id: int, request: Request):
    user = get_current_user(request)
    username = user["username"]
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以删除")
    try:
        row = trash_service.fetch(username, item_id)
        trash_service.purge(username, row, _html_trash_cleanup)
    except trash_service.TrashError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)
    return {"message": "已彻底删除"}


@router.post("/trash/empty", summary="清空回收站")
async def empty_trash(request: Request):
    user = get_current_user(request)
    username = user["username"]
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以清空回收站")

    ids = [int(x["id"]) for x in trash_service.list_items(username)["items"]]
    ok = fail = 0
    for item_id in ids:
        try:
            trash_service.purge(username, trash_service.fetch(username, item_id), _html_trash_cleanup)
            ok += 1
        except Exception as e:
            fail += 1
            logger.warning(f"清空回收站条目失败 id={item_id}: {e}")
    return {
        "message": f"已清空 {ok} 项" + (f"，{fail} 项失败" if fail else ""),
        "purged": ok, "failed": fail,
    }



@router.delete("/file")
async def delete_resource(request: Request, path: str = Query(...), hard: bool = Query(False)):
    """删除资源文件或目录（仅管理员/教师）。

    默认软删除：字节移进该账号的回收站，30 天内可还原；hard=true 才是真删
    （回收站里「彻底删除」走的还是原来那套完整清理链路）。
    """
    # T5: 鉴权与边界检查无条件执行(旧写法包在 if request 判断内, 参数缺失即整体跳过)
    user = get_current_user(request)
    username = user["username"]

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以删除")

    if hard:
        return {"message": _delete_resource_core(username, path)["message"]}
    return {"message": _trash_resource(username, path)["message"]}


@router.post("/file/batch-delete", summary="批量删除资源文件或目录（仅管理员/教师）")
async def batch_delete_resources(request: Request):
    """批量删除：逐项执行、逐项报告（文件系统操作没有事务，部分失败是正常语义）。

    默认软删除（进回收站，可整批原样还原）；body 里 hard=true 时走硬删链路。

    守卫：单次 ≤200 项；去重；同时选中父目录与子项时先删父目录，子项标记"已随目录删除"；
    播客音频引用整批收集、批后统一回收一次。
    """
    user = get_current_user(request)
    username = user["username"]

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以删除")

    body = await request.json()
    raw_paths = body.get("paths") or []
    hard = bool(body.get("hard"))
    if not isinstance(raw_paths, list) or not raw_paths:
        raise HTTPException(status_code=400, detail="未选择要删除的文件")
    if len(raw_paths) > 200:
        raise HTTPException(status_code=400, detail="单次最多删除 200 项")

    cleaned: list[str] = []
    seen: set[str] = set()
    for _p in raw_paths:
        s = str(_p or "").replace("\\", "/").strip("/")
        if not s or s in seen:
            continue
        seen.add(s)
        cleaned.append(s)
    # 浅路径在前：父目录先删，其后子项直接标记"已随所在目录删除"，不误报"文件不存在"
    cleaned.sort(key=lambda s: (s.count("/"), s))

    results: list[dict] = []
    deleted_dirs: list[str] = []
    deferred_refs: set[str] = set()
    ok_n = fail_n = 0
    for s in cleaned:
        if any(s == d or s.startswith(d + "/") for d in deleted_dirs):
            results.append({"path": s, "ok": True, "message": "已随所在目录删除"})
            ok_n += 1
            continue
        try:
            r = (_delete_resource_core(username, s, deferred_podcast_refs=deferred_refs)
                 if hard else _trash_resource(username, s))
            if r.get("was_dir"):
                deleted_dirs.append(s)
            results.append({"path": s, "ok": True, "message": r["message"]})
            ok_n += 1
        except HTTPException as e:
            results.append({"path": s, "ok": False, "error": str(e.detail)})
            fail_n += 1
        except Exception as e:
            results.append({"path": s, "ok": False, "error": str(e)})
            fail_n += 1

    reaped_msg = _reap_podcast_audio(deferred_refs) if deferred_refs else ""

    logger.info(f"[batch-delete] 资源批量删除 user={username} 成功={ok_n} 失败={fail_n}")
    return {"results": results, "deleted": ok_n, "failed": fail_n, "reaped": reaped_msg}


# ── 重命名 ──

@router.put("/rename")
async def rename_resource(request: Request):
    """重命名文件或目录（仅管理员/教师）"""
    user = get_current_user(request)
    username = user["username"]

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足")

    body = await request.json()
    path = body.get("path", "")
    new_name = body.get("new_name", "")

    if not path or not new_name:
        raise HTTPException(status_code=400, detail="缺少 path 或 new_name")
    if "/" in new_name or "\\" in new_name or ".." in new_name:
        raise HTTPException(status_code=400, detail="新名称不能包含路径分隔符")
    if new_name.startswith("."):
        raise HTTPException(status_code=400, detail="新名称不能以 . 开头")

    html_dir = os.path.abspath(get_account_html_dir(username))
    if not os.path.isabs(path):
        old_path = os.path.abspath(os.path.join(html_dir, path))
    else:
        old_path = os.path.abspath(path)

    # T2: 旧实现用 startswith, 兄弟目录 html_bypass 也能通过
    if not path_within(html_dir, old_path):
        raise HTTPException(status_code=403, detail="无权操作该文件")

    if not os.path.exists(old_path):
        raise HTTPException(status_code=404, detail="文件或目录不存在")

    new_path = os.path.join(os.path.dirname(old_path), new_name)
    if not path_within(html_dir, new_path):
        raise HTTPException(status_code=403, detail="目标位置超出资源目录范围")
    if os.path.exists(new_path):
        raise HTTPException(status_code=409, detail="目标名称已存在")

    _rename_was_dir = os.path.isdir(old_path)   # G2: 改名后旧路径就不在了, 先捕获目录态
    try:
        os.rename(old_path, new_path)
        logger.info(f"资源已重命名: {old_path} -> {new_path}")

        # ── 同步更新数据库关联记录（共享记录 / 资源分组 / 资源元数据），
        #    避免重命名后旧名称残留、共享与绑定指向不存在的文件 ──
        synced_shares = synced_groups = 0
        try:
            from datetime import datetime as _dt
            from backend.database import execute_query_dict, execute_insert_update
            now = _dt.now().strftime("%Y-%m-%d %H:%M:%S")
            old_rel = os.path.relpath(old_path, html_dir).replace("\\", "/")
            new_rel = os.path.relpath(new_path, html_dir).replace("\\", "/")
            old_bn = os.path.basename(old_path)
            new_bn = os.path.basename(new_path)

            def _swap(fp: str) -> str:
                """把路径中指向旧名的尾段/目录段替换为新名，保持原存储格式"""
                fp = (fp or "").replace("\\", "/")
                for suffix in ("", "/"):
                    core = fp[: -1] if suffix else fp
                    if core.endswith(old_bn) and (core == old_bn or core[-len(old_bn) - 1] == "/"):
                        return fp[: len(core) - len(old_bn)] + new_bn + suffix
                if ("/" + old_bn + "/") in fp:
                    return fp.replace("/" + old_bn + "/", "/" + new_bn + "/", 1)
                if fp.startswith(old_bn + "/"):
                    return new_bn + fp[len(old_bn):]
                return fp

            new_display = new_bn
            for _ext in (".html", ".htm"):
                if new_display.lower().endswith(_ext):
                    new_display = new_display[: -len(_ext)]
                    break

            share_rows = execute_query_dict(
                """SELECT id, file_path FROM shared_resources
                   WHERE owner_username=?
                   AND (file_path=? OR file_path=? OR file_path LIKE ? OR file_path LIKE ?
                        OR file_path LIKE ? OR file_path LIKE ?)""",
                (username, old_rel, old_bn,
                 f"%/{old_rel}", f"%/{old_bn}",
                 f"{old_rel}/%", f"%/{old_rel}/%"),
            )
            for row in share_rows:
                fp = (row["file_path"] or "").replace("\\", "/")
                swapped = _swap(fp)
                if swapped == fp:
                    continue
                if os.path.basename(fp.rstrip("/")) == old_bn:
                    execute_insert_update(
                        "UPDATE shared_resources SET file_path=?, file_name=?, updated_at=? WHERE id=?",
                        (swapped, new_display, now, row["id"]),
                    )
                else:  # 目录改名下的子资源：仅调整路径前缀，保留自身显示名
                    execute_insert_update(
                        "UPDATE shared_resources SET file_path=?, updated_at=? WHERE id=?",
                        (swapped, now, row["id"]),
                    )
                synced_shares += 1

            # G2: 再共享行（owner != 物理属主, 如管理员/同事再共享）也要跟随改名,
            # 否则同事的绑定变死链、最终被 purge 当脏行清掉（"改个名, 同事绑定的资源就没了"）。
            old_canon = resource_kind.canon_path(username, old_rel, "html")
            new_canon = resource_kind.canon_path(username, new_rel, "html")
            _other_rows = execute_query_dict(
                "SELECT id, owner_username, file_path FROM shared_resources WHERE resource_type='html' AND owner_username<>?",
                (username,))
            for _r in _other_rows:
                _fp = str(_r["file_path"] or "").replace("\\", "/")
                _c = resource_kind.canon_path(str(_r["owner_username"] or ""), _fp, "html")
                if _c == old_canon:
                    _new_fp = new_canon if _fp == _c else (
                        _fp[:-len(old_bn)] + new_bn if _fp.endswith(old_bn) else new_canon)
                    execute_insert_update(
                        "UPDATE shared_resources SET file_path=?, file_name=?, updated_at=? WHERE id=?",
                        (_new_fp, new_display, now, _r["id"]))
                    synced_shares += 1
                elif _rename_was_dir and _c.startswith(old_canon.rstrip("/") + "/"):
                    _new_c = new_canon.rstrip("/") + _c[len(old_canon.rstrip("/")):]
                    _new_fp = _new_c if _fp == _c else _fp.replace(old_canon, new_canon, 1)
                    execute_insert_update(
                        "UPDATE shared_resources SET file_path=?, updated_at=? WHERE id=?",
                        (_new_fp, now, _r["id"]))
                    synced_shares += 1

            # 资源分组引用：按统一后的规范路径重写（含目录改名下的子资源）
            synced_groups = _remap_group_items_after_rename(username, old_path, new_path)
            # 内容类型标注跟着改名走 —— 落盘即定类之后，改名不再掉标
            synced_kind = resource_kind.remap_mark(old_path, new_path)

            execute_insert_update(
                "UPDATE resource_meta SET file_path=?, file_name=?, updated_at=? WHERE file_path=? OR file_path=?",
                (new_bn, new_bn, now, old_bn, old_rel),
            )

            if synced_shares or synced_groups or synced_kind:
                logger.info(f"重命名同步: shares={synced_shares}, groups={synced_groups}, "
                            f"kinds={synced_kind} ({old_bn} -> {new_bn})")
        except Exception as sync_err:
            logger.warning(f"重命名后同步数据库记录失败: {sync_err}")

        return {"message": f"已重命名为 {new_name}", "synced_shares": synced_shares, "synced_groups": synced_groups}
    except Exception as e:
        logger.error(f"重命名失败: {e}")
        raise HTTPException(status_code=500, detail=f"重命名失败: {str(e)}")


# ── 导航页 ──

def _rewrite_html_links(html_content: str, base_url: str, token: str = "") -> str:
    """重写 HTML 中的相对链接为可访问的绝对链接，并添加 target=_blank"""

    def _rewrite_attr(match):
        prefix = match.group(1)  # href="
        url = match.group(2)     # 链接值
        if url.startswith(("http://", "https://", "#", "javascript:", "data:", "mailto:")):
            return match.group(0)
        if url.startswith(("/api/", "/gradio_api/", "/uploads/")):
            # 已是绝对路径，加 target
            return f'{prefix}{url}" target="_blank"'
        # 重写相对路径为绝对路径并加 target（Cookie 自动认证，无需 URL token）
        return f'{prefix}{base_url}{url}" target="_blank"'

    # 先处理已有的 target，避免重复
    html_content = re.sub(r'\s+target="[^"]*"', '', html_content)
    # 重写所有链接
    html_content = re.sub(r'(href=")([^"]*)(")', _rewrite_attr, html_content)
    html_content = re.sub(r"(data-href=')([^']*)(')", _rewrite_attr, html_content)
    html_content = re.sub(r'(data-href=")([^"]*)(")', _rewrite_attr, html_content)
    return html_content


@router.get("/nav")
async def get_nav_html(request: Request):
    """获取导航页 HTML 内容（需登录，展示对应用户的资源）"""
    user = request.state.user
    if not user:
        return HTMLResponse(content="""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8"><title>请登录</title>
<style>body{font-family:sans-serif;display:flex;justify-content:center;align-items:center;height:100vh;margin:0;color:#999;text-align:center}
</style></head>
<body><div><h2>🔒 请先登录</h2><p>您需要登录后才能查看自己的资源。</p></div></body></html>""")

    username = user["username"]
    html_dir = get_account_html_dir(username)
    index_path = os.path.join(html_dir, "index.html")

    try:
        if os.path.exists(index_path):
            with open(index_path, "r", encoding="utf-8") as f:
                content = f.read()
            # 机器生成的历史落盘页 → 删除文件并迁移为动态生成。
            # 需同时命中自动标记，或（旧版页脚 + 旧版主标题）双重特征，避免误删用户自定义文件
            is_auto = (_NAV_AUTO_MARK in content) or (
                (("SmartKB 资源中心" in content) or ("SmartKBS 资源中心" in content))
                and ("<h1>\U0001F4DA 资源中心</h1>" in content)
            )
            if is_auto:
                try:
                    os.remove(index_path)
                    logger.info(f"资源中心导航页迁移为动态生成，已删除旧自动文件: {index_path}")
                except OSError as rm_err:
                    logger.warning(f"删除旧自动导航页失败: {rm_err}")
            else:
                # 用户自定义 index.html → 继续原样服务（重写相对链接）
                base_url_path = html_dir.replace("\\", "/") + "/"
                base_url = "/api/files/" + urllib.parse.quote(base_url_path)
                content = _rewrite_html_links(content, base_url)
                return HTMLResponse(content=content)
        # 默认导航：每次按当前文件实时生成、直接返回，不再落盘
        return HTMLResponse(content=_generate_default_nav_html(html_dir))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"加载导航页失败: {str(e)}")


_NAV_AUTO_MARK = "<!-- smartkb-nav:auto v2 -->"

# 扩展名 -> 文件类型图标（资源中心导航页）
_NAV_ICON_MAP = {
    ".html": "\U0001F310", ".htm": "\U0001F310",
    ".png": "\U0001F5BC\uFE0F", ".jpg": "\U0001F5BC\uFE0F", ".jpeg": "\U0001F5BC\uFE0F",
    ".gif": "\U0001F5BC\uFE0F", ".bmp": "\U0001F5BC\uFE0F", ".webp": "\U0001F5BC\uFE0F",
    ".svg": "\U0001F5BC\uFE0F", ".ico": "\U0001F5BC\uFE0F", ".tiff": "\U0001F5BC\uFE0F",
    ".mp4": "\U0001F3AC", ".avi": "\U0001F3AC", ".mov": "\U0001F3AC", ".wmv": "\U0001F3AC",
    ".flv": "\U0001F3AC", ".mkv": "\U0001F3AC", ".webm": "\U0001F3AC",
    ".mp3": "\U0001F3B5", ".wav": "\U0001F3B5", ".flac": "\U0001F3B5", ".aac": "\U0001F3B5",
    ".ogg": "\U0001F3B5", ".m4a": "\U0001F3B5",
    ".pdf": "\U0001F4D5",
    ".doc": "\U0001F4D8", ".docx": "\U0001F4D8",
    ".xls": "\U0001F4D7", ".xlsx": "\U0001F4D7", ".csv": "\U0001F4D7",
    ".ppt": "\U0001F4D9", ".pptx": "\U0001F4D9",
    ".txt": "\U0001F4DD", ".md": "\U0001F4DD",
    ".zip": "\U0001F4E6", ".rar": "\U0001F4E6", ".7z": "\U0001F4E6", ".tar": "\U0001F4E6", ".gz": "\U0001F4E6",
    ".py": "\U0001F40D", ".java": "\u2615", ".go": "\U0001F537", ".rs": "\U0001F980",
    ".c": "\U0001F9E9", ".cpp": "\U0001F9E9", ".h": "\U0001F9E9",
}

# 资源包辅助文件 / 配置文件，不作为独立资源展示
_NAV_SKIP_EXT = {".js", ".css", ".map"}


def _nav_icon_for(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    return _NAV_ICON_MAP.get(ext, "\U0001F4C4")


def _generate_default_nav_html(html_dir: str = "") -> str:
    """生成默认导航页：列出目录中生成/上传的资源文件，按扩展名显示类型图标"""
    import html as _html
    body_section = ""
    if html_dir and os.path.exists(html_dir):
        from backend.config import STORAGE_DIR
        files = [
            f for f in os.listdir(html_dir)
            if os.path.isfile(os.path.join(html_dir, f))
            and f != "index.html"
            and not f.startswith(".")
            and os.path.splitext(f)[1].lower() not in _NAV_SKIP_EXT
        ]
        # HTML 资源在前，其余文件在后，各自按名称排序
        files.sort(key=lambda f: (0 if f.lower().endswith((".html", ".htm")) else 1, f.lower()))
        if files:
            cards = []
            for f in files:
                rel = os.path.relpath(os.path.join(html_dir, f), str(STORAGE_DIR)).replace("\\", "/")
                display = _html.escape(os.path.splitext(f)[0])
                icon = _nav_icon_for(f)
                href = "/api/files/" + urllib.parse.quote(rel)
                cards.append(
                    f'<a href="{href}" target="_blank" class="card" title="{display}">'
                    f'<span class="ic">{icon}</span><span class="nm">{display}</span></a>'
                )
            body_section = (
                f'<h2>\U0001F4DA 我的资源（{len(files)}）</h2>'
                f'<div class="grid">{"".join(cards)}</div>'
            )

    return f"""{_NAV_AUTO_MARK}
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>资源中心</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:960px;margin:0 auto;padding:30px 20px;color:#333}}
h1{{color:#1677ff;border-bottom:2px solid #1677ff;padding-bottom:10px}}
h2{{font-size:1.05em;color:#555;margin:18px 0 10px}}
.tip{{background:#e8f0fe;border-left:4px solid #1677ff;padding:14px 18px;margin:20px 0;border-radius:0 4px 4px 0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px;margin:16px 0}}
.card{{display:flex;align-items:center;gap:8px;padding:10px 14px;background:#fafafa;border:1px solid #e8e8e8;border-radius:6px;text-decoration:none;color:#333;font-size:14px;transition:all .2s;min-width:0}}
.card:hover{{background:#e6f4ff;border-color:#1677ff;transform:translateY(-1px);box-shadow:0 2px 6px rgba(22,119,255,0.1)}}
.card .ic{{font-size:18px;flex:none;line-height:1}}
.card .nm{{word-break:break-all;white-space:normal}}
.footer{{margin-top:40px;font-size:.85em;color:#888;text-align:center}}
</style>
</head>
<body>
<h1>\U0001F4DA 资源中心</h1>
<div class="tip"><strong>\U0001F4A1 提示：</strong>点击下方资源文件可在新标签页中打开查看；图标按文件类型自动匹配。</div>
{body_section if body_section else '<p style="color:#999;text-align:center;padding:40px">暂无资源文件，请在「资源管理」中上传或使用 AI 生成。</p>'}
<div class="footer"><p>此页面由系统自动生成并随文件变化更新 · SmartKBS</p></div>
</body>
</html>"""


# ═══════════════════════════════════════════════
# 资源分组管理 API
# ═══════════════════════════════════════════════

import time
from backend.database import (
    execute_query, execute_insert_update, execute_batch, get_connection, get_transaction,
)
from backend import resource_kind
from backend import resource_registry as rr


# ── 分组内资源路径统一（收敛为 url_path 格式）+ 残留清理 ──
#
# 分组条目 file_path 历史上并存过 4 种写法：相对项目根(前端 url_path, 正确格式)、
# 相对 html 目录(资源管理树节点 key)、纯文件名、服务器绝对路径。
# 混用导致两类问题：① 删除/重命名后按单一格式匹配不到 -> 引用残留；
# ② 侧栏分组计数(数据库行数) 与右侧真实可见资源数不一致。
# 下面统一收敛为「相对项目根的 POSIX 路径」，与前端 url_path 完全一致。

def _html_root_rel(username: str) -> str:
    """当前用户 html 根目录相对项目根的 POSIX 路径, 如 root/html、stu/张三/html"""
    html_dir = os.path.abspath(get_account_html_dir(username))
    return os.path.relpath(html_dir, str(STORAGE_DIR)).replace("\\", "/")


def _resolve_group_path(raw: str, root_rel: str) -> tuple[str, bool, bool]:
    """把任意写法的路径统一为「相对项目根的 POSIX 路径」。

    返回 (规范路径, 目标是否存在, 是否能落在项目根内)。
    第三个返回值为 False 表示无法判定(项目根之外/URL 等), 调用方不得据此删除数据。
    """
    fp = (raw or "").strip().replace("\\", "/")
    if not fp:
        return "", False, False
    if "://" in fp:  # 外链等异常存量数据, 原样保留
        return fp, False, False
    base = str(STORAGE_DIR)
    if os.path.isabs(fp) or re.match(r"^[A-Za-z]:[/\\]", fp):
        abs_p = os.path.normpath(fp)
    else:
        rel = fp.lstrip("/")
        parts = rel.split("/")
        inside_root = bool(root_rel) and (rel == root_rel or rel.startswith(root_rel + "/"))
        if not inside_root and "/" in rel and os.path.exists(os.path.join(base, *parts)):
            inside_root = True  # 已是相对项目根的写法(可能指向其他账号目录/共享资源)
        if inside_root:
            abs_p = os.path.normpath(os.path.join(base, *parts))
        else:
            # 相对 html 目录或纯文件名 -> 补全本用户 html 根前缀
            joined = f"{root_rel}/{rel}" if root_rel else rel
            abs_p = os.path.normpath(os.path.join(base, *joined.split("/")))
    try:
        rel_out = os.path.relpath(abs_p, base).replace("\\", "/")
    except ValueError:  # 跨盘符等, 无法相对化
        return fp, os.path.exists(abs_p), False
    if rel_out.startswith(".."):
        return fp, os.path.exists(abs_p), False
    return rel_out, os.path.exists(abs_p), True


def _group_item_rows(username: str) -> list[tuple[int, int, str]]:
    """一次取出该用户全部分组条目 (group_id, item_id, file_path), 避免 N+1 查询"""
    return execute_query(
        """SELECT i.group_id, i.id, i.file_path
           FROM resource_group_items i
           JOIN resource_groups g ON g.id = i.group_id
           WHERE g.username=?
           ORDER BY i.group_id, i.sort_order, i.id""",
        (username,),
    )


def _group_existing_paths(username: str) -> dict[int, list[str]]:
    """分组 ID -> 规范化且真实存在的资源路径列表。

    顺带自愈存量脏数据：删除指向已不存在资源的残留引用、合并同一资源的重复
    不同写法引用, 并把保留下来的路径统一成规范格式, 使「个数」与「列表」一致。
    """
    html_dir = os.path.abspath(get_account_html_dir(username))
    root_rel = _html_root_rel(username)
    # html 目录缺失或为空时不做删除, 避免挂载/同步/新部署异常时误清用户的分组数据
    try:
        can_purge = os.path.isdir(html_dir) and bool(os.listdir(html_dir))
    except OSError:
        can_purge = False

    paths_by_group: dict[int, list[str]] = {}
    del_ids: list[int] = []
    norm_ops: list[tuple[str, tuple]] = []
    for gid, iid, raw in _group_item_rows(username):
        raw_norm = (raw or "").strip().replace("\\", "/")
        canon, exists, resolved = _resolve_group_path(raw_norm, root_rel)
        if can_purge and resolved and not exists:
            del_ids.append(iid)  # 残留: 资源已被删除/改名, 引用失效
            continue
        seen = paths_by_group.setdefault(gid, [])
        key = canon or raw_norm
        if key and key in seen:
            del_ids.append(iid)  # 残留: 同一资源被多种写法重复引用
            continue
        seen.append(key)
        if resolved and canon and canon != raw_norm:
            norm_ops.append(("UPDATE resource_group_items SET file_path=? WHERE id=?", (canon, iid)))

    if del_ids or norm_ops:
        try:
            execute_batch(
                [("DELETE FROM resource_group_items WHERE id=?", (iid,)) for iid in del_ids] + norm_ops
            )
            logger.info(f"资源分组引用自愈: user={username} 清理残留={len(del_ids)} 路径统一={len(norm_ops)}")
        except Exception as e:
            logger.warning(f"资源分组引用自愈失败: {e}")
    return paths_by_group


def _purge_group_items_for_path(username: str, target_abs: str) -> int:
    """删除指向 target_abs（文件或目录, 含其子树）的分组引用, 返回删除条数"""
    root_rel = _html_root_rel(username)
    tgt = os.path.normpath(target_abs)
    base = str(STORAGE_DIR)
    hit_ids: list[int] = []
    for _gid, iid, raw in _group_item_rows(username):
        canon, _exists, resolved = _resolve_group_path((raw or "").strip(), root_rel)
        if not resolved or not canon:
            continue
        abs_p = os.path.normpath(os.path.join(base, *canon.split("/")))
        if abs_p == tgt or abs_p.startswith(tgt + os.sep):
            hit_ids.append(iid)
    if hit_ids:
        execute_batch([("DELETE FROM resource_group_items WHERE id=?", (iid,)) for iid in hit_ids])
    return len(hit_ids)


def _remap_group_items_after_rename(username: str, old_abs: str, new_abs: str) -> int:
    """资源/目录改名后同步分组内引用路径, 避免旧名称残留"""
    base = str(STORAGE_DIR)
    try:
        old_canon = os.path.relpath(os.path.normpath(old_abs), base).replace("\\", "/")
        new_canon = os.path.relpath(os.path.normpath(new_abs), base).replace("\\", "/")
    except ValueError:
        return 0
    if old_canon == new_canon:
        return 0
    root_rel = _html_root_rel(username)
    ops: list[tuple[int, str]] = []
    for _gid, iid, raw in _group_item_rows(username):
        canon, _exists, resolved = _resolve_group_path((raw or "").strip(), root_rel)
        if not resolved or not canon:
            continue
        if canon == old_canon:
            ops.append((iid, new_canon))
        elif canon.startswith(old_canon + "/"):
            ops.append((iid, new_canon + canon[len(old_canon):]))
    if not ops:
        return 0
    synced = 0
    with get_transaction() as conn:
        cur = conn.cursor()
        for item_id, new_path in ops:
            try:
                cur.execute("UPDATE resource_group_items SET file_path=? WHERE id=?", (new_path, item_id))
            except sqlite3.IntegrityError:
                # 改名后与分组内已有条目重复(UNIQUE(group_id, file_path)) -> 合并为一条
                cur.execute("DELETE FROM resource_group_items WHERE id=?", (item_id,))
            synced += 1
    return synced


def _find_group_name_conflict(username: str, group_name: str, exclude_id: int | None = None):
    """同名分组检查（大小写不敏感, 与用户认知一致）, 返回冲突分组 (id, name) 或 None"""
    rows = execute_query(
        "SELECT id, group_name FROM resource_groups WHERE username=? AND LOWER(group_name)=LOWER(?)",
        (username, group_name),
    )
    for gid, gname in rows:
        if exclude_id is None or gid != exclude_id:
            return (gid, gname)
    return None


@router.get("/groups")
async def list_groups(request: Request):
    """获取当前用户的所有资源分组及包含的文件（已统一路径格式并剔除失效引用）"""
    user = get_current_user(request)
    username = user["username"]

    groups = execute_query(
        "SELECT id, group_name, sort_order FROM resource_groups WHERE username=? ORDER BY sort_order, id",
        (username,),
    )
    paths_by_group = _group_existing_paths(username)
    result = []
    for gid, gname, sort in groups:
        files = paths_by_group.get(gid, [])
        result.append({
            "id": gid,
            "group_name": gname,
            "sort_order": sort,
            "files": files,
            "file_count": len(files),
        })
    return {"groups": result}


@router.get("/three-stats", summary="3D 互动资源占比")
async def get_three_stats(request: Request, scope: str = Query("self", description="self=当前账号；all=全站（仅管理员）")):
    """3D 占比。**默认只算当前账号名下的**，全站要显式传 scope=all 且必须是管理员。

    为什么默认改成 self：这个数字挂在资源管理的工具栏上，而那个列表只显示本账号的文件。
    管理员一登录就看到「全站有 1 个 3D」，可列表里一个都找不到 —— 第一反应必然是
    「我是不是看到了别人的资源」。数字必须描述你正在看的那张表，跨账号的口径要另说。

    分母是「已标注内容类型的网页」而不是磁盘上所有 html：没进过标注体系的历史文件
    既不知道是不是 3D、也不该进分母，否则占比会被老数据稀释成一个看着合理的假数。
    """
    user = get_current_user(request)
    is_admin = user.get("role", 2) == 0
    want_all = (scope or "self").strip() == "all" and is_admin
    prefix = "" if want_all else _html_root_rel(user["username"])
    st = resource_kind.three_stats(prefix)
    total = st.get("marked_total", 0)
    three = st.get("three_total", 0)
    return {
        "three_total": three,
        "marked_total": total,
        "ratio": round(three / total, 4) if total else 0.0,
        "scope": "all" if want_all else "self",
    }


@router.get("/kinds", summary="网页资源内容类型清单")
async def list_resource_kinds(request: Request):
    """内容类型的唯一清单：键 + 中文兜底标签。

    前端拿它当「哪些值属于内容类型」的判据，不再各自硬列名单 —— 历史上正是名单漏项
    让界面先显示成「其它网页」、后露出裸键 kind.courseware。前端有 i18n 文案时用文案，
    没有时用这里的 label，两级都没有才退回原始值。
    """
    get_current_user(request)
    return {"kinds": resource_kind.kinds_payload()}


@router.put("/kind-mark", summary="设置/撤销资源内容类型（人工标注）")
async def set_kind_mark(request: Request):
    """给一份资源定内容类型。人工标注优先级最高，且跟着改名走。

    body：`{file_path, sub_kind}`；`sub_kind` 传空 = 撤销标注、交回按文件名判断。
    与分组同一套边界：只能标本人 html 目录里的资源。
    """
    user = get_current_user(request)
    username = user["username"]
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    raw = str(body.get("file_path") or "").strip()
    kind = str(body.get("sub_kind") or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="file_path 不能为空")

    root_rel = _html_root_rel(username)
    canon, exists, resolved = _resolve_group_path(raw, root_rel)
    if not resolved or not exists:
        raise HTTPException(status_code=400, detail="资源不存在，请刷新后重试")
    abs_target = os.path.join(str(STORAGE_DIR), *canon.split("/"))
    if not path_within(os.path.abspath(get_account_html_dir(username)), abs_target):
        raise HTTPException(status_code=400, detail="只能标注本人资源目录内的资源")

    if not kind:
        removed = resource_kind.purge_mark(canon)
        logger.info(f"撤销内容类型标注: {username} {canon} removed={removed}")
        return {"message": "已撤销内容类型标注", "file_path": canon, "sub_kind": "", "removed": removed}
    if not resource_kind.valid_kind(kind):
        raise HTTPException(status_code=400, detail="内容类型不合法")
    if not resource_kind.set_mark(canon, kind, "manual", username):
        raise HTTPException(status_code=500, detail="标注失败，请查看服务端日志")
    logger.info(f"内容类型标注: {username} {canon} -> {kind}")
    return {"message": "已设置内容类型", "file_path": canon, "sub_kind": kind, "set_by": "manual"}


@router.post("/groups")
async def create_group(request: Request):
    """创建新分组"""
    user = get_current_user(request)
    username = user["username"]
    body = await request.json()
    group_name = (body.get("group_name") or "").strip()
    if not group_name:
        raise HTTPException(status_code=400, detail="分组名称不能为空")

    if _find_group_name_conflict(username, group_name):
        raise HTTPException(status_code=409, detail=f"分组 '{group_name}' 已存在，请换一个名称")

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        gid = execute_insert_update(
            "INSERT INTO resource_groups (username, group_name, sort_order, created_at) VALUES (?, ?, ?, ?)",
            (username, group_name, 0, now),
        )
    except sqlite3.IntegrityError:
        # 并发创建的兜底(UNIQUE(username, group_name)), 统一转成业务错误而不是 500
        raise HTTPException(status_code=409, detail=f"分组 '{group_name}' 已存在，请换一个名称")
    logger.info(f"资源分组创建: {username}/{group_name}")
    return {"message": f"分组 '{group_name}' 已创建", "id": gid, "group_name": group_name}


# ── 自动归类：把「未分组」的资源按内容小类 / 章节前缀批量建组 ──────────────

# 内容小类 -> 分组名。分组名是**落库的数据**而不是界面文案，所以在这里固定中文，
# 与前端 curriculum:subKind.* 同口径；other（未归类网页）不建组 —— 硬造一个
# 「未归类」组只会把「未分组」这个数字变好看，资源照样得自己翻。
# 分组名直接取注册表里的中文标签（单一来源，不再抄第二份）。
_SUBKIND_GROUP_NAMES: dict[str, str] = {
    k: v for k, v in rr.SUBKIND_LABELS.items() if k != "other"
}

# 章节前缀必须写成「数字.数字」才算章节号：AI 产物的文件名是
# `{知识点id}_{知识点名}_课件.html`，前导数字是知识点 ID（如 14_正等轴测图），
# 按第一段取号会把几十个知识点拆成几十个假"章"。
_CHAPTER_PREFIX_RE = re.compile(r"^\s*(\d+(?:\.\d+)+)")
_CHAPTER_CN_RE = re.compile(r"^\s*第\s*([0-9一二三四五六七八九十]+)\s*章")

AUTO_CLASSIFY_BY: tuple[str, ...] = ("subkind", "chapter", "section")


def _auto_group_name(path: str, fname: str, by: str,
                     marks: dict[str, tuple[str, str]] | None = None) -> str:
    """算一个资源该进哪个分组；返回空串 = 这条规则不覆盖它，继续留在未分组。

    内容类型这一维走 resource_kind.resolve：教师手工标注过的一律优先，没标注的才按文件名推。
    """
    stem = os.path.splitext(fname)[0]
    if by == "subkind":
        return _SUBKIND_GROUP_NAMES.get(resource_kind.resolve(path, stem, marks), "")
    cn = _CHAPTER_CN_RE.match(stem)
    if cn:
        return f"第{cn.group(1)}章"
    m = _CHAPTER_PREFIX_RE.match(stem)
    if not m:
        return ""
    parts = m.group(1).split(".")
    if by == "chapter":
        return f"第{int(parts[0])}章"
    return f"{parts[0]}.{parts[1]}" if len(parts) > 1 else f"{parts[0]}.0"


@router.post("/groups/auto-classify")
async def auto_classify_groups(request: Request):
    """按内容小类或章节前缀，把「未分组」的资源自动归进分组。

    入参：`by` = subkind | chapter | section；`apply` = false(默认，只预览) | true(写库)。
    只动未分组的资源：已经在任何分组里的文件一律不碰，教师手工归好的不会被覆盖。
    同名分组直接复用（root 手工建的「动画讲解」「章节练习」正是这些名字），不产生重复组。
    """
    user = get_current_user(request)
    username = user["username"]
    try:
        body = await request.json()
    except Exception:  # 允许空 body，按默认口径预览
        body = {}
    if not isinstance(body, dict):
        body = {}
    by = str(body.get("by") or "subkind").strip()
    apply_it = bool(body.get("apply"))
    if by not in AUTO_CLASSIFY_BY:
        raise HTTPException(status_code=400, detail=f"by 只能是 {' / '.join(AUTO_CLASSIFY_BY)}")

    html_dir = os.path.abspath(get_account_html_dir(username))
    root_rel = _html_root_rel(username)
    # 与 /list 完全同一套扫描口径：该目录下的顶层文件，跳过 .json/.js 附属文件
    try:
        names = [f for f in sorted(os.listdir(html_dir), key=str.lower)
                 if os.path.isfile(os.path.join(html_dir, f)) and not f.endswith((".json", ".js"))]
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"资源目录读取失败: {e}")

    grouped: set[str] = set()
    for paths in _group_existing_paths(username).values():
        grouped.update(paths)
    candidates = [f for f in names if f"{root_rel}/{f}" not in grouped]

    _kind_marks = resource_kind.marks_for(f"{root_rel}/{f}" for f in candidates)
    buckets: dict[str, list[str]] = {}
    for fname in candidates:
        gname = _auto_group_name(f"{root_rel}/{fname}", fname, by, _kind_marks)
        if gname:
            buckets.setdefault(gname, []).append(f"{root_rel}/{fname}")

    existing = {gname: gid for gid, gname in execute_query(
        "SELECT id, group_name FROM resource_groups WHERE username=?", (username,)
    )}
    groups_out = [
        {
            "group_name": gname,
            "count": len(paths),
            "samples": [os.path.basename(p) for p in paths[:5]],
            "reused": gname in existing,
        }
        for gname, paths in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ]
    matched = sum(len(v) for v in buckets.values())
    base = {
        "by": by, "apply": apply_it, "scanned": len(names),
        "candidates": len(candidates), "matched": matched,
        "unmatched": len(candidates) - matched, "groups": groups_out,
    }
    if not apply_it:
        return base

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    ops: list[tuple[str, tuple]] = []
    created = reused = 0
    for gname, paths in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        gid = existing.get(gname)
        if gid is None:
            try:
                gid = execute_insert_update(
                    "INSERT INTO resource_groups (username, group_name, sort_order, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (username, gname, 0, now),
                )
                created += 1
            except sqlite3.IntegrityError:
                conflict = _find_group_name_conflict(username, gname)
                if not conflict:
                    raise
                gid = conflict[0]
        if gid is None:
            continue
        reused += int(gname in existing)
        for idx, canon in enumerate(paths):
            ops.append((
                "INSERT OR IGNORE INTO resource_group_items "
                "(group_id, file_path, sort_order, created_at) VALUES (?, ?, ?, ?)",
                (gid, canon, idx, now),
            ))
    if ops:
        execute_batch(ops)
    logger.info(
        f"资源自动归类: {username} by={by} 新建分组={created} 归类={len(ops)} 候选={len(candidates)}"
    )
    base.update({
        "added": len(ops), "created_groups": created,
        "message": f"已归类 {len(ops)} 份资源，新建 {created} 个分组",
    })
    return base


@router.put("/groups/reorder")
async def reorder_groups(request: Request):
    """调整分组排序（传入分组 ID 数组，按数组顺序更新 sort_order）"""
    user = get_current_user(request)
    username = user["username"]
    body = await request.json()
    group_ids = body.get("group_ids", [])
    if not group_ids:
        raise HTTPException(status_code=400, detail="group_ids 不能为空")

    ops = []
    for idx, gid in enumerate(group_ids):
        ops.append((
            "UPDATE resource_groups SET sort_order=? WHERE id=? AND username=?",
            (idx, gid, username),
        ))
    execute_batch(ops)
    logger.info(f"分组排序已更新: {username}, order={group_ids}")
    return {"message": "排序已更新"}


@router.put("/groups/{group_id}")
async def rename_group(group_id: int, request: Request):
    """重命名分组"""
    user = get_current_user(request)
    username = user["username"]
    body = await request.json()
    new_name = (body.get("group_name") or "").strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="分组名称不能为空")

    # 验证分组属于当前用户
    rows = execute_query(
        "SELECT group_name FROM resource_groups WHERE id=? AND username=?",
        (group_id, username),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="分组不存在")
    old_name = rows[0][0]
    if old_name == new_name:
        # 幂等：同名提交(未做任何修改)直接返回成功, 不再触发唯一约束
        return {"message": f"分组名称未变更", "group_name": new_name, "id": group_id}

    # 同名检测（大小写不敏感）：提前给出友好提示, 避免撞上 UNIQUE(username, group_name)
    if _find_group_name_conflict(username, new_name, exclude_id=group_id):
        raise HTTPException(status_code=409, detail=f"分组 '{new_name}' 已存在，请换一个名称")

    try:
        execute_insert_update(
            "UPDATE resource_groups SET group_name=? WHERE id=? AND username=?",
            (new_name, group_id, username),
        )
    except sqlite3.IntegrityError:
        # 并发改名的兜底: 转成业务错误, 不再抛 sqlite3.IntegrityError -> 500
        raise HTTPException(status_code=409, detail=f"分组 '{new_name}' 已存在，请换一个名称")
    logger.info(f"资源分组重命名: {username}/{group_id} {old_name} -> {new_name}")
    return {"message": f"已重命名为 '{new_name}'", "group_name": new_name, "id": group_id}


@router.delete("/groups/{group_id}")
async def delete_group(group_id: int, request: Request):
    """删除分组（不删除资源文件）"""
    user = get_current_user(request)
    username = user["username"]

    rows = execute_query(
        "SELECT id FROM resource_groups WHERE id=? AND username=?",
        (group_id, username),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="分组不存在")

    # 删除分组及关联记录
    execute_batch([
        ("DELETE FROM resource_group_items WHERE group_id=?", (group_id,)),
        ("DELETE FROM resource_groups WHERE id=?", (group_id,)),
    ])
    logger.info(f"资源分组删除: {username}/{group_id}")
    return {"message": "分组已删除"}


@router.post("/groups/{group_id}/items")
async def add_to_group(group_id: int, request: Request):
    """将资源添加到分组"""
    user = get_current_user(request)
    username = user["username"]

    rows = execute_query(
        "SELECT id FROM resource_groups WHERE id=? AND username=?",
        (group_id, username),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="分组不存在")

    body = await request.json()
    raw_path = (body.get("file_path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=400, detail="file_path 不能为空")

    # 入库前统一路径格式, 同一资源不再因写法不同产生重复引用
    root_rel = _html_root_rel(username)
    canon, exists, resolved = _resolve_group_path(raw_path, root_rel)
    if not resolved or not exists:
        raise HTTPException(status_code=400, detail="资源不存在，请刷新后重试")
    # 只能分组自己 html 目录内的资源, 避免 ../ 等越界路径入库
    abs_target = os.path.join(str(STORAGE_DIR), *canon.split("/"))
    if not path_within(os.path.abspath(get_account_html_dir(username)), abs_target):
        raise HTTPException(status_code=400, detail="只能将本人资源目录内的资源加入分组")

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        execute_insert_update(
            "INSERT OR IGNORE INTO resource_group_items (group_id, file_path, sort_order, created_at) VALUES (?, ?, ?, ?)",
            (group_id, canon, 0, now),
        )
        logger.info(f"资源加入分组: {username}/group={group_id}, file={canon}")
        return {"message": "已添加到分组", "file_path": canon}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"添加失败: {str(e)}")


@router.delete("/groups/{group_id}/items")
async def remove_from_group(group_id: int, request: Request):
    """从分组中移除资源"""
    user = get_current_user(request)
    username = user["username"]

    rows = execute_query(
        "SELECT id FROM resource_groups WHERE id=? AND username=?",
        (group_id, username),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="分组不存在")

    body = await request.json()
    raw_path = (body.get("file_path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=400, detail="file_path 不能为空")

    # 按统一后的路径匹配, 兼容存量旧格式引用, 避免"点了移除但记录还在"导致计数不变
    root_rel = _html_root_rel(username)
    target = _resolve_group_path(raw_path, root_rel)[0] or raw_path.replace("\\", "/")
    item_rows = execute_query(
        "SELECT id, file_path FROM resource_group_items WHERE group_id=?", (group_id,)
    )
    hit_ids = [
        iid for iid, fp in item_rows
        if (fp or "").strip().replace("\\", "/") == raw_path.replace("\\", "/")
        or (_resolve_group_path((fp or "").strip(), root_rel)[0] or (fp or "")) == target
    ]
    if hit_ids:
        execute_batch([("DELETE FROM resource_group_items WHERE id=?", (iid,)) for iid in hit_ids])
    logger.info(f"资源移出分组: {username}/group={group_id}, file={target}, removed={len(hit_ids)}")
    return {"message": "已从分组移除", "removed": len(hit_ids)}


# ═══════════════════════════════════════════════
# AI 生成 HTML 资源（预览 + 保存）
# ═══════════════════════════════════════════════

def _sanitize_filename(name: str) -> str:
    """清理文件名，移除不安全字符"""
    name = re.sub(r'[\\/:*?"<>|]', '_', name)
    name = re.sub(r'\s+', '', name)
    return name[:80]


def _extract_html_title(html_content: str) -> str:
    """从 HTML 中提取 <title> 内容"""
    m = re.search(r'<title[^>]*>(.*?)</title>', html_content, re.DOTALL)
    if m:
        return m.group(1).strip()
    return ""


@router.get("/three-recipes", summary="3D 场景形态清单")
async def list_three_recipes(subject: str = Query("", description="已选学科，用于给出建议顺序")):
    """3D 形态清单的唯一来源。

    前端那份常量只当兜底：形态与尺度约束的权威在 backend/prompts/three_recipes.py，
    两边各写一遍迟早漂（内容小类当年就是这么露出裸键的）。
    """
    from backend.prompts.three_recipes import recipe_list, suggest_for_subject
    return {"recipes": recipe_list(), "suggest": suggest_for_subject(subject) if subject else []}


@router.get("/ai-themes")
async def get_ai_themes(type: str = Query("animation", description="资源类型: animation/quiz/practice/custom/interactive")):
    """获取指定资源类型的可选视觉主题列表"""
    from backend.prompts.html_generator import get_themes_for_type
    themes = get_themes_for_type(type)
    return {"themes": themes, "type": type}


# ── 题库取题 ──

def _fetch_matching_questions(topic: str, subject: str = "",
                               limit: int = 15,
                               need_types: tuple[str, ...] = ('single', 'true_false')) -> list[dict]:
    """从题库取与主题相关的真题 —— 统一走 backend.question_select 的分层召回。

    原先这里是第 7 套自己写的分级 LIKE（学科名不当检索词、强相关优先这两条经验
    已并入统一模块），缺学科族隔离、ID 关联、泛词防护、审计与轮换，故改为适配器，
    保持返回形状不变（options 已解析）以免动到 prompt 组装处。
    """
    try:
        from backend.question_select import log_audit, select_questions

        rows, audit = select_questions(
            kp_name=(topic or "").strip(), subject=(subject or "").strip(),
            types=tuple(need_types or ("single", "true_false")), count=max(1, int(limit)),
            rotate="call", seed="resource",
        )
        log_audit("resource_real_questions", audit)
        out: list[dict] = []
        for r in rows or []:
            r = dict(r)
            opts = r.get("options")
            if opts and isinstance(opts, str):
                try:
                    r["options"] = json.loads(opts)
                except (json.JSONDecodeError, TypeError):
                    r["options"] = {}
            out.append(r)
        return out
    except Exception as e:
        logger.warning(f"题库检索失败: {e}")
        return []


def _save_questions_to_db(questions: list[dict], username: str, name: str = "") -> int:
    """把 AI 生成页面里解析出的新题落到 question_bank，返回实际新增数量。

    2026-10 收敛到 backend.question_factory（题目入库唯一出口），本站点不再自己
    写 INSERT / 查重 / 连边。迁移动机与口径差异（实测 active 965 道）：
      · 判重从「全库题干精确相等」换成统一口径（学科族 + 题型 + 规范化题干）：
        旧口径 0 组命中、新口径多拦 2 组（标点和空格造成的真重复），且库里不存
        在「文本相同但题型或学科不同」的组，所以新口径是严格超集 —— 只会少塞重复题，
        不会把原来能跳过的题变成新题。
      · 命中重复时也补知识点边（link_duplicates）：这是本站原本就有的行为，老题连上
        边才能进 T0 候选池，下次出题就不必再烧一次 AI。
      · 入库前统一体检：缺答案、答案越界、把选项写进题干的模型输出不再进库。
    解析层照旧不动：题干内嵌选项仍由 ai_json.strip_options_from_stem 先剥掉。
    """
    from backend import ai_json, question_factory

    prepared: list[dict] = []
    for raw_q in questions or []:
        try:
            q, changed, why = ai_json.strip_options_from_stem(raw_q)
            if changed:
                logger.info("剥离题干内嵌选项: %s", why)
            prepared.append(q)
        except Exception as e:
            logger.warning("题目规整失败，跳过: %s", e)
    if not prepared:
        return 0

    # 一次调用的题目同属一个学科（来自同一个页面的 QUESTION_BANK）
    subject = next((str(q.get("subject") or "").strip() for q in prepared if q.get("subject")), "")
    outcome = question_factory.persist_questions(
        prepared,
        subject=subject,
        source="ai",
        username=username,
        creator_name=name,
        link_duplicates=True,
    )
    stats = outcome["stats"]
    for r in outcome["rejected"][:5]:
        logger.warning("跳过不合格题目(%s): %s", r["reason"], r["question_text"])
    if stats["duplicated"] or stats["rejected"]:
        logger.info("题库入库：查重跳过 %d 道、不合格剔除 %d 道、实际新增 %d 道",
                    stats["duplicated"], stats["rejected"], stats["saved"])
    return int(stats["saved"])


# ── 页面类出题（章节练习 / 互动答题）的题量与题库优先 ──

# 每类页面允许的题量区间：与前端输入框同口径，越界直接说明而不是偷偷夹取
PAGE_QUESTION_LIMITS = {"quiz": (1, 30), "practice": (1, 50)}
PAGE_QUESTION_DEFAULTS = {"quiz": 10, "practice": 15}


def _resolve_question_count(gen_type: str, body: dict[str, Any]) -> int:
    """题量入参：老师说了算。

    以前页面题量在三个地方各写一套、谁也听不见谁：prompt 模板写"10-15 道 / 15-20 道"，
    检索真题的数量在端点里硬编码 q_limit，前端连一个输入框都没有。现在统一成一个入参：
    没传就按原来的类型默认值（行为不变），传了就以此为准；越界**明确报错**不静默夹取
    （静默改老师的输入是这类"看着没生效"问题的根源）。
    """
    lo, hi = PAGE_QUESTION_LIMITS.get(gen_type, (1, 30))
    raw = body.get("question_count", None)
    if raw in (None, ""):
        return PAGE_QUESTION_DEFAULTS.get(gen_type, 10)
    # 注意 bool 是 int 的子类，且 int(1.5) 会静默变成 1 —— 两种都要拦下来，
    # 否则又回到"老师填的数与实际题数不一致"这个老问题上。
    if isinstance(raw, bool) or (isinstance(raw, float) and not float(raw).is_integer()):
        raise HTTPException(status_code=400,
                            detail=f"题目数量必须是 {lo}-{hi} 之间的整数（当前 {raw!r}）")
    try:
        n = int(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400,
                            detail=f"题目数量必须是 {lo}-{hi} 之间的整数")
    if n < lo or n > hi:
        raise HTTPException(status_code=400,
                            detail=f"题目数量范围为 {lo}-{hi} 道（当前 {n}）")
    return n


def _page_real_questions(gen_type: str, topic: str, subject: str,
                         count: int) -> list[dict[str, Any]]:
    """题库优先：按题量从题库取真题塞进页面（只有答题类页面有题目概念）。"""
    if gen_type not in ("quiz", "practice"):
        return []
    need_types = ('single', 'true_false', 'multiple')
    rows = _fetch_matching_questions(topic, subject, limit=count, need_types=need_types)
    logger.info(f"页面出题：题库命中 {len(rows)}/{count} 道 (type={gen_type}, topic={topic})")
    return rows


def _question_count_instruction(gen_type: str, count: int, real_n: int) -> str:
    """把"题量以本次入参为准"写成硬要求，覆盖模板里那些写死的区间。"""
    if gen_type not in ("quiz", "practice"):
        return ""
    gap = max(count - real_n, 0)
    return (
        f"\n\n## 题目数量（本次硬性要求，覆盖上文一切题量区间）\n"
        f"- 本页**总共恰好 {count} 道题**，不多不少\n"
        f"- 上面 JSON 里已给出 {real_n} 道题库真题，必须原样使用（题干、选项、答案、解析都不改）\n"
        + (f"- 还缺 {gap} 道：请按同样格式新出 {gap} 道与该主题紧密相关的题补齐\n" if gap else
           "- 题量已由题库真题满足，**不要再额外加题**\n")
        + "- 题号从 1 连续编到 " + str(count) + "，页面标题/统计里显示的题数也必须是 " + str(count) + "\n"
    )


@router.post("/ai-supplement", summary="AI 生成资源补充要求")
async def ai_supplement(request: Request):
    """给「AI 生成资源」弹窗的补充要求框写一段可用的生成指令。"""
    user = get_current_user(request)
    if not can_manage_html_files(user["username"]):
        raise HTTPException(status_code=403, detail="权限不足：仅教师和管理员可用")
    body = await request.json()
    topic = str(body.get("topic") or "").strip()[:120]
    subject = str(body.get("subject") or "").strip()[:40]
    gen_type = str(body.get("type") or "").strip()[:30]
    if not topic:
        raise HTTPException(status_code=400, detail="先选知识点或填写主题")
    try:
        from backend.api.chat_router import get_api_keys
        api_key, _ = get_api_keys(user["username"])
    except Exception:
        api_key = ""
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，请在系统配置中设置")
    type_label = {
        "animation": "动画讲解", "quiz": "互动答题", "practice": "章节练习",
        "interactive": "实验交互", "custom": "自定义页面",
    }.get(gen_type, gen_type or "互动")
    prompt = (
        f"你是{subject or ''}教师，要交给 AI 生成一个「{type_label}」课堂资源。"
        f"请写一段给生成器的补充要求（60-120 字，面向学生，具体说明页面展示什么、学生怎么操作、"
        f"会看到什么反馈；实验交互/自定义页面尤其要写清可交互的步骤）。"
        f"只输出这段要求本身，不要客套。知识点/主题：{topic}。"
    )
    try:
        from backend.api.ai_service import call_ai_async
        ai_text = await call_ai_async(prompt, api_key, use_kb=False, max_tokens=budget("lesson_note"))
    except Exception as e:
        logger.error(f"[resources] AI 补充要求生成失败 by={user.get('username')}: {e}")
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {e}")
    text = (ai_text or "").strip().strip('"“”')[:600]
    if not text:
        raise HTTPException(status_code=502, detail="AI 未生成有效内容，请重试")
    return {"text": text}


@router.post("/ai-preview")
async def ai_preview_html(request: Request):
    """AI 生成 HTML 资源预览（不保存，返回 HTML 内容）
    
    题目来源策略（quiz/practice 类型）：
    1. 优先从 question_bank 检索匹配的试题
    2. 检索到的试题直接嵌入 HTML
    3. 若试题不够，AI 补充生成缺少的题目
    4. AI 新生成的题目自动存入 question_bank
    """
    user = get_current_user(request)
    username = user["username"]

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以生成资源")

    body = await request.json()
    gen_type = body.get("type", "custom")  # animation / quiz / practice / custom / interactive
    topic = body.get("topic", "").strip()
    subject = body.get("subject", "").strip()
    grade = body.get("grade", "").strip()
    custom_prompt = body.get("custom_prompt", "").strip()
    theme = body.get("theme", "").strip()
    experiment_params = body.get("experiment_params", {})
    enable_media = body.get("enable_media", True)
    # 3D 只走异步生成：骨架拼装 + 双模式重试，同步接口那 5 分钟超时兜不住。
    # 这里必须当场拒绝 —— 否则老师勾了「3D 场景」却拿回一张 2D 页面，只会当成功能没生效。
    if (body.get("render_mode") or "").strip() == "three":
        raise HTTPException(status_code=400,
                            detail="3D 互动资源请走异步生成入口（/api/resources/ai-generate-async）")
    # 题量：老师说了算（越界明确报错，不静默夹取）
    question_count = _resolve_question_count(gen_type, body)

    # 校验
    if gen_type == "custom":
        if not custom_prompt:
            raise HTTPException(status_code=400, detail="自定义类型需要提供 custom_prompt")
    elif gen_type == "interactive":
        # 交互式类型：topic 或 custom_prompt 至少有一个
        if not topic and not custom_prompt:
            raise HTTPException(status_code=400, detail="请输入实验/交互主题或自定义需求")
        # 如果有 experiment_params，附加到 custom_prompt
        if experiment_params and isinstance(experiment_params, dict):
            extra = "\n【用户指定的实验参数】\n"
            for k, v in experiment_params.items():
                extra += f"- {k}: {v}\n"
            custom_prompt = (custom_prompt or "") + extra
    elif not topic:
        raise HTTPException(status_code=400, detail="请输入知识点/主题")

    # 获取 API Key
    from backend.api.chat_router import get_api_keys
    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，请在系统配置中设置")

    # RAG 检索相关知识
    rag_context = ""
    try:
        from backend.rag import retrieve_knowledge
        rag_context = retrieve_knowledge(topic, username)
    except Exception as e:
        logger.warning(f"RAG 检索失败（不影响生成）: {e}")
        rag_context = ""

    # ── 题库取题（仅 quiz/practice / interactive 类型）──
    real_questions = _page_real_questions(gen_type, topic, subject, question_count)
    user_name = user.get("name", "")

    # 构建 Prompt（含真实题目数据）
    prompt = build_html_prompt(
        prompt_type=gen_type,
        topic=topic,
        rag_context=rag_context,
        subject=subject,
        grade=grade,
        custom_prompt=custom_prompt,
        theme=theme,
        real_questions=real_questions,  # 传入真实题目
    )

    # ── 技能增强 ──
    from backend.prompts import apply_skills
    prompt = apply_skills(prompt, "html-generation")
    if gen_type in ("quiz", "practice"):
        # 页面里内嵌的题目数组就是本页面往题库写题的来源（_extract_questions_from_html），
        # 所以字段口径与引号铁律必须和 AI 出题端点用同一份，否则"页面看得到、题库进不去"
        from backend.prompts.question_schema import JSON_QUOTES_RULE, QUESTION_DATA_CONTRACT
        prompt += ("\n\n## 题目数据字段口径（与题库入库校验一致）\n"
                   + QUESTION_DATA_CONTRACT + "\n\n" + JSON_QUOTES_RULE)
    prompt += _question_count_instruction(gen_type, question_count, len(real_questions))

    # 调用 AI（HTML 页面动辄上万字，必须显式给 max_tokens，
    # 否则走服务商默认上限会被静默截断，产出半截页面）
    try:
        from backend.api.ai_service import call_ai_sync_with_timeout
        logger.info(f"开始 AI 生成 HTML, 类型={gen_type}, 主题={topic}, prompt长度={len(prompt)}")
        raw_output = await call_ai_sync_with_timeout(prompt, api_key, timeout=300,
                                             max_tokens=budget("resource_html"),
                                             kb_query=topic) or ""
        logger.info(f"AI 生成完成, 内容长度={len(raw_output)}")
    except TimeoutError as e:
        logger.error(f"AI 生成超时: {e}")
        raise HTTPException(status_code=504, detail=f"AI 生成超时，请简化描述或稍后重试")
    except Exception as e:
        logger.error(f"AI 生成 HTML 失败: {e}")
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {str(e)}")

    if not raw_output.strip():
        raise HTTPException(status_code=502, detail="AI 返回内容为空，请重试")

    # ── 提取纯 HTML + 落盘前体检 ──
    # 原来的正则要求 ```html 之后紧跟 <!DOCTYPE，else 分支又会把 </html> 之后的客套话
    # 一起截进来；模型换个写法（先说一句"好的"、只写 <html>）就会漏剥或带杂质。
    from backend import ai_json

    multi_files = _parse_multi_file_output(raw_output)
    if multi_files:
        main_html = ai_json.extract_html(multi_files.get("index.html") or next(iter(multi_files.values()), ""))
        if not ai_json.looks_like_html(main_html):
            ai_json.dump_failed_raw("preview-multi-" + gen_type, raw_output)
            raise HTTPException(status_code=502, detail="AI 生成的多文件资源缺少可用的 HTML 主入口，请重试")
        # 多文件产物要保留 === FILE: === 标记，交给 ai-save-multi 拆分，不能提前剥掉
        html_content = raw_output.strip()
    else:
        main_html = ai_json.extract_html(raw_output)
        ok_html, why = ai_json.html_is_complete(main_html)
        if not ok_html:
            ai_json.dump_failed_raw("preview-" + gen_type, raw_output)
            raise HTTPException(status_code=502, detail=f"AI 生成的页面不可用：{why}，请重试或简化描述")
        html_content = main_html

    # ── 保存 AI 新生成的题目到题库 ──
    new_saved = 0
    question_extract_warning = ""
    db_note = ""
    if gen_type in ("quiz", "practice"):
        try:
            # new_questions = 题库里没有的新题；parsed_total = 页面题目总数
            new_questions, parsed_total = _extract_questions_from_html(main_html, real_questions, topic, subject)
            if new_questions:
                new_saved = _save_questions_to_db(new_questions, username, user_name)
                if new_saved:
                    logger.info(f"AI 生成的 {new_saved} 道新题目已保存到题库")
            if parsed_total == 0:
                # 真失败：页面里根本没解析出题目数据
                question_extract_warning = "题目未能从生成结果中解析出来，本次没有写入题库，可下载页面查看或重新生成"
                logger.warning("AI 生成 %s：页面解析到 0 题", gen_type)
            elif new_saved == 0:
                # 正常：题目全部复用现有题库（章节练习的既定策略），不是异常
                db_note = f"本页 {parsed_total} 题全部复用现有题库，无需重复入库"
                logger.info("AI 生成 %s：%d 题均来自题库复用，无新增入库", gen_type, parsed_total)
        except Exception as e:
            question_extract_warning = f"题目入库失败：{e}"
            logger.warning(f"保存 AI 题目到题库失败（不影响结果）: {e}")

    # ── SVG + 图片配图增强（仅交互/自定义类型需要，简单资源跳过） ──
    if enable_media and gen_type in ("interactive", "custom"):
        try:
            from backend.api.image_gen_service import plan_and_generate_media
            html_dir = get_account_html_dir(username)
            enhanced_html = await plan_and_generate_media(
                html_content=main_html,
                topic=topic or custom_prompt or "",
                subject=subject,
                resource_type=gen_type,
                api_key=api_key,
                html_dir=html_dir,
            )
            if enhanced_html and len(enhanced_html) > len(main_html):
                logger.info(f"配图增强完成: {len(enhanced_html) - len(main_html)} chars 新增")
                main_html = enhanced_html
                if not multi_files:
                    html_content = enhanced_html
        except ImportError:
            logger.debug("image_gen_service 中未找到 plan_and_generate_media")
        except Exception as e:
            logger.warning(f"配图增强失败（不影响主结果）: {e}")

    # 生成建议文件名
    title = _extract_html_title(main_html)
    type_labels = {"animation": "动画讲解", "quiz": "互动答题", "practice": "练习题", "custom": "自定义", "interactive": "实验交互"}
    type_label = type_labels.get(gen_type, "HTML资源")
    if title:
        suggested_name = f"{_sanitize_filename(title)}_{type_label}.html"
    elif topic:
        # 知识点可能是"、"连接的多个：文件名只取第一个，避免又长又串
        from backend.question_select import split_tags as _split_tags
        _first_topic = (_split_tags(topic) or [topic])[0]
        suggested_name = f"{_sanitize_filename(_first_topic)}_{type_label}.html"
    else:
        suggested_name = f"AI生成_{type_label}_{int(time.time())}.html"

    result = {
        "html_content": html_content,
        "suggested_name": suggested_name,
        "type_label": type_label,
    }
    if new_saved:
        result["db_saved"] = new_saved
    if question_extract_warning:
        result["db_warning"] = question_extract_warning
    if db_note:
        result["db_note"] = db_note

    return result


def _extract_questions_from_html(html_content: str,
                                  existing_questions: list[dict],
                                  topic: str, subject: str) -> tuple[list[dict], int]:
    """从生成的 HTML 中提取 AI 新增的题目（排除已有题库题目）
    
    通过解析 HTML 中的 JavaScript 题目数据（QUESTION_BANK / questions 数组）
    与已有的题库题目对比，找出 AI 新生成的题目。

    返回 (AI 新增题目, 页面解析到的题目总数)。章节练习优先复用题库真题，
    「新增 0 题」往往是正常的（全部来自题库），只有「解析 0 题」才是真失败。
    """
    # 跳过 animation 和 custom 类型
    if not html_content or "<!DOCTYPE" not in html_content:
        return [], 0

    # 构建已有题目的指纹集合（用于去重）
    existing_fingerprints = set()
    for q in existing_questions:
        text = q.get("question_text", "")[:50]
        ans = q.get("correct_answer", "")
        existing_fingerprints.add(f"{text}|{ans}")

    new_questions = []
    parsed_total = 0

    # 尝试匹配 quiz 格式: const QUESTION_BANK = [...] 或 const questions = [...]
    # 配平与解析统一走 backend.ai_json —— 旧手写循环在 `for i in range(...)` 里改 i
    # 想跳过字符串（Python 中无效），且严格 json.loads 遇不上「键不带引号」的 JS 字面量，
    # 于是页面明明有 15 题却被报成「解析到 0 题」，题目永远进不了题库。
    from backend.ai_json import balanced_slice, parse_js_array_loose

    qb_match = re.search(
        r'(?:const|let|var)\s+(?:QUESTION_BANK|questions)\s*=\s*(\[)',
        html_content,
    )
    if qb_match:
        try:
            raw = balanced_slice(html_content[qb_match.start(1):], "[", "]")
            parsed = parse_js_array_loose(raw)
            if not isinstance(parsed, list):
                logger.warning("解析 HTML 题目数组失败（宽松解析仍不通过）")
                return new_questions, parsed_total
            parsed_total = len(parsed)
            for item in parsed:
                qtext = item.get("question", item.get("text", ""))[:50]
                qans = str(item.get("answer", item.get("correctAnswer", "")))
                fingerprint = f"{qtext}|{qans}"
                if fingerprint not in existing_fingerprints and len(qtext) > 5:
                    # 转换为 question_bank 格式
                    opts = item.get("options", {})
                    # 如果是数组格式（练习题的 options），转为 dict
                    if isinstance(opts, list):
                        opt_dict = {}
                        for o in opts:
                            if isinstance(o, dict):
                                k = o.get("value", "")
                                v = o.get("text", "")
                                if k and v:
                                    opt_dict[k] = v
                        opts = opt_dict
                    new_q = {
                        "type": "single",
                        "question_text": item.get("question", item.get("text", "")),
                        "options": opts,
                        "correct_answer": str(item.get("answer", item.get("correctAnswer", ""))),
                        "explanation": item.get("explanation", ""),
                        "knowledge_points": topic,
                        "subject": subject,
                        "difficulty": "medium",
                        "svg_content": item.get("svg_code", item.get("svg_content", "")),
                    }
                    # 处理 principle 字段作为知识点
                    if "principle" in item:
                        new_q["knowledge_points"] = item["principle"]
                    new_questions.append(new_q)
        except Exception as e:
            logger.warning(f"解析 HTML 题目数据失败: {e}")

    return new_questions, parsed_total


def _register_own_html(username: str) -> bool:
    """把本账号 html 目录里未入库的文件登记为「仅本人可见」的私有资源。

    与 curriculum_router 的候选登记共用同一实现；生成/保存后立刻调用，
    否则「我的资源」(扫盘)看得见、知识点绑定候选(读库)看不见。
    函数内 import 避免模块间循环依赖。
    """
    try:
        from backend.api.curriculum_router import _register_personal_resources
        _register_personal_resources(username, "html")
        return True
    except Exception as e:
        logger.warning("登记生成资源失败(不影响文件已保存): %s", e)
        return False


@router.post("/ai-save")
async def ai_save_html(request: Request):
    """保存 AI 生成的 HTML 到用户目录"""
    user = get_current_user(request)
    username = user["username"]

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可以保存资源")

    body = await request.json()
    html_content = body.get("html_content", "").strip()
    filename = body.get("filename", "").strip()

    if not html_content:
        raise HTTPException(status_code=400, detail="HTML 内容不能为空")
    if not filename:
        raise HTTPException(status_code=400, detail="文件名不能为空")
    if not filename.lower().endswith(".html"):
        filename += ".html"

    # 清理文件名
    filename = _sanitize_filename(filename)
    if not filename.lower().endswith(".html"):
        filename += ".html"

    # 目标目录
    html_dir = get_account_html_dir(username)
    os.makedirs(html_dir, exist_ok=True)

    target_path = os.path.join(html_dir, filename)

    # 处理重名
    if os.path.exists(target_path):
        name, ext = os.path.splitext(filename)
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        filename = f"{name}_{timestamp}{ext}"
        target_path = os.path.join(html_dir, filename)

    from backend import ai_json

    html_content, n_fix = ai_json.repair_js_literal_control_chars(html_content)
    if n_fix:
        logger.warning("[ai-save] %s 还原了 %d 处字面量里的裸换行", filename, n_fix)

    try:
        with open(target_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        logger.info(f"AI 生成 HTML 已保存: {target_path}")
    except Exception as e:
        logger.error(f"保存 HTML 失败: {e}")
        raise HTTPException(status_code=500, detail=f"保存失败: {str(e)}")

    # 刷新教师同步
    ensure_teacher_html_files(username)

    from backend.config import STORAGE_DIR
    rel_path = os.path.relpath(target_path, str(STORAGE_DIR)).replace("\\", "/")

    return {
        "message": f"✅ HTML 资源已保存为 {filename}",
        "file_name": filename,
        "file_path": rel_path,
        "url_path": rel_path,
        "is_subdir": False,
        "registered": _register_own_html(username),
    }


# ═══════════════════════════════════════════════
# 多文件结构解析 + 子目录保存（适用于复杂交互资源）
# ═══════════════════════════════════════════════

def _parse_multi_file_output(ai_output: str) -> dict[str, str]:
    """解析 AI 输出的多文件格式，返回 {相对路径: 文件内容} 字典

    格式示例：
    === FILE: index.html ===
    <!DOCTYPE html>...
    === FILE: css/style.css ===
    ...

    Returns:
        { "index.html": "...", "css/style.css": "...", "js/app.js": "..." }
    """
    files: dict[str, str] = {}
    if not ai_output:
        return files

    # 匹配 === FILE: 路径 === 块
    pattern = r'=== FILE:\s*([^\n=]+?)\s*==='
    matches = list(re.finditer(pattern, ai_output))
    if not matches:
        # 没有多文件标记，当作单文件处理
        return {}

    for i, match in enumerate(matches):
        file_path = match.group(1).strip()
        # 文件内容从当前标记末尾到下一个标记开始（或字符串末尾）
        content_start = match.end()
        if i + 1 < len(matches):
            content_end = matches[i + 1].start()
        else:
            content_end = len(ai_output)
        content = ai_output[content_start:content_end].strip()

        # 清理可能残留的 markdown 代码块标记
        if content.startswith("```"):
            first_nl = content.find("\n")
            if first_nl != -1:
                content = content[first_nl + 1:]
        if content.endswith("```"):
            content = content[:-3].strip()
        elif content.endswith("```\n"):
            content = content[:-4].strip()

        # 模板转义被吃掉时模型会照抄裸换行, 整块脚本报废、页面卡在「加载中」
        if content and file_path.lower().endswith((".html", ".htm", ".js")):
            from backend import ai_json

            if file_path.lower().endswith(".js"):
                content, n_fix = ai_json.repair_js_text(content)
            else:
                content, n_fix = ai_json.repair_js_literal_control_chars(content)
            if n_fix:
                logger.warning("[多文件] %s 还原了 %d 处字面量里的裸换行", file_path, n_fix)

        if content:
            files[file_path] = content

    return files


def _save_resource_subdir(
    files: dict[str, str],
    base_dir: str,
    dir_name: str,
) -> tuple[str, str]:
    """将多文件结构保存到 HTML 目录

    结构：
      base_dir/
        res_name.html       ← 主入口，直接放在 HTML 目录，资源列表可见
        res_name/            ← 同名子目录，存放 CSS/JS/图片等配套文件
          css/style.css
          js/app.js
          data/config.json
          media/img_xxx.png

    Args:
        files: {相对路径: 文件内容} 字典
        base_dir: HTML 目录（如 /d/SmartKBS/youufis/html）
        dir_name: 目录/文件名前缀（如 "冒泡排序_实验交互"）

    Returns:
        (main_entry_abs_path, main_entry_rel_path)
    """
    os.makedirs(base_dir, exist_ok=True)

    safe_name = _sanitize_filename(dir_name)

    # 确定主 .html 文件名（处理重名）
    main_html = f"{safe_name}.html"
    main_path = os.path.join(base_dir, main_html)
    counter = 1
    while os.path.exists(main_path):
        main_html = f"{safe_name}_{counter}.html"
        main_path = os.path.join(base_dir, main_html)
        counter += 1

    # 配套子目录（与 .html 同名，不含扩展名）
    assets_dir_name = os.path.splitext(main_html)[0]
    assets_dir = os.path.join(base_dir, assets_dir_name)
    os.makedirs(assets_dir, exist_ok=True)

    # 分离主入口和配套文件
    main_content = ""
    saved_asset_count = 0
    for rel_path, content in files.items():
        clean_path = rel_path.replace("\\", "/")
        # 安全校验
        if ".." in clean_path.split("/"):
            logger.warning(f"跳过含路径穿越的条目: {rel_path}")
            continue

        if clean_path in ("index.html", "index.htm"):
            main_content = content
        else:
            # 配套文件 → 保存到 assets_dir
            target_path = os.path.normpath(os.path.join(assets_dir, clean_path))
            if not target_path.startswith(os.path.normpath(assets_dir)):
                logger.warning(f"跳过越界路径: {rel_path}")
                continue
            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            with open(target_path, "w", encoding="utf-8") as f:
                f.write(content)
            saved_asset_count += 1

    # 如果没有 index.html，将第一个文件当作主入口
    if not main_content:
        first_key = next(iter(files.keys()), "")
        if first_key:
            main_content = files[first_key]
            # 如果第一个文件是配套文件，已写入 assets_dir，需复制到主文件
            if first_key not in ("index.html", "index.htm"):
                with open(main_path, "w", encoding="utf-8") as f:
                    f.write(main_content)
                saved_asset_count -= 1  # 已在 assets_dir 写了一份

    # ── 路径重写：将 index.html 中的相对引用改为带 assets_dir 前缀 ──
    if main_content and saved_asset_count > 0:
        # 只重写非绝对路径引用，添加 assets_dir_name/ 前缀
        # 处理 href="xxx" / src="xxx" / src='xxx' — 排除已含 / 前缀的绝对路径
        main_content = re.sub(
            r'(href="|src=")([^"\'/][^"]*")',
            lambda m: f'{m.group(1)}{assets_dir_name}/{m.group(2)}'
            if not m.group(2).startswith(("http://", "https://", "data:", "#", "mailto:"))
            else m.group(0),
            main_content,
        )
        main_content = re.sub(
            r"(src=')([^'/][^']*')",
            lambda m: f"{m.group(1)}{assets_dir_name}/{m.group(2)}",
            main_content,
        )
        # 处理 CSS url(xxx) / url("xxx")
        main_content = re.sub(
            r'(url\()([^"\')\s][^)\s]*\))',
            lambda m: f'{m.group(1)}{assets_dir_name}/{m.group(2)}',
            main_content,
        )
        main_content = re.sub(
            r'(url\(")([^"]+)("\))',
            lambda m: f'{m.group(1)}{assets_dir_name}/{m.group(2)}{m.group(3)}',
            main_content,
        )
        # 处理 import 语句
        main_content = re.sub(
            r'(import\s+["\'])([^"\']+)(["\'])',
            lambda m: f'{m.group(1)}{assets_dir_name}/{m.group(2)}{m.group(3)}'
            if not m.group(2).startswith(("/", "http", ".")) else m.group(0),
            main_content,
        )

    # 写主入口
    if main_content:
        with open(main_path, "w", encoding="utf-8") as f:
            f.write(main_content)

    logger.info(
        f"多文件资源已保存: {main_html} + {assets_dir_name}/ "
        f"({saved_asset_count} 个配套文件)"
    )

    from backend.config import STORAGE_DIR as _STORAGE_DIR
    rel_path = os.path.relpath(main_path, str(_STORAGE_DIR)).replace("\\", "/")

    return main_path, rel_path


@router.post("/ai-save-multi")
async def ai_save_multi_html(request: Request):
    """保存 AI 生成的多文件 HTML 资源到子目录

    从 AI 输出的多文件格式中解析出各个文件，保存到子目录。
    """
    user = get_current_user(request)
    username = user["username"]

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足")

    body = await request.json()
    ai_output = body.get("ai_output", "").strip()
    dir_name = body.get("dir_name", "").strip()
    single_html = body.get("html_content", "").strip()

    if not ai_output and not single_html:
        raise HTTPException(status_code=400, detail="请提供 AI 输出内容")

    html_dir = get_account_html_dir(username)

    if ai_output:
        # 尝试解析多文件格式
        files = _parse_multi_file_output(ai_output)
        if files:
            # 有多文件结构，保存到子目录
            if not dir_name:
                # 从文件名或 index.html 标题推断
                if "index.html" in files:
                    title_match = re.search(r'<title[^>]*>(.*?)</title>', files["index.html"], re.DOTALL)
                    if title_match:
                        dir_name = _sanitize_filename(title_match.group(1).strip())
                    else:
                        dir_name = f"AI资源_{int(time.time())}"
                else:
                    dir_name = f"AI资源_{int(time.time())}"

            main_path, rel_path = _save_resource_subdir(files, html_dir, dir_name)
            main_basename = os.path.basename(main_path)
            assets_dir_name = os.path.splitext(main_basename)[0]

            file_count = len(files)
            registered = _register_own_html(username)
            return {
                "message": f"✅ 多文件资源已保存：{main_basename} + {assets_dir_name}/ 目录 ({file_count} 个文件)",
                "is_subdir": True,
                "dir_name": assets_dir_name,
                "main_entry": main_basename,
                "url_path": rel_path,
                "file_count": file_count,
                "registered": registered,
            }

    # 没有多文件结构，回退到单文件保存
    if not single_html:
        from backend.ai_json import extract_html, looks_like_html

        # 整段 AI 输出直接当 HTML 存下来，会把客套话/说明文字也写进 .html，
        # 页面打开就是半截内容 —— 先剥壳并校验，不合格就明确报错
        candidate = extract_html(ai_output)
        if not looks_like_html(candidate):
            raise HTTPException(status_code=400, detail="AI 输出里没找到完整的 HTML 页面（缺少 <!DOCTYPE html>），请重新生成后再保存")
        single_html = candidate

    # 沿用现有的 ai-save 逻辑
    from backend.config import STORAGE_DIR as _STORAGE_DIR
    filename = f"{_sanitize_filename(dir_name or 'AI资源')}.html"
    filename = filename if filename.lower().endswith(".html") else filename + ".html"
    target_path = os.path.join(html_dir, filename)

    if os.path.exists(target_path):
        name, ext = os.path.splitext(filename)
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        filename = f"{name}_{timestamp}{ext}"
        target_path = os.path.join(html_dir, filename)

    with open(target_path, "w", encoding="utf-8") as f:
        f.write(single_html)

    ensure_teacher_html_files(username)
    rel_path = os.path.relpath(target_path, str(_STORAGE_DIR)).replace("\\", "/")

    return {
        "message": f"✅ HTML 资源已保存为 {filename}",
        "file_name": filename,
        "file_path": rel_path,
        "url_path": rel_path,
        "is_subdir": False,
    }


# ═══════════════════════════════════════════════
# 异步 AI 生成（适用于复杂耗时的资源生成）
# ═══════════════════════════════════════════════

def _save_single_html(html_dir: str, dir_name: str, html_text: str,
                      username: str) -> tuple[str, dict[str, Any]]:
    """单文件资源落盘：重名自动加时间戳，返回 (相对路径, 前端要用的 saved_info)。"""
    from backend.config import STORAGE_DIR as _STORAGE_DIR

    # 目录可能还不存在（新账号 / 账号目录被清理过）。不建的话，
    # 一次几十秒的模型调用会白烧在最后一步的 FileNotFoundError 上。
    os.makedirs(html_dir, exist_ok=True)
    filename = f"{_sanitize_filename(dir_name)}.html"
    target_path = os.path.join(html_dir, filename)
    if os.path.exists(target_path):
        name, ext = os.path.splitext(filename)
        filename = f"{name}_{time.strftime('%Y%m%d_%H%M%S')}{ext}"
        target_path = os.path.join(html_dir, filename)
    with open(target_path, "w", encoding="utf-8") as f:
        f.write(html_text)
    ensure_teacher_html_files(username)
    rel_path = os.path.relpath(target_path, str(_STORAGE_DIR)).replace("\\", "/")
    return rel_path, {
        "is_subdir": False,
        "file_name": filename,
        "url_path": rel_path,
        "registered": _register_own_html(username),
    }


async def _generate_three_html(*, username: str, api_key: str, topic: str, subject: str,
                               grade: str, custom_prompt: str, theme: str, recipe: str,
                               timeout: float) -> dict[str, Any]:
    """生成 3D 互动资源：提示词只要场景描述，整页由 three_skeleton 拼装。

    两档模式自动降级：先让模型写 three.js 代码（表达力强），体检不过再用同一主题
    要求它只交 JSON 场景描述（骨架内置解释器执行）。当场报错重试比存下一个白屏页面
    便宜得多 —— 3D 页面坏掉时学生不会报告，老师也看不出来。
    """
    from backend import ai_json  # noqa: F401  (与 2D 路径同一套产物留档口径)
    from backend.ai_budget import budget
    from backend.api.ai_service import call_ai_sync_with_timeout
    from backend.prompts import three_generator

    rag_context = ""
    try:
        from backend.rag import retrieve_knowledge
        rag_context = retrieve_knowledge(topic or custom_prompt, username)
    except Exception as e:
        logger.warning(f"[3D] RAG 检索失败: {e}")

    problems: list[str] = []
    for mode in ("code", "json"):
        prompt = three_generator.build_three_prompt(
            topic=topic, subject=subject, grade=grade, custom_prompt=custom_prompt,
            recipe=recipe, rag_context=rag_context, mode=mode,
        )
        ai_result = await call_ai_sync_with_timeout(prompt, api_key, timeout=timeout,
                                                    max_tokens=budget("resource_three_html"),
                                                    kb_query=(topic or "3D")[:60])
        if not ai_result or len(ai_result.strip()) < 50:
            problems.append(f"{mode} 模式：AI 返回内容为空")
            continue
        ok, html, why = three_generator.three_page_from_output(ai_result, theme=theme, recipe=recipe)
        if ok:
            if mode != "code":
                logger.info("[3D] code 模式未过体检，已用 JSON 场景描述模式产出")
            return {"html": html, "mode": mode, "warnings": [w for w in why if w]}
        problems.append(f"{mode} 模式：" + "；".join(why[:3]))
        logger.warning("[3D] %s 模式体检未过: %s", mode, why)
        ai_json.dump_failed_raw(f"three-{mode}", ai_result or "")

    return {"error": "3D 场景生成失败：" + " / ".join(problems) + "（可换个说法或改用实验交互的 2D 模式）"}


@router.post("/ai-generate-async")
async def ai_generate_async(request: Request):
    """异步启动 AI 生成 HTML 资源，立即返回 task_id

    前端通过轮询 /api/resources/ai-task/{task_id} 获取生成进度和结果。
    """
    user = get_current_user(request)
    username = user["username"]
    user_name = user.get("name", "")

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足")

    body = await request.json()
    gen_type = body.get("type", "interactive")
    topic = body.get("topic", "").strip()
    subject = body.get("subject", "").strip()
    grade = body.get("grade", "").strip()
    custom_prompt = body.get("custom_prompt", "").strip()
    theme = body.get("theme", "").strip()
    experiment_params = body.get("experiment_params", {})
    enable_media = body.get("enable_media", True)
    # 呈现方式：canvas2d（默认，沿用整页生成）/ three（3D 互动，走骨架拼装）
    render_mode = (body.get("render_mode") or "canvas2d").strip()
    scene_recipe = (body.get("scene_recipe") or "free").strip()
    question_count = _resolve_question_count(gen_type, body)

    if not topic and not custom_prompt:
        raise HTTPException(status_code=400, detail="请输入主题或自定义需求")

    # 处理实验参数（与同步路径一致）
    if experiment_params and isinstance(experiment_params, dict):
        extra = "\n【用户指定的实验参数】\n"
        for k, v in experiment_params.items():
            extra += f"- {k}: {v}\n"
        custom_prompt = (custom_prompt or "") + extra

    # 获取 API Key
    from backend.api.chat_router import get_api_keys
    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置")

    # 构建异步任务
    from backend.ai_task_manager import task_manager as _task_manager

    async def _do_generate_inner() -> dict:
        """实际生成逻辑（在超时保护内执行）"""
        try:
            # ── 阶段1: 构建 Prompt 并调用 AI ──
            logger.info(f"[异步] 开始 AI 生成 HTML, 类型={gen_type}, 主题={topic}")

            # RAG 检索
            rag_context = ""
            try:
                from backend.rag import retrieve_knowledge
                rag_context = retrieve_knowledge(topic, username)
            except Exception as e:
                logger.warning(f"[异步] RAG 检索失败: {e}")

            # ── 异步任务用更长的超时（后台不阻塞 HTTP）──
            ASYNC_AI_TIMEOUT = 600  # 10 分钟，复杂资源可能需要更长时间

            # ── 3D 互动资源：模型只填场景，整页由骨架拼装 ──
            if render_mode == "three":
                got = await _generate_three_html(
                    username=username, api_key=api_key, topic=topic, subject=subject,
                    grade=grade, custom_prompt=custom_prompt, theme=theme,
                    recipe=scene_recipe, timeout=ASYNC_AI_TIMEOUT,
                )
                if got.get("error"):
                    return {"error": got["error"]}
                html_three = got["html"]
                html_dir = get_account_html_dir(username)
                title3 = _extract_html_title(html_three) or topic or "3D 互动资源"
                rel_path, saved_info = _save_single_html(
                    html_dir, f"{_sanitize_filename(title3)}_实验交互", html_three, username)
                if resource_kind.valid_kind("interactive"):
                    resource_kind.mark_file(rel_path, "interactive", "rule", username)
                # 呈现方式单独写。以前它是跟着 mark_file 一起写的，而 mark_file 走的是
                # 内容类型的优先级通道（manual > rule）：老师先前手工标过类型的文件，
                # 整条写入被挡掉，结果这个 3D 资源在报表里根本不存在 —— 不是标错，是静默漏计。
                resource_kind.mark_render(rel_path, "three", "rule", username)
                logger.info(f"[3D] 生成完成（{got.get('mode')} 模式）: {saved_info.get('file_name')}")
                out = {"saved": saved_info, "render": "three", "scene_mode": got.get("mode", "code"),
                       "question_count": 0, "bank_used": 0, "db_saved": 0}
                if got.get("warnings"):
                    out["warnings"] = got["warnings"]
                return out

            # 题库优先：异步生成路径以前**根本不查题库**（只有已无人调用的 /ai-preview 查），
            # 于是同一个知识点重复生成十次、每次都是全新的题，题库既没参与也没沉淀。
            real_questions = _page_real_questions(gen_type, topic, subject, question_count)
            prompt = build_html_prompt(
                prompt_type=gen_type,
                topic=topic,
                rag_context=rag_context,
                subject=subject,
                grade=grade,
                custom_prompt=custom_prompt,
                theme=theme,
                real_questions=real_questions,
            )
            if gen_type in ("quiz", "practice"):
                from backend.prompts.question_schema import JSON_QUOTES_RULE, QUESTION_DATA_CONTRACT
                prompt += ("\n\n## 题目数据字段口径（与题库入库校验一致）\n"
                           + QUESTION_DATA_CONTRACT + "\n\n" + JSON_QUOTES_RULE)
            prompt += _question_count_instruction(gen_type, question_count, len(real_questions))

            from backend.api.ai_service import call_ai_sync_with_timeout
            from backend import ai_json

            ai_result = await call_ai_sync_with_timeout(prompt, api_key, timeout=ASYNC_AI_TIMEOUT, kb_query=theme)
            if not ai_result or len(ai_result.strip()) < 50:
                return {"error": "AI 返回内容为空或过短"}

            # 统一剥壳：原来的正则要求 ```html 之后紧跟 <!DOCTYPE，
            # 模型先说一句「好的，我来生成」就会漏剥，把客套话写进课件
            html_cleaned = ai_json.extract_html(ai_result)

            # ── 阶段2: 解析多文件结构 ──
            files = _parse_multi_file_output(ai_result)

            # 落盘前体检：残缺页面存下来后学生点开只有半截，比当场报错难查得多
            if files:
                probe = files.get("index.html") or next(iter(files.values()), "")
                if not ai_json.looks_like_html(probe):
                    raw = ai_json.dump_failed_raw("async-multi", ai_result or "")
                    logger.warning(f"[异步] 多文件产物里没有可用的 HTML 主入口（原文留档 {raw or '失败'}）")
                    return {"error": "AI 生成的内容不完整：没找到可用的 HTML 主入口，请重试"}
            else:
                ok, why = ai_json.html_is_complete(html_cleaned)
                if not ok:
                    raw = ai_json.dump_failed_raw("async-single", ai_result or "")
                    logger.warning(f"[异步] 单文件产物不合格: {why}（原文留档 {raw or '失败'}）")
                    return {"error": f"AI 生成的内容不可用：{why}，请重试"}
            main_html = (files.get("index.html") or next(iter(files.values()), "")) if files else html_cleaned

            html_dir = get_account_html_dir(username)
            # 确定目录名（多知识点用"、"连接时只取第一个，避免目录名又长又串）
            title = _extract_html_title(html_cleaned)
            if not title and topic:
                from backend.question_select import split_tags as _split_tags
                title = (_split_tags(topic) or [topic])[0]
            type_labels = {
                "animation": "动画讲解", "quiz": "互动答题",
                "practice": "练习题", "custom": "自定义", "interactive": "实验交互",
            }
            dir_name = f"{_sanitize_filename(title)}_{type_labels.get(gen_type, '资源')}"

            saved_info = {}
            if files:
                # 多文件 → 主 .html + 同名目录
                main_path, rel_path = _save_resource_subdir(files, html_dir, dir_name)
                main_basename = os.path.basename(main_path)
                assets_dir = os.path.splitext(main_basename)[0]
                saved_info = {
                    "is_subdir": True,
                    "dir_name": assets_dir,
                    "main_entry": main_basename,
                    "url_path": rel_path,
                    "file_count": len(files),
                    "registered": _register_own_html(username),
                }
            else:
                # 单文件
                rel_path, saved_info = _save_single_html(html_dir, dir_name, html_cleaned, username)

            # 落盘即定类：这条链路知道 gen_type，直接写标注，之后改名也不掉标。
            # 只有 practice 要改名 —— 生成器的「练习题」页不留成绩，和知识点的课程练习不是一回事。
            _sub_kind = {"practice": "chapter_practice"}.get(gen_type, gen_type)
            if resource_kind.valid_kind(_sub_kind):
                resource_kind.mark_file(rel_path, _sub_kind, "rule", username)

            # ── 阶段3: 配图增强（如果启用）──
            media_count = 0
            if enable_media:
                try:
                    from backend.api.image_gen_service import plan_and_generate_media
                    # 如果是子目录，将增强后的内容写回 index.html
                    enhanced = await plan_and_generate_media(
                        html_content=html_cleaned,
                        topic=topic,
                        subject=subject,
                        resource_type=gen_type,
                        api_key=api_key,
                        html_dir=html_dir,
                    )
                    if enhanced and len(enhanced) > len(html_cleaned):
                        if files and saved_info.get("is_subdir"):
                            # 配图增强写入主 .html 文件
                            main_html_path = os.path.join(html_dir, saved_info["main_entry"])
                            if os.path.exists(main_html_path):
                                with open(main_html_path, "w", encoding="utf-8") as f:
                                    f.write(enhanced)
                        elif not saved_info.get("is_subdir"):
                            fpath = os.path.join(html_dir, saved_info.get("file_name", ""))
                            if os.path.exists(fpath):
                                with open(fpath, "w", encoding="utf-8") as f:
                                    f.write(enhanced)
                except Exception as e:
                    logger.warning(f"[异步] 配图增强失败: {e}")

            # 新题回收入库：AI 为补齐题量新出的题写进题库（校验/查重/连边同一道关口），
            # 下次再生成同一主题时它们就成了"题库真题"，不再重复烧钱
            db_saved = 0
            db_note = ""
            if gen_type in ("quiz", "practice"):
                try:
                    new_questions, parsed_total = _extract_questions_from_html(
                        main_html, real_questions, topic, subject)
                    if new_questions:
                        db_saved = _save_questions_to_db(new_questions, username, user_name)
                    if parsed_total and not db_saved:
                        db_note = f"本页 {parsed_total} 题全部复用现有题库"
                except Exception as e:
                    db_note = "题目入库失败（不影响页面）"
                    logger.warning(f"[异步] 保存 AI 题目到题库失败: {e}")

            logger.info(f"[异步] 生成完成: {saved_info} 题库命中={len(real_questions)} "
                        f"新题入库={db_saved}")
            out = {"saved": saved_info, "question_count": question_count,
                   "bank_used": len(real_questions), "db_saved": db_saved}
            if db_note:
                out["db_note"] = db_note
            return out

        except Exception as e:
            logger.error(f"[异步] 生成失败: {e}")
            return {"error": str(e)}

    async def _generate_task() -> dict:
        """后台生成任务（带整体超时保护）"""
        OVERALL_TASK_TIMEOUT = 900  # 15 分钟
        try:
            return await asyncio.wait_for(
                _do_generate_inner(),
                timeout=OVERALL_TASK_TIMEOUT,
            )
        except asyncio.TimeoutError:
            logger.error(f"[异步] 生成任务整体超时（{OVERALL_TASK_TIMEOUT}s）")
            return {"error": f"生成任务超时（超过 {OVERALL_TASK_TIMEOUT//60} 分钟），请简化描述后重试"}

    _kind_tag = "3D" if render_mode == "three" else gen_type
    task_id = await _task_manager.create_task(
        description=f"AI 生成 {_kind_tag} 资源: {topic or custom_prompt[:30]}",
        coro_factory=_generate_task,
        dedupe_key=f"resources:ai-html:{username}:{gen_type}:{render_mode}:{(topic or custom_prompt)[:40]}",
        reuse_completed=False,
    )

    return {
        "task_id": task_id,
        "message": "生成任务已启动",
        "poll_url": f"/api/resources/ai-task/{task_id}",
    }


@router.get("/ai-task/{task_id}")
async def get_ai_task_status(task_id: str, request: Request):
    """获取异步 AI 生成任务的状态和结果（T3: 必须登录且只能读自己/管理员可读的任务）"""
    user = get_current_user(request)
    from backend.ai_task_manager import task_manager as _task_manager
    task = _task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")

    owner = getattr(task, "owner", "") or ""
    if owner and user.get("role", 2) != 0 and owner != user["username"]:
        raise HTTPException(status_code=403, detail="无权查看该任务")

    result = task.to_dict()
    result.pop("owner", None)
    # 如果已完成且有 saved_info，格式化输出
    if task.status.value == "completed" and task.result:
        result["data"] = task.result

    return result
