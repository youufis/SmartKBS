"""

文件服务 API 路由

文件上传 + 静态文件服务

"""

import os

import hashlib

import uuid

import shutil

import json

from datetime import datetime

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, UploadFile, File, Query
from starlette.concurrency import run_in_threadpool

from fastapi.responses import FileResponse, HTMLResponse

from backend.api.auth_guard import unauthorized

from backend.api.dependencies import get_current_user

from backend.utils import path_within

from backend.auth import is_admin

from backend.config import BASE_DIR, STORAGE_DIR, TEMP_UPLOAD_ROOT, CHAT_ASSET_ROOT, MEDIA_ROOT

from backend.api.config_router import get_config_value

from backend.config import ROOT_DIR, STU_DIR

from backend.api.sharing_router import is_file_bound_to_course, is_file_shared_with_user
from backend.image_orientation import prepare_image_bytes

def _lesson_running_grants_file(owner: str, res_type: str, rel_paths: list[str], username: str) -> bool:
    """授课中的课堂清单引用的文件，对学生放行（学生点清单条目直达资源）。

    背景：教师把自己名下“仅教师可见”的课件放进课堂清单，学生点条目会 403；
    清单既然是教师主动发给本班的，授课中应视为授权。
    """
    try:
        from backend.database import execute_query_one, execute_query_dict
        from backend.permission_service import check_activity_visibility
        rid = None
        for p in rel_paths:
            if not p:
                continue
            cand = p if p.startswith(owner + "/") else (owner + "/" + p)
            row = execute_query_one(
                "SELECT id FROM shared_resources WHERE owner_username=? AND resource_type=? AND file_path=?",
                (owner, res_type, cand))
            if row:
                rid = int(row["id"])
                break
        if rid is None:
            return False
        linked = execute_query_dict(
            "SELECT list_id FROM lesson_list_items WHERE resource_type=? AND resource_id=?",
            (res_type, str(rid)))
        if not linked:
            return False
        list_ids = {str(x["list_id"]) for x in linked}
        stu = execute_query_one("SELECT grade, class FROM users WHERE username=?", (username,))
        g = str(stu["grade"] or "") if stu else ""
        c = str(stu["class"] or "") if stu else ""
        for L in execute_query_dict(
                "SELECT * FROM lesson_lists WHERE (status='active' AND live_status='running') "
                "OR status='closed'"):
            if L["id"] not in list_ids:
                continue
            if check_activity_visibility(
                    username, g, c, L["creator_username"], L["target_scope"],
                    L["target_grade"], L["target_class"], L["target_users"]):
                return True
    except Exception as e:
        logger.warning(f"[files] 课堂清单放行判定失败: {e}")
    return False

from backend import shared_assets

from backend.database import execute_insert_update

from backend.logger import logger

router = APIRouter()

# 任何角色都不得通过文件接口读取运行时代码/依赖目录(内含 system_config.json 等敏感配置)

_DENY_TOP_DIRS = {

    ".venv", "venv", "node_modules", ".git", ".vscode", ".codex",

    "backend", "frontend", "Temp", "__pycache__", "dist",

}

# 顶层打开即在主站源执行脚本的"文档类"扩展名：downloads 下只许下载，不许 inline 渲染

# （H2/M2 只挡了 .html/.htm；.svg 在 DOWNLOAD_ALLOWED_EXTENSIONS 里，

#   教师传一个带 onload 的 svg，管理员/学生点"下载"即在其会话里执行脚本）

_DOWNLOAD_ATTACHMENT_EXTS = (

    ".html", ".htm", ".xhtml", ".svg", ".svgz", ".xml", ".mht", ".mhtml",

)

# 允许匿名访问的公开文档(必须位于项目根目录)

_PUBLIC_ROOT_FILES = {"USER_MANUAL.md", "README.md", "README.en.md"}

TEMP_UPLOAD_DIR = TEMP_UPLOAD_ROOT

TEMP_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# 已入档附件：长期保留，与历史记录同寿命

CHAT_ASSET_DIR = CHAT_ASSET_ROOT

CHAT_ASSET_DIR.mkdir(parents=True, exist_ok=True)

def _user_chat_asset_dir(username: str) -> Path:

    d = CHAT_ASSET_DIR / str(username or "_")

    d.mkdir(parents=True, exist_ok=True)

    return d

def _dir_bytes(d: Path) -> int:

    total = 0

    for root, _dirs, files in os.walk(d):

        for fn in files:

            try:

                total += os.path.getsize(os.path.join(root, fn))

            except OSError:

                pass

    return total

def _image_exts() -> set[str]:

    from backend.config_lists import as_str_list

    default = ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.webp']

    return set(as_str_list(get_config_value("IMAGE_EXTENSIONS", default), default))

def _get_allowed_extensions() -> set[str]:

    """获取允许的文件扩展名集合（运行时读取，支持热更新）"""

    from backend.config_lists import as_str_list

    img = as_str_list(

        get_config_value("IMAGE_EXTENSIONS", ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.webp']),

        ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.webp'],

    )

    doc = as_str_list(

        get_config_value("DOCUMENT_EXTENSIONS",

                         ['.txt', '.md', '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',

                          '.csv', '.json', '.html', '.htm']),

        ['.txt', '.md', '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',

         '.csv', '.json', '.html', '.htm'],

    )

    return set(img + doc)

# ── 自动清理旧临时文件（每 24 小时检查一次，删除超过 24 小时的） ──

_last_temp_cleanup: float = 0

_TEMP_CLEANUP_INTERVAL = 86400  # 24 小时

_TEMP_MAX_AGE = 86400  # 24 小时

def _auto_cleanup_temp():

    """自动清理过期临时文件"""

    global _last_temp_cleanup

    import time

    now = time.time()

    if now - _last_temp_cleanup < _TEMP_CLEANUP_INTERVAL:

        return

    _last_temp_cleanup = now

    if not TEMP_UPLOAD_DIR.exists():

        return

    cutoff = now - _TEMP_MAX_AGE

    for user_dir in TEMP_UPLOAD_DIR.iterdir():

        if not user_dir.is_dir():

            continue

        for f in user_dir.iterdir():

            if f.is_file() and f.stat().st_mtime < cutoff:

                f.unlink()

        # 删除空目录

        if user_dir.exists() and not list(user_dir.iterdir()):

            user_dir.rmdir()

@router.post("/upload-temp")

async def upload_temp_file(request: Request, file: UploadFile = File(...)):

    """上传临时文件，返回服务器端路径（相同内容只保存一份）"""

    _auto_cleanup_temp()

    user = get_current_user(request)

    username = user["username"]

    filename = file.filename or "unknown"

    _, ext = os.path.splitext(filename.lower())

    if ext not in _get_allowed_extensions():

        raise HTTPException(status_code=400, detail=f"不支持的文件类型: {ext}")

    user_dir = TEMP_UPLOAD_DIR / username

    user_dir.mkdir(parents=True, exist_ok=True)

    try:

        is_image = ext in _image_exts()
        max_size = 10 * 1024 * 1024

        if is_image:

            max_size = int(get_config_value("MAX_IMAGE_SIZE_MB", 5) or 5) * 1024 * 1024
            # 手机原图可能 6~12MB，先收进来再转正/缩放，最终仍按 max_size 入库
            raw_limit = max(20 * 1024 * 1024, max_size)

        else:

            raw_limit = max_size

        # M6: 先按声明大小拒绝超限文件, 不全量读入内存

        if file.size is not None and file.size > raw_limit:

            raise HTTPException(status_code=400, detail="文件超过大小限制")

        content = await file.read(raw_limit + 1)

        if len(content) > raw_limit:

            raise HTTPException(status_code=400, detail="文件超过大小限制")

        if is_image:

            try:

                content, _changed = await run_in_threadpool(
                    prepare_image_bytes, content,
                    max_bytes=max_size, max_edge=3000, label=filename)

            except ValueError as exc:

                raise HTTPException(status_code=400, detail=str(exc))

            if len(content) > max_size:

                raise HTTPException(status_code=400, detail="图片处理后仍超过大小限制")

        # 计算内容哈希，相同内容的文件只保存一份

        import hashlib

        file_hash = hashlib.sha256(content).hexdigest()

        save_path = user_dir / f"{file_hash}{ext}"

        if not save_path.exists():

            with open(save_path, "wb") as f:

                f.write(content)

        return {"path": str(save_path), "filename": filename, "size": len(content)}

    except HTTPException:

        raise

    except Exception as e:

        logger.error(f"文件上传失败: {e}")

        raise HTTPException(status_code=500, detail=f"文件上传失败: {str(e)}")

@router.post("/promote")

async def promote_chat_assets(request: Request):

    """把已发送的附件从 temp_uploads 转入长期目录。

    temp_uploads 只服务"选了但还没发"的草稿（24h 清理）；一旦发送成功，

    文件必须搬进 chat_assets，否则第二天历史里的图就全成死链。

    """

    user = get_current_user(request)

    username = user["username"]

    body = await request.json()

    items = body.get("items") or []

    if not isinstance(items, list) or not items:

        return {"attachments": []}

    temp_root = os.path.realpath(str(TEMP_UPLOAD_DIR / username))

    asset_dir = _user_chat_asset_dir(username)

    quota_mb = int(get_config_value("CHAT_ASSET_QUOTA_MB", 1024) or 1024)

    used = _dir_bytes(asset_dir)

    month = datetime.now().strftime("%Y-%m")

    img_exts = _image_exts()

    out: list[dict] = []

    for it in items[:20]:

        if not isinstance(it, dict):

            continue                       # 脏请求直接跳过，别让 500 冒出来

        raw = str(it.get("path") or "")

        name = str(it.get("name") or os.path.basename(raw) or "附件")[:120]

        src = os.path.realpath(raw)

        if not path_within(temp_root, src) or not os.path.isfile(src):

            out.append({"name": name, "f": "", "error": "文件已失效"})

            continue

        size = os.path.getsize(src)

        if quota_mb > 0 and used + size > quota_mb * 1024 * 1024:

            raise HTTPException(status_code=413,

                                detail=f"附件空间已满（每人上限 {quota_mb} MB），删除一些旧对话后可继续")

        dest_dir = asset_dir / month

        dest_dir.mkdir(parents=True, exist_ok=True)

        dest = dest_dir / os.path.basename(src)

        deduped = dest.exists()

        if deduped:

            try:

                os.unlink(src)          # 同内容已入档：去重，只留一份

            except OSError:

                pass

        else:

            try:

                os.replace(src, dest)

            except OSError:

                shutil.copy2(src, dest)

                try:

                    os.unlink(src)

                except OSError:

                    pass

        if not deduped:

            used += size                # 去重命中时不占新空间，别把配额算虚

        ext = os.path.splitext(dest.name)[1].lower()

        out.append({

            "name": name,

            "f": f"{month}/{dest.name}",

            "path": str(dest),

            "size": size,

            "kind": "image" if ext in img_exts else "file",

        })

    logger.info("附件入档: user=%s n=%s used=%sKB", username, len(out), used // 1024)

    return {"attachments": out}

@router.get("/chat-asset")

async def get_chat_asset(request: Request, f: str = Query(...), dl: int = 0):

    """读取已入档附件：只允许访问本人目录，路径必须落在目录内"""

    user = get_current_user(request)

    base = os.path.realpath(str(_user_chat_asset_dir(user["username"])))

    target = os.path.realpath(os.path.join(base, f))

    if not path_within(base, target) or not os.path.isfile(target):

        raise HTTPException(status_code=404, detail="附件不存在或已过期")

    return FileResponse(

        target,

        filename=os.path.basename(target) if dl else None,

        content_disposition_type="attachment" if dl else "inline",

    )

@router.delete("/cleanup-temp")

async def cleanup_temp_files(request: Request, all: bool = False):

    """清理临时文件

    - 管理员传 all=true 清理所有用户的临时文件

    - 普通用户只能清理自己的

    """

    user = get_current_user(request)

    username = user["username"]

    if all:

        if not is_admin(username):

            raise HTTPException(status_code=403, detail="权限不足：仅管理员可清理所有缓存")

        if TEMP_UPLOAD_DIR.exists():

            shutil.rmtree(TEMP_UPLOAD_DIR)

            TEMP_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

        return {"message": "所有临时文件已清理"}

    else:

        user_dir = TEMP_UPLOAD_DIR / username

        if user_dir.exists():

            shutil.rmtree(user_dir)

        return {"message": "已清理"}

def _parse_file_owner_and_type(rel_path: str):

    """从相对路径解析文件的所有者和资源类型"""

    parts = rel_path.split("/")

    if len(parts) >= 3:

        if parts[0] == STU_DIR:

            return parts[1], parts[2]  # stu/s110005/html/... → (s110005, html)

        elif parts[0] == ROOT_DIR:

            return parts[0], parts[1]  # root/html/... → (root, html)

        else:

            return parts[0], parts[1]  # youufis/html/... → (youufis, html)

    return None, None

# ── 题库配图缩略图 ──────────────────────────────────────────────
# 列表里只有 60×30 的格子，却加载 1024×1024 的原图（实测单张 1.4MB）。
# 首次请求时生成小图落盘缓存，后续直接发缓存；宽度走白名单，避免变成
# 任意尺寸的图片处理器。
_THUMB_WIDTHS = (120, 160, 240, 320, 480, 640)
# 放在 question_media/ 下（该目录整体被 .gitignore 忽略）；.thumbs 不是数字目录，
# sweep_orphan_dirs 不会把它当孤儿题图目录回收
_THUMB_CACHE_DIR = MEDIA_ROOT / ".thumbs"
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")


def _thumb_cache_path(rel_path: str, src: Path, width: int) -> Path:
    st = src.stat()
    key = hashlib.sha1(
        f"{rel_path}|{st.st_mtime_ns}|{st.st_size}|{width}".encode("utf-8")
    ).hexdigest()[:24]
    return _THUMB_CACHE_DIR / f"{key}_{width}.jpg"


def _thumb_for(src: Path, rel_path: str, width: int) -> Path | None:
    """生成/复用缩略图；失败返回 None，调用方回落到原图。"""
    try:
        dest = _thumb_cache_path(rel_path, src, width)
    except OSError:
        return None
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    tmp = None
    try:
        from PIL import Image, ImageOps
        _THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((width, width), Image.LANCZOS)
            if im.mode in ("RGBA", "LA", "P"):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            # 并发请求同一张图时不能共用同一个临时文件，否则会互相覆盖/替换失败
            tmp = dest.with_name(f"{dest.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
            im.save(tmp, "JPEG", quality=82, optimize=True, progressive=True)
        os.replace(tmp, dest)
        return dest
    except Exception as exc:
        logger.warning(f"[files] 生成缩略图失败({rel_path} w={width}): {exc}")
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return None


@router.get("/{path:path}")

async def serve_static_file(path: str, request: Request):

    """静态文件服务（需登录，按用户角色隔离）

    

    URL 示例: /api/files/root/html/some/file.html

    

    访问权限规则：

    - 管理员 (role=0): 可访问所有目录

    - 教师 (role=1): 可访问 root/（共享资源）和自己目录下的资源

    - 学生 (role=2): 仅可访问 stu/自己学号/ 下的资源 + 共享给该学生的资源

    - 未登录: 仅可访问 USER_MANUAL.md 等公开文件

    

    共享覆盖：管理员共享给所有人的资源、教师共享给对应年级/班级的资源也可访问。

    """

    base_dir_abs = os.path.realpath(str(STORAGE_DIR))   # 用户数据根（root/、stu/、question_media/…）

    doc_dir_abs = os.path.realpath(str(BASE_DIR))       # 随包文档根（README 等）

    # T8: 用 realpath + 路径段比较判边界(旧写法 startswith 会把兄弟目录当成前缀放行)

    requested_path = os.path.realpath(os.path.join(base_dir_abs, path))

    # 随包文档（README/USER_MANUAL）不在用户数据目录里：只对白名单文件名、且确实位于

    # 代码目录根部时放行，其余越界请求一律拒绝（与改动前的安全口径一致）

    if not path_within(base_dir_abs, requested_path) or not os.path.exists(requested_path):

        alt_path = os.path.realpath(os.path.join(doc_dir_abs, path))

        if (os.path.basename(alt_path) in _PUBLIC_ROOT_FILES

                and os.path.dirname(alt_path) == doc_dir_abs

                and path_within(doc_dir_abs, alt_path)

                and os.path.exists(alt_path)):

            return FileResponse(alt_path)

    if not path_within(base_dir_abs, requested_path):

        raise HTTPException(status_code=403, detail="无权访问该文件")

    

    if not os.path.exists(requested_path):

        raise HTTPException(status_code=404, detail="文件不存在")

    

    # ── 用户隔离检查 ──

    user = request.state.user  # 由中间件注入

    basename = os.path.basename(requested_path)

    

    # T7: 公开文件必须确实位于（用户数据）根目录, 不再按"任意目录同名文件"放行

    if basename in _PUBLIC_ROOT_FILES and os.path.dirname(requested_path) == base_dir_abs:

        return FileResponse(requested_path)

    # T7: 试题配图也要登录(旧实现只要 URL 含 /question_media/ 即匿名放行,

    #     凭 uuid 文件名即可批量拖走全部教学配图)

    if user is None:

        raise unauthorized(message="需要登录才能访问资源文件")

    

    username = user.get("username", "")

    role = user.get("role", 2)  # 默认学生

    rel_path = os.path.relpath(requested_path, base_dir_abs).replace("\\", "/")

    path_parts = rel_path.split("/")

    if path_parts and path_parts[0] in _DENY_TOP_DIRS:

        raise HTTPException(status_code=403, detail="无权访问该位置")

    

    # 标记是否允许访问

    # 试题配图(question_media)本就随考题下发给学生: 收口为"登录即可读", 但不再匿名可枚举

    allowed = path_parts[0] == "question_media"

    

    # 管理员：除上面 deny 列表(运行时代码/依赖目录)外均可

    if role == 0:

        allowed = True

    

    # 教师：可访问 root/（共享）和自己名下的资源

    elif role == 1:

        # 原来的 backend/data 放行分支指向一个不存在的目录, 反而成了口子, 已移除

        if path_parts[0] == ROOT_DIR or path_parts[0] == username:

            allowed = True

    

    # 学生：仅可访问 stu/自己学号/ 下的资源

    elif role == 2:

        if len(path_parts) >= 3 and path_parts[0] == STU_DIR and path_parts[1] == username:

            allowed = True

    

    # ── 共享覆盖检查：如果普通检查未通过，检查是否为共享资源 ──

    if not allowed:

        owner, dir_type = _parse_file_owner_and_type(rel_path)

        resource_type_map = {"html": "html", "downloads": "download"}

        if owner and dir_type in resource_type_map:

            res_type = resource_type_map[dir_type]

            # 构建相对于所有者目录的文件路径

            if dir_type in ("html", "downloads"):

                idx = rel_path.index(dir_type)

                file_rel = rel_path[idx + len(dir_type) + 1:]  # 去掉 "html/" 或 "downloads/"

            else:

                file_rel = ""

            # 同时尝试两种路径格式：

            # 1. 截短后的相对路径（来自资源管理页 tree node.key）

            # 2. 完整 rel_path（来自资源中心页 f.url_path）

            if is_file_shared_with_user(file_rel, res_type, owner, username):

                allowed = True

            elif is_file_shared_with_user(rel_path, res_type, owner, username):

                allowed = True

            # 学生：授课中的课堂清单引用的文件放行（清单即授权）
            elif role == 2 and _lesson_running_grants_file(owner, res_type, [file_rel, rel_path], username):

                allowed = True

            # 教师：同事绑到课程知识点上的资源，课程面板里人人可见，就该人人打得开

            elif role == 1 and (

                is_file_bound_to_course(file_rel, res_type, owner)

                or is_file_bound_to_course(rel_path, res_type, owner)

            ):

                allowed = True

    

        # 依赖文件跟随：共享页面自己引用的 ruffle.js / *.wasm / *.swf / 图片等素材

        # 在 shared_resources 里没有独立记录，若不放行，学生打开互动课件就会白屏(403)

        if not allowed and owner:

            allowed = shared_assets.is_asset_of_shared_page(rel_path, owner, username)

        # 已绑定页面的依赖素材：同上，教师侧放开，否则同事打开是白屏

        if not allowed and owner and role == 1:

            allowed = shared_assets.is_asset_of_bound_page(rel_path, owner)

    

    if not allowed:

        raise HTTPException(

            status_code=403,

            detail="无权访问该资源（该文件本身未共享，也不是已共享页面引用的依赖文件）",

        )

    

    # ── 学生访问 HTML/下载文件时记录查看日志 ──

    if role == 2 and (path_parts[-1].endswith('.html') or path_parts[-1].endswith('.htm') or "downloads" in path_parts):

        try:

            _log_resource_access(rel_path, username, role, path_parts, request)

        except Exception as log_err:

            # 不阻断访问, 但要留下线索(旧实现静默 pass, 统计缺失时无从排查)

            logger.warning(f"记录资源查看日志失败: {log_err}")

    

    # 题库配图：列表缩略图（?w=160）走缓存，避免 60×30 的格子下载 1.4MB 原图
    thumb_w = request.query_params.get("w")
    if (thumb_w and rel_path.startswith("question_media/")
            and requested_path.lower().endswith(_IMAGE_EXTS)):
        try:
            width = int(thumb_w)
        except (TypeError, ValueError):
            width = 0
        if width in _THUMB_WIDTHS:
            # 首次生成要解码/缩放图片，放线程池，别阻塞事件循环
            thumb = await run_in_threadpool(_thumb_for, Path(requested_path), rel_path, width)
            if thumb is not None:
                return FileResponse(
                    str(thumb),
                    media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=31536000, immutable"},
                )

    # 白板图片按内容哈希命名，永不变化：给一年强缓存，学生只下一次。

    if rel_path.startswith(("question_media/whiteboard_assets/", "question_media/explore_canvas_assets/")):

        return FileResponse(

            requested_path,

            headers={"Cache-Control": "public, max-age=31536000, immutable"},

        )

    # H2/M2: downloads 里的可执行文档一律附件下发 —— 顶层 inline 打开就在主站源跑脚本,

    # 上传的恶意 .svg/.html 被管理员/教师/学生直接打开时即成存储型 XSS

    # （课件预览走 html 目录，那条路是另一套口径，见下面的 HTML 分支）

    if "/downloads/" in rel_path and rel_path.lower().endswith(_DOWNLOAD_ATTACHMENT_EXTS):

        return FileResponse(

            requested_path,

            filename=os.path.basename(requested_path),

            content_disposition_type="attachment",

            # 双保险：万一有客户端/代理无视 Content-Disposition，也不许把内容"猜"成 HTML/SVG 执行

            headers={"X-Content-Type-Options": "nosniff"},

        )

    # 课件：html 目录的 HTML 一律 inline 返回 —— 课件本身就要跑脚本，这是功能

    # ⚠ 这里**不做**鉴权代理、也不注入令牌：课件靠同源 Cookie 调 API；

    #   前端 iframe 带 allow-same-origin（否则课件 API 全 401），因此它只防跨站、

    #   不防课件自身 —— 教师写的 HTML 被顶层直接打开时等同同源脚本。真隔离需另立项。

    if requested_path.lower().endswith((".html", ".htm")):


        try:

            html_text = Path(requested_path).read_text(encoding="utf-8", errors="replace")

            # no-store: 旧 FileResponse 带 Last-Modified 无 cache-control，浏览器启发式缓存

            # 会让 iframe 一直用修复前的旧 HTML（桥注入不生效）



            html_text = _localize_html(html_text)
            try:
                trk = _lesson_tracker_config(requested_path, rel_path, user, request)
                if trk:
                    html_text = _inject_lesson_tracker(html_text, trk)
            except Exception as trk_err:
                logger.warning(f"[lesson-tracker] 注入失败: {trk_err}", exc_info=True)
            return HTMLResponse(html_text, headers={"Cache-Control": "no-store"})

        except OSError:

            return FileResponse(requested_path)

    # 题库配图文件名是 uuid，内容不会再变；一天内复用本地缓存，少一次往返
    if rel_path.startswith("question_media/") and requested_path.lower().endswith(_IMAGE_EXTS):
        return FileResponse(requested_path, headers={"Cache-Control": "private, max-age=86400"})

    return FileResponse(requested_path)

def _localize_html(html: str) -> str:

    """课件外部依赖本地化：校园网无外网时阻断式字体/CDN 会挂起致白屏。

    字体 link 移除（CSS 已有系统字体回退）；KaTeX/Chart.js 改指内置本地副本。"""

    import re as _re

    html = _re.sub(r"<link[^>]*(fonts\.googleapis\.com|fonts\.gstatic\.com)[^>]*>", "", html, flags=_re.I)

    html = _re.sub(r"@import\s+url\(\s*['\"]?https://(fonts\.googleapis|fonts\.gstatic)[^)]*\)\s*;?", "", html, flags=_re.I)

    html = _re.sub(r"url\(\s*['\"]?https://(fonts\.googleapis|fonts\.gstatic)[^)]*\)", "none", html, flags=_re.I)

    html = _re.sub(r"https://cdn\.jsdelivr\.net/npm/katex@[\d.]+/dist/", "/katex/", html)

    html = _re.sub(r"https://cdn\.jsdelivr\.net/npm/chart\.js(@[\d.]+)?(/dist/chart\.umd\.js)?",

                   "/vendor/chart.umd.js", html)

    # three.js：内置的是 scripts/vendor_three.mjs 打的自打包全局包。

    # 规则单独放 three_generator.localize_three_refs，避免「哪种写法算引了 three」有两套判断。

    from backend.prompts.three_generator import localize_three_refs

    html = localize_three_refs(html)

    return html


# ── 课堂清单 HTML 学习追踪 ─────────────────────────────────────────────
# 只对「从课堂清单打开、且资源确实是该条目」的 HTML 注入；普通资源浏览不受影响。

LESSON_TRACKER_TEMPLATE = r"""
(function(){
  if (window.__smartkbLessonTracker) return;
  window.__smartkbLessonTracker = 1;
  var CFG = __CFG__;
  var box = null;
  var done = false;
  var st = {active: 0, scroll: 0, media: 0, hasMedia: false, interactions: 0, last: Date.now(), lastSend: 0};
  var cp = {required: !!CFG.checkpointRequired, loaded: false, loading: false, show: false,
            questions: [], idx: 0, answers: [], passed: false, score: null, result: null, error: ''};
  var resumeBtn = null;
  var trackerPos = null;
  var dragState = null;
  var token = '';
  try {
    var qs = new URLSearchParams(location.search || '');
    token = qs.get('token') || '';
  } catch(e) {}
  if (!token) { try { token = localStorage.getItem('smartkb_token') || ''; } catch(e) {} }

  var katexLoading = null;
  function ensureKatex(){
    if (window.katex) return Promise.resolve(true);
    if (katexLoading) return katexLoading;
    katexLoading = new Promise(function(resolve){
      try {
        if (!document.getElementById('smartkb-katex-css')) {
          var lk = document.createElement('link');
          lk.id = 'smartkb-katex-css'; lk.rel = 'stylesheet'; lk.href = '/katex/katex.min.css';
          document.head.appendChild(lk);
        }
        var sc = document.createElement('script');
        sc.src = '/katex/katex.min.js';
        sc.onload = function(){ resolve(!!window.katex); };
        sc.onerror = function(){ resolve(false); };
        document.head.appendChild(sc);
      } catch(e) { resolve(false); }
    });
    return katexLoading;
  }
  function escapeHtml(x){
    return String(x == null ? '' : x).replace(/[&<>"']/g, function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }
  function safeUrl(u){
    var v = String(u || '').trim();
    if (!v) return '';
    if (/^javascript:/i.test(v)) return '';
    if (/^(https?:|data:image\/|blob:|\/)/i.test(v)) return v;
    return '';
  }
  function withToken(u){
    if (!token || !/^\/api\//.test(u) || /[?&]token=/.test(u)) return u;
    return u + (u.indexOf('?') >= 0 ? '&' : '?') + 'token=' + encodeURIComponent(token);
  }
  function renderRich(text){
    var s = String(text == null ? '' : text);
    var tokens = [];
    // Markdown 图片：![说明](url)
    s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, function(_, alt, url){
      var src = safeUrl(withToken(url));
      if (!src) return _;
      var idx = tokens.length;
      tokens.push('<img class="llq-img" alt="' + escapeHtml(alt) + '" src="' + escapeHtml(src) + '">');
      return '\u0001' + idx + '\u0001';
    });
    // 公式：$$...$$ / \[...\] / \(...\) / $...$
    s = s.replace(/(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+?\$)/g, function(m){
      var idx = tokens.length;
      var display = m.slice(0,2) === '$$' || m.slice(0,2) === '\\[';
      var body = m;
      if (m.slice(0,2) === '$$') body = m.slice(2,-2);
      else if (m.slice(0,2) === '\\[') body = m.slice(2,-2);
      else if (m.slice(0,2) === '\\(') body = m.slice(2,-2);
      else if (m.charAt(0) === '$') body = m.slice(1,-1);
      var html;
      try {
        html = window.katex ? window.katex.renderToString(body, {throwOnError:false, displayMode:display}) : escapeHtml(m);
      } catch(e) { html = escapeHtml(m); }
      tokens.push(html);
      return '\u0001' + idx + '\u0001';
    });
    s = escapeHtml(s).replace(/\n/g, '<br>');
    s = s.replace(/\u0001(\d+)\u0001/g, function(_, i){ return tokens[Number(i)] || ''; });
    return s;
  }

  function q(sel){ try { return document.querySelector(sel); } catch(e){ return null; } }
  function pctWindow(){
    var doc = document.scrollingElement || document.documentElement || document.body;
    var sh = Math.max(doc.scrollHeight || 0, document.body ? document.body.scrollHeight : 0);
    var vh = window.innerHeight || doc.clientHeight || 1;
    var top = window.pageYOffset || doc.scrollTop || 0;
    if (sh <= vh + 24) return 100;
    return Math.min(100, Math.max(0, (top + vh) / sh * 100));
  }
  function pctEl(el){
    try {
      var max = el.scrollHeight - el.clientHeight;
      if (max <= 24) return 0;
      return Math.min(100, Math.max(0, el.scrollTop / max * 100));
    } catch(e){ return 0; }
  }
  function updateScroll(){
    var p = 0, scrollable = false;
    try {
      var se = document.scrollingElement || document.documentElement;
      var htmlCS = window.getComputedStyle(document.documentElement);
      var bodyCS = document.body ? window.getComputedStyle(document.body) : {overflowY:'visible'};
      var htmlScrollable = (se.scrollHeight > window.innerHeight + 24)
        && !/(hidden|clip)/.test(htmlCS.overflowY || '')
        && !/(hidden|clip)/.test(bodyCS.overflowY || '');
      if (htmlScrollable) { p = Math.max(p, pctWindow()); scrollable = true; }
      var els = document.querySelectorAll('main,article,section,div');
      var n = 0;
      for (var i=0; i<els.length && n<900; i++) {
        var el = els[i];
        if (el.scrollHeight > el.clientHeight + 80 && el.clientHeight > 120) {
          var cs = window.getComputedStyle(el);
          if (/(auto|scroll|overlay)/.test(cs.overflowY || '')) {
            p = Math.max(p, pctEl(el)); scrollable = true; n++;
          }
        }
      }
    } catch(e) {}
    // 幻灯片/全屏交互页没有可滚动容器：视为已“看完全部”，用有效时长+媒体/交互兜底
    if (!scrollable) p = 100;
    st.scroll = Math.max(st.scroll, p);
  }
  function scanMedia(){
    try {
      var ms = document.querySelectorAll('video,audio');
      for (var i=0; i<ms.length; i++) {
        var m = ms[i];
        st.hasMedia = true;
        if (isFinite(m.duration) && m.duration > 0) {
          st.media = Math.max(st.media, Math.min(100, (m.currentTime || 0) / m.duration * 100));
        }
        if (!m.__smartkbBound) {
          m.__smartkbBound = 1;
          var upd = function(){
            try {
              if (isFinite(this.duration) && this.duration > 0) {
                st.media = Math.max(st.media, Math.min(100, (this.currentTime || 0) / this.duration * 100));
                st.hasMedia = true;
              }
            } catch(e) {}
          };
          m.addEventListener('timeupdate', upd);
          m.addEventListener('ended', upd);
        }
      }
    } catch(e) {}
  }
  function shownPct(){
    var need = Math.max(1, CFG.minSeconds || 1);
    var read = Math.min(100, st.active / need * 100, (st.scroll || 0) / Math.max(1, CFG.minScrollPct || 80) * 100);
    return Math.round(st.hasMedia ? Math.max(st.media, read) : read);
  }
  function readingMet(){
    var need = Math.max(1, CFG.minSeconds || 1);
    var read = st.active >= need && (st.scroll || 0) >= (CFG.minScrollPct || 80);
    var media = st.hasMedia && st.media >= (CFG.mediaPct || 80);
    return read || media;
  }
  function apiUrl(suffix){
    return '/api/lesson-lists/item/' + CFG.itemId + suffix + (token ? '?token=' + encodeURIComponent(token) : '');
  }
  function showResume(){
    if (!resumeBtn) return;
    if (box) {
      box.style.display = 'none';
      var h = box.parentElement;
      try { if (h && h.matches(':popover-open')) h.hidePopover(); } catch(e) {}
    }
    resumeBtn.style.display = 'block';
    try { if (resumeBtn.showPopover) resumeBtn.showPopover(); } catch(e) {}
  }
  function hideResume(){
    if (!resumeBtn) return;
    try { if (resumeBtn.hidePopover) resumeBtn.hidePopover(); } catch(e) {}
    resumeBtn.style.display = 'none';
    if (box) {
      box.style.display = 'block';
      var h = box.parentElement;
      try { if (h && h.tagName === 'DIALOG' && !h.open && !h.matches(':popover-open')) h.showPopover(); } catch(e) {}
    }
  }
  function openQuizModal(){
    cp.show = true;
    hideResume();
    var host = box && box.parentElement;
    if (host && host.tagName === 'DIALOG') {
      try {
        try { if (host.matches(':popover-open')) host.hidePopover(); } catch(e0) {}
        if (host.open) host.close();
        host.classList.add('llq-modal');
        host.showModal();
      } catch(e) {
        try { host.show(); } catch(e2) {}
      }
    }
  }
  function closeQuiz(){
    cp.show = false;
    var host = box && box.parentElement;
    if (host && host.tagName === 'DIALOG') {
      try { host.close(); } catch(e) {}
      render();
      try { host.showPopover(); } catch(e) { try { host.show(); } catch(e2) {} }
    } else {
      render();
    }
    if (!cp.passed && !(cp.result && cp.result.completed)) showResume();
  }
  function loadCheckpoint(open){
    if (!cp.required) return;
    if (open) { cp.result = null; cp.idx = 0; cp.error = ''; }
    cp.loading = true; cp.error = ''; if (open) openQuizModal(); render();
    fetch(apiUrl('/checkpoint'), {credentials:'include'})
      .then(function(r){ return r.ok ? r.json() : null; })
      .then(function(j){
        cp.loading = false;
        if (!j) { cp.error = '检测题加载失败'; render(); return; }
        cp.questions = j.questions || [];
        cp.answers = new Array(cp.questions.length).fill(-1);
        cp.idx = 0;
        cp.passed = !!j.passed; cp.score = j.score == null ? null : j.score;
        if (!cp.questions.length) cp.error = j.error || '检测题尚未生成';
        render();
      }).catch(function(){ cp.loading = false; cp.error = '检测题加载失败'; render(); });
  }
  function saveCurrentAnswer(){
    var sel = box.querySelector('input[name="cpq' + cp.idx + '"]:checked');
    if (sel) cp.answers[cp.idx] = Number(sel.value);
  }
  function submitCheck(){
    saveCurrentAnswer();
    var answers = cp.answers.slice(0, cp.questions.length);
    if (answers.some(function(a){ return a == null || a < 0; })) { cp.error = '还有题目未作答'; render(); return; }
    cp.error = '';
    fetch(apiUrl('/checkpoint-submit'), {
      method:'POST', credentials:'include', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({answers: answers})
    }).then(function(r){ return r.ok ? r.json() : null; }).then(function(j){
      if (!j) { cp.error = '提交失败，请重试'; render(); return; }
      cp.result = j; cp.score = j.score; cp.passed = !!j.passed;
      if (j.completed) {
        done = true; hideResume();
        try { new BroadcastChannel('smartkb-lesson').postMessage({type:'progress', listId: CFG.listId, itemId: CFG.itemId}); } catch(e) {}
      }
      render();
    }).catch(function(){ cp.error = '提交失败，请重试'; render(); });
  }
  function renderQuiz(){
    var gatePass = CFG.checkpointGate === 'pass';
    var total = (cp.questions || []).length;
    var idx = Math.min(Math.max(0, cp.idx), Math.max(0, total - 1));
    var pill = cp.result
      ? ('已完成' + (cp.result.rating ? ' · ' + cp.result.rating : ''))
      : ((total ? '第 ' + (idx + 1) + ' / ' + total + ' 题 · ' : '') +
         (gatePass ? '通过 ' + (CFG.passScore || 80) + ' 分' : '提交即计入完成'));
    var h = '<div class="llq-head"><div><div class="llq-eyebrow">LESSON CHECK</div>' +
      '<div class="llq-title">课堂检测</div></div>' +
      '<div class="llq-pill">' + pill + '</div></div>';
    if (total) {
      h += '<div class="llq-progress"><div class="llq-bar" style="width:' + Math.round((idx + 1) * 100 / total) + '%"></div></div>';
    }
    if (cp.loading) {
      h += '<div style="opacity:.75;padding:12px 0">正在加载题目…</div>';
    } else if (cp.error && !cp.questions.length) {
      h += '<div style="color:#fca5a5;line-height:1.7;padding:8px 0">' + escapeHtml(cp.error) + '</div>';
    } else if (cp.result) {
      var r = cp.result;
      var head = r.passed ? '检测通过'
        : (r.gate === 'pass' ? '检测未通过，可重试' : '已提交，已计入完成');
      var rating = r.rating ? ' · ' + r.rating : '';
      h += '<div class="llq-result" style="margin-top:0"><div style="font-weight:750;font-size:16px">' +
           (r.passed ? '✅ ' : (r.gate === 'pass' ? '❌ ' : '✅ ')) + head + rating +
           '<span style="float:right;color:#9ec1ff">' + r.score + ' / 100</span></div>';
      if (r.rating === '合格') h += '<div class="llq-explain" style="color:#fbbf24;margin-top:6px">建议回看原文后再试一次。</div>';
      h += '<details class="llq-review"><summary>查看逐题解析</summary>';
      (r.results || []).forEach(function(x, i){
        h += '<div class="llq-explain" style="margin-top:8px"><b style="color:' +
             (x.correct ? '#86efac' : '#fca5a5') + '">第' + (i+1) + '题 ' +
             (x.correct ? '正确' : '错误') + '</b>' +
             (x.explain ? ' · ' + renderRich(x.explain) : '') + '</div>';
      });
      h += '</details></div>';
      h += '<div class="llq-actions">';
      if (!r.passed && !r.completed) h += '<button class="llq-btn llq-primary" data-act="retry-check">重新作答</button>';
      else h += '<button class="llq-btn llq-primary" data-act="close-check">' + (r.passed ? '完成' : '知道了') + '</button>';
      h += '<button class="llq-btn llq-ghost" data-act="close-check">收起</button></div>';
    } else {
      var q = cp.questions[idx] || {};
      h += '<div class="llq-q"><div class="llq-qtop"><div class="llq-num">' + (idx + 1) + '</div>' +
           '<div class="llq-stem">' + renderRich(q.q || '题目加载失败') + '</div></div>';
      if (q.image) {
        var im = safeUrl(withToken(q.image));
        if (im) h += '<img class="llq-img" alt="题目配图" src="' + escapeHtml(im) + '">';
      }
      (q.options || []).forEach(function(op, oi){
        var letter = String.fromCharCode(65 + oi);
        var checked = cp.answers[idx] === oi ? ' checked' : '';
        h += '<label class="llq-opt"><input type="radio" name="cpq' + idx + '" value="' + oi + '"' + checked + '>' +
             '<span class="llq-letter">' + letter + '</span><span class="llq-text">' + renderRich(op) + '</span></label>';
      });
      h += '</div>';
      if (cp.error) h += '<div style="color:#fca5a5;font-size:12px;margin:2px 2px 8px">' + escapeHtml(cp.error) + '</div>';
      h += '<div class="llq-actions">';
      if (idx > 0) h += '<button class="llq-btn llq-ghost" data-act="prev-q">上一题</button>';
      if (idx < total - 1) h += '<button class="llq-btn llq-primary" data-act="next-q">下一题</button>';
      else h += '<button class="llq-btn llq-primary" data-act="submit-check">提交检测</button>';
      h += '<button class="llq-btn llq-ghost" data-act="close-check">收起</button></div>';
    }
    if (!cp.questions.length && !cp.result) {
      h += '<div class="llq-actions"><button class="llq-btn llq-ghost" data-act="close-check">收起</button></div>';
    }
    box.innerHTML = h;
  }
  function render(){
    if (!box) return;
    var host = box.parentElement;
    if (host && host.tagName === 'DIALOG') {
      if (cp.show) {
        host.style.inset = '50% auto auto 50%';
        host.style.transform = 'translate(-50%,-50%)';
        host.style.width = 'min(560px, calc(100vw - 32px))';
        host.style.maxWidth = 'none';
        host.style.maxHeight = '85vh';
      } else {
        host.style.transform = 'none';
        host.style.width = '224px';
        host.style.maxWidth = '224px';
        host.style.maxHeight = '80vh';
        if (!dragState) {
          if (trackerPos) {
            host.style.inset = 'auto';
            host.style.left = trackerPos.left + 'px';
            host.style.top = trackerPos.top + 'px';
            host.style.right = 'auto';
            host.style.bottom = 'auto';
          } else {
            host.style.inset = 'auto';
            host.style.left = Math.max(4, window.innerWidth - 224 - 16) + 'px';
            host.style.top = 'auto';
            host.style.right = 'auto';
            host.style.bottom = '16px';
          }
        }
      }
    }
    if (host) host.classList.toggle('llq-modal', !!cp.show);
    box.className = cp.show ? 'llq-quiz' : 'llq-mini';
    box.style.maxWidth = cp.show ? '100%' : '224px';
    box.style.width = cp.show ? '100%' : '224px';
    box.style.maxHeight = cp.show ? '80vh' : 'none';
    box.style.overflowY = cp.show ? 'auto' : 'visible';
    if (host) host.style.pointerEvents = 'auto';
    box.style.pointerEvents = 'auto';
    if (cp.show) { renderQuiz(); return; }
    if (!done && cp.required && !cp.passed && readingMet() && !cp.autoOpened) {
      cp.autoOpened = true;
      setTimeout(function(){ loadCheckpoint(true); }, 0);
    }
    var rm = readingMet();
    var attention = !done && cp.required && !cp.passed && rm;
    var checkPassed = !done && cp.required && cp.passed;
    var p = done ? 100 : (attention ? 100 : shownPct());
    var notStarted = !done && !attention && st.active <= 0 && p <= 0;
    box.className = 'llq-mini' + (done ? ' llq-mini-done' : attention ? ' llq-mini-attn' : '');
    var title = done ? '已完成' : attention ? '阅读完成' : checkPassed ? '检测已通过' : (notStarted ? '等待开始' : '学习中');
    var sub = '';
    if (done) sub = '可关闭页面';
    else if (notStarted) sub = '保持前台并阅读';
    else if (attention) sub = '请完成课堂检测';
    else if (checkPassed) sub = '继续阅读至达标后自动完成';
    else if (st.active < (CFG.minSeconds || 0)) sub = '还需约 ' + Math.max(1, Math.ceil(((CFG.minSeconds || 0) - st.active) / 60)) + ' 分钟';
    else if ((st.scroll || 0) < (CFG.minScrollPct || 80) && p < 100) sub = '请继续阅读（已读 ' + Math.round(st.scroll || 0) + '%）';
    else if (st.hasMedia && st.media < (CFG.mediaPct || 80)) sub = '请继续播放（已听 ' + Math.round(st.media || 0) + '%）';
    else sub = '即将完成';
    var mins = Math.floor(st.active / 60), secs = Math.floor(st.active % 60);
    var clock = (mins < 10 ? '0' : '') + mins + ':' + (secs < 10 ? '0' : '') + secs;
    var icon = done
      ? '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>'
      : '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>';
    var btn = attention ? '<button class="llq-mini-btn" data-act="start-check">开始检测</button>' : '';
    box.innerHTML =
      '<div class="llq-mini-head"><div class="llq-mini-icon">' + icon + '</div>' +
      '<div class="llq-mini-title">' + title + '</div>' +
      '<div class="llq-mini-pct">' + p + '<span>%</span></div></div>' +
      '<div class="llq-mini-track"><div class="llq-mini-fill" style="width:' + p + '%"></div></div>' +
      '<div class="llq-mini-foot"><span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis">' + sub + '</span>' +
      '<span class="llq-mini-time">' + clock + '</span></div>' + btn;
  }
  function send(beacon){
    var body = JSON.stringify({
      active_seconds: Math.max(0, st.active - st.lastSend),
      scroll_pct: st.scroll,
      media_pct: st.media,
      has_media: st.hasMedia,
      interactions: st.interactions,
      visible: document.visibilityState === 'visible'
    });
    st.lastSend = st.active;
    var url = '/api/lesson-lists/item/' + CFG.itemId + '/heartbeat' + (token ? '?token=' + encodeURIComponent(token) : '');
    if (beacon && navigator.sendBeacon) {
      try { navigator.sendBeacon(url, new Blob([body], {type: 'application/json'})); return; } catch(e) {}
    }
    try {
      fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body:body, keepalive:true})
        .then(function(r){ return r.ok ? r.json() : null; })
        .then(function(j){
          if (!j) return;
          if (j.completed) {
            done = true; render();
            try { new BroadcastChannel('smartkb-lesson').postMessage({type:'progress', listId: CFG.listId, itemId: CFG.itemId}); } catch(e) {}
          }
        }).catch(function(){});
    } catch(e) {}
  }
  function mount(){
    // 用非模态 dialog 放进浏览器 top layer：普通 div 会被课件自己的 fixed/全屏区块挡住点击
    var host = document.createElement('dialog');
    host.id = 'smartkb-lesson-tracker-host';
    host.setAttribute('popover', 'manual');
    host.style.cssText = 'position:fixed;inset:auto 16px 16px auto;margin:0;padding:0;border:0;outline:none;background:transparent;max-width:420px;max-height:80vh;overflow:visible;pointer-events:none;';
    box = document.createElement('div');
    box.id = 'smartkb-lesson-tracker';
    box.style.cssText = 'min-width:210px;max-width:300px;padding:10px 12px;border-radius:12px;background:rgba(15,23,42,.92);color:#fff;font:13px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;box-shadow:0 8px 28px rgba(0,0,0,.28);pointer-events:none;';
    box.addEventListener('click', function(e){
      var t = e.target && e.target.closest ? e.target.closest('[data-act]') : null;
      if (!t) return;
      var act = t.getAttribute('data-act');
      if (act === 'start-check') loadCheckpoint(true);
      else if (act === 'submit-check') submitCheck();
      else if (act === 'next-q') {
        saveCurrentAnswer();
        if (cp.answers[cp.idx] == null || cp.answers[cp.idx] < 0) { cp.error = '请选择一个答案'; render(); return; }
        cp.error = ''; cp.idx = Math.min(cp.questions.length - 1, cp.idx + 1); render();
      } else if (act === 'prev-q') {
        saveCurrentAnswer(); cp.error = ''; cp.idx = Math.max(0, cp.idx - 1); render();
      } else if (act === 'retry-check') {
        cp.result = null; cp.error = ''; cp.passed = false; cp.idx = 0;
        cp.answers = new Array(cp.questions.length).fill(-1); render();
      } else if (act === 'close-check') { closeQuiz(); }
    });
    try {
      if (!document.getElementById('smartkb-lesson-tracker-style')) {
        var stEl = document.createElement('style');
        stEl.id = 'smartkb-lesson-tracker-style';
        stEl.textContent = [
          '#smartkb-lesson-tracker-host.llq-modal::backdrop{background:rgba(6,10,20,.55);backdrop-filter:blur(2px)}',
          '.llq-quiz{width:100%;color:#f8fafc;border:1px solid rgba(148,163,184,.18);border-radius:16px;background:linear-gradient(180deg,#111c31 0%,#0b1322 100%);box-shadow:0 24px 70px rgba(0,0,0,.55);padding:18px 18px 14px;}',
          '.llq-mini{width:224px;padding:9px 11px;border-radius:12px;color:#f8fafc;background:linear-gradient(145deg,rgba(17,28,49,.97),rgba(8,14,27,.97));border:1px solid rgba(96,165,250,.22);box-shadow:0 12px 30px rgba(2,6,23,.38),inset 0 1px 0 rgba(255,255,255,.06);backdrop-filter:blur(10px);cursor:grab;user-select:none;}',
          '.llq-mini:active{cursor:grabbing}',
          '.llq-mini-done{border-color:rgba(52,211,153,.38);box-shadow:0 12px 30px rgba(2,6,23,.34),0 0 0 1px rgba(52,211,153,.12) inset;}',
          '.llq-mini-attn{border-color:rgba(251,191,36,.42);box-shadow:0 12px 30px rgba(2,6,23,.38),0 0 0 1px rgba(251,191,36,.1) inset;}',
          '.llq-mini-head{display:flex;align-items:center;gap:7px}',
          '.llq-mini-icon{width:22px;height:22px;border-radius:7px;display:flex;align-items:center;justify-content:center;background:rgba(59,130,246,.16);color:#93c5fd;flex:none}',
          '.llq-mini-done .llq-mini-icon{background:rgba(52,211,153,.14);color:#6ee7b7}',
          '.llq-mini-attn .llq-mini-icon{background:rgba(251,191,36,.14);color:#fcd34d}',
          '.llq-mini-title{font-size:12px;font-weight:700;letter-spacing:.01em;color:#e8eef9;line-height:1.2}',
          '.llq-mini-pct{margin-left:auto;font-size:17px;font-weight:800;color:#93c5fd;line-height:1;font-variant-numeric:tabular-nums}',
          '.llq-mini-pct span{font-size:10px;font-weight:700;color:#7d96b8;margin-left:1px}',
          '.llq-mini-track{height:5px;border-radius:999px;background:rgba(148,163,184,.16);overflow:hidden;margin-top:7px;box-shadow:inset 0 1px 2px rgba(0,0,0,.28)}',
          '.llq-mini-fill{height:100%;border-radius:999px;background:linear-gradient(90deg,#60a5fa,#2563eb);transition:width .45s cubic-bezier(.2,.8,.2,1);box-shadow:0 0 10px rgba(59,130,246,.4)}',
          '.llq-mini-done .llq-mini-fill{background:linear-gradient(90deg,#34d399,#10b981);box-shadow:0 0 10px rgba(16,185,129,.4)}',
          '.llq-mini-attn .llq-mini-fill{background:linear-gradient(90deg,#fbbf24,#f59e0b);box-shadow:0 0 10px rgba(245,158,11,.35)}',
          '.llq-mini-foot{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:5px;font-size:9.5px;color:#7890ad;white-space:nowrap}',
          '.llq-mini-time{padding:1px 6px;border-radius:999px;background:rgba(255,255,255,.055);color:#c4d2e5;border:1px solid rgba(148,163,184,.12)}',
          '.llq-mini-btn{margin-top:7px;width:100%;border:0;border-radius:8px;padding:6px 8px;background:linear-gradient(180deg,#3b82f6,#2563eb);color:#fff;font:700 11px system-ui;cursor:pointer;box-shadow:0 5px 14px rgba(37,99,235,.28)}',
          '.llq-head{display:flex;align-items:flex-start;gap:10px;margin-bottom:14px}',
          '.llq-quiz::-webkit-scrollbar{width:6px}',
          '.llq-quiz::-webkit-scrollbar-thumb{background:rgba(148,163,184,.35);border-radius:999px}',
          '.llq-eyebrow{font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:#7ea6ff;font-weight:700;margin-bottom:3px}',
          '.llq-title{font-size:19px;font-weight:750;line-height:1.3;color:#fff}',
          '.llq-pill{margin-left:auto;flex:none;font-size:11px;font-weight:700;padding:4px 8px;border-radius:999px;background:rgba(76,141,255,.16);color:#9ec1ff;border:1px solid rgba(76,141,255,.28)}',
          '.llq-progress{height:5px;border-radius:999px;background:rgba(148,163,184,.18);overflow:hidden;margin:-4px 0 14px}',
          '.llq-bar{height:5px;border-radius:999px;background:linear-gradient(90deg,#60a5fa,#2563eb);transition:width .25s}',
          '.llq-q{padding:13px 14px;border:1px solid rgba(148,163,184,.14);border-radius:14px;background:rgba(255,255,255,.035);margin-bottom:12px}',
          '.llq-qtop{display:flex;gap:9px;align-items:flex-start;margin-bottom:8px}',
          '.llq-num{flex:none;width:24px;height:24px;border-radius:8px;display:flex;align-items:center;justify-content:center;background:#2563eb;color:#fff;font-size:12px;font-weight:750}',
          '.llq-stem{font-size:15px;line-height:1.75;font-weight:650;color:#f1f5f9}',
          '.llq-opt{position:relative;display:flex;align-items:flex-start;gap:9px;border:1px solid rgba(148,163,184,.16);background:rgba(255,255,255,.025);border-radius:11px;padding:9px 11px;margin:7px 0;cursor:pointer;transition:all .16s ease;line-height:1.65;font-size:14px;color:#dbe4f3}',
          '.llq-opt:hover{border-color:rgba(126,166,255,.55);background:rgba(76,141,255,.08)}',
          '.llq-opt input{position:absolute;opacity:0;pointer-events:none}',
          '.llq-letter{flex:none;width:22px;height:22px;border-radius:50%;display:flex;align-items:center;justify-content:center;border:1px solid rgba(148,163,184,.38);color:#a9b7cc;font-size:11px;font-weight:700;margin-top:1px}',
          '.llq-opt:has(input:checked){border-color:#4c8dff;background:rgba(76,141,255,.16);box-shadow:0 0 0 1px rgba(76,141,255,.22) inset}',
          '.llq-opt:has(input:checked) .llq-letter{background:#2563eb;border-color:#2563eb;color:#fff}',
          '.llq-img{display:block;max-width:100%;max-height:240px;margin:10px auto 4px;border-radius:10px;border:1px solid rgba(148,163,184,.2);background:#fff}',
          '.llq-actions{display:flex;gap:8px;margin-top:12px}',
          '.llq-btn{flex:1;border:0;border-radius:10px;padding:9px 12px;font-size:14px;font-weight:700;cursor:pointer;transition:filter .15s}',
          '.llq-btn:hover{filter:brightness(1.08)}',
          '.llq-primary{background:linear-gradient(180deg,#3b82f6,#2563eb);color:#fff;box-shadow:0 6px 18px rgba(37,99,235,.28)}',
          '.llq-ghost{background:rgba(255,255,255,.06);color:#cbd5e1;border:1px solid rgba(148,163,184,.2)}',
          '.llq-result{margin-top:12px;padding:10px 12px;border-radius:12px;background:rgba(255,255,255,.055);border:1px solid rgba(148,163,184,.16);line-height:1.7;font-size:13px}',
          '.llq-explain{font-size:12px;color:#a9b7cc;margin-top:5px;line-height:1.65}',
          '.llq-review{margin-top:10px;border-top:1px solid rgba(148,163,184,.14);padding-top:8px}',
          '.llq-review summary{cursor:pointer;color:#9ec1ff;font-size:12px;font-weight:650}',
          '.llq-foot{display:flex;justify-content:flex-end;margin-top:8px}',
          '@media(max-width:520px){.llq-title{font-size:17px}.llq-stem{font-size:14px}.llq-opt{font-size:13px}}'
        ].join('');
        document.head.appendChild(stEl);
      }
    } catch(e) {}
    host.addEventListener('cancel', function(ev){ ev.preventDefault(); closeQuiz(); });
    resumeBtn = document.createElement('div');
    resumeBtn.id = 'smartkb-lesson-resume';
    resumeBtn.setAttribute('popover', 'manual');
    resumeBtn.style.cssText = 'position:fixed;inset:auto 16px 112px auto;margin:0;padding:0;border:0;background:transparent;display:none;';
    resumeBtn.innerHTML = '<button style="border:0;border-radius:999px;padding:10px 16px;background:linear-gradient(180deg,#3b82f6,#2563eb);color:#fff;font:700 13px system-ui,sans-serif;box-shadow:0 10px 30px rgba(37,99,235,.45);cursor:pointer">继续课堂检测</button>';
    resumeBtn.querySelector('button').addEventListener('click', function(){ hideResume(); loadCheckpoint(true); });
    document.documentElement.appendChild(resumeBtn);
    try {
      var savedPos = localStorage.getItem('smartkb_lesson_tracker_pos');
      if (savedPos) trackerPos = JSON.parse(savedPos);
    } catch(e) {}
    host.addEventListener('pointerdown', function(e){
      if (cp.show) return;
      var t = e.target;
      if (t && t.closest && t.closest('button,input,label,a')) return;
      var r = host.getBoundingClientRect();
      dragState = {id: e.pointerId, dx: e.clientX - r.left, dy: e.clientY - r.top};
      try { host.setPointerCapture(e.pointerId); } catch(err) {}
      host.style.cursor = 'grabbing';
      e.preventDefault();
    });
    host.addEventListener('pointermove', function(e){
      if (!dragState || e.pointerId !== dragState.id) return;
      var w = host.offsetWidth || 224, h = host.offsetHeight || 80;
      var left = Math.max(4, Math.min(window.innerWidth - w - 4, e.clientX - dragState.dx));
      var top = Math.max(4, Math.min(window.innerHeight - h - 4, e.clientY - dragState.dy));
      host.style.inset = 'auto';
      host.style.left = left + 'px';
      host.style.top = top + 'px';
      host.style.right = 'auto';
      host.style.bottom = 'auto';
      host.style.transform = 'none';
    });
    function endDrag(){
      if (!dragState) return;
      dragState = null;
      host.style.cursor = '';
      var r = host.getBoundingClientRect();
      trackerPos = {left: r.left, top: r.top};
      try { localStorage.setItem('smartkb_lesson_tracker_pos', JSON.stringify(trackerPos)); } catch(e) {}
    }
    host.addEventListener('pointerup', endDrag);
    host.addEventListener('pointercancel', endDrag);
    host.appendChild(box);
    document.documentElement.appendChild(host);
    render();
    try { host.showPopover(); } catch(e) { try { host.show(); } catch(e2) {} }
    if (cp.required) ensureKatex();
    if (cp.required) setTimeout(function(){ loadCheckpoint(false); }, 1600);
  }
  function tick(){
    var now = Date.now();
    if (document.visibilityState === 'visible') {
      st.active += Math.min(2, Math.max(0, (now - st.last) / 1000));
    }
    st.last = now;
    scanMedia(); updateScroll();
    if (!cp.show) render();
    if (now - (st.lastSentAt || 0) >= 20000) { st.lastSentAt = now; send(false); }
  }
  try {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
    else mount();
    setInterval(tick, 1000);
    setTimeout(function(){ send(false); }, 1200);
    document.addEventListener('scroll', updateScroll, {passive:true});
    ['pointerdown','keydown','touchstart','wheel'].forEach(function(ev){
      document.addEventListener(ev, function(){ st.interactions += 1; }, {passive:true});
    });
    document.addEventListener('visibilitychange', function(){ if (document.visibilityState === 'hidden') send(true); });
    window.addEventListener('pagehide', function(){ send(true); });
  } catch(e) {}
})();
"""


def _lesson_tracker_config(requested_path: str, rel_path: str, user: dict, request: Request) -> dict | None:
    """校验「清单上下文」并返回追踪配置；任何不匹配都返回 None。"""
    qp = request.query_params
    if str(qp.get("from") or "") != "lesson":
        return None
    if int(user.get("role", 2)) != 2:
        return None
    list_id = str(qp.get("lesson") or "").strip()
    try:
        item_id = int(qp.get("item") or 0)
    except (TypeError, ValueError):
        return None
    if not list_id or item_id <= 0:
        return None
    try:
        from backend.database import execute_query_one
        from backend.permission_service import check_activity_visibility
        row = execute_query_one(
            """SELECT i.id, i.list_id, i.resource_type, i.resource_id, i.minutes, i.done_rule,
                      l.status, l.live_status, l.closed_at, l.creator_username,
                      l.target_scope, l.target_grade, l.target_class, l.target_users
               FROM lesson_list_items i JOIN lesson_lists l ON l.id=i.list_id
               WHERE i.id=? AND i.list_id=?""", (item_id, list_id))
        if not row or str(row["resource_type"] or "") != "html":
            return None
        rid = str(row["resource_id"] or "")
        if not rid.isdigit():
            return None
        share = execute_query_one(
            "SELECT id, file_path, owner_username FROM shared_resources "
            "WHERE id=? AND resource_type='html'", (int(rid),))
        if not share:
            return None
        fp = str(share["file_path"] or "").replace("\\", "/").lstrip("/")
        rel = str(rel_path or "").replace("\\", "/").lstrip("/")
        if fp != rel and not rel.endswith("/" + fp) and not fp.endswith("/" + rel):
            return None
        stu = execute_query_one("SELECT grade, class FROM users WHERE username=?",
                                (str(user.get("username") or ""),))
        if not stu:
            return None
        if not check_activity_visibility(
                str(user.get("username") or ""), str(stu["grade"] or ""), str(stu["class"] or ""),
                str(row["creator_username"] or ""), str(row["target_scope"] or ""),
                str(row["target_grade"] or ""), str(row["target_class"] or ""),
                str(row["target_users"] or "")):
            return None
        if not (str(row["status"] or "") == "active" and str(row["live_status"] or "") == "running"):
            # 结课后补学窗口内仍允许（与 lesson_list_router 的 MAKEUP_DAYS 保持一致）
            if str(row["status"] or "") == "closed" and str(row["closed_at"] or ""):
                from datetime import datetime as _dt, timedelta as _td
                try:
                    closed = _dt.strptime(str(row["closed_at"])[:19], "%Y-%m-%d %H:%M:%S")
                    if _dt.now() - closed > _td(days=MAKEUP_DAYS):
                        return None
                except ValueError:
                    return None
            else:
                return None
        from backend.api.lesson_list_router import _norm_done_rule, _min_seconds_of, MAKEUP_DAYS
        rule = _norm_done_rule(row["done_rule"], "html")
        if str(rule.get("mode") or "") == "confirm":
            return None
        chk = execute_query_one(
            "SELECT pass_score FROM lesson_item_checks WHERE item_id=?", (int(item_id),))
        return {
            "itemId": int(item_id), "listId": list_id,
            "minSeconds": int(_min_seconds_of({"minutes": row["minutes"]}, rule)),
            "minScrollPct": int(rule.get("min_scroll_pct") or 80),
            "mediaPct": int(rule.get("media_pct") or 80),
            "mode": str(rule.get("mode") or "read"),
            "checkpointRequired": bool(rule.get("require_checkpoint") and chk),
            "checkpointGate": str(rule.get("checkpoint_gate") or "attempt"),
            "passScore": int(chk["pass_score"] if chk else 80),
        }
    except Exception as e:
        logger.warning(f"[lesson-tracker] 配置校验失败: {e}", exc_info=True)
        return None


def _inject_lesson_tracker(html: str, cfg: dict) -> str:
    import re as _re
    payload = json.dumps(cfg, ensure_ascii=False).replace("</", "<\\/")
    script = LESSON_TRACKER_TEMPLATE.replace("__CFG__", payload)
    tag = f'<script data-smartkb-lesson-tracker="1">{script}</script>'
    if _re.search(r"</body\s*>", html, flags=_re.I):
        # 用函数替换，避免 tag 里的 \s / \u0001 等被 re.sub 当成转义序列
        return _re.sub(r"</body\s*>", lambda _m: tag + "\n</body>", html, count=1, flags=_re.I)
    return html + "\n" + tag


def _log_resource_access(rel_path: str, username: str, role: int, path_parts: list[str], request: Request):

    """记录学生访问 HTML 资源的日志（后端兜底记录）"""

    from datetime import datetime

    # 只记录学生

    if role != 2:

        return

    # 推断资源类型

    if "html" in path_parts:

        dir_type = "html"

    elif "downloads" in path_parts:

        dir_type = "download"

    else:

        return

    # 尝试从共享记录中查找 resource_id

    resource_id = 0

    owner_username = ""

    try:

        # 解析所有者

        if len(path_parts) >= 3:

            if path_parts[0] == "stu":

                owner_username = path_parts[1]

            else:

                owner_username = path_parts[0]

        # 通过文件路径查询共享记录中的资源 ID

        # 注意：URL 里的目录段是 "downloads"，而 resource_type 是 "download"，

        # 早先用 dir_type 去 index 会 ValueError 被外层 except 静默吞掉，

        # 结果是共享文件的浏览记录从来没关联到 resource_id（已读态/浏览量/积分全丢）

        _dir_seg = "html" if dir_type == "html" else "downloads"

        file_rel = "/".join(path_parts[path_parts.index(_dir_seg) + 1:]) if _dir_seg in path_parts else ""

        from backend.database import execute_query_one

        def _find_share(fp: str):

            # 同一个文件可能被多人各存一行共享（「再共享」会产生 owner != 文件属主的行）。

            # 已读态/浏览量必须稳定挂到文件属主那一行，否则和资源中心卡片用的 id 对不上。

            return execute_query_one(

                """SELECT id, owner_username FROM shared_resources

                   WHERE resource_type=? AND (file_path=? OR file_path LIKE ?)

                   ORDER BY CASE WHEN owner_username=? THEN 0 ELSE 1 END, id

                   LIMIT 1""",

                (dir_type, fp, f"%/{fp}", owner_username),

            )

        share = _find_share(file_rel) if file_rel else None

        if file_rel and not share:

            # 目录型共享（一个共享指向整个文件夹）：文件自己没有共享记录，

            # 逐级向上找「父目录被共享」的那条，否则目录里的文件永远带 resource_id=0，

            # 已读态、浏览量、首次浏览积分全都对不上号

            _segs = [s for s in file_rel.strip("/").split("/") if s]

            for _i in range(len(_segs) - 1, 0, -1):

                _d = "/".join(_segs[:_i])

                share = _find_share(_d) or _find_share(_d + "/")

                if share:

                    break

        if share:

            resource_id = share["id"]

            owner_username = share["owner_username"]

    except Exception:

        # 兜底查询失败只影响 resource_id 关联，不阻断文件访问；但必须留痕——

        # 否则像「占位符与参数个数不符」这类低级错误会永远静默（2026-10-27 就踩了）

        logger.debug("共享资源浏览日志关联失败: %s", rel_path, exc_info=True)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    client_ip = request.client.host if request.client else ""

    # 去重: 前端埋点通常已记一条, 60 秒内同人同资源存在记录则跳过(消除 total_views 双计)

    try:

        from datetime import timedelta as _td

        from backend.database import execute_query_one as _q1

        _cut = (datetime.now() - _td(seconds=60)).strftime("%Y-%m-%d %H:%M:%S")

        if resource_id > 0:

            _dup = _q1(

                "SELECT id FROM resource_view_logs WHERE student_username=? AND resource_type=? AND resource_id=? AND viewed_at>=? LIMIT 1",

                (username, dir_type, resource_id, _cut),

            )

        else:

            _dup = _q1(

                "SELECT id FROM resource_view_logs WHERE student_username=? AND resource_type=? AND file_path=? AND viewed_at>=? LIMIT 1",

                (username, dir_type, rel_path, _cut),

            )

        if _dup:

            return

    except Exception:

        pass

    try:

        execute_insert_update(

            """INSERT INTO resource_view_logs

               (student_username, resource_type, resource_id, knowledge_point_id,

                binding_id, source, file_path, owner_username, viewed_at, ip_address)

               VALUES (?, ?, ?, NULL, NULL, 'direct', ?, ?, ?, ?)""",

            (username, dir_type, resource_id, rel_path, owner_username, now, client_ip),

        )

        # 首次浏览共享资源奖励 1 分（幂等，不重复累计）

        if resource_id > 0:

            try:

                from backend.reward_engine import award_participation

                award_participation(

                    student_username=username,

                    activity_type="resource_view",

                    # 键里带资源类型：html 与 download 的 id 各自成体系，只用裸 id 会让

                    # "下载 #6"和"网页 #6"互相顶掉，后者静默不给分

                    activity_id=f"{dir_type}:{resource_id}",

                    activity_title=rel_path.split("/")[-1] or "共享资源",

                )

            except Exception:

                pass

    except Exception:

        pass

