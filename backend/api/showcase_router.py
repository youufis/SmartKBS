"""
学子风采·荣誉展示墙 API 路由
教师生成荣誉卡片，全校师生浏览、搜索、点赞
"""
import json
import re
import threading
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from starlette.concurrency import run_in_threadpool

from backend.api.dependencies import get_current_user
from backend.auth import is_admin
from backend.database import execute_query, execute_insert_update, get_connection
from backend.logger import logger
from backend.permission_service import get_teacher_grades, get_teacher_classes, get_grade_by_name
from backend.utils import like_escape
from backend.reward_engine import get_student_total
from backend.title_system import (
    get_main_title, get_main_title_progress,
    get_student_subject_titles, get_student_badges,
    get_badge_config,
)

router = APIRouter()

# ── 数据模型 ──

class ReorderRequest(BaseModel):
    ids: list[int]


# ── 10 套预设主题（供师生手动更换）──

PRESET_THEMES = {
    "golden":    {"name": "晨曦金", "color": "#faad14", "desc": "温暖金色，如晨曦般耀眼"},
    "ocean":     {"name": "海洋蓝", "color": "#1677ff", "desc": "深邃蓝色，如海洋般广阔"},
    "forest":    {"name": "森林绿", "color": "#52c41a", "desc": "生机绿色，如森林般蓬勃"},
    "cherry":    {"name": "樱花粉", "color": "#eb2f96", "desc": "柔美粉色，如樱花般绚烂"},
    "aurora":    {"name": "极光紫", "color": "#722ed1", "desc": "梦幻紫色，如极光般神秘"},
    # 原键 gunset 是 sunset 的拼写错误（CSS 里只有 .theme-sunset，于是这套主题点了没反应）。
    # 这里以 sunset 为准；老前端/历史数据里的 gunset 由 LEGACY_THEME_ALIASES 兼容。
    "sunset":    {"name": "日落橙", "color": "#fa8c16", "desc": "温暖橙色，如夕阳般浪漫"},
    "cosmic":    {"name": "星空黑", "color": "#1a1a2e", "desc": "深邃星空，神秘而高贵"},
    "mint":      {"name": "薄荷青", "color": "#13c2c2", "desc": "清新薄荷，如春风般怡人"},
    "flame":     {"name": "烈焰红", "color": "#f5222d", "desc": "热情红色，如火焰般奔放"},
    "minimal":   {"name": "极简灰", "color": "#8c8c8c", "desc": "简约灰色，低调而高级"},
}

# ── 称号等级 → 默认主题映射（12级→10套）──

LEVEL_THEME_MAP = [
    "golden",   # Lv.1
    "forest",   # Lv.2
    "mint",     # Lv.3
    "ocean",    # Lv.4
    "aurora",   # Lv.5
    "aurora",   # Lv.6
    "cherry",   # Lv.7
    "golden",   # Lv.8
    "sunset",   # Lv.9
    "flame",    # Lv.10
    "flame",    # Lv.11
    "cosmic",   # Lv.12
]

LEGACY_THEME_ALIASES = {"gunset": "sunset"}


def _get_default_theme(level: int) -> str:
    """根据称号等级返回默认主题"""
    idx = max(0, min(level - 1, len(LEVEL_THEME_MAP) - 1))
    return LEVEL_THEME_MAP[idx]


class ThemeUpdateRequest(BaseModel):
    theme: str  # theme key


class CitationUpdateRequest(BaseModel):
    citation: str


# ── 手动刷新频控（与新闻手动抓取同一套路，防止刷接口）──

MANUAL_REFRESH_MIN_INTERVAL = 5      # 秒：同一用户点「刷新」的最小间隔
_manual_gate: dict[str, float] = {}
_manual_gate_lock = threading.Lock()


def _throttle_manual_refresh(username: str) -> None:
    """只约束"刷新按钮"（manual=1）；翻页/筛选等常规浏览不受影响"""
    now = time.time()
    with _manual_gate_lock:
        last = _manual_gate.get(username, 0)
        if now - last < MANUAL_REFRESH_MIN_INTERVAL:
            wait_s = int(MANUAL_REFRESH_MIN_INTERVAL - (now - last)) + 1
            raise HTTPException(429, f"刷新过于频繁，请 {wait_s} 秒后再试")
        _manual_gate[username] = now
        if len(_manual_gate) > 500:      # 兜底清理，避免字典长期驻留
            cutoff = now - MANUAL_REFRESH_MIN_INTERVAL * 5
            for k in [k for k, v in _manual_gate.items() if v < cutoff]:
                _manual_gate.pop(k, None)


# ── 实时荣誉块（积分/称号/进度/学科称号/徽章）+ 60 秒缓存 ──

_HONOR_TTL_SECONDS = 60
_honor_cache: dict[str, tuple[float, int, dict[str, Any]]] = {}
_honor_lock = threading.Lock()


def _live_honor_block(username: str, live_points: int) -> dict[str, Any]:
    """算一名学生的实时荣誉数据；同一学生 60 秒内（且积分未变）直接命中缓存。

    徽章与学科称号原本取建卡定格，点刷新看不到新解锁的徽章 —— 这里改成实时，
    并用缓存把成本压住：命中后每生 0 次查询，未命中每生 2 次带索引查询。
    """
    now = time.time()
    with _honor_lock:
        hit = _honor_cache.get(username)
        if hit and (now - hit[0]) < _HONOR_TTL_SECONDS and hit[1] == live_points:
            return hit[2]
    # 逐项独立计算：任何一项拿不到就不写进块里（宁可保留定格，也不能把
    # 卡片上的徽章/学科称号数组刷成空 —— 前端 badges.filter(...) 是直接用到的）
    block: dict[str, Any] = {
        "total_points": live_points,
        "main_title": get_main_title(live_points),
        "progress": get_main_title_progress(live_points),
    }
    try:
        subject_titles = get_student_subject_titles(username)
        if subject_titles:
            block["subject_titles"] = subject_titles
    except Exception as e:
        logger.debug(f"学科称号实时化跳过({username}): {e}")
    try:
        badges = get_student_badges(username)
        badge_total = len(get_badge_config())
        if badges and badge_total:
            block["badges"] = badges
            block["unlocked_badge_count"] = sum(1 for b in badges if b.get("unlocked"))
            block["total_badge_count"] = badge_total
    except Exception as e:
        logger.debug(f"徽章实时化跳过({username}): {e}")
    with _honor_lock:
        _honor_cache[username] = (now, live_points, block)
        if len(_honor_cache) > 800:
            cutoff = now - _HONOR_TTL_SECONDS * 4
            for k in [k for k, v in _honor_cache.items() if v[0] < cutoff]:
                _honor_cache.pop(k, None)
    return block


def _overlay_live_points(card: dict[str, Any], live_points: int) -> None:
    """把建卡时冻结的积分/称号/进度/学科称号/徽章换成实时值。

    - 快照原值另存 snapshot_points，前端/排障需要对比时可取用。
    - 实时口径与建卡口径的唯一差异是"这 60 秒内发生的变化"，
      所以徽章/学科称号新解锁后点刷新即可见，无需重新建卡。
    - 任一环节异常都退回原快照，绝不因为装饰性数据把列表接口打挂。
    """
    snap = card.get("snapshot_data")
    if not isinstance(snap, dict):
        return
    try:
        old = int(snap.get("total_points") or 0)
        live = int(live_points or 0)
    except (TypeError, ValueError):
        return
    card["snapshot_points"] = old
    card["live_points"] = live
    stu = str(card.get("student_username") or "")
    if not stu:
        return
    try:
        block = _live_honor_block(stu, live)
    except Exception as e:
        # 装饰性数据失败不影响列表：最多退回建卡定格
        logger.warning(f"荣耀殿堂实时化失败(退回快照): {e}")
        block = {"total_points": live}
    for k, v in block.items():
        if k == "theme_style":
            continue
        snap[k] = v
    # 兜底：前端直接用 badges.filter(...)，缺字段会整块崩；补齐空数组与计数
    snap.setdefault("badges", [])
    snap.setdefault("subject_titles", [])
    snap.setdefault("unlocked_badge_count", len([b for b in snap.get("badges") or [] if b.get("unlocked")]))
    snap.setdefault("total_badge_count", 0)


def _assemble_cards(rows: list[Any], current_username: str, points_mode: str) -> list[dict[str, Any]]:
    """组装列表：点赞状态一次查（SH4 防 N+1）+ 逐卡实时化（放线程池里跑）"""
    liked_ids: set[int] = set()
    card_ids = [r[0] for r in rows]
    if card_ids:
        lph = ",".join("?" * len(card_ids))
        liked_ids = {r[0] for r in execute_query(
            f"SELECT showcase_id FROM showcase_likes WHERE username=? AND showcase_id IN ({lph})",
            tuple([current_username] + card_ids),
        )}

    # S1/S2: 一页卡片的基础信息/名次/本周进步都批量取（避免每卡再打 3~4 次查询）
    usernames = [r[1] for r in rows]
    metas = _batch_card_meta(usernames) if usernames else {}

    cards = []
    for row in rows:
        card = _format_showcase_row(row)
        card["liked"] = card["id"] in liked_ids
        if points_mode != "snapshot":
            _overlay_live_points(card, row[12])
        meta = metas.get(row[1]) or {}
        # S1: 姓名/年级/班级以 users 实时为准（建卡快照可能是转班/升年级之前的）
        if meta.get("name") or meta.get("grade") or meta.get("class"):
            card["student_name"] = meta.get("name") or card.get("student_name")
            card["grade"] = meta.get("grade", card.get("grade") or "")
            card["class_name"] = meta.get("class", card.get("class_name") or "")
            snap = card.get("snapshot_data")
            if isinstance(snap, dict):
                snap["student_info"] = {"name": card["student_name"],
                                        "grade": card["grade"], "class": card["class_name"]}
        # S2: 名次（本班/全校）+ 本周进步 + 是否展示名次（低分保护由服务端一处决定）
        card["week_gain"] = int(meta.get("week_gain") or 0)
        card["class_rank"] = meta.get("class_rank")
        card["class_total"] = meta.get("class_total")
        card["school_rank"] = meta.get("school_rank")
        card["school_total"] = meta.get("school_total")
        card["rank_show"] = bool(meta.get("rank_show"))
        cards.append(card)
    return cards


def _rank_mode() -> str:
    """名次展示策略：all=都显示 / top30=本班前 10 或全校前 30 / top10=本班前 3 或全校前 10 / none=都不显示。

    默认 top30 —— "有积分都能上墙"（这是产品口径），但名次只给值得炫耀的那批看，
    其余同学改为"距离下一级还差 X 分 / 本周进步 +Y"，避免把靠后的名次公开示众。
    """
    raw = str(_cfg_value("SHOWCASE_RANK_MODE", "top30") or "top30").strip().lower()
    return raw if raw in ("all", "top30", "top10", "none") else "top30"


def _batch_card_meta(usernames: list[str]) -> dict[str, dict[str, Any]]:
    """批量算：姓名/年级班级、本周新增积分、本班与全校名次、名次是否展示。"""
    if not usernames:
        return {}
    uniq = list(dict.fromkeys(usernames))
    ph = ",".join("?" * len(uniq))
    out: dict[str, dict[str, Any]] = {}

    # 基本信息 + 名次（"超过我的人数" = COUNT(比我分高)，同分同名次）
    rows = execute_query(
        f"""SELECT u.username, COALESCE(u.name, u.username), COALESCE(u.grade, ''), COALESCE(u.class, ''),
                   (SELECT COUNT(*) FROM student_total_points t2 JOIN users u2 ON u2.username = t2.student_username
                     WHERE u2.role = 2 AND u2.grade = u.grade AND u2.class = u.class
                       AND COALESCE(t2.total_points,0) > COALESCE(t.total_points,0)) + 1 AS class_rank,
                   (SELECT COUNT(*) FROM student_total_points t2 JOIN users u2 ON u2.username = t2.student_username
                     WHERE u2.role = 2
                       AND COALESCE(t2.total_points,0) > COALESCE(t.total_points,0)) + 1 AS school_rank
            FROM users u
            LEFT JOIN student_total_points t ON t.student_username = u.username
            WHERE u.username IN ({ph})""",
        tuple(uniq),
    ) or []
    pairs: set[str] = set()
    for r in rows:
        key = f"{r[2]}|{r[3]}"
        pairs.add(key)
        out[r[0]] = {"name": r[1], "grade": r[2], "class": r[3],
                     "class_rank": int(r[4] or 0), "school_rank": int(r[5] or 0)}

    # 各范围总人数（"第 3 / 42 名"里的 42）
    threshold = _showcase_min_points()
    try:
        school_total = execute_query(
            """SELECT COUNT(*) FROM users u JOIN student_total_points t ON t.student_username = u.username
               WHERE u.role = 2 AND COALESCE(t.total_points,0) >= ?""",
            (threshold,),
        )
        school_total = int(school_total[0][0]) if school_total else 0
    except Exception:
        school_total = 0
    class_totals: dict[str, int] = {}
    if pairs:
        tph = ",".join("?" * len(pairs))
        try:
            trows = execute_query(
                f"""SELECT u.grade || '|' || u.class, COUNT(*)
                    FROM users u JOIN student_total_points t ON t.student_username = u.username
                    WHERE u.role = 2 AND COALESCE(t.total_points,0) >= ?
                      AND (u.grade || '|' || u.class) IN ({tph})
                    GROUP BY u.grade || '|' || u.class""",
                tuple([threshold] + list(pairs)),
            ) or []
            class_totals = {r[0]: int(r[1]) for r in trows}
        except Exception as e:
            logger.warning(f"名次总人数统计失败: {e}")

    # 本周进步（近 7 天新增积分）
    try:
        wrows = execute_query(
            f"""SELECT student_username, COALESCE(SUM(points),0) FROM activity_rewards
                WHERE created_at >= datetime('now', '-7 days', 'localtime')
                  AND student_username IN ({ph})
                GROUP BY student_username""",
            tuple(uniq),
        ) or []
        for r in wrows:
            if r[0] in out:
                out[r[0]]["week_gain"] = int(r[1] or 0)
    except Exception as e:
        logger.warning(f"本周进步统计失败: {e}")

    mode = _rank_mode()
    for meta in out.values():
        cr, sr = meta.get("class_rank") or 0, meta.get("school_rank") or 0
        meta["class_total"] = class_totals.get(f"{meta.get('grade')}|{meta.get('class')}")
        meta["school_total"] = school_total
        if mode == "all":
            meta["rank_show"] = True
        elif mode == "none":
            meta["rank_show"] = False
        elif mode == "top10":
            meta["rank_show"] = bool((cr and cr <= 3) or (sr and sr <= 10))
        else:  # top30（默认）
            meta["rank_show"] = bool((cr and cr <= 10) or (sr and sr <= 30))
    return out


def _cfg_value(key: str, default: Any = None) -> Any:
    try:
        from backend.api.config_router import get_config_value
        return get_config_value(key, default)
    except Exception:
        return default


def _showcase_min_points() -> int:
    """上墙门槛（0 分不上墙：默认 1）"""
    try:
        return max(0, int(_cfg_value("SHOWCASE_MIN_POINTS", 1)))
    except (TypeError, ValueError):
        return 1


def _showcase_auto_enabled() -> bool:
    """自动建卡总闸（默认开）"""
    return bool(_cfg_value("SHOWCASE_AUTO_ENABLED", True))


_last_lazy_sweep = 0.0
_LAZY_SWEEP_MIN_INTERVAL = 60        # 秒：页面惰性补齐的最小间隔（防写放大）


def _format_showcase_row(row: tuple) -> dict[str, Any]:
    """将数据库行转为响应字典"""
    snapshot = json.loads(row[3]) if isinstance(row[3], str) else {}
    return {
        "id": row[0],
        "student_username": row[1],
        "generated_by": row[2],
        "snapshot_data": snapshot,
        "theme_style": row[4] or "auto",
        "like_count": row[5] or 0,
        "view_count": row[6] or 0,
        "is_active": bool(row[7]),
        "sort_order": row[8] or 0,
        "batch_id": row[9],
        "generated_at": row[10],
        "updated_at": row[11],
        "ai_citation": (row[13] if len(row) > 13
                         else (row[12] if len(row) > 12 else "")) or "",
        # 补充字段
        "student_name": snapshot.get("student_info", {}).get("name", row[1]),
        "grade": snapshot.get("student_info", {}).get("grade", ""),
        "class_name": snapshot.get("student_info", {}).get("class", ""),
    }


def _card_rows_with_scope(ids: list[int]) -> dict[int, dict[str, Any]]:
    """一次查出卡片及其学生的年级班级(SH1)"""
    ids = [int(i) for i in ids]
    if not ids:
        return {}
    ph = ",".join("?" * len(ids))
    rows = execute_query(
        f"""SELECT sc.id, sc.student_username, sc.generated_by,
                   COALESCE(u.grade, ''), COALESCE(u.class, '')
            FROM student_showcase sc
            LEFT JOIN users u ON u.username = sc.student_username
            WHERE sc.id IN ({ph})""",
        tuple(ids),
    )
    return {r[0]: {"id": r[0], "student_username": r[1], "generated_by": r[2] or "",
                   "grade": str(r[3] or ""), "class": str(r[4] or "")} for r in rows}


def _teacher_covers_card(teacher: str, card: dict[str, Any]) -> bool:
    """教师是否管辖该卡片对应的学生(与 generate 的年级+班级口径一致)"""
    grade = card.get("grade") or ""
    if not grade:
        return False
    grades = [g["name"] for g in get_teacher_grades(teacher)]
    if grade not in grades:
        return False
    gi = get_grade_by_name(grade)
    if not gi:
        return False
    allowed = [str(c["name"]).replace("班", "").strip() for c in get_teacher_classes(teacher, gi["id"])]
    if not allowed:
        return True  # 该年级不限班级
    cls = str(card.get("class") or "").replace("班", "").strip()
    return (not cls) or (cls in allowed)


def _assert_can_manage_card(user: dict, card: dict[str, Any]) -> None:
    """SH1: 管理员不限; 教师仅限自己任教的学生或自己生成的卡"""
    role = user.get("role", 2)
    username = user.get("username", "")
    if role == 0:
        return
    if role != 1:
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")
    if card.get("generated_by") == username or _teacher_covers_card(username, card):
        return
    raise HTTPException(status_code=403, detail="该学生不在您的任教范围内")


def _check_liked(showcase_id: int, username: str) -> bool:
    """检查用户是否已点赞"""
    rows = execute_query(
        "SELECT id FROM showcase_likes WHERE showcase_id=? AND username=?",
        (showcase_id, username),
    )
    return bool(rows)


# ═══════════════════════════════════════════════
# API 端点
# ═══════════════════════════════════════════════


@router.get("/showcase/list", summary="获取荣誉展示卡列表")
async def list_showcase(
    request: Request,
    grade: str = Query("", description="年级筛选"),
    class_name: str = Query("", description="班级筛选"),
    student_name: str = Query("", description="学生姓名模糊搜索"),
    sort_by: str = Query("points", description="排序: points/likes/newest/progress"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    points_mode: str = Query("live", description="live=积分按实时汇总显示与排序(默认); snapshot=按建卡时的定格快照"),
    manual: bool = Query(False, description="true=页面「刷新」按钮触发的强制刷新, 受每用户最小间隔限流"),
    include_inactive: bool = Query(False, description="true=连已下架的卡片一起返回（仅教师/管理员可见，用于重新上架）"),
):
    """获取荣誉展示卡列表，支持筛选、搜索、排序和分页

    积分口径: 卡片存在 snapshot_data(建卡那一刻的定格), 默认用 points_mode=live 把
    积分/称号/进度/学科称号/徽章换成实时值, 因此页面上的"刷新"能立即看到变化;
    教师若想看历史定格, 传 points_mode=snapshot。
    manual=1 走每用户最小间隔限流(默认 5 秒), 翻页与筛选不受限。
    """
    user = get_current_user(request)
    current_username = user["username"]
    if manual:
        _throttle_manual_refresh(current_username)

    # S1: 惰性自动建卡 —— 无需教师操作；只补"达到积分门槛且还没有卡"的学生，
    #     不碰 is_active（被下架的卡片不会被自动复活）。同一进程 60 秒最多扫一次。
    global _last_lazy_sweep
    if _showcase_auto_enabled() and (time.time() - _last_lazy_sweep) > _LAZY_SWEEP_MIN_INTERVAL:
        _last_lazy_sweep = time.time()
        try:
            from backend.showcase_auto import ensure_cards
            await run_in_threadpool(ensure_cards, None, grade=grade, class_name=class_name)
        except Exception as e:
            logger.warning(f"惰性自动建卡失败(不影响列表): {e}")

    # S2: 0 分不上墙（门槛可配，默认 1 分）
    # include_inactive 只有教师/管理员能用：否则"下架"之后卡片从列表消失，再也没有入口重新上架
    can_manage = user.get("role", 2) in (0, 1)
    conditions = [] if (include_inactive and can_manage) else ["sc.is_active=1"]
    conditions.append("COALESCE(stp.total_points, 0) >= ?")
    params: list[Any] = [_showcase_min_points()]

    if grade:
        conditions.append("u.grade=?")
        params.append(grade)
    if class_name:
        # 班级写法兼容：前端下拉可能给「1」「1班」「高一1班」。
        # users.class 存的是纯班级号（"1"），所以既比原样、也比抽出来的数字，避免筛不出东西。
        raw_cls = str(class_name).strip()
        cls_num = raw_cls.replace("班", "").strip()
        digits = re.search(r"(\d+)", cls_num)
        cls_alts = [cls_num] if not digits else [cls_num, digits.group(1)]
        cls_alts = list(dict.fromkeys([c for c in cls_alts if c]))
        conditions.append("(" + " OR ".join(["u.class=?"] * len(cls_alts)) + ")")
        params.extend(cls_alts)
    if student_name:
        conditions.append("u.name LIKE ? ESCAPE '\\'")
        params.append(f"%{like_escape(student_name)}%")

    where_clause = " AND ".join(conditions) if conditions else "1=1"

    # 排序(默认按实时积分, 否则积分变了名次却不动)
    points_order = (
        "COALESCE(stp.total_points, 0) DESC" if points_mode != "snapshot"
        else "COALESCE(json_extract(sc.snapshot_data, '$.total_points'), 0) DESC"
    )
    order_map = {
        "points": points_order,
        # S2: 本周进步榜 —— 总分榜天然是学霸榜，进步榜让后进学生也有机会上榜
        "progress": "COALESCE((SELECT SUM(points) FROM activity_rewards ar "
                    "WHERE ar.student_username = sc.student_username "
                    "AND ar.created_at >= datetime('now', '-7 days', 'localtime')), 0) DESC",
        "likes": "sc.like_count DESC",
        "newest": "sc.generated_at DESC",
    }
    order_by = order_map.get(sort_by, order_map["points"])

    # 统计总数
    # 注意：S2 的"上墙门槛"条件用到 stp，这里必须与 data_sql 一样带上这张表的 JOIN
    count_sql = f"""
        SELECT COUNT(*) FROM student_showcase sc
        JOIN users u ON sc.student_username = u.username
        LEFT JOIN student_total_points stp ON stp.student_username = sc.student_username
        WHERE {where_clause}
    """
    count_row = execute_query(count_sql, tuple(params))
    total = count_row[0][0] if count_row else 0

    # 分页查询
    offset = (page - 1) * page_size
    data_sql = f"""
        SELECT sc.id, sc.student_username, sc.generated_by,
               sc.snapshot_data, sc.theme_style, sc.like_count, sc.view_count,
               sc.is_active, sc.sort_order, sc.batch_id, sc.generated_at, sc.updated_at,
               COALESCE(stp.total_points, 0),
               COALESCE(sc.ai_citation, '')
        FROM student_showcase sc
        JOIN users u ON sc.student_username = u.username
        LEFT JOIN student_total_points stp ON stp.student_username = sc.student_username
        WHERE {where_clause}
        ORDER BY {order_by}, sc.sort_order ASC
        LIMIT ? OFFSET ?
    """
    rows = execute_query(data_sql, tuple(params) + (page_size, offset))

    # 组装 + 实时化整段放线程池执行，避免几十次小查询堵住事件循环
    cards = await run_in_threadpool(_assemble_cards, rows, current_username, points_mode)

    return {
        "cards": cards,
        "total": total,
        "page": page,
        "page_size": page_size,
        "refresh_interval": MANUAL_REFRESH_MIN_INTERVAL,
    }


@router.get("/showcase/{showcase_id}", summary="获取单张展示卡详情")
async def get_showcase_detail(
    showcase_id: int,
    request: Request,
    points_mode: str = Query("live", description="live=积分按实时汇总(默认); snapshot=按建卡快照"),
):
    """获取单张展示卡详情，并记录浏览(积分口径与列表一致)"""
    user = get_current_user(request)
    current_username = user["username"]

    rows = execute_query(
        """SELECT id, student_username, generated_by, snapshot_data, theme_style,
                  like_count, view_count, is_active, sort_order, batch_id,
                  generated_at, updated_at, COALESCE(ai_citation, '')
           FROM student_showcase WHERE id=?""",
        (showcase_id,),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="展示卡不存在")

    card = _format_showcase_row(rows[0])
    if points_mode != "snapshot":
        live = execute_query(
            "SELECT COALESCE(total_points, 0) FROM student_total_points WHERE student_username=?",
            (rows[0][1],),
        )
        _overlay_live_points(card, int(live[0][0]) if live else 0)

    if not card["is_active"]:
        raise HTTPException(status_code=404, detail="展示卡已下架")

    # 记录浏览（每人每卡仅计一次）
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        execute_insert_update(
            "INSERT OR IGNORE INTO showcase_view_logs (showcase_id, username, viewed_at) VALUES (?, ?, ?)",
            (showcase_id, current_username, now_str),
        )
        # 更新浏览计数（只增不减）
        execute_insert_update(
            "UPDATE student_showcase SET view_count = (SELECT COUNT(*) FROM showcase_view_logs WHERE showcase_id=?) WHERE id=?",
            (showcase_id, showcase_id),
        )
    except Exception as e:
        logger.warning(f"记录浏览失败: {e}")

    card["liked"] = _check_liked(showcase_id, current_username)
    return card


@router.post("/showcase/{showcase_id}/like", summary="点赞/取消点赞")
def toggle_like(showcase_id: int, request: Request):
    """点赞或取消点赞（L1: 单事务, 点赞/计数/更新同连接一致; 转 def 走线程池）"""
    user = get_current_user(request)
    current_username = user["username"]

    from backend.database import get_connection
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        c = conn.cursor()
        rows = c.execute("SELECT id, is_active FROM student_showcase WHERE id=?", (showcase_id,)).fetchall()
        if not rows:
            raise HTTPException(status_code=404, detail="展示卡不存在")
        if not rows[0][1]:
            raise HTTPException(status_code=400, detail="展示卡已下架")

        # SH5: UNIQUE(showcase_id, username) + INSERT OR IGNORE 防并发双击
        existing = c.execute(
            "SELECT id FROM showcase_likes WHERE showcase_id=? AND username=?",
            (showcase_id, current_username),
        ).fetchall()
        if existing:
            c.execute("DELETE FROM showcase_likes WHERE showcase_id=? AND username=?",
                      (showcase_id, current_username))
            action = "unliked"
        else:
            c.execute("INSERT OR IGNORE INTO showcase_likes (showcase_id, username, created_at) VALUES (?, ?, ?)",
                      (showcase_id, current_username, now_str))
            action = "liked"

        count = c.execute("SELECT COUNT(*) FROM showcase_likes WHERE showcase_id=?",
                          (showcase_id,)).fetchone()[0]
        c.execute("UPDATE student_showcase SET like_count=? WHERE id=?", (count, showcase_id))
        conn.commit()

    return {"action": action, "count": count}


@router.delete("/showcase/{showcase_id}", summary="下架展示卡")
async def deactivate_showcase(showcase_id: int, request: Request):
    """教师下架单张展示卡"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    rows = execute_query(
        "SELECT id, student_username FROM student_showcase WHERE id=?",
        (showcase_id,),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="展示卡不存在")
    # SH1: 旧实现只判"是教师", 任一教师可下架任意年级的卡
    _assert_can_manage_card(user, _card_rows_with_scope([showcase_id]).get(showcase_id, {}))

    execute_insert_update(
        "UPDATE student_showcase SET is_active=0 WHERE id=?",
        (showcase_id,),
    )
    logger.info(f"展示卡已下架: id={showcase_id}, operator={username}")
    return {"message": "已下架"}


@router.post("/showcase/{showcase_id}/activate", summary="重新上架展示卡")
async def activate_showcase(showcase_id: int, request: Request):
    """教师把误下架（或需要恢复展示）的卡片重新上架。

    为什么需要它：自动建卡只补缺失、绝不改 is_active（避免把违规卡悄悄复活），
    所以"下架"必须有一个显式的反向动作，否则下架就成了不可逆操作。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    rows = execute_query(
        "SELECT id, student_username FROM student_showcase WHERE id=?",
        (showcase_id,),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="展示卡不存在")
    _assert_can_manage_card(user, _card_rows_with_scope([showcase_id]).get(showcase_id, {}))

    execute_insert_update(
        "UPDATE student_showcase SET is_active=1, updated_at=? WHERE id=?",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), showcase_id),
    )
    logger.info(f"展示卡已重新上架: id={showcase_id}, operator={username}")
    return {"message": "已重新上架"}


@router.put("/showcase/reorder", summary="批量调整排序")
async def reorder_showcase(request: Request, body: ReorderRequest):
    """批量调整展示卡排序"""
    user = get_current_user(request)
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")
    if len(body.ids) > 500:
        raise HTTPException(status_code=400, detail="单次最多调整 500 张卡片")

    # SH1: 逐张校验任教范围
    scope = _card_rows_with_scope(body.ids)
    for card_id in body.ids:
        card = scope.get(int(card_id))
        if card is None:
            raise HTTPException(status_code=404, detail=f"展示卡 {card_id} 不存在")
        _assert_can_manage_card(user, card)

    with get_connection() as conn:
        c = conn.cursor()
        for idx, card_id in enumerate(body.ids):
            c.execute(
                "UPDATE student_showcase SET sort_order=? WHERE id=?",
                (idx, card_id),
            )
        conn.commit()

    # SH2: 旧实现漏了 return, 响应体恒为 null(那句 return 掉到了 update_theme 后面成死代码)
    return {"message": "排序已更新", "count": len(body.ids)}


@router.get("/showcase/themes", summary="获取所有预设主题")
async def get_themes():
    """获取10套预设主题列表"""
    themes = []
    for key, info in PRESET_THEMES.items():
        themes.append({
            "key": key,
            "name": info["name"],
            "color": info["color"],
            "desc": info["desc"],
        })
    return {"themes": themes}


@router.put("/showcase/{showcase_id}/theme", summary="更新展示卡主题")
async def update_theme(showcase_id: int, request: Request, body: ThemeUpdateRequest):
    """学生或教师更新展示卡的主题风格"""
    user = get_current_user(request)
    username = user["username"]

    # 兼容老前端/历史数据里的拼写错误键（gunset → sunset）
    theme = LEGACY_THEME_ALIASES.get(str(body.theme or "").strip(), str(body.theme or "").strip())
    if theme not in PRESET_THEMES:
        raise HTTPException(status_code=400, detail=f"无效的主题: {body.theme}，可选: {', '.join(PRESET_THEMES.keys())}")

    rows = execute_query(
        "SELECT id, student_username FROM student_showcase WHERE id=?",
        (showcase_id,),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="展示卡不存在")

    # 允许：卡片主人 + 教师/管理员 修改
    owner = rows[0][1]
    role = user.get("role", 2)
    if owner != username and role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅卡片主人或教师可修改主题")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_insert_update(
        "UPDATE student_showcase SET theme_style=?, updated_at=? WHERE id=?",
        (theme, now_str, showcase_id),
    )
    # SH1: 非卡片主人的教师同样需要任教范围校验
    if owner != username:
        _assert_can_manage_card(user, _card_rows_with_scope([showcase_id]).get(showcase_id, {}))

    logger.info(f"展示卡主题更新: id={showcase_id}, theme={theme}, operator={username}")
    return {"message": f"主题已更新为「{PRESET_THEMES[theme]['name']}」"}


# ═══════════════════════════════════════════════════════════
# AI 颁奖词（教师生成 → 可编辑 → 保存后展示）
# ═══════════════════════════════════════════════════════════

@router.post("/showcase/{showcase_id}/ai-citation", summary="AI 生成颁奖词（教师复核）")
async def generate_showcase_citation(showcase_id: int, request: Request):
    user = get_current_user(request)
    role = int(user.get("role", 2))
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可生成颁奖词")

    scoped = _card_rows_with_scope([showcase_id]).get(showcase_id)
    if not scoped:
        raise HTTPException(status_code=404, detail="展示卡不存在")
    _assert_can_manage_card(user, scoped)

    rows = execute_query(
        "SELECT snapshot_data, student_username FROM student_showcase WHERE id=?",
        (showcase_id,),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="展示卡不存在")
    try:
        snap = json.loads(rows[0][0]) if isinstance(rows[0][0], str) else {}
    except Exception:
        snap = {}
    if not isinstance(snap, dict):
        snap = {}
    student_username = str(rows[0][1] or scoped.get("student_username") or "")

    meta = _batch_card_meta([student_username]).get(student_username, {}) if student_username else {}
    grade = str(meta.get("grade") or scoped.get("grade") or "")
    cls = str(meta.get("class") or scoped.get("class") or "")

    try:
        live_points = int(get_student_total(student_username) or 0)
    except Exception:
        live_points = int(snap.get("total_points") or 0)
    try:
        honor = _live_honor_block(student_username, live_points)
    except Exception:
        honor = {}
    main = honor.get("main_title") or snap.get("main_title") or {}
    subjects = honor.get("subject_titles") or snap.get("subject_titles") or []
    badges = [b for b in (honor.get("badges") or snap.get("badges") or []) if b.get("unlocked")][:4]
    subject_text = "、".join(
        f"{s.get('subject') or ''}{s.get('name') or ''}".strip() for s in subjects[:3]
    ) or "无"
    badge_text = "、".join(str(b.get("name") or "") for b in badges if b.get("name")) or "无"
    week_gain = int(meta.get("week_gain") or 0)
    class_rank = meta.get("class_rank") if meta.get("rank_show") else None
    rank_line = f"- 本班名次：第 {class_rank} 名" if class_rank else "- 本班名次：不展示"

    from backend.api.chat_router import get_api_keys
    api_key, _ = get_api_keys("")
    if not api_key:
        raise HTTPException(status_code=400, detail="AI 功能不可用：请管理员在系统配置中填写 API Key")

    from backend.ai_budget import budget
    from backend.api.ai_service import call_ai_async
    from backend.prompts import build_ai_role
    from backend.prompts.showcase_citation import SHOWCASE_CITATION_PROMPT

    ai_role = build_ai_role(grade=grade, style="擅长写颁奖词的")
    prompt = f"{ai_role}\n\n" + SHOWCASE_CITATION_PROMPT.format(
        name=str(meta.get("name") or snap.get("student_info", {}).get("name") or student_username),
        grade=grade,
        cls=cls,
        points=int(honor.get("total_points") or live_points or 0),
        title_level=int(main.get("level") or 0),
        title_name=str(main.get("name") or ""),
        subject_titles=subject_text,
        badges=badge_text,
        week_gain=week_gain,
        class_rank_line=rank_line,
    )
    text = await call_ai_async(
        prompt, api_key, use_kb=False,
        max_tokens=budget("showcase_citation"), temperature=0.7,
    )
    citation = " ".join(str(text or "").split()).strip().strip('"“”')
    if not citation:
        raise HTTPException(status_code=502, detail="AI 没有返回有效颁奖词，请重试")
    if len(citation) > 200:
        citation = citation[:200]
    return {"citation": citation, "model": "current"}


@router.put("/showcase/{showcase_id}/citation", summary="保存/修改颁奖词")
def save_showcase_citation(showcase_id: int, request: Request, body: CitationUpdateRequest):
    user = get_current_user(request)
    role = int(user.get("role", 2))
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可保存颁奖词")

    scoped = _card_rows_with_scope([showcase_id]).get(showcase_id)
    if not scoped:
        raise HTTPException(status_code=404, detail="展示卡不存在")
    _assert_can_manage_card(user, scoped)

    citation = " ".join(str(body.citation or "").split()).strip()
    if len(citation) > 200:
        raise HTTPException(status_code=400, detail="颁奖词不能超过 200 字")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_insert_update(
        "UPDATE student_showcase SET ai_citation=?, updated_at=? WHERE id=?",
        (citation, now_str, showcase_id),
    )
    return {"citation": citation}
