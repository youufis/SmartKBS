# -*- coding: utf-8 -*-
"""教师教学快照 v2（docs/companion-assistant-review T1/T2）

为助手模式注入平台实时数据。旧版只有 5 行：任教范围、自己创建的最近 3 场考试、
待批改、错题本 Top5 —— 最常被问的「分析某班最近一次考试」拿不到班级维度数据，
而右侧「教学数据」侧栏却显示着点名/对话/测验/投票（两套数据源互不相通）。
v2 补三件事：
  1) 侧栏同源指标：直接调 /api/dashboard/summary 的同一个函数（传原始 request），
     保证「侧栏显示什么数，助手就答得出什么数」；
  2) 班级维度：对每个任教班级，取「最近一次该班可见且有提交的考试」的
     提交率 / 平均得分率 / 及格率（按班聚合，口径同 exam_attempts）；
  3) 修截断：任教班级不再 [:6]，全量列出；薄弱点标注样本量。
任何一步失败都只降级为少一行，绝不阻塞对话主链路。
"""
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable

from backend.database import execute_query
from backend.question_db import execute_query as q_execute_query
from backend.logger import logger

_cache: dict[str, tuple[float, str]] = {}
_LOCK = threading.Lock()
_TTL_SECONDS = 60

_STATUS_LABEL = {"draft": "草稿", "published": "进行中/已发布", "ended": "已结束"}
_CLASS_DIGEST_MAX_CLASSES = 8      # 班级维度最多列 8 个班（其余给"等 N 个班"）
_CANDIDATE_EXAMS = 30              # 候选考试：最近 30 场（已结束/已发布）
_STUDENTS_TTL = 60                # 范围学生名单缓存（秒）
_BRIEF_TTL = 120                  # 单个学生简报缓存（秒）
_MAX_BRIEF_STUDENTS = 2

_students_cache: dict[str, tuple[float, list]] = {}
_brief_cache: dict[str, tuple[float, str]] = {}


def build_teacher_snapshot(username: str, role: int, request=None, prompt: str = "") -> str:
    """带 60 秒缓存的快照文本；任何异常都吞掉返回空串。

    request：FastAPI 的 Request（用于复算 /api/dashboard/summary 同源指标）。
    prompt ：本轮教师提问。若其中出现了**本范围学生**的姓名/用户名，就在快照尾部
             追加该生简报（P2 · T1-4「点名式」个体查询）——不命中则零额外开销。
    基础快照按 username 缓存 60s；学生简报单独按 (学生) 缓存，不进基础缓存（避免串提示词）。
    """
    now = time.time()
    with _LOCK:
        hit = _cache.get(username)
        base = hit[1] if hit and now - hit[0] < _TTL_SECONDS else None
    if base is None:
        try:
            base = _build(username, role, request)
        except Exception as e:
            logger.warning(f"教学快照构建失败 ({username}): {e}")
            base = ""
        with _LOCK:
            _cache[username] = (now, base)
    if not prompt or role not in (0, 1):
        return base
    try:
        extra = _student_briefs(username, role, prompt)
    except Exception as e:
        logger.debug(f"快照-学生简报失败 ({username}): {e}")
        extra = ""
    return (base + "\n\n" + extra) if extra else base


def _students_for(username: str, role: int) -> list:
    """本范围学生名单（60s 缓存；与权限服务同源，只含本人可查看的学生）"""
    now = time.time()
    hit = _students_cache.get(username)
    if hit and now - hit[0] < _STUDENTS_TTL:
        return hit[1]
    try:
        from backend.permission_service import get_students_in_scope
        students = get_students_in_scope(username) or []
    except Exception:
        students = []
    _students_cache[username] = (now, students)
    return students


def match_students(prompt: str, students: list) -> list:
    """在提问文本里找「本范围学生」：姓名（≥2 字）或用户名出现在提问中即命中。

    只在本范围名单里找（天然满足越权隔离）；同名多人会都命中，由调用方按班级分别列出。
    """
    text = str(prompt or "")
    if not text:
        return []
    hits, seen = [], set()
    for s in students or []:
        uname = str(s.get("username") or "").strip()
        name = str(s.get("name") or "").strip()
        if not uname or uname in seen:
            continue
        if (len(name) >= 2 and name in text) or (uname and uname in text):
            seen.add(uname)
            hits.append(s)
    return hits


def _student_brief(stu: dict) -> str:
    """单个学生的简报（复用学伴画像同源数据 + 最近 3 次考试），按学生缓存 120s"""
    uname = str(stu.get("username") or "").strip()
    if not uname:
        return ""
    now = time.time()
    hit = _brief_cache.get(uname)
    if hit and now - hit[0] < _BRIEF_TTL:
        return hit[1]
    lines: list[str] = []
    grade = str(stu.get("grade") or "")
    cls = str(stu.get("class") or "")
    name = str(stu.get("name") or uname)
    lines.append(f"### {name}（{grade}{cls}班 · {uname}）")
    try:
        from backend.companion_memory import get_student_profile
        prof = get_student_profile(uname) or {}
        titles = prof.get("titles") or {}
        main_title = titles.get("main") or "—"
        pts = prof.get("total_points", 0)
        streak = prof.get("streak_days", 0)
        lines.append(f"- 称号：{main_title}（{pts} 积分），连续学习 {streak} 天")
        ex = prof.get("recent_exams") or {}
        if ex.get("count"):
            lines.append(f"- 近 {ex.get('count')} 次考试平均得分率：{ex.get('avg')}%（趋势：{ex.get('trend')}）")
        weakness = prof.get("weakness") or []
        if weakness:
            items = "、".join(f"{w.get('kp')}（待巩固 {w.get('question_count', w.get('wrong_count', 0))} 道）"
                              for w in weakness[:3])
            lines.append(f"- 最薄弱知识点：{items}")
        rec = prof.get("recommendation")
        if rec:
            lines.append(f"- 学伴建议：{rec}")
    except Exception as e:
        logger.debug(f"学生简报-画像失败 ({uname}): {e}")
    try:
        rows = execute_query(
            "SELECT COUNT(*) FROM wrong_book WHERE student_username=? AND status='pending'", (uname,))
        total_pending = int(rows[0][0] or 0) if rows else 0
        lines.append(f"- 待巩固错题合计：{total_pending} 道")
    except Exception:
        pass
    try:
        recent = q_execute_query(
            "SELECT e.title, ea.score, ea.total_score FROM exam_attempts ea "
            "JOIN exams e ON e.id = ea.exam_id "
            "WHERE ea.student_username=? AND ea.status IN ('submitted', 'graded') "
            "ORDER BY ea.submitted_at DESC LIMIT 3", (uname,))
        if recent:
            bits = []
            for r in recent:
                ts = float(r.get("total_score") or 0) or 0
                rate = f"{round(float(r.get('score') or 0) / ts * 100, 1)}%" if ts > 0 else "—"
                bits.append(f"《{r.get('title') or ''}》{rate}")
            lines.append("- 最近 3 次考试得分率：" + " / ".join(bits))
    except Exception as e:
        logger.debug(f"学生简报-近期考试失败 ({uname}): {e}")
    text = "\n".join(lines)
    _brief_cache[uname] = (now, text)
    return text


def _student_briefs(username: str, role: int, prompt: str) -> str:
    """点名式命中 → 「提问里提到的学生」段；一次最多展开 2 人，超过只列名单"""
    students = _students_for(username, role)
    hits = match_students(prompt, students)
    if not hits:
        return ""
    if len(hits) > _MAX_BRIEF_STUDENTS:
        names = "、".join(f"{h.get('name')}（{h.get('grade')}{h.get('class')}班）" for h in hits[:8])
        more = f" 等 {len(hits)} 人" if len(hits) > 8 else ""
        return ("## 提问里提到的学生\n你在提问里提到了多位学生：" + names + more +
                "。请先确认要查哪一位（一次最多展开 2 位）。")
    parts = ["## 提问里提到的学生（平台实时数据，仅限本次提问提到的人；未提到的学生不要编造）"]
    for h in hits:
        b = _student_brief(h)
        if b:
            parts.append(b)
    return "\n".join(parts) if len(parts) > 1 else ""


def clear_snapshot_cache(username: str = "") -> None:
    """清缓存（测试/配置变更用）"""
    with _LOCK:
        if username:
            _cache.pop(username, None)
        else:
            _cache.clear()


# ── 班级可见性（与 check_activity_visibility 同一套规则，只是按「班」而不是按「人」）──

def _norm_class(value: Any) -> str:
    s = str(value or "").strip()
    digits = re.sub(r"[^\d]", "", s)
    return digits or s


def _creator_covers_class(creator: str, grade: str, cls: str,
                          scope_of: Callable[[str], list]) -> bool:
    """creator 的任教范围是否覆盖 (grade, cls)。scope_of: creator → get_teacher_scope 结果"""
    try:
        groups = scope_of(creator) or []
    except Exception:
        return False
    want_cls = _norm_class(cls)
    for grp in groups:
        for g in (grp.get("grades") or []):
            if str(g.get("grade_name") or "") != grade:
                continue
            if g.get("all_classes"):
                return True
            if want_cls and want_cls in {_norm_class(c) for c in (g.get("classes") or [])}:
                return True
    return False


def class_can_see_exam(exam: dict, grade: str, cls: str,
                       scope_of: Callable[[str], list]) -> bool:
    """某班学生是否能看到这场考试（对齐 permission_service.check_activity_visibility）"""
    scope = str(exam.get("target_scope") or "").strip() or "teacher_classes"
    creator = str(exam.get("creator_username") or "")
    if scope == "all":
        return True
    if scope == "grade":
        gs = [g.strip() for g in str(exam.get("target_grade") or "").split(",") if g.strip()]
        if not gs:
            return _creator_covers_class(creator, grade, cls, scope_of)
        return grade in gs
    if scope == "class":
        gs = [g.strip() for g in str(exam.get("target_grade") or "").split(",") if g.strip()]
        cs = [_norm_class(c) for c in str(exam.get("target_class") or "").split(",") if c.strip()]
        if not gs or not cs:
            return _creator_covers_class(creator, grade, cls, scope_of)
        return grade in gs and _norm_class(cls) in cs
    if scope == "individual":
        return False
    # teacher_classes / 未知：看创建者的任教范围
    return _creator_covers_class(creator, grade, cls, scope_of)


# ── 侧栏同源指标 ──

def _sidebar_line(username: str, role: int, request) -> str:
    if request is None:
        return ""
    try:
        from backend.api.dashboard_router import dashboard_summary
        d = dashboard_summary(request) or {}
    except Exception as e:
        logger.debug(f"快照-侧栏同源指标失败 ({username}): {e}")
        return ""
    if not isinstance(d, dict) or d.get("role") not in ("teacher", "admin"):
        return ""
    parts: list[str] = []
    if d.get("total_students") is not None:
        parts.append(f"范围内学生 {d.get('total_students')} 人")
    es = d.get("exam_stats") or {}
    if es:
        parts.append(f"考试 {es.get('total', 0)} 场（草稿 {es.get('draft', 0)} / 已发布 {es.get('published', 0)} / 已结束 {es.get('ended', 0)}）")
    if d.get("active_task_count") is not None:
        parts.append(f"进行中任务 {d.get('active_task_count')} 个")
    if d.get("total_submissions") is not None:
        parts.append(f"已交作业 {d.get('total_submissions')} 份")
    if d.get("rollcall_this_week_rounds") is not None:
        parts.append(f"本周点名 {d.get('rollcall_this_week_rounds')} 轮")
    elif d.get("rollcall_this_week") is not None:
        parts.append(f"本周点名 {d.get('rollcall_this_week')} 轮")
    if d.get("today_chat_count") is not None:
        parts.append(f"今日学生对话 {d.get('today_chat_count')} 条")
    if d.get("teacher_quiz_count") is not None:
        parts.append(f"随堂测验 {d.get('teacher_quiz_count')} 个")
    if d.get("teacher_poll_count") is not None:
        parts.append(f"投票 {d.get('teacher_poll_count')} 个")
    if d.get("teacher_question_count") is not None:
        parts.append(f"课堂提问 {d.get('teacher_question_count')} 个")
    if d.get("discussion_active") is not None:
        parts.append(f"进行中讨论 {d.get('discussion_active')} 个")
    if d.get("practice_published") is not None:
        parts.append(f"进行中同步练习 {d.get('practice_published')} 个")
    if not parts:
        return ""
    return "- 教学数据（与「教学数据」侧栏同源）：" + "；".join(parts)


# ── 班级维度：最近一次考试的提交率 / 得分率 / 及格率 ──

def _fmt_pct(v: float) -> str:
    return f"{round(v, 1)}%"


def _class_exam_digest(role: int, students: list[dict], scope_of) -> tuple[list[str], int | None]:
    """返回 (班级最近考试行, 待批改份数)。

    - 教师：按任教班级聚合，每班取最近一场「可见且有提交」的考试；
    - 管理员：取全平台最近 3 场已结束/已发布考试做整体统计。
    - 待批改 = 候选考试里 status='submitted' 的作答数（限本范围学生）。
    """
    try:
        exams = q_execute_query(
            "SELECT id, title, status, creator_username, target_scope, target_grade, target_class, "
            "       target_users, created_at, total_score "
            "FROM exams WHERE status IN ('ended', 'published') ORDER BY created_at DESC, id DESC LIMIT ?",
            (_CANDIDATE_EXAMS,),
        ) or []
    except Exception as e:
        logger.debug(f"快照-候选考试查询失败: {e}")
        return [], None
    if not exams:
        return [], 0

    ids = [int(e["id"]) for e in exams]
    ph = ",".join("?" * len(ids))
    try:
        attempts = q_execute_query(
            f"SELECT exam_id, student_username, score, total_score, status FROM exam_attempts "
            f"WHERE exam_id IN ({ph}) AND status IN ('submitted', 'graded')",
            tuple(ids),
        ) or []
    except Exception as e:
        logger.debug(f"快照-作答查询失败: {e}")
        attempts = []

    # 学生 → 班级 映射；班级 → 名单
    username_class: dict[str, tuple[str, str]] = {}
    class_roster: dict[tuple[str, str], set[str]] = {}
    for s in students or []:
        g = str(s.get("grade") or "").strip()
        c = str(s.get("class") or "").strip()
        u = str(s.get("username") or "")
        if not u:
            continue
        username_class[u] = (g, c)
        class_roster.setdefault((g, c), set()).add(u)

    scope_usernames = set(username_class.keys()) if role == 1 else None

    by_exam: dict[int, list[dict]] = {}
    for a in attempts:
        u = str(a.get("student_username") or "")
        if scope_usernames is not None and u not in scope_usernames:
            continue
        by_exam.setdefault(int(a["exam_id"]), []).append(a)

    pending: int | None = None
    try:
        pending = sum(1 for a in attempts if str(a.get("status")) == "submitted"
                      and (scope_usernames is None or str(a.get("student_username") or "") in scope_usernames))
    except Exception:
        pending = None

    def _rate(a: dict) -> float | None:
        ts = float(a.get("total_score") or 0) or 0.0
        if ts <= 0:
            return None
        return float(a.get("score") or 0) / ts * 100.0

    lines: list[str] = []
    if role == 0:
        # 管理员：全平台最近 3 场有提交的考试
        shown = 0
        for ex in exams:
            rows = by_exam.get(int(ex["id"])) or []
            if not rows:
                continue
            rates = [r for r in (_rate(a) for a in rows) if r is not None]
            if not rates:
                continue
            st = _STATUS_LABEL.get(str(ex.get("status")), str(ex.get("status") or "-"))
            lines.append(
                f"  {shown + 1}.《{ex.get('title') or ''}》[{st}]：已交 {len(rows)} 份，"
                f"平均得分率 {_fmt_pct(sum(rates) / len(rates))}，及格率 {_fmt_pct(sum(1 for r in rates if r >= 60) / len(rates) * 100)}"
            )
            shown += 1
            if shown >= 3:
                break
        return lines, pending

    # 教师：按班级
    classes = [k for k, v in class_roster.items() if v and k[0]]
    if not classes:
        return [], pending
    shown = 0
    for (g, c) in classes[:_CLASS_DIGEST_MAX_CLASSES]:
        roster = class_roster[(g, c)]
        for ex in exams:
            if not class_can_see_exam(ex, g, c, scope_of):
                continue
            rows = [a for a in (by_exam.get(int(ex["id"])) or [])
                    if str(a.get("student_username") or "") in roster]
            if not rows:
                continue
            rates = [r for r in (_rate(a) for a in rows) if r is not None]
            if not rates:
                continue
            st = _STATUS_LABEL.get(str(ex.get("status")), str(ex.get("status") or "-"))
            total = len(roster)
            submit_rate = len(rows) / total * 100 if total else 0
            lines.append(
                f"  {shown + 1}. {g}{c}班《{ex.get('title') or ''}》[{st}]："
                f"已交 {len(rows)}/{total}（{_fmt_pct(submit_rate)}），平均得分率 {_fmt_pct(sum(rates) / len(rates))}，"
                f"及格率 {_fmt_pct(sum(1 for r in rates if r >= 60) / len(rates) * 100)}"
            )
            shown += 1
            break   # 该班只要最近一场
    if len(classes) > _CLASS_DIGEST_MAX_CLASSES:
        lines.append(f"  （其余 {len(classes) - _CLASS_DIGEST_MAX_CLASSES} 个班略）")
    return lines, pending


def _build(username: str, role: int, request=None) -> str:
    from backend.permission_service import (
        get_teacher_subjects, get_teacher_scope, get_students_in_scope,
    )

    lines: list[str] = []

    # ── 身份与任教范围（班级全量列出，不再 [:6] 截断）──
    row = execute_query("SELECT name FROM users WHERE username=?", (username,))
    name = row[0][0] if row and row[0][0] else username
    subjects = [s for s in (get_teacher_subjects(username) or []) if s]
    scope_of = get_teacher_scope
    if role == 0:
        scope_desc = "管理员（全平台）"
        try:
            n_students = int(execute_query(
                "SELECT COUNT(*) FROM users WHERE role=2 AND IFNULL(status,'active')='active'")[0][0] or 0)
        except Exception:
            n_students = 0
    else:
        parts: list[str] = []
        for grp in get_teacher_scope(username):
            for g in grp.get("grades", []):
                gname = str(g.get("grade_name") or "")
                if g.get("all_classes"):
                    parts.append(f"{gname}全部班级")
                elif g.get("classes"):
                    parts.append(f"{gname}" + "".join(f"{c}班" for c in g["classes"]))
                else:
                    parts.append(gname or "未配置班级")
        scope_desc = "、".join(dict.fromkeys(p for p in parts if p)) or "未配置任教范围"
        n_students = len(_students_for(username, role))
    lines.append(f"- 教师：{name}｜学科：{'、'.join(subjects) or '未配置'}｜任教：{scope_desc}｜范围内学生：{n_students} 人")

    # ── 教学数据（与侧栏同源）──
    side = _sidebar_line(username, role, request)
    if side:
        lines.append(side)

    # ── 学生名单（用于班级维度与薄弱点；与点名式学生简报共用同一份 60s 缓存）──
    students = _students_for(username, role)

    # ── 班级维度 / 全平台最近的考试 ──
    digest_lines, pending = _class_exam_digest(role, students, scope_of)
    if role == 0:
        if digest_lines:
            lines.append("- 全平台最近有提交的考试：")
            lines.extend(digest_lines)
        else:
            lines.append("- 全平台近期考试：暂无已结束/已发布的作答数据")
    else:
        if digest_lines:
            lines.append("- 班级最近一次考试（按班，最近一场该班可见且有提交的）：")
            lines.extend(digest_lines)
        else:
            lines.append("- 班级最近一次考试：任教班级暂无已发布/已结束考试的作答记录")

    # ── 我创建的近期考试（保留原口径，便于追问「我建的那几场」）──
    try:
        if role == 0:
            exams = q_execute_query(
                "SELECT id, title, status, total_score FROM exams ORDER BY created_at DESC LIMIT 3")
        else:
            exams = q_execute_query(
                "SELECT id, title, status, total_score FROM exams WHERE creator_username=? "
                "ORDER BY created_at DESC LIMIT 3", (username,))
        exams = list(exams or [])
        if exams:
            brief = []
            for ex in exams:
                st = _STATUS_LABEL.get(str(ex.get("status")), str(ex.get("status") or "-"))
                brief.append(f"《{ex.get('title') or ''}》[{st}]")
            lines.append("- 我创建的最近考试：" + "、".join(brief))
    except Exception:
        pass

    # ── 待批改 ──
    try:
        if pending is None:
            if role == 0:
                pending = int(q_execute_query("SELECT COUNT(*) AS n FROM exam_attempts WHERE status='submitted'")[0]["n"] or 0)
            else:
                pending = 0
        lines.append(f"- 待批改（已提交未评分，候选考试范围内）：{pending} 份")
    except Exception:
        pass

    # ── 薄弱知识点（错题本聚合，限前 300 名学生，标注样本量）──
    try:
        students_limited = students[:300]
        usernames = [str(s["username"]) for s in students_limited if s.get("username")]
        if usernames:
            ph = ",".join("?" * len(usernames))
            rows = execute_query(
                f"""SELECT knowledge_points, COUNT(*) AS q_cnt, COALESCE(SUM(wrong_count), 0) AS c
                    FROM wrong_book
                    WHERE student_username IN ({ph})
                      AND status='pending'
                      AND knowledge_points IS NOT NULL AND knowledge_points != ''
                    GROUP BY knowledge_points ORDER BY q_cnt DESC, c DESC LIMIT 5""",
                tuple(usernames),
            )
            label = "全平台" if role == 0 else "任教范围"
            if rows:
                lines.append(f"- {label}薄弱知识点 Top5（错题本待巩固题数，样本 {len(usernames)} 人）：" +
                             "；".join(f"{str(r[0]).strip()}×{int(r[1] or 0)}" for r in rows if r[0]))
    except Exception as e:
        logger.debug(f"快照-薄弱点查询失败: {e}")

    header = f"## 当前教学快照（平台实时数据，生成于 {datetime.now().strftime('%Y-%m-%d %H:%M')}）"
    return header + "\n" + "\n".join(lines)

# ── 模板占位符推荐值（P2+ · 我的模板「AI 推荐」）──
# 纯规则 + 平台数据（不调 LLM）：按占位符名字猜类型，从本范围数据里给候选值。

_PH_STUDENT = ("姓名", "学生", "同学", "名字")
_PH_CLASS = ("班级", "班别", "上课班级")
_PH_DURATION = ("时长", "分钟", "课时", "时间")
_PH_TOTAL = ("分值", "总分", "满分", "分数")
_PH_SUBJECT = ("学科", "科目")
_PH_KP = ("课题", "主题", "知识点", "章节", "内容", "单元", "题目", "考点", "专题")


def _placeholder_kind(name: str) -> str:
    n = str(name or "")
    if any(k in n for k in _PH_STUDENT):
        return "students"
    if any(k in n for k in _PH_CLASS):
        return "classes"
    if any(k in n for k in _PH_DURATION):
        return "duration"
    if any(k in n for k in _PH_TOTAL):
        return "total"
    if any(k in n for k in _PH_SUBJECT):
        return "subjects"
    if any(k in n for k in _PH_KP):
        return "kps"
    return ""


def suggest_placeholder_values(username: str, role: int, placeholders: list[str],
                               limit: int = 6) -> dict[str, list[str]]:
    """给模板占位符推荐候选值：姓名→本范围学生、班级→任教班级、课题/知识点→任教范围薄弱知识点、
    时长/分值→助教偏好默认值、学科→任教学科。只读，不调模型；未知占位符不返回。"""
    names_needed = {str(p) for p in placeholders or [] if str(p).strip()}
    if not names_needed:
        return {}
    kinds = {p: _placeholder_kind(p) for p in names_needed}
    pools: dict[str, list[str]] = {}

    def _students():
        try:
            return _students_for(username, role) or []
        except Exception:
            return []

    if any(k in ("students", "classes", "kps") for k in kinds.values()):
        students = _students()
    else:
        students = []

    if "students" in kinds.values():
        seen, arr = set(), []
        for s in students:
            nm = str(s.get("name") or "").strip()
            if nm and nm not in seen:
                seen.add(nm); arr.append(nm)
            if len(arr) >= limit:
                break
        pools["students"] = arr

    if "classes" in kinds.values():
        seen, arr = set(), []
        for s in students:
            g = str(s.get("grade") or "").strip()
            c = str(s.get("class") or "").strip()
            if g and c:
                label = f"{g}{c}班"
                if label not in seen:
                    seen.add(label); arr.append(label)
            if len(arr) >= limit:
                break
        pools["classes"] = arr

    if "subjects" in kinds.values():
        try:
            from backend.permission_service import get_teacher_subjects
            pools["subjects"] = [str(x) for x in (get_teacher_subjects(username) or []) if str(x).strip()][:limit]
        except Exception:
            pools["subjects"] = []

    if "kps" in kinds.values():
        arr = []
        try:
            usernames = [str(s.get("username")) for s in students[:300] if s.get("username")]
            if usernames:
                ph = ",".join("?" * len(usernames))
                rows = execute_query(
                    f"""SELECT knowledge_points, COUNT(*) AS c FROM wrong_book
                        WHERE student_username IN ({ph}) AND status='pending'
                          AND knowledge_points IS NOT NULL AND knowledge_points != ''
                        GROUP BY knowledge_points ORDER BY c DESC LIMIT ?""",
                    tuple(usernames) + (limit,),
                )
                arr = [str(r[0]).strip() for r in rows if r and r[0]]
        except Exception as e:
            logger.debug(f"占位符推荐-薄弱知识点失败 ({username}): {e}")
        pools["kps"] = arr

    # 时长 / 分值：助教偏好里设过就用，否则给常用默认
    if any(k in ("duration", "total") for k in kinds.values()):
        try:
            from backend.api.assistant_router import get_prefs
            pref = get_prefs(username) or {}
        except Exception:
            pref = {}
        pools["duration"] = [str(pref.get("default_duration") or 40)]
        pools["total"] = [str(pref.get("default_total") or 100)]

    out: dict[str, list[str]] = {}
    for ph, kind in kinds.items():
        if kind and pools.get(kind):
            out[ph] = pools[kind][:limit]
    return out

