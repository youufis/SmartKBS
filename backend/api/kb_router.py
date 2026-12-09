"""本地知识库 API（独立命名空间 /api/kb，不接入文件中心/资源中心）。"""
import hashlib
import os
import shutil
import urllib.parse
import uuid

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.datastructures import UploadFile

from backend import local_kb
from backend.api.dependencies import get_current_user
from backend.config import STORAGE_DIR
from backend.logger import logger

router = APIRouter()

_MAX_PER_REQUEST = 20


class KbAiSummaryUpdate(BaseModel):
    summary: str = ""
    tags: list[str] = []


def _user(request: Request) -> dict:
    return get_current_user(request)


def _role(user: dict) -> int:
    try:
        return int(user.get("role", 2))
    except Exception:
        return 2


def _need_editor(user: dict) -> None:
    if _role(user) not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可使用知识库")


def _need_admin(user: dict) -> None:
    if _role(user) != 0:
        raise HTTPException(status_code=403, detail="权限不足：仅管理员")


def _cfg(key: str, default=None):
    try:
        from backend.api.config_router import get_config_value
        return get_config_value(key, default)
    except Exception:
        return default


def _guard_enabled() -> None:
    if not local_kb.enabled():
        raise HTTPException(status_code=400, detail="本地知识库未启用（系统配置 → AI 能力 → 知识库（云端 + 本地文库））")


async def _save_to_tmp(uf: UploadFile, max_bytes: int) -> tuple:
    tmp = local_kb.tmp_dir() / f"{uuid.uuid4().hex}.part"
    sha = hashlib.sha256()
    size = 0
    try:
        with open(tmp, "wb") as f:
            while True:
                chunk = await uf.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(status_code=413, detail=f"文件超过 {max_bytes // 1048576}MB 限制")
                sha.update(chunk)
                f.write(chunk)
    except HTTPException:
        try:
            tmp.unlink()
        except Exception:
            pass
        raise
    except Exception as e:
        try:
            tmp.unlink()
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"写入临时文件失败: {e}")
    if size == 0:
        try:
            tmp.unlink()
        except Exception:
            pass
        raise HTTPException(status_code=422, detail="文件内容为空")
    return tmp, sha.hexdigest(), size


def _folder_row(fid: int):
    for it in local_kb.folders().get("items", []):
        if int(it["id"]) == int(fid):
            return it
    return None


@router.get("/folders", summary="目录列表（扁平，含 parent_id/sort_order）")
async def kb_folders(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    return local_kb.folders()


def _body_parent(body: dict) -> tuple:
    """parent_id：不传/空/0 都当顶级目录。返回 (值, 是否有效)。"""
    raw = (body or {}).get("parent_id")
    if raw in (None, "", 0, "0"):
        return None, True
    try:
        return int(raw), True
    except (TypeError, ValueError):
        return None, False


@router.post("/folders", summary="新建目录（可指定上级）")
async def kb_folder_create(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    try:
        body = await request.json()
    except Exception:
        body = {}
    pid, ok = _body_parent(body)
    if not ok:
        raise HTTPException(status_code=400, detail="上级目录 ID 无效")
    res = local_kb.create_folder(str((body or {}).get("name") or ""), user.get("username", ""), pid)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "创建失败")
    return res


@router.put("/folders/reorder", summary="拖动排序目录（同级重排 / 改层级）")
async def kb_folder_reorder(request: Request):
    """整批提交拖动结果：items=[{id, sort_order, parent_id?}]，不传 parent_id 就是只改序号。

    这条路由必须排在 /folders/{fid} 前面：fid 声明成 int，"reorder" 落到那条上
    只会回一句没头没脑的 422，教师看不出是自己点错了还是系统坏了。
    """
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    try:
        body = await request.json()
    except Exception:
        body = {}
    items = (body or {}).get("items")
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="排序列表为空")
    if len(items) > 500:
        raise HTTPException(status_code=400, detail="一次提交的目录过多")
    # 权限与重命名/删除同口径：非管理员只能动自己建的目录（整批里有一个不合格就都不动）
    rows = {int(it["id"]): it for it in local_kb.folders().get("items", []) if it.get("id") is not None}
    for it in items:
        fid = it.get("id") if isinstance(it, dict) else None
        if not str(fid or "").isdigit():
            raise HTTPException(status_code=400, detail="排序项缺少目录 ID")
        row = rows.get(int(fid))
        if not row:
            raise HTTPException(status_code=404, detail="文件夹不存在")
        if _role(user) != 0 and row.get("owner") != user.get("username"):
            raise HTTPException(status_code=403, detail=f"仅创建者或管理员可调整「{row.get('name')}」")
    res = local_kb.reorder_folders(items, user.get("username", ""))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "排序未生效")
    return res


@router.put("/folders/{fid}", summary="重命名目录")
async def kb_folder_rename(request: Request, fid: int):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    row = _folder_row(fid)
    if not row:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    if _role(user) != 0 and row.get("owner") != user.get("username"):
        raise HTTPException(status_code=403, detail="仅创建者或管理员可重命名")
    try:
        body = await request.json()
    except Exception:
        body = {}
    res = local_kb.rename_folder(fid, str((body or {}).get("name") or ""), user.get("username", ""))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "重命名失败")
    return res


@router.delete("/folders/{fid}", summary="删除目录（仅限空目录，非空整条拒绝）")
async def kb_folder_delete(request: Request, fid: int):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    row = _folder_row(fid)
    if not row:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    if _role(user) != 0 and row.get("owner") != user.get("username"):
        raise HTTPException(status_code=403, detail="仅创建者或管理员可删除")
    res = local_kb.delete_folder(fid, user.get("username", ""))
    if not res.get("ok"):
        # "目录非空：还有 12 篇文档、2 个子目录"原样回给前端——这句话就是教师下一步要做的事
        raise HTTPException(status_code=400, detail=res.get("error") or "删除失败")
    return res


@router.post("/docs/{doc_id}/move", summary="移动到目录")
async def kb_doc_move(request: Request, doc_id: int):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    detail = local_kb.doc_detail(doc_id)
    if not detail:
        raise HTTPException(status_code=404, detail="文档不存在")
    if _role(user) != 0 and detail.get("owner") != user.get("username"):
        raise HTTPException(status_code=403, detail="仅上传者或管理员可移动")
    try:
        body = await request.json()
    except Exception:
        body = {}
    fid = (body or {}).get("folder_id")
    try:
        fid = int(fid) if fid not in (None, "", 0, "0") else None
    except Exception:
        fid = None
    res = local_kb.move_doc(doc_id, fid, user.get("username", ""))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "移动失败")
    return res


@router.get("/stats", summary="知识库容量与健康")
async def kb_stats(request: Request):
    user = _user(request)
    _need_editor(user)
    return local_kb.stats()


# /ai-mode 已下线（v9.3）：它回答的"现在走云端知识库还是本地文库"，与
# /api/config/ai-runtime 的 kb.chain / kb.effective 同源，但只给编辑者读、字段也更窄。
# 两处口径并存迟早和真实调用链漂开 —— 前端统一状态胶囊已改读后者。


@router.get("/docs", summary="文档列表")
async def kb_docs(request: Request, q: str = "", status: str = "", scope: str = "all",
                  folder: str = "all", page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                  sort: str = "", order: str = "desc"):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    data = local_kb.list_docs(q=q, status=status, scope=scope, folder=folder,
                              username=user.get("username", ""), page=page, page_size=page_size,
                              sort=sort, order=order)
    data["stats"] = local_kb.stats()
    return data


@router.get("/docs/status", summary="批量状态轮询")
async def kb_status(request: Request, ids: str = ""):
    user = _user(request)
    _need_editor(user)
    id_list = []
    for part in (ids or "").split(","):
        part = part.strip()
        if part.isdigit():
            id_list.append(int(part))
    return {"items": local_kb.status_batch(id_list[:100])}


@router.get("/docs/{doc_id}", summary="文档详情")
async def kb_doc_detail(request: Request, doc_id: int, preview_offset: int = Query(0, ge=0, le=100000)):
    user = _user(request)
    _need_editor(user)
    d = local_kb.doc_detail(doc_id, preview_offset)
    if not d:
        raise HTTPException(status_code=404, detail="文档不存在")
    return d


@router.get("/docs/{doc_id}/file", summary="下载原件")
async def kb_doc_file(request: Request, doc_id: int):
    user = _user(request)
    _need_editor(user)
    d = local_kb.doc_detail(doc_id)
    if not d:
        raise HTTPException(status_code=404, detail="文档不存在")
    c = local_kb._conn()
    try:
        row = c.execute("SELECT path,name FROM kb_docs WHERE id=?", (doc_id,)).fetchone()
    finally:
        c.close()
    abs_path = local_kb._abs_path(row["path"]) if row and row["path"] else ""
    if not row or not abs_path or not os.path.exists(abs_path):
        raise HTTPException(status_code=404, detail="原件已不存在")
    fname = urllib.parse.quote(row["name"])
    return FileResponse(abs_path, filename=row["name"],
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"})

@router.post("/upload", summary="上传文档（多文件）")
async def kb_upload(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    username = user.get("username", "")
    form = await request.form()
    try:
        folder_id = int(str(form.get("folder_id") or "").strip() or 0) or None
    except Exception:
        folder_id = None
    force_new = str(form.get("force_new") or "").strip().lower() in ("1", "true", "yes")
    files = []
    for key in form.keys():
        item = form[key]
        if isinstance(item, UploadFile) and item.filename:
            files.append(item)
    if not files:
        raise HTTPException(status_code=400, detail="未收到文件")
    if len(files) > _MAX_PER_REQUEST:
        raise HTTPException(status_code=400, detail=f"一次最多上传 {_MAX_PER_REQUEST} 个文件")

    max_bytes = local_kb._max_file_mb() * 1048576
    free = shutil.disk_usage(str(STORAGE_DIR)).free
    uploaded, skipped, errors = [], [], []
    for uf in files:
        name = local_kb.safe_name(uf.filename)
        ext = os.path.splitext(name)[1].lower()
        if ext not in local_kb.allowed_exts():
            errors.append({"name": uf.filename,
                           "reason": "格式不支持（仅 " + " / ".join(sorted(x.lstrip(".") for x in local_kb.allowed_exts())) + "；旧版 Office 请另存为 docx/pdf）"})
            continue
        if uf.size is not None and uf.size > max_bytes:
            errors.append({"name": uf.filename, "reason": f"超过 {local_kb._max_file_mb()}MB 限制"})
            continue
        if free < max_bytes * 2:
            errors.append({"name": uf.filename, "reason": "服务器磁盘空间不足"})
            continue
        try:
            tmp, sha, size = await _save_to_tmp(uf, max_bytes)
        except HTTPException as e:
            errors.append({"name": uf.filename, "reason": str(e.detail)})
            continue
        try:
            res = local_kb.register_upload(tmp, name, username, sha, size,
                                           folder_id=folder_id, force_new=force_new)
        except Exception as e:
            logger.warning(f"[KB] 入库失败 {name}: {e}")
            res = {"ok": False, "error": str(e)[:160]}
        finally:
            try:
                tmp.unlink()
            except Exception:
                pass
        if res.get("ok"):
            uploaded.append({"id": res["id"], "name": res["name"], "status": res.get("status", "pending")})
        elif res.get("skipped"):
            skipped.append({"name": res.get("name") or name, "id": res.get("id"),
                            "reason": res.get("reason")})
        else:
            errors.append({"name": uf.filename, "reason": res.get("error") or "入库失败"})
    return {"uploaded": uploaded, "skipped": skipped, "errors": errors}


@router.post("/docs/{doc_id}/replace", summary="替换文件（管理员）")
async def kb_replace(request: Request, doc_id: int):
    user = _user(request)
    _need_admin(user)
    _guard_enabled()
    form = await request.form()
    uf = None
    for key in form.keys():
        item = form[key]
        if isinstance(item, UploadFile) and item.filename:
            uf = item
            break
    if not uf:
        raise HTTPException(status_code=400, detail="未收到文件")
    ext = os.path.splitext(local_kb.safe_name(uf.filename))[1].lower()
    if ext not in local_kb.allowed_exts():
        raise HTTPException(status_code=415, detail="格式不支持（仅 " + " / ".join(sorted(x.lstrip(".") for x in local_kb.allowed_exts())) + "）")
    tmp, sha, size = await _save_to_tmp(uf, local_kb._max_file_mb() * 1048576)
    try:
        res = local_kb.replace_doc(doc_id, tmp, uf.filename, sha, size, user.get("username", ""))
    finally:
        try:
            tmp.unlink()
        except Exception:
            pass
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "替换失败")
    return res


@router.post("/docs/{doc_id}/reindex", summary="重新索引（上传者/管理员）")
async def kb_reindex(request: Request, doc_id: int):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    detail = local_kb.doc_detail(doc_id)
    if not detail:
        raise HTTPException(status_code=404, detail="文档不存在")
    if _role(user) != 0 and detail.get("owner") != user.get("username"):
        raise HTTPException(status_code=403, detail="仅上传者或管理员可重新索引")
    return local_kb.reindex_doc(doc_id, user.get("username", ""))


@router.delete("/docs/{doc_id}", summary="移出知识库（软删）")
async def kb_remove(request: Request, doc_id: int):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    detail = local_kb.doc_detail(doc_id)
    if not detail:
        raise HTTPException(status_code=404, detail="文档不存在")
    if _role(user) != 0 and detail.get("owner") != user.get("username"):
        raise HTTPException(status_code=403, detail="仅上传者或管理员可移除")
    res = local_kb.remove_doc(doc_id, user.get("username", ""))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "移除失败")
    return res


@router.get("/trash", summary="回收站（管理员看全部，教师看自己的）")
async def kb_trash(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    scope_user = None if _role(user) == 0 else user.get("username", "")
    return {"items": local_kb.list_trash(scope_user)}


@router.post("/trash/{doc_id}/restore", summary="恢复（上传者/管理员）")
async def kb_restore(request: Request, doc_id: int):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    detail = local_kb.doc_detail(doc_id)
    if not detail:
        raise HTTPException(status_code=404, detail="文档不存在")
    if _role(user) != 0 and detail.get("owner") != user.get("username"):
        raise HTTPException(status_code=403, detail="仅上传者或管理员可恢复")
    res = local_kb.restore_doc(doc_id, user.get("username", ""))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "恢复失败")
    return res


@router.delete("/trash/{doc_id}", summary="彻底删除（管理员）")
async def kb_purge(request: Request, doc_id: int, confirm_name: str = Query("")):
    user = _user(request)
    _need_admin(user)
    _guard_enabled()
    detail = local_kb.doc_detail(doc_id)
    if not detail:
        raise HTTPException(status_code=404, detail="文档不存在")
    if (confirm_name or "").strip() != detail.get("name"):
        raise HTTPException(status_code=400, detail="确认名称不匹配")
    res = local_kb.purge_doc(doc_id, user.get("username", ""))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "删除失败")
    return res


async def _batch_ids(request: Request) -> tuple[list, str]:
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    raw = (body or {}).get("ids") or []
    ids = []
    for x in raw:
        try:
            ids.append(int(x))
        except Exception:
            continue
    return ids[:200], str(body.get("folder_id") or "")


@router.post("/docs/batch-move", summary="批量移动到目录")
async def kb_docs_batch_move(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    ids, fid_raw = await _batch_ids(request)
    try:
        fid = int(fid_raw) if fid_raw not in ("", "0", "none", "null", None) else None
    except Exception:
        fid = None
    username = user.get("username", "")
    moved = skipped = 0
    for i in ids:
        d = local_kb.doc_detail(i)
        if not d or d.get("status") == "deleted":
            skipped += 1
            continue
        if _role(user) != 0 and d.get("owner") != username:
            skipped += 1
            continue
        if local_kb.move_doc(i, fid, username).get("ok"):
            moved += 1
        else:
            skipped += 1
    return {"ok": True, "moved": moved, "skipped": skipped}


@router.post("/docs/batch-reindex", summary="批量重新索引")
async def kb_docs_batch_reindex(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    ids, _ = await _batch_ids(request)
    username = user.get("username", "")
    ok = skipped = 0
    for i in ids:
        d = local_kb.doc_detail(i)
        if not d or d.get("status") == "deleted" or d.get("status") == "indexing":
            skipped += 1
            continue
        if _role(user) != 0 and d.get("owner") != username:
            skipped += 1
            continue
        local_kb.reindex_doc(i, username)
        ok += 1
    return {"ok": True, "queued": ok, "skipped": skipped}


@router.post("/docs/batch-remove", summary="批量移出知识库（回收站）")
async def kb_docs_batch_remove(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    ids, _ = await _batch_ids(request)
    username = user.get("username", "")
    ok = skipped = 0
    for i in ids:
        d = local_kb.doc_detail(i)
        if not d or d.get("status") == "deleted":
            skipped += 1
            continue
        if _role(user) != 0 and d.get("owner") != username:
            skipped += 1
            continue
        if local_kb.remove_doc(i, username).get("ok"):
            ok += 1
        else:
            skipped += 1
    return {"ok": True, "removed": ok, "skipped": skipped}


@router.post("/rebuild", summary="重建向量索引（管理员）")
def kb_rebuild(request: Request):
    # 同步 def：删集合、探通道都是秒级重活，async def 会把事件循环卡给全站
    user = _user(request)
    _need_admin(user)
    _guard_enabled()
    return local_kb.rebuild_all(user.get("username", ""))


@router.post("/refill-vectors", summary="增量补齐向量索引（管理员）")
def kb_refill_vectors(request: Request):
    # 同步 def：embedding 重活在 FastAPI 线程池跑，绝不占用事件循环
    user = _user(request)
    _need_admin(user)
    _guard_enabled()
    return local_kb.refill_vectors(limit=10)


@router.post("/search-test", summary="检索测试")
async def kb_search_test(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    q = str((body or {}).get("q") or "").strip()
    if not q:
        raise HTTPException(status_code=400, detail="请输入检索问题")
    # top_k 交给调用方：调试召回边界时 8 条常常不够看，也省得每轮都改代码重启
    try:
        top_k = int(body.get("top_k") or 8)
    except Exception:
        top_k = 8
    top_k = max(1, min(20, top_k))
    hits, stat = local_kb.search(q, top_k=top_k)
    return {"items": hits, "stat": stat, "embed": local_kb.stats().get("embed")}


# ═══════════════════════════════════════════════════════════
# 文档级 AI 摘要 + 标签建议（只读生成；教师复核后保存）
# ═══════════════════════════════════════════════════════════

@router.get("/docs/{doc_id}/ai-summary", summary="读取文档 AI 摘要")
async def kb_ai_summary_get(request: Request, doc_id: int):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    doc = local_kb.doc_detail(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    from backend import kb_ai_service
    return kb_ai_service.get_summary(doc_id)


@router.post("/docs/{doc_id}/ai-summary", summary="AI 生成文档摘要与标签")
async def kb_ai_summary_generate(request: Request, doc_id: int):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    doc = local_kb.doc_detail(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    if _role(user) != 0 and str(doc.get("owner") or "") != str(user.get("username") or ""):
        raise HTTPException(status_code=403, detail="仅文档上传者或管理员可生成摘要")
    if not (doc.get("chunks_total") or 0) > 0:
        raise HTTPException(status_code=409, detail="文档还没有可读切片，请先完成索引")

    from backend.api.chat_router import get_api_keys
    api_key, _ = get_api_keys("")
    if not api_key:
        raise HTTPException(status_code=400, detail="AI 功能不可用：请管理员在系统配置中填写 API Key")

    from backend import kb_ai_service
    from backend.ai_budget import budget
    from backend.api.ai_service import call_ai_async
    from backend.prompts import build_ai_role
    from backend.prompts.kb_summary import KB_SUMMARY_PROMPT

    snap = kb_ai_service.build_doc_snapshot(doc_id)
    ai_role = build_ai_role(role_type="assistant", style="善于整理教学资料的")
    prompt = f"{ai_role}\n\n" + KB_SUMMARY_PROMPT.format(
        name=snap["name"],
        chunk_count=snap["chunk_count"],
        used_chunks=snap["used_chunks"],
        text=snap["text"],
    )
    text = await call_ai_async(
        prompt, api_key, use_kb=False, json_mode=True,
        max_tokens=budget("kb_summary"), temperature=0.3,
    )
    summary, tags = kb_ai_service.parse_ai_summary(text)
    if not summary:
        raise HTTPException(status_code=502, detail="AI 没有返回有效摘要，请重试")
    return {"summary": summary, "tags": tags}


@router.put("/docs/{doc_id}/ai-summary", summary="保存教师复核后的文档摘要")
def kb_ai_summary_save(request: Request, doc_id: int, body: KbAiSummaryUpdate):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    doc = local_kb.doc_detail(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    if _role(user) != 0 and str(doc.get("owner") or "") != str(user.get("username") or ""):
        raise HTTPException(status_code=403, detail="仅文档上传者或管理员可保存摘要")

    summary = str(body.summary or "").strip()
    if len(summary) > 1000:
        raise HTTPException(status_code=400, detail="摘要不能超过 1000 字")
    tags = [str(t).strip() for t in (body.tags or []) if str(t).strip()][:8]

    from backend import kb_ai_service
    saved = kb_ai_service.save_summary(
        doc_id, summary, tags, user.get("username", ""), model="current",
    )
    return saved
