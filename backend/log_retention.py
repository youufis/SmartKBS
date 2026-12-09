# -*- coding: utf-8 -*-
"""业务日志表保留策略: 启动 60s 后首跑 + 每 24h 定期清理, 防只增不删

保留窗设置偏保守(考勤视图依赖 login_logs、资源统计依赖 resource_view_logs):
- config_sync_logs  30 天
- login_logs       180 天
- resource_view_logs 365 天
- notifications     90 天(仅已读, 未读永不清理)
- ai_reports        90 天(AI 只读报告正文与导出元数据)
"""
import re as _re
import threading
import time as _time
from datetime import datetime, timedelta

from backend.database import get_connection
from backend.logger import logger


def _state_get(key: str):
    """读 system_state 里上次报告过的结果签名(表缺失/异常时按"从未报告"处理)"""
    try:
        with get_connection() as conn:
            row = conn.execute("SELECT value FROM system_state WHERE key=?", (key,)).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def _state_set(key: str, value: str) -> None:
    try:
        with get_connection() as conn:
            conn.execute(
                """INSERT INTO system_state (key, value, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (key, value, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            conn.commit()
    except Exception:
        pass


def _log_if_changed(key: str, signature: str, message: str) -> None:
    """例行维护日志: 结果与上次不同时才 INFO 提示, 重复出现只写文件(DEBUG)。

    后台任务每 24h 跑一次, 数值长期不变(例如某个学生有一条无流水的积分汇总)时,
    每次都往控制台刷一条同内容的日志没有意义。
    """
    if _state_get(key) == signature:
        logger.debug(message + " (与上次一致, 已在文件日志降级)")
        return
    _state_set(key, signature)
    logger.info(message)


_ITEMS = [
    # B1: 原候选列名(synced_at/created_at/timestamp/log_time)在该表里一个都不存在,
    # _pick_col 返回 None -> 该条目被静默跳过, 30 天保留从不执行。真实列为
    # first_sync/last_sync(本地时间字符串, 与 datetime.now() 同基准)。
    ("config_sync_logs", ("last_sync", "first_sync"), 30, ""),
    ("login_logs", ("login_time",), 180, ""),
    ("resource_view_logs", ("viewed_at",), 365, ""),
    ("notifications", ("created_at",), 90, "is_read=1"),
    # AI 只读报告：表由 ai_report_cache 首次生成时懒创建，不存在时 _pick_col 自动跳过
    ("ai_reports", ("created_at",), 90,
     "kind IN ('participation_report','supervision_report','resource_usage_report','notification_summary')"),
]


def _pick_col(conn, table, candidates):
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)]
    except Exception:
        return None
    for c in candidates:
        if c in cols:
            return c
    return None


def _dedupe_view_logs() -> None:
    """清理历史双写产生的「同人+同资源+同秒」重复浏览记录(保留信息最全的一条):
    优先保留带 knowledge_point/binding 上下文或非 direct 来源, 再按最小 id; 幂等安全"""
    try:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT id, student_username, resource_type, resource_id, file_path, viewed_at,"
                " source, knowledge_point_id, binding_id FROM resource_view_logs"
            ).fetchall()
            groups: dict = {}
            for r in rows:
                key = (r[1], r[2], r[3] or 0, r[4] or "", r[5])
                groups.setdefault(key, []).append(r)
            to_delete = []
            for members in groups.values():
                if len(members) < 2:
                    continue
                def rank(m):
                    return (1 if m[7] else 0, 1 if m[8] else 0, 1 if (m[6] or "") != "direct" else 0, -m[0])
                keep = max(members, key=rank)
                to_delete.extend([m[0] for m in members if m[0] != keep[0]])
            if to_delete:
                ph = ",".join("?" * len(to_delete))
                conn.execute("DELETE FROM resource_view_logs WHERE id IN (%s)" % ph, tuple(to_delete))
                conn.commit()
                logger.info(f"[log_retention] resource_view_logs 清理历史双写重复 {len(to_delete)} 条")
    except Exception as e:
        logger.warning(f"[log_retention] 浏览日志去重失败: {e}")


def _repair_view_logs_provenance() -> None:
    """资源浏览记录的归属修复（幂等，只动"任何资源级统计都够不着"的数据）：

    1) binding_id 指向已删除的 curriculum_bindings -> 置回 NULL。
       这类行是按 binding_id 维度排查时的黑洞；置空后它与"后端兜底/共享页埋点"写出的
       记录同构，由资源级口径统一处理。
    2) resource_id > 0 但对应 shared_resources 行已不存在 -> 删除整行。
       这是删除资源时按类型过滤漏删留下的悬空记录，教师端任何页面都看不到它，
       却仍计入学生画像的浏览次数。resource_id<=0 的行不在此列（学生打开自己目录下
       未登记成共享的文件，仍是有意义的浏览事件，保留）。
    """
    try:
        with get_connection() as conn:
            cur = conn.execute(
                """UPDATE resource_view_logs SET binding_id = NULL
                   WHERE binding_id IS NOT NULL
                     AND NOT EXISTS (SELECT 1 FROM curriculum_bindings cb
                                     WHERE cb.id = resource_view_logs.binding_id)"""
            )
            unstuck = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            dangling = conn.execute(
                """SELECT COUNT(*) FROM resource_view_logs v
                   WHERE v.resource_id > 0
                     AND NOT EXISTS (SELECT 1 FROM shared_resources s
                                     WHERE s.id = v.resource_id)"""
            ).fetchone()[0]
            if dangling:
                conn.execute(
                    """DELETE FROM resource_view_logs
                       WHERE resource_id > 0
                         AND NOT EXISTS (SELECT 1 FROM shared_resources s
                                         WHERE s.id = resource_view_logs.resource_id)""")
            conn.commit()
        if unstuck or dangling:
            _log_if_changed(
                "view_logs_provenance", f"{unstuck}/{dangling}",
                f"[log_retention] 浏览记录归属修复: 失效 binding 置空 {unstuck} 条, "
                f"清理悬空(资源已删)记录 {dangling} 条",
            )
    except Exception as e:
        logger.warning(f"[log_retention] 浏览记录归属修复失败: {e}")


def _maintain_exam_attempts() -> None:
    """考试尝试维护(X1/X4):
    - 超 24h 未完结的 in_progress/grading → expired
    - 确保"同一考试同一学生至多一条进行中"部分唯一索引存在
    """
    try:
        from backend.question_db import get_connection as _qconn
        with _qconn() as conn:
            cutoff = (datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
            cur = conn.execute(
                "UPDATE exam_attempts SET status='expired' WHERE status IN ('in_progress','grading') AND started_at < ?",
                (cutoff,),
            )
            if cur.rowcount:
                logger.info(f"[log_retention] exam_attempts 超期未完结尝试置为 expired: {cur.rowcount} 条")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_ea_one_active ON exam_attempts(exam_id, student_username) "
                "WHERE status IN ('in_progress','grading')"
            )
            conn.commit()
    except Exception as e:
        logger.warning(f"[log_retention] exam_attempts 维护失败: {e}")


def _maintain_question_media() -> None:
    """题库配图磁盘维护(Q6) —— 规矩只有一条：**只有题目被删除，才允许动它的配图**。

    这里只做三件事，全是"加"或"清除已归档"，绝不按年龄或清单差异删在用的图：
    - ``question_media/.archived/`` 里超过 30 天的归档目录物理清除（删除题目时先把配图
      归档，留 30 天恢复窗口）；清除前逐个目录落一行审计日志，事后查得到删了什么。
    - 已删除（``status='deleted'``）却还留着配图目录的题，目录移入归档。空目录直接回收，
      不生成归档条目 —— 历史上 ``question_media/1`` 每轮被重建又被归档，攒了几十个空壳。
    - 把"图在盘上、manifest 却丢了"的题重新挂接回去（纯修复，不删任何文件）。

    2026-11-07 起**不再调用** ``sweep_orphan_dirs``（按目录年龄回收孤儿目录）与
    ``sweep_stale_files``（按 manifest 差异回收残留文件）：两者都只按"当前题库状态"判断
    归属，看不见题池快照 / 考试 / 练习 / 错题本这些第二引用方，题目一改状态图就先没、
    引用还留着（排查 ``question_media/902`` 缺图时确认：11-01 清了 8 项 6.6MB、
    11-06 19:34 清了 24 项 23.4MB，是这台机器上唯一带真实图片体量的清除）。
    要腾磁盘请人工显式调用这两个函数，先核对引用面。
    """
    import os
    import shutil
    import time

    try:
        from backend.question_db import execute_query as q_exec
        from backend.question_db import execute_update as q_update
        from backend.question_media import (
            archive_bank_dir,
            dump_json,
            media_root,
            plan_salvage,
            _safe_token,
        )
        root = media_root()
        if not root.exists():
            return
        month_ago = time.time() - 30 * 86400
        freed = 0
        removed = 0

        def _dir_size(path):
            total = 0
            for dp, _dirs, files in os.walk(path):
                for f in files:
                    try:
                        total += os.path.getsize(os.path.join(dp, f))
                    except OSError:
                        pass
            return total

        archived = root / ".archived"
        if archived.exists():
            purged: list[str] = []
            for name in sorted(os.listdir(archived)):
                p = archived / name
                try:
                    if not (p.is_dir() and p.stat().st_mtime < month_ago):
                        continue
                    files = sorted(f.name for f in p.rglob("*") if f.is_file())
                    size = _dir_size(p)
                    freed += size
                    shutil.rmtree(p, ignore_errors=True)
                    removed += 1
                    head = ",".join(n[:12] for n in files[:3])
                    purged.append(f"{name}[{len(files)}张 {size // 1024}KB {head}]")
                except OSError:
                    continue
            if purged:
                more = f" …共 {len(purged)} 个" if len(purged) > 20 else ""
                logger.info(f"[log_retention] 配图归档到期清除: "
                            f"{'; '.join(purged[:20])}{more}")

        # 收敛历史状态：只认 deleted 这一个状态。``status <> 'active'`` 会把将来新增的
        # 待审/停用等状态一并当成"已删除"顺手删图，正是误删入口。删除路径本身已在
        # delete 时归档（question_router._archive_media_dir）。
        soft_deleted = [str(r["id"]) for r in q_exec("SELECT id FROM question_bank WHERE status='deleted'")]
        for sid in soft_deleted:
            try:
                if archive_bank_dir(_safe_token(sid)):
                    removed += 1
            except OSError:
                continue

        rows = [dict(r) for r in q_exec(
            "SELECT id, media_files, media_placeholders FROM question_bank")]

        # 先把"图片在盘上、manifest 却丢了"的题救回来（历史上 media_files 被后续写库
        # 覆盖成空数组的题就是这种），剩下的才允许进归档
        salvaged = 0
        for r in rows:
            try:
                d = root / str(r["id"])
                if not d.is_dir():
                    continue
                names = sorted(f.name for f in d.iterdir() if f.is_file())
                plan = plan_salvage(r["id"], r.get("media_placeholders"),
                                    r.get("media_files"), names)
                if plan:
                    merged = _as_list_json(r.get("media_files")) + plan
                    q_update("UPDATE question_bank SET media_files=? WHERE id=?",
                             (dump_json(merged), r["id"]))
                    r["media_files"] = dump_json(merged)
                    salvaged += len(plan)
            except Exception:
                continue
        if salvaged:
            logger.info(f"题库配图对账: 重新挂接 {salvaged} 张丢失引用的配图")

        if removed:
            logger.info(f"题库配图维护: 归档/清除 {removed} 项, 释放 {freed / 1048576:.1f}MB")
    except Exception as e:
        logger.warning(f"题库配图治理失败: {e}")


# 白板素材（question_media/whiteboard_assets）孤儿回收:
# 这些图**不是**用完即弃的临时文件 —— 快照里只存 URL，历史板书回看/导出/学生端
# 全靠它们，所以绝不能像 temp_uploads 那样「超 24h 就删」。
# 只回收「任何白板快照都不再引用」且已晾够 _WB_ASSET_IDLE_DAYS 天的文件。
_WB_ASSET_IDLE_DAYS = 30
_WB_ASSET_NAME_RE = _re.compile(r"^[a-f0-9]{64}\.(?:png|jpg)$")
_WB_ASSET_REF_RE = _re.compile(r"[a-f0-9]{64}\.(?:png|jpg)")


def _wb_referenced_assets() -> set[str] | None:
    """收集所有白板快照里出现过的素材文件名；读库失败返回 None（调用方放弃清理）"""
    try:
        rows = []
        with get_connection() as conn:
            for sql in (
                "SELECT snapshot_data FROM whiteboard_pages WHERE snapshot_data LIKE '%whiteboard_assets%'",
                "SELECT self_snapshot FROM whiteboard_room_members "
                "WHERE self_snapshot LIKE '%whiteboard_assets%'",
            ):
                try:
                    rows.extend(conn.execute(sql).fetchall())
                except Exception:
                    continue
    except Exception as e:
        logger.warning(f"[log_retention] 读取白板快照失败，跳过素材回收: {e}")
        return None
    refs: set[str] = set()
    for row in rows:
        try:
            refs.update(_WB_ASSET_REF_RE.findall(row[0] or ""))
        except Exception:
            continue
    return refs


def _maintain_whiteboard_assets() -> None:
    """白板素材孤儿回收：只删「无快照引用 + 超过 30 天」的文件

    上传接口按内容哈希命名、同图只存一份，所以被引用过的文件永远会被上面那批快照保住；
    真正能删的只有「传了但白板后来没保留」的残留。30 天与题库配图的孤儿口径一致，
    也给「快照尚在内存、还没落库」的极端情况留足余量。
    """
    import os
    import time

    try:
        from backend.api.whiteboard_router import WB_ASSET_DIR
    except Exception as e:
        logger.warning(f"[log_retention] 白板素材目录不可用，跳过回收: {e}")
        return

    if not WB_ASSET_DIR.is_dir():
        return

    refs = _wb_referenced_assets()
    if refs is None:
        return

    cutoff = time.time() - _WB_ASSET_IDLE_DAYS * 86400
    removed = 0
    freed = 0
    for path in WB_ASSET_DIR.iterdir():
        try:
            if not path.is_file() or not _WB_ASSET_NAME_RE.match(path.name):
                continue
            if path.name in refs:
                continue
            st = path.stat()
            if st.st_mtime >= cutoff:
                continue
            path.unlink()
            removed += 1
            freed += st.st_size
        except OSError:
            # Windows 上刚被读过的文件可能删不掉，下一轮再试
            continue

    if removed:
        logger.info(
            f"[log_retention] 白板素材孤儿回收 {removed} 张，释放 {freed / 1048576:.1f}MB"
            f"（保留被 {len(refs)} 张快照引用的素材）"
        )


def _as_list_json(raw):
    """media_files 字段的 JSON 兼容层（字符串/列表 → 字典列表）"""
    import json as _json
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if not raw:
        return []
    try:
        parsed = _json.loads(raw)
    except (ValueError, TypeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _quest_rows_raw():
    """闯关题库的 media 字段（主库；读不到就返回空，宁可不清理也不能误删）"""
    try:
        from backend.database import execute_query as main_exec
        return [dict(r) if not isinstance(r, dict) else r
                for r in (main_exec("SELECT id, media_files FROM quest_question_bank") or [])]
    except Exception:
        return []


def _quest_known_ids() -> set[str]:
    return {str(r.get("id")) for r in _quest_rows_raw() if r.get("id") is not None}


def _quest_referenced_files() -> set[str]:
    out: set[str] = set()
    for r in _quest_rows_raw():
        for item in _json_rows(r.get("media_files")):
            url = str(item.get("url", ""))
            if url:
                out.add(url.rstrip("/").split("/")[-1])
    return out


def _json_rows(raw):
    """JSON 字段兼容层（字符串/列表都归一成列表）"""
    import json as _json
    if not raw:
        return []
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    try:
        parsed = _json.loads(raw)
    except (ValueError, TypeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _check_question_references() -> None:
    """引用一致性巡检(Q3): 只记录告警不自动改数据, 便于及时发现"题目已删但仍被考试/练习引用" """
    try:
        from backend.question_db import execute_query as q_exec
        bad_exam = q_exec(
            """SELECT DISTINCT eq.exam_id, e.title AS exam_title, eq.question_id
               FROM exam_questions eq
               JOIN exams e ON e.id = eq.exam_id
               JOIN question_bank qb ON qb.id = eq.question_id
               WHERE qb.status <> 'active'"""
        )
        bad_practice = q_exec(
            """SELECT DISTINCT psq.session_id, ps.title AS session_title, psq.question_id
               FROM practice_session_questions psq
               JOIN practice_sessions ps ON ps.id = psq.session_id
               JOIN question_bank qb ON qb.id = psq.question_id
               WHERE qb.status <> 'active'"""
        )
        for r in bad_exam:
            logger.warning(
                f"[log_retention] 数据一致性: 考试「{r['exam_title']}」(id={r['exam_id']}) "
                f"仍引用已删除题目 id={r['question_id']}, 该题会在组卷/答卷中被跳过"
            )
        for r in bad_practice:
            logger.warning(
                f"[log_retention] 数据一致性: 练习「{r['session_title']}」(id={r['session_id']}) "
                f"仍引用已删除题目 id={r['question_id']}"
            )
    except Exception as e:
        logger.warning(f"[log_retention] 引用一致性巡检失败: {e}")


def _reconcile_points_and_badges() -> None:
    """R6/R10 日常维护:
    - student_total_points 与 activity_rewards 对账(删活动会删奖励流水但没人重算汇总, 排行榜会长期虚高)
    - 对近 7 天有积分变动的学生做一次全量徽章检测(事件驱动的增量兜底)
    """
    try:
        from backend.reward_engine import reconcile_student_totals
        res = reconcile_student_totals(auto_fix=True)
        if res.get("mismatch") or res.get("orphan"):
            _log_if_changed(
                "log_retention:points_reconcile",
                f"mismatch={res['mismatch']},orphan={res['orphan']}",
                f"[log_retention] 积分对账: 校正 {res['mismatch']} 人, 清理无流水汇总 {res['orphan']} 人 "
                f"(共检查 {res['checked']}), 样例={res['samples'][:3]}",
            )
    except Exception as e:
        logger.warning(f"[log_retention] 积分对账失败: {e}")

    try:
        from backend.database import execute_query as dbq
        from backend.title_system import check_and_unlock_badges, update_subject_question_counts
        rows = dbq(
            """SELECT DISTINCT student_username FROM activity_rewards
               WHERE created_at >= datetime('now', '-7 day')"""
        ) or []
        students = [r[0] for r in rows if r[0]]
        unlocked = 0
        subject_up = 0
        for stu in students[:800]:          # 单次上限, 避免凌晨任务跑太久
            try:
                if check_and_unlock_badges(stu):
                    unlocked += 1
            except Exception:
                pass
            # 学科称号：update_subject_question_counts 此前全仓唯一的触发点是
            # POST /api/rewards/update-subject-counts，而前端从来没调用过它 ——
            # 结果 478 个用户里只有 2 行学科称号记录，这个功能实际是死的。
            # 放到夜间兜底里跑，既不在答题热路径上加开销，也能让榜单有数。
            try:
                if update_subject_question_counts(stu):
                    subject_up += 1
            except Exception:
                continue
        # 解锁数为 0 属正常巡检结果, 只写文件日志; 真的新解锁了才提示
        if unlocked or subject_up:
            logger.info(f"[log_retention] 荣誉兜底: 检查 {len(students)} 人, "
                        f"新解锁徽章 {unlocked} 人, 学科称号升级 {subject_up} 人")
        elif students:
            logger.debug(f"[log_retention] 荣誉兜底完成: {len(students)} 人, 无新解锁/升级")
    except Exception as e:
        logger.warning(f"[log_retention] 徽章兜底检测失败: {e}")


def _prune_log_files() -> None:
    """日志文件兜底回收(随每日 purge 跑):
    - 迁出产生的 backend.<pid>.log 及其归档: 进程已死且 7 天未更新 -> 删
    - 除主文件 backend.log(永不自动删)外, backend* 家族按 mtime 只保留最新 8 个
    """
    import glob as _glob
    import os as _os
    try:
        from backend.config import LOG_FILES_DIR
        from backend.instance_guard import _process_alive
        d = str(LOG_FILES_DIR)
        now = _time.time()
        entries = []
        removed = 0
        for path in _glob.glob(_os.path.join(d, "backend*.log*")):
            name = _os.path.basename(path)
            if name == "backend.log":
                continue
            try:
                mt = _os.path.getmtime(path)
            except OSError:
                continue
            parts = name.split(".")
            pid = int(parts[1]) if len(parts) > 2 and parts[1].isdigit() else None
            if pid is not None and pid != _os.getpid() and not _process_alive(pid) and mt < now - 7 * 86400:
                try:
                    _os.remove(path)
                    removed += 1
                    continue
                except OSError:
                    pass
            entries.append((mt, path))
        entries.sort(reverse=True)
        # 家族硬顶跟着配置走：份数 + (day/both 下的)天数 + 6 份余量（迁出的 pid 文件及其归档），
        # 保底 8 与历史一致——否则按天保留 14 天会被这层第二天悄悄删到只剩 8 个（2026-11-19 实测）。
        try:
            from backend.logger import rotation_settings_snapshot
            _snap = rotation_settings_snapshot()
            cap = max(8, _snap["keep_count"] + (_snap["keep_days"] if _snap["mode"] in ("day", "both") else 0) + 6)
        except Exception:
            cap = 8
        for _mt, path in entries[cap:]:
            try:
                _os.remove(path)
                removed += 1
            except OSError:
                pass
        if removed:
            logger.info(f"[log_retention] 日志文件回收 {removed} 个")
    except Exception as e:
        logger.warning(f"[log_retention] 日志文件回收失败: {e}")


def purge_once() -> None:
    _dedupe_view_logs()
    _repair_view_logs_provenance()
    _maintain_exam_attempts()
    _maintain_question_media()
    _maintain_whiteboard_assets()
    _check_question_references()
    _reconcile_points_and_badges()
    _prune_log_files()
    for table, cands, days, extra in _ITEMS:
        try:
            with get_connection() as conn:
                col = _pick_col(conn, table, cands)
                if not col:
                    continue
                cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
                sql = "DELETE FROM %s WHERE %s < ?" % (table, col)
                if extra:
                    sql += " AND " + extra
                cur = conn.execute(sql, (cutoff,))
                conn.commit()
                if cur.rowcount:
                    logger.info(f"[log_retention] {table} 清理 {cur.rowcount} 条过期记录(保留 {days} 天)")
        except Exception as e:
            logger.warning(f"[log_retention] {table} 清理失败: {e}")


def _prune_chat_memory() -> None:
    """直连对话记忆的分钟级兜底清理(五道清除里的第④道)

    活跃会话由「写入即裁剪 + 读取即过期」自管，这里只负责回收
    「用户再也不回来」的死会话，保证表中数据最长存活 = TTL + 一个节拍。
    """
    try:
        from backend import chat_memory
        removed = chat_memory.prune_expired()
        if removed:
            ttl = chat_memory._cfg("CHAT_MEMORY_TTL_MINUTES")
            logger.info(f"[log_retention] chat_turns 清理 {removed} 条过期对话记忆(保留 {ttl} 分钟)")
    except Exception as e:
        logger.warning(f"[log_retention] 对话记忆清理失败: {e}")


def start() -> None:
    """启动后台守护线程(不阻塞服务启动)

    同一线程跑两种节拍: 业务日志表每 24h 一次, 对话记忆每几分钟一次。
    """
    def _loop():
        _time.sleep(60)
        purge_once()
        _prune_chat_memory()
        next_purge = _time.time() + 24 * 3600
        while True:
            _time.sleep(60)
            now = _time.time()
            if now >= next_purge:
                purge_once()
                next_purge = now + 24 * 3600
            try:
                from backend import chat_memory
                step = max(1, int(chat_memory._cfg("CHAT_MEMORY_PRUNE_INTERVAL_MINUTES"))) * 60
            except Exception:
                step = 5 * 60
            if not hasattr(_loop, "_next_mem"):
                _loop._next_mem = now + step
            if now >= _loop._next_mem:
                _prune_chat_memory()
                _loop._next_mem = now + step

    threading.Thread(target=_loop, daemon=True, name="log-retention").start()
