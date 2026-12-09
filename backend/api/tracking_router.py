"""
资源查看追踪 API 路由
记录学生查看 HTML/下载资源的日志，并提供教师端统计查询
"""
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Query

from backend.api.dependencies import get_current_user
from backend.database import execute_insert_update, execute_query_dict, execute_query_one
from backend.logger import logger

router = APIRouter()


# ═══════════════════════════════════════════════════════════
# 播客收听进度（播到 80% 记"已听完"）
# ═══════════════════════════════════════════════════════════

@router.post("/tracking/podcast-progress", summary="上报播客收听进度")
async def log_podcast_progress(request: Request):
    """播客页内嵌脚本每 ~15 媒体秒上报一次；服务端只增不减，≥80% 记完成。"""
    user = get_current_user(request)
    if int(user.get("role", 2)) != 2:
        return {"ok": True}
    username = str(user.get("username") or "")
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体不是 JSON")
    fp = str(body.get("file_path") or "").strip().lstrip("/")
    if fp.startswith("api/files/"):
        fp = fp[len("api/files/"):]
    if not fp or ".." in fp or len(fp) > 500:
        raise HTTPException(status_code=400, detail="file_path 不合法")
    try:
        pct = max(0.0, min(100.0, float(body.get("percent") or 0)))
    except (TypeError, ValueError):
        pct = 0.0
    # 文件必须存在于共享资源且对该生可见，防止凭空写进度
    try:
        from backend.permission_service import check_share_visibility
        sr = execute_query_one(
            "SELECT share_scope, target_users, target_grade, target_class FROM shared_resources"
            " WHERE file_path=? AND resource_type='html' LIMIT 1", (fp,))
        if sr and not check_share_visibility(
                username, str(sr["share_scope"] or ""), str(sr["target_users"] or ""),
                str(sr["target_grade"] or ""), str(sr["target_class"] or "")):
            return {"ok": True}
    except Exception as e:
        logger.debug(f"[podcast] 收听进度可见性校验失败，按未命中继续: {e}")

    done = 1 if pct >= 80 else 0
    execute_insert_update(
        """INSERT INTO resource_listen_progress
           (student_username, file_path, percent, completed, updated_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(student_username, file_path) DO UPDATE SET
             percent = MAX(percent, excluded.percent),
             completed = MAX(completed, excluded.completed),
             updated_at = excluded.updated_at""",
        (username, fp, pct, done, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    return {"ok": True, "completed": bool(done)}


# ═══════════════════════════════════════════════════════════
# 记录资源查看
# ═══════════════════════════════════════════════════════════

@router.post("/tracking/resource-view", summary="记录资源查看事件")
async def log_resource_view(request: Request):
    """
    记录学生查看 HTML/下载资源的事件。
    由前端在点击资源时调用。
    """
    user = get_current_user(request)
    username = user.get("username", "")
    role = user.get("role", 2)
    if role != 2:
        # 非学生不记录
        return {"message": "ok"}

    body = await request.json()
    resource_type = body.get("resource_type", "")
    resource_id = body.get("resource_id", 0)
    knowledge_point_id = body.get("knowledge_point_id")
    binding_id = body.get("binding_id")
    source = body.get("source", "curriculum")
    file_path = body.get("file_path", "")
    owner_username = body.get("owner_username", "")

    if not resource_type or not file_path:
        raise HTTPException(status_code=400, detail="缺少必要参数 resource_type 或 file_path")

    # ── M3: 资源必须存在且对该学生可见, 否则静默拒绝（防遍历 resource_id 刷首浏积分/伪造统计）──
    try:
        _rid_int = int(resource_id) if resource_id else 0
    except (TypeError, ValueError):
        _rid_int = 0
    if _rid_int > 0:
        from backend.permission_service import check_share_visibility
        _sr = execute_query_one(
            """SELECT owner_username, file_path, resource_type, share_scope,
                      target_users, target_grade, target_class
               FROM shared_resources WHERE id=?""", (_rid_int,))
        if not _sr or not check_share_visibility(
                username, str(_sr["share_scope"] or ""), str(_sr["target_users"] or ""),
                str(_sr["target_grade"] or ""), str(_sr["target_class"] or "")):
            return {"message": "ok"}
        # 展示字段以服务端为准, 不信客户端
        resource_type = str(_sr["resource_type"] or resource_type)
        file_path = str(_sr["file_path"] or file_path)
        owner_username = str(_sr["owner_username"] or "")

    # M3: binding/kp 服务端反查, 客户端值不再直接入库
    if binding_id:
        _b = execute_query_one("SELECT knowledge_point_id FROM curriculum_bindings WHERE id=?", (binding_id,))
        if _b:
            knowledge_point_id = _b["knowledge_point_id"]
        else:
            binding_id, knowledge_point_id = None, None
    else:
        knowledge_point_id = None

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    client_ip = request.client.host if request.client else ""

    # 60 秒内同人同资源只记一次：埋点会因组件重挂 / 重复点击再报一次，
    # 直接访问文件那侧(files_router)早有这个窗口、埋点这侧没有 —— 于是最近动态出现
    # “同一资源、相差 1 秒”的两条，资源浏览数也被双计。
    try:
        _cut = (datetime.now() - timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S")
        if resource_id and int(resource_id) > 0:
            _dup = execute_query_one(
                "SELECT id FROM resource_view_logs WHERE student_username=? AND resource_type=?"
                " AND resource_id=? AND viewed_at>=? LIMIT 1",
                (username, resource_type, int(resource_id), _cut),
            )
        else:
            _dup = execute_query_one(
                "SELECT id FROM resource_view_logs WHERE student_username=? AND resource_type=?"
                " AND file_path=? AND viewed_at>=? LIMIT 1",
                (username, resource_type, file_path, _cut),
            )
        if _dup:
            return {"message": "ok", "deduped": True}
    except Exception as e:
        logger.debug(f"[tracking] 资源浏览去重检查失败，按未命中继续记录: {e}")

    try:
        execute_insert_update(
            """INSERT INTO resource_view_logs
               (student_username, resource_type, resource_id, knowledge_point_id,
                binding_id, source, file_path, owner_username, viewed_at, ip_address)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (username, resource_type, resource_id,
             knowledge_point_id, binding_id, source,
             file_path, owner_username, now, client_ip),
        )

        # 首次浏览共享资源奖励 1 分（幂等，不重复累计）
        # resource_id<=0 说明这次浏览没对应到任何共享记录，过去会以 activity_id="0"
        # 发一笔「全账号只此一次」的幽灵分，属误发，这里直接跳过
        if resource_id and int(resource_id) > 0:
            try:
                from backend.reward_engine import award_participation
                award_participation(
                    student_username=username,
                    activity_type="resource_view",
                    activity_id=f"{resource_type}:{resource_id}",   # 同上：键里带资源类型
                    activity_title=file_path.split("/")[-1] or "共享资源",
                )
            except Exception as reward_err:
                logger.warning(f"资源浏览积分奖励失败: {reward_err}")

        return {"message": "记录成功"}
    except Exception as e:
        logger.warning(f"记录资源查看失败: {e}")
        return {"message": "ok"}  # 不影响用户操作


def _is_self_only_share(resource_type: str, resource_id: int) -> bool:
    """该共享记录是否"仅共享给所有者自己"(含个人目录自动登记的私有行)。

    与 /tracking/resource-view-stats/all 的排除口径保持一致(T11):
    私有登记不是"共享出来的资源", 不应出现在教师端的浏览统计里。
    """
    try:
        rows = execute_query_dict(
            """SELECT share_scope, target_users, target_grade, target_class, owner_username
               FROM shared_resources WHERE resource_type=? AND id=? LIMIT 1""",
            (resource_type, resource_id),
        )
    except Exception:
        return False
    if not rows:
        return False
    r = rows[0]
    return (
        (r.get("share_scope") or "") == "teacher"
        and not (r.get("target_grade") or "")
        and not (r.get("target_class") or "")
        and (r.get("target_users") or "") == (r.get("owner_username") or "")
    )


# ═══════════════════════════════════════════════════════════
# 获取单个资源的查看统计
# ═══════════════════════════════════════════════════════════

@router.get("/tracking/resource-view-stats", summary="获取单个资源的查看统计")
async def get_resource_view_stats(
    request: Request,
    resource_type: str = Query(...),
    resource_id: int = Query(...),
):
    """获取指定资源的查看统计数据（教师/管理员）"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    # T11: 仅共享给自己/私有登记的资源不参与教师端统计(与 /all 版口径一致)
    if _is_self_only_share(resource_type, resource_id):
        return {"total_views": 0, "unique_viewers": 0, "last_view": None, "excluded": True}

    # 总查看次数
    total_views = execute_query_one(
        "SELECT COUNT(*) as cnt FROM resource_view_logs WHERE resource_type=? AND resource_id=?",
        (resource_type, resource_id),
    )
    total = total_views["cnt"] if total_views else 0

    # 去重人数
    unique_students = execute_query_one(
        "SELECT COUNT(DISTINCT student_username) as cnt FROM resource_view_logs WHERE resource_type=? AND resource_id=?",
        (resource_type, resource_id),
    )
    unique = unique_students["cnt"] if unique_students else 0

    # 最近查看
    last_view = execute_query_one(
        "SELECT student_username, viewed_at FROM resource_view_logs WHERE resource_type=? AND resource_id=? ORDER BY viewed_at DESC LIMIT 1",
        (resource_type, resource_id),
    )

    return {
        "total_views": total,
        "unique_viewers": unique,
        "last_view": last_view,
    }


# ═══════════════════════════════════════════════════════════
# 全部共享资源浏览统计（一次聚合，替代前端逐资源循环请求）
# ═══════════════════════════════════════════════════════════

@router.get("/tracking/resource-view-stats/all", summary="获取全部共享资源的浏览统计")
async def get_all_resource_view_stats(request: Request):
    """一次性返回共享资源的浏览统计（教师=自己的共享，管理员=全部共享）。

    仅共享给自己（target_users 只有本人且未指定年级/班级）的资源不参与统计，
    包括个人目录自动登记的私有记录——它们不是"共享出来的"资源。
    """
    user = get_current_user(request)
    username = user.get("username", "")
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    # M6 补漏: GET 不做破坏性清理（与课程侧同口径）——文件一时不可达即删共享行
    # 会联动误删绑定/日志/成绩; 脏行由启动任务与后台清理负责, 统计容忍短暂残留。

    # 排除共享给自己的记录（私有登记 / 仅共享给自己）
    _not_self_only = (
        "NOT (s.share_scope='teacher'"
        " AND COALESCE(s.target_grade,'')=''"
        " AND COALESCE(s.target_class,'')=''"
        " AND s.target_users = s.owner_username)"
    )
    if role == 0:
        where_sql, params = _not_self_only, []
    else:
        where_sql, params = f"s.owner_username=? AND {_not_self_only}", [username]

    try:
        agg_rows = execute_query_dict(
            f"""SELECT s.id AS resource_id, s.resource_type, s.file_name, s.owner_username,
                       COUNT(v.id) AS total_views,
                       COUNT(DISTINCT v.student_username) AS unique_viewers
                FROM shared_resources s
                LEFT JOIN resource_view_logs v
                       ON v.resource_type = s.resource_type AND v.resource_id = s.id
                WHERE {where_sql}
                GROUP BY s.id, s.resource_type, s.file_name, s.owner_username
                ORDER BY total_views DESC, s.id DESC""",
            tuple(params),
        )

        # 每个资源最近一次查看（单条窗口函数查询 + 关联学生姓名）
        last_rows = execute_query_dict(
            """SELECT t.resource_type, t.resource_id, t.student_username,
                      COALESCE(u.name, '') AS student_name, t.viewed_at
               FROM (
                   SELECT resource_type, resource_id, student_username, viewed_at,
                          ROW_NUMBER() OVER (
                              PARTITION BY resource_type, resource_id
                              ORDER BY viewed_at DESC, id DESC
                          ) AS rn
                   FROM resource_view_logs
               ) t
               LEFT JOIN users u ON u.username = t.student_username
               WHERE t.rn = 1""",
        )
    except Exception as e:
        logger.warning(f"聚合资源浏览统计失败: {e}")
        raise HTTPException(status_code=500, detail="统计查询失败")

    last_map = {(r["resource_type"], r["resource_id"]): r for r in last_rows}
    resources = []
    for r in agg_rows:
        last = last_map.get((r["resource_type"], r["resource_id"]))
        resources.append({
            "id": r["resource_id"],
            "resource_name": r["file_name"],
            "resource_type": r["resource_type"],
            "owner": r["owner_username"],
            "total_views": r["total_views"],
            "unique_viewers": r["unique_viewers"],
            "last_view_time": (last["viewed_at"] if last else "") or "",
            "last_view_student": (last["student_name"] or last["student_username"]) if last else "",
        })
    return {"resources": resources, "total": len(resources)}


# ═══════════════════════════════════════════════════════════
# 学生个人资源浏览统计（自己查看自己的）
# ═══════════════════════════════════════════════════════════

@router.get("/tracking/my-view-stats", summary="学生个人资源浏览统计")
async def get_my_view_stats(request: Request):
    """获取当前学生自己的资源浏览统计数据"""
    user = get_current_user(request)
    username = user.get("username", "")
    role = user.get("role", 2)

    if role != 2:
        return {"total_views": 0, "unique_html": 0, "unique_download": 0, "total_reward_points": 0}

    total_row = execute_query_one(
        "SELECT COUNT(*) as cnt FROM resource_view_logs WHERE student_username=?",
        (username,),
    )
    total_views = total_row["cnt"] if total_row else 0

    html_row = execute_query_one(
        "SELECT COUNT(DISTINCT resource_id) as cnt FROM resource_view_logs WHERE student_username=? AND resource_type='html' AND resource_id>0",
        (username,),
    )
    unique_html = html_row["cnt"] if html_row else 0

    dl_row = execute_query_one(
        "SELECT COUNT(DISTINCT resource_id) as cnt FROM resource_view_logs WHERE student_username=? AND resource_type='download' AND resource_id>0",
        (username,),
    )
    unique_download = dl_row["cnt"] if dl_row else 0

    points_row = execute_query_one(
        """SELECT COALESCE(SUM(points), 0) as total
           FROM activity_rewards
           WHERE student_username=? AND activity_type='resource_view'""",
        (username,),
    )
    total_reward_points = points_row["total"] if points_row else 0

    return {
        "total_views": total_views,
        "unique_html": unique_html,
        "unique_download": unique_download,
        "total_reward_points": total_reward_points,
    }


# ═══════════════════════════════════════════════════════════
# 教师端：按知识点维度查看全班统计
# ═══════════════════════════════════════════════════════════

@router.get("/tracking/kp-view-stats/{kp_id}", summary="获取知识点绑定的资源浏览统计")
async def get_kp_view_stats(kp_id: int, request: Request):
    """教师查看指定知识点下所有 HTML/下载资源的浏览统计"""
    user = get_current_user(request)
    role = user.get("role", 2)
    username = user.get("username", "")
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    bindings = execute_query_dict(
        """SELECT cb.id as binding_id, cb.resource_type, cb.resource_id,
                  COALESCE(sr.file_name, '') as resource_name,
                  COALESCE(sr.owner_username, '') as owner_username
           FROM curriculum_bindings cb
           LEFT JOIN shared_resources sr ON cb.resource_id=sr.id AND cb.resource_type=sr.resource_type
           WHERE cb.knowledge_point_id=? AND cb.resource_type IN ('html', 'download')
           ORDER BY cb.sort_order, cb.id""",
        (kp_id,),
    )

    result = []
    for b in bindings:
        # 教师只看自己共享的资源（管理员不限），与"查看学生"同口径；
        # 否则这里能顺手读到同事资源的浏览次数
        if role != 0 and (b.get("owner_username") or "") != username:
            continue
        stats = get_resource_view_stats_sync(b["resource_type"], b["resource_id"])
        result.append({
            "binding_id": b["binding_id"],
            "resource_type": b["resource_type"],
            "resource_id": b["resource_id"],
            "resource_name": b["resource_name"] or f"[{b['resource_type']}:{b['resource_id']}]",
            "owner": b.get("owner_username") or "",
            **stats,
        })

    return {"resources": result, "total": len(result)}


def get_resource_view_stats_sync(resource_type: str, resource_id: int) -> dict[str, Any]:
    """同步版本获取资源查看统计"""
    try:
        total = execute_query_one(
            "SELECT COUNT(*) as cnt FROM resource_view_logs WHERE resource_type=? AND resource_id=?",
            (resource_type, resource_id),
        )
        unique = execute_query_one(
            "SELECT COUNT(DISTINCT student_username) as cnt FROM resource_view_logs WHERE resource_type=? AND resource_id=?",
            (resource_type, resource_id),
        )
        last = execute_query_one(
            "SELECT student_username, viewed_at FROM resource_view_logs WHERE resource_type=? AND resource_id=? ORDER BY viewed_at DESC LIMIT 1",
            (resource_type, resource_id),
        )
        return {
            "total_views": total["cnt"] if total else 0,
            "unique_viewers": unique["cnt"] if unique else 0,
            "last_view": last,
        }
    except Exception:
        return {"total_views": 0, "unique_viewers": 0, "last_view": None}


# ═══════════════════════════════════════════════════════════
# 教师端：按班级维度统计资源浏览情况
# ═══════════════════════════════════════════════════════════

@router.get("/tracking/resource-view-students", summary="查看哪些学生看了某个资源")
async def get_resource_view_students(
    request: Request,
    resource_type: str = Query(...),
    resource_id: int = Query(...),
    status_filter: str = Query("viewed", description="viewed=已浏览 / unviewed=未浏览 / all=全部"),
):
    """获取某个资源的学生浏览情况（已浏览 / 未浏览 / 全部）。

    权限（与活动监控一致）：教师只能看**自己共享**的资源，且只统计**本人任教班级**的
    学生；管理员不限。旧实现只校验了"是教师"，任何老师传任意 (type,id) 都能列出
    全校看过该资源的学生，属于越权读取。

    未浏览 = 名册（教师=本人任教班级，管理员=全部在读学生）减去已浏览的人，
    这样老师一眼能看出"谁还没看"。
    """
    user = get_current_user(request)
    role = user.get("role", 2)
    username = user.get("username", "")
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    share = execute_query_dict(
        "SELECT owner_username, file_name FROM shared_resources WHERE id=? AND resource_type=?",
        (resource_id, resource_type),
    )
    if not share:
        raise HTTPException(status_code=404, detail="资源不存在")
    if role != 0 and (share[0].get("owner_username") or "") != username:
        raise HTTPException(status_code=403, detail="只能查看自己共享的资源")

    rows = execute_query_dict(
        """SELECT rvl.student_username, u.name as student_name,
                  COUNT(*) as view_count, MAX(rvl.viewed_at) as last_viewed
           FROM resource_view_logs rvl
           LEFT JOIN users u ON rvl.student_username = u.username
           WHERE rvl.resource_type=? AND rvl.resource_id=?
           GROUP BY rvl.student_username
           ORDER BY last_viewed DESC""",
        (resource_type, resource_id),
    )

    if status_filter not in ("viewed", "unviewed", "all"):
        raise HTTPException(status_code=400, detail="status_filter 只能是 viewed / unviewed / all")

    # 名册：教师=本人任教班级，管理员=全部在读学生
    from backend.permission_service import attach_student_info, get_students_in_scope
    roster = get_students_in_scope(username)

    # 学生明细补年级班级(原本只有学号+姓名)
    attach_student_info(rows, key="student_username", prefix="student_")
    viewed_names = {r.get("student_username") for r in rows}

    # 教师只看本人任教班级的学生（管理员看全部浏览记录，含已离册学生）
    if role != 0:
        scope = {s["username"] for s in roster}
        rows = [r for r in rows if r.get("student_username") in scope]

    for r in rows:
        r["viewed"] = True

    # 未浏览：名册里没出现在浏览记录中的人
    unviewed = [{
        "student_username": s["username"],
        "student_name": s.get("name") or s["username"],
        "student_grade": s.get("grade") or "",
        "student_class_name": str(s.get("class") or ""),
        "view_count": 0,
        "last_viewed": "",
        "viewed": False,
    } for s in roster if s["username"] not in viewed_names]

    if status_filter == "viewed":
        students = rows
    elif status_filter == "unviewed":
        students = unviewed
    else:
        students = rows + unviewed

    return {
        "students": students,
        "total": len(students),
        "viewed_count": len(rows),
        "unviewed_count": len(unviewed),
        "total_views": sum(int(r.get("view_count") or 0) for r in rows),
        "resource_name": share[0].get("file_name") or "",
    }


# ═══════════════════════════════════════════════════════════
# 教师端：按知识点查看学生浏览明细
# ═══════════════════════════════════════════════════════════

@router.get("/tracking/kp-student-views/{kp_id}", summary="获取某个知识点下所有学生的资源浏览明细")
async def get_kp_student_views(kp_id: int, request: Request):
    """获取指定知识点下所有资源被哪些学生查看了"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    # 获取该知识点下所有绑定的资源
    bindings = execute_query_dict(
        "SELECT id as binding_id, resource_type, resource_id FROM curriculum_bindings WHERE knowledge_point_id=? AND resource_type IN ('html', 'download')",
        (kp_id,),
    )

    if not bindings:
        return {"students": [], "total": 0}

    # 构建 IN 子句
    conditions = []
    params: list[Any] = []
    for b in bindings:
        conditions.append("(resource_type=? AND resource_id=?)")
        params.extend([b["resource_type"], b["resource_id"]])

    sql = f"""SELECT rvl.student_username, u.name as student_name,
                     rvl.resource_type, rvl.resource_id,
                     rvl.source, rvl.file_path,
                     MIN(rvl.viewed_at) as first_viewed,
                     MAX(rvl.viewed_at) as last_viewed,
                     COUNT(*) as view_count
              FROM resource_view_logs rvl
              LEFT JOIN users u ON rvl.student_username = u.username
              WHERE ({' OR '.join(conditions)})
              GROUP BY rvl.student_username, rvl.resource_type, rvl.resource_id
              ORDER BY last_viewed DESC"""

    rows = execute_query_dict(sql, tuple(params))

    return {"students": rows, "total": len(rows)}


# ═══════════════════════════════════════════════════════════
# 教师端：按班级/年级统计资源浏览情况（仪表盘用）
# ═══════════════════════════════════════════════════════════

@router.get("/tracking/resource-view-dashboard", summary="资源浏览仪表盘数据")
async def get_resource_view_dashboard(
    request: Request,
    grade: str = Query(default=""),
    class_name: str = Query(default=""),
    days: int = Query(default=7, alias="days"),
):
    """获取资源浏览的概要数据，供教师仪表盘使用"""
    user = get_current_user(request)
    role = user.get("role", 2)
    username = user.get("username", "")
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    # 时间范围
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

    # 如果是指定年级/班级，先查出该班所有学生
    student_cond = "1=1"
    params: list[Any] = [cutoff]
    if grade and class_name:
        student_cond = "u.grade=? AND u.class=?"
        params.extend([grade, class_name])

    # 老师只能看自己班级的，如果是教师角色，通过 teacher_assignments 过滤
    if role == 1:
        if grade and class_name:
            student_cond += " AND EXISTS (SELECT 1 FROM teacher_assignments ta JOIN grades g ON ta.grade_id=g.id WHERE ta.teacher_username=? AND g.name=? AND (ta.class_id IS NULL OR ta.class_id IN (SELECT id FROM classes WHERE display_name=?)))"
            params.extend([username, grade, class_name])
        else:
            student_cond = "EXISTS (SELECT 1 FROM teacher_assignments ta JOIN grades g ON ta.grade_id=g.id WHERE ta.teacher_username=? AND g.name=u.grade AND (ta.class_id IS NULL OR ta.class_id IN (SELECT id FROM classes c WHERE c.display_name=u.class)))"
            params.append(username)

    sql = f"""SELECT COUNT(DISTINCT rvl.student_username) as active_students,
                     COUNT(*) as total_views,
                     COUNT(DISTINCT rvl.resource_id) as viewed_resources
              FROM resource_view_logs rvl
              JOIN users u ON rvl.student_username = u.username
              WHERE rvl.viewed_at >= ? AND {student_cond}"""

    row = execute_query_one(sql, tuple(params))
    if not row:
        return {"active_students": 0, "total_views": 0, "viewed_resources": 0}

    return {
        "active_students": row["active_students"],
        "total_views": row["total_views"],
        "viewed_resources": row["viewed_resources"],
    }


# ═══════════════════════════════════════════════════════════
# AI 资源使用诊断（只读生成；口径与资源浏览统计页一致）
# ═══════════════════════════════════════════════════════════

@router.get("/tracking/ai/resource-usage-report", summary="AI 生成资源使用诊断")
async def ai_resource_usage_report(
    request: Request,
    days: int = Query(30, ge=7, le=90, description="统计天数"),
    course_id: int = Query(0, ge=0, description="课程 ID，0=全部"),
    kp_id: int = Query(0, ge=0, description="知识点 ID，0=全部"),
    refresh: int = Query(0, ge=0, le=1, description="1=强制重新生成"),
):
    user = get_current_user(request)
    role = int(user.get("role", 2))
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可查看")

    cid = course_id or 0
    kid = kp_id or 0
    scope_key = f"res:v1:{user['username']}:{days}:{cid or '-'}:{kid or '-'}"

    from backend.ai_task_util import cached_report
    if not refresh:
        cached = cached_report("resource_usage_report", scope_key, max_age_hours=2)
        if cached:
            meta = cached.get("meta") or {}
            return {
                "cached": True,
                "report": cached.get("content") or "",
                "report_id": cached.get("id"),
                "generated_at": cached.get("created_at") or "",
                "scope": meta.get("scope") or {},
                "summary": meta.get("summary") or {},
                "sources": meta.get("sources") or [],
            }

    from backend.resource_usage_service import build_resource_usage_snapshot
    snap = build_resource_usage_snapshot(user, days, cid, kid)
    if int(snap["resource_count"]) <= 0:
        return {
            "empty": True,
            "message": "该范围内没有可统计的共享资源",
            "scope": {"scope_text": snap["scope_text"], "days": days},
        }

    hot_lines = "\n".join(
        f"{r['name']}｜{r['type']}｜{r['viewers']}｜{r['views']}｜{r['last_view'] or '-'}"
        for r in snap["hot"]
    ) or "（无）"
    cold_lines = "\n".join(
        f"{r['name']}｜{r['type']}｜{r['owner'] or '-'}" for r in snap["cold"]
    ) or "（无）"
    low_lines = "\n".join(
        f"{r['name']}｜{r['viewers']}｜"
        f"{round(r['viewers'] * 100.0 / snap['active_students'], 1) if snap['active_students'] else 0}%｜"
        f"{r['last_view'] or '-'}"
        for r in snap["low"]
    ) or "（无）"
    stale_lines = "\n".join(
        f"{r['name']}｜{r['last_view']}" for r in snap["stale"]
    ) or "（无）"
    gap_lines = "\n".join(
        f"{g['name']}｜{g['bindings']}｜{g['views']}" for g in snap["gaps"]
    ) or "（无）"

    summary = {
        "resource_count": snap["resource_count"],
        "viewed_count": snap["viewed_count"],
        "zero_count": snap["zero_count"],
        "active_students": snap["active_students"],
        "total_views": snap["total_views"],
        "per_capita": snap["per_capita"],
    }

    from backend.ai_budget import budget
    from backend.prompts import build_ai_role
    from backend.prompts.resource_usage import RESOURCE_USAGE_PROMPT

    ai_role = build_ai_role(style="熟悉教学资源分析的")
    prompt = f"{ai_role}\n\n" + RESOURCE_USAGE_PROMPT.format(
        scope_text=snap["scope_text"],
        days=days,
        resource_count=snap["resource_count"],
        viewed_count=snap["viewed_count"],
        zero_count=snap["zero_count"],
        active_students=snap["active_students"],
        total_views=snap["total_views"],
        per_capita=snap["per_capita"],
        hot_lines=hot_lines,
        cold_lines=cold_lines,
        low_lines=low_lines,
        stale_lines=stale_lines,
        gap_lines=gap_lines,
        quality_note=snap["quality_note"] or "无",
    )

    from backend.ai_task_util import submit_report_task
    task_id = await submit_report_task(
        description="AI 资源使用诊断",
        prompt=prompt,
        dedupe_key=scope_key,
        cache_kind="resource_usage_report",
        cache_scope=scope_key,
        created_by=user["username"],
        max_concurrent=2,
        max_tokens=budget("resource_usage_report"),
        temperature=0.2,
        reuse_completed=not bool(refresh),
        cache_meta={
            "scope": {
                "scope_text": snap["scope_text"],
                "days": days,
                "course_id": cid,
                "kp_id": kid,
            },
            "summary": summary,
            "sources": snap["sources"],
            "tables": snap["tables"],
        },
    )
    return {
        "cached": False,
        "task_id": task_id,
        "scope": {
            "scope_text": snap["scope_text"],
            "days": days,
            "course_id": cid,
            "kp_id": kid,
        },
        "summary": summary,
        "sources": snap["sources"],
    }


@router.get("/tracking/ai/resource-usage-report/export", summary="导出资源使用诊断为 Word")
async def export_ai_resource_usage_report(
    request: Request,
    days: int = Query(30, ge=7, le=90),
    course_id: int = Query(0, ge=0),
    kp_id: int = Query(0, ge=0),
    report_id: int = Query(0, ge=0, description="页面生成的报告 ID"),
):
    user = get_current_user(request)
    role = int(user.get("role", 2))
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可导出")

    cid = course_id or 0
    kid = kp_id or 0
    scope_key = f"res:v1:{user['username']}:{days}:{cid or '-'}:{kid or '-'}"

    from backend.ai_report_cache import docx_response, get_latest_report, get_report
    if report_id:
        report = get_report(report_id, user["username"], role, kind="resource_usage_report")
    else:
        report = get_latest_report("resource_usage_report", scope_key, max_age_hours=24)
    if not report:
        raise HTTPException(status_code=409, detail="请先在页面生成 AI 资源诊断，再导出")

    meta = report.get("meta") or {}
    scope_text = str((meta.get("scope") or {}).get("scope_text") or "资源使用")
    title = f"{scope_text} 资源使用诊断"
    subtitle = f"统计周期：近 {days} 天 · AI 生成，仅供教学参考"
    filename = f"资源使用诊断_{scope_text}_{days}天.docx"
    return docx_response(
        title, subtitle, report.get("content") or "", filename,
        tables=meta.get("tables") or [],
    )
