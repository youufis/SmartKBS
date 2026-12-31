"""
统一权限服务
教师年级/班级权限的唯一入口，替代散落的 _parse_teacher_grade_class

核心原则:
- 管理员 (role=0): 全局权限，不查 teacher_assignments
- 教师 (role=1): 查 teacher_assignments 表
- 学生 (role=2): 查自身 grade_id/class_id 与教师匹配
"""
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Optional

from backend.database import execute_query, execute_insert_update, get_connection, execute_query_dict, DB_PATH
from backend.logger import logger
from backend.school_year import (expected_school_year_by_date, label_of, read_data_school_year,
                                 target_school_year, write_data_school_year)
from backend.auth import ROLE_ADMIN, ROLE_TEACHER, ROLE_STUDENT


# ── 请求级可见性 memo（A3）──────────────────────────────────────────────────
# 列表接口（测验列表 / 练习列表）对同一批 creator 逐行调 check_activity_visibility，
# 每次内部要走 is_admin → 查 users → can_access_class（多次查询）。实测 20.5ms/次 × 22 行。
# 这里给「一次请求内」加个可选 memo：with visibility_memo_scope(): 期间的
# is_student_in_teacher_scope / can_access_class 结果按 key 复用；**退出 with 即丢弃**
# （不做跨请求缓存 → 权限变更立即生效，不存在陈旧窗口）。不进入 with 时行为与原先完全一致。
_vis_memo_tls = threading.local()


@contextmanager
def visibility_memo_scope():
    prev = getattr(_vis_memo_tls, "memo", None)
    _vis_memo_tls.memo = {}
    try:
        yield
    finally:
        _vis_memo_tls.memo = prev


# ═══════════════════════════════════════════════════════════════
# 年级主数据
# ═══════════════════════════════════════════════════════════════

def get_all_grades(stage: str | None = None) -> list[dict[str, Any]]:
    """获取所有年级，可按学段筛选"""
    if stage:
        rows = execute_query_dict(
            "SELECT id, name, stage, sort_order FROM grades WHERE is_active=1 AND stage=? ORDER BY sort_order",
            (stage,),
        )
    else:
        rows = execute_query_dict(
            "SELECT id, name, stage, sort_order FROM grades WHERE is_active=1 ORDER BY sort_order",
        )
    return rows


def get_all_stages() -> list[str]:
    """获取所有学段"""
    rows = execute_query(
        "SELECT DISTINCT stage FROM grades WHERE is_active=1 AND stage!='' ORDER BY stage"
    )
    return [r[0] for r in rows]


def get_user_grade_class(username: str) -> tuple[str, str]:
    """查询用户的年级(grade)和班级(class)"""
    rows = execute_query(
        "SELECT grade, class FROM users WHERE username=?",
        (username,),
    )
    if rows and rows[0]:
        return str(rows[0][0] or ""), str(rows[0][1] or "")
    return "", ""


def upsert_grade(name: str, stage: str = "", sort_order: int = 0) -> int:
    """查找或创建年级，返回 grade_id"""
    rows = execute_query("SELECT id FROM grades WHERE name=?", (name,))
    if rows:
        return rows[0][0]
    # 自动推断学段
    if not stage:
        stage = _infer_stage(name)
    # 自动推断排序
    if not sort_order:
        sort_order = _infer_sort_order(name, stage)
    with get_connection() as conn:
        c = conn.cursor()
        c.execute(
            "INSERT INTO grades (name, stage, sort_order) VALUES (?, ?, ?)",
            (name, stage, sort_order),
        )
        conn.commit()
        assert c.lastrowid is not None
        return c.lastrowid


def get_grade_by_id(grade_id: int) -> dict[str, Any] | None:
    rows = execute_query_dict("SELECT id, name, stage, sort_order FROM grades WHERE id=?", (grade_id,))
    return rows[0] if rows else None


def get_grade_by_name(name: str) -> dict[str, Any] | None:
    rows = execute_query_dict("SELECT id, name, stage, sort_order FROM grades WHERE name=?", (name,))
    return rows[0] if rows else None


def _infer_stage(name: str) -> str:
    """根据年级名称自动推断学段"""
    if not name:
        return ""
    # 小学: 一年级~六年级 或 1年级~6年级
    for i in range(1, 7):
        if f"{i}" in name or f"{'一二三四五六'[i-1]}" in name:
            if "年级" in name or "年" in name:
                return "小学"
    # 初中: 初一~初三, 七年级~九年级
    if any(k in name for k in ["初", "七", "八", "九"]):
        return "初中"
    # 高中: 高一~高三
    if "高" in name:
        return "高中"
    return ""


def _infer_sort_order(name: str, stage: str) -> int:
    """根据年级名称推断排序"""
    base = {"小学": 10, "初中": 30, "高中": 50}.get(stage, 0)
    # 提取数字
    import re
    nums = re.findall(r'\d+', name)
    if nums:
        return base + int(nums[0]) * 2
    # 中文数字映射
    cn_map = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
              "七": 7, "八": 8, "九": 9}
    for cn, num in cn_map.items():
        if cn in name:
            return base + num * 2
    return base


# ═══════════════════════════════════════════════════════════════
# 班级主数据
# ═══════════════════════════════════════════════════════════════

def get_all_classes(grade_id: int) -> list[dict[str, Any]]:
    """获取某年级下的所有班级"""
    return execute_query_dict(
        "SELECT id, grade_id, name, display_name, sort_order FROM classes WHERE grade_id=? ORDER BY sort_order",
        (grade_id,),
    )


def upsert_class(grade_id: int, name: str, display_name: str = "") -> int:
    """查找或创建班级，返回 class_id"""
    rows = execute_query("SELECT id FROM classes WHERE grade_id=? AND name=?", (grade_id, name))
    if rows:
        return rows[0][0]
    # 生成 display_name
    if not display_name:
        grade_info = get_grade_by_id(grade_id)
        grade_name = grade_info["name"] if grade_info else ""
        # 如果 name 已包含"班"，直接拼接；否则加"班"后缀
        if "班" in name:
            display_name = f"{grade_name}{name}"
        else:
            display_name = f"{grade_name}{name}班"
    # 自动排序
    import re
    nums = re.findall(r'\d+', name)
    sort_order = int(nums[0]) * 2 if nums else 0
    with get_connection() as conn:
        c = conn.cursor()
        c.execute(
            "INSERT INTO classes (grade_id, name, display_name, sort_order) VALUES (?, ?, ?, ?)",
            (grade_id, name, display_name, sort_order),
        )
        # 建班当场就把「级」归属写上：否则新班要等下次启动的同步才有标签，
        # 期间导入/升年级看到的都是空级（CSV 导入建班是常见路径）
        try:
            from backend.database import _sync_class_cohorts
            _sync_class_cohorts(c)
        except Exception as e:
            logger.warning(f"[班级] cohort（级）归属同步失败（班级已建好）: {e}")
        conn.commit()
        assert c.lastrowid is not None
        return c.lastrowid


def get_class_by_id(class_id: int) -> dict[str, Any] | None:
    rows = execute_query_dict(
        "SELECT id, grade_id, name, display_name, sort_order FROM classes WHERE id=?", (class_id,)
    )
    return rows[0] if rows else None


def get_class_by_name(grade_id: int, name: str) -> dict[str, Any] | None:
    rows = execute_query_dict(
        "SELECT id, grade_id, name, display_name, sort_order FROM classes WHERE grade_id=? AND name=?",
        (grade_id, name),
    )
    return rows[0] if rows else None


# ═══════════════════════════════════════════════════════════════
# 教师任教关系
# ═══════════════════════════════════════════════════════════════

def get_teacher_assignments(teacher_username: str) -> list[dict[str, Any]]:
    """获取教师的所有任教关系"""
    return execute_query_dict(
        """SELECT ta.id, ta.teacher_username, ta.grade_id, ta.class_id, ta.subject,
                  g.name AS grade_name, g.stage,
                  c.name AS class_name, c.display_name AS class_display_name
           FROM teacher_assignments ta
           JOIN grades g ON ta.grade_id = g.id
           LEFT JOIN classes c ON ta.class_id = c.id
           WHERE ta.teacher_username = ?
           ORDER BY g.sort_order, c.sort_order""",
        (teacher_username,),
    )


def get_teacher_subjects(teacher_username: str) -> list[str]:
    """获取教师的任教学科列表（去重），管理员返回系统全部学科"""
    from backend.auth import is_admin
    if is_admin(teacher_username):
        from backend.subject_config import get_subjects
        return get_subjects()
    rows = execute_query_dict(
        "SELECT DISTINCT subject FROM teacher_assignments WHERE teacher_username=? AND subject!=''",
        (teacher_username,),
    )
    return [r['subject'] for r in rows]


def get_teacher_grades(teacher_username: str) -> list[dict[str, Any]]:
    """教师任教的年级列表（去重），管理员返回全部"""
    from backend.auth import is_admin
    if is_admin(teacher_username):
        return get_all_grades()
    return execute_query_dict(
        """SELECT DISTINCT g.id, g.name, g.stage, g.sort_order
           FROM teacher_assignments ta
           JOIN grades g ON ta.grade_id = g.id
           WHERE ta.teacher_username = ?
           ORDER BY g.sort_order""",
        (teacher_username,),
    )


def get_teacher_classes(teacher_username: str, grade_id: int) -> list[dict[str, Any]]:
    """教师在指定年级的任教班级，class_id=NULL 表示该年级全部班级"""
    from backend.auth import is_admin
    if is_admin(teacher_username):
        return get_all_classes(grade_id)

    rows = execute_query(
        "SELECT class_id FROM teacher_assignments WHERE teacher_username=? AND grade_id=? AND class_id IS NULL",
        (teacher_username, grade_id),
    )
    if rows:
        return get_all_classes(grade_id)

    return execute_query_dict(
        """SELECT DISTINCT c.id, c.grade_id, c.name, c.display_name, c.sort_order
           FROM teacher_assignments ta
           JOIN classes c ON ta.class_id = c.id
           WHERE ta.teacher_username = ? AND ta.grade_id = ?
           ORDER BY c.sort_order""",
        (teacher_username, grade_id),
    )


def _class_no_of(name: Any) -> str:
    """班级名 → 短班号："高一1班"/"1班"/"1" 都取到 "1"；纯文字班名（"实验班"）去掉"班"原样给回"""
    s = str(name if name is not None else "").replace("班", "").strip()
    if not s:
        return ""
    digits = ""
    for ch in reversed(s):
        if ch.isdigit():
            digits = ch + digits
        else:
            break
    return digits or s


def _class_sort_key(token: str) -> tuple[int, int, str]:
    """数字班号按数值序排前，非数字班名按字典序跟后 —— 展示层压缩连续号段依赖这个顺序"""
    return (0, int(token), "") if token.isdigit() else (1, 0, token)


def get_teacher_scope(teacher_username: str) -> list[dict[str, Any]]:
    """教师任教范围（按学科分组），与所有越权校验同源：只认 teacher_assignments。

    为什么不再用 users.grade / users.class 那两条竖线字符串（2026-10）：
      1) 权限判定全部走 teacher_assignments，展示走 legacy 列，只要有旁路写入
         （批量导入、升年级工具），横幅就变成"说能管 15 个班、接口只放行 13 个班"；
      2) legacy 把学科压成另一条独立清单，"哪个班教哪门课"在展示层直接丢了；
      3) class_id IS NULL 表示"该年级全部班级"，legacy 只能渲染成光秃秃的年级名，
         和"这个年级压根没填班级"长得一模一样，这里用 all_classes 显式区分。

    返回 [{"subject": "通用技术",
           "grades": [{"grade_id": 10, "grade_name": "高一",
                       "all_classes": False, "classes": ["1", "2", ...]}]}]
    班级只留短班号并排好数值序，连续号段的压缩交给展示层。
    """
    rows = get_teacher_assignments(teacher_username)
    groups: dict[str, dict[int, dict[str, Any]]] = {}
    grade_order: dict[str, list[int]] = {}
    subject_order: list[str] = []

    for r in rows:
        subject = str(r.get("subject") or "").strip()
        gid = int(r["grade_id"])
        if subject not in groups:
            groups[subject] = {}
            grade_order[subject] = []
            subject_order.append(subject)
        grade = groups[subject].get(gid)
        if grade is None:
            grade = {"grade_id": gid, "grade_name": str(r.get("grade_name") or ""),
                     "all_classes": False, "classes": []}
            groups[subject][gid] = grade
            grade_order[subject].append(gid)
        if r.get("class_id") is None:
            # 整年级任教：不再列具体班级，列了反而误导（看起来像只教其中几个）
            grade["all_classes"] = True
            grade["classes"] = []
            continue
        if not grade["all_classes"]:
            token = _class_no_of(r.get("class_display_name") or r.get("class_name"))
            if token and token not in grade["classes"]:
                grade["classes"].append(token)

    result: list[dict[str, Any]] = []
    for subject in subject_order:
        grades = [groups[subject][gid] for gid in grade_order[subject]]
        for grade in grades:
            grade["classes"].sort(key=_class_sort_key)
        result.append({"subject": subject, "grades": grades})
    return result


def assign_teacher(teacher_username: str, grade_id: int, class_id: int | None = None, subject: str = ""):
    """为教师添加任教关系（幂等）"""
    execute_insert_update(
        """INSERT OR IGNORE INTO teacher_assignments (teacher_username, grade_id, class_id, subject)
           VALUES (?, ?, ?, ?)""",
        (teacher_username, grade_id, class_id, subject),
    )


def remove_teacher_assignment(teacher_username: str, grade_id: int, class_id: int | None = None):
    """移除教师的任教关系"""
    if class_id is None:
        execute_insert_update(
            "DELETE FROM teacher_assignments WHERE teacher_username=? AND grade_id=? AND class_id IS NULL",
            (teacher_username, grade_id),
        )
    else:
        execute_insert_update(
            "DELETE FROM teacher_assignments WHERE teacher_username=? AND grade_id=? AND class_id=?",
            (teacher_username, grade_id, class_id),
        )


def clear_teacher_assignments(teacher_username: str):
    """清除教师所有任教关系（用于重新导入）"""
    execute_insert_update(
        "DELETE FROM teacher_assignments WHERE teacher_username=?",
        (teacher_username,),
    )


# ═══════════════════════════════════════════════════════════════
# 权限检查（统一入口）
# ═══════════════════════════════════════════════════════════════

def can_access_grade(username: str, grade_id: int) -> bool:
    """用户是否有权限访问该年级"""
    from backend.auth import is_admin
    if is_admin(username):
        return True
    rows = execute_query(
        "SELECT 1 FROM teacher_assignments WHERE teacher_username=? AND grade_id=?",
        (username, grade_id),
    )
    return len(rows) > 0


def can_access_class(username: str, grade_id: int, class_id: int) -> bool:
    """用户是否有权限访问该班级"""
    from backend.auth import is_admin
    memo = getattr(_vis_memo_tls, "memo", None)
    mkey = ("access", username, grade_id, class_id)
    if memo is not None and mkey in memo:
        return memo[mkey]
    if is_admin(username):
        result = True
    else:
        rows = execute_query(
            "SELECT 1 FROM teacher_assignments WHERE teacher_username=? AND grade_id=? AND class_id=?",
            (username, grade_id, class_id),
        )
        if rows:
            result = True
        else:
            rows = execute_query(
                "SELECT 1 FROM teacher_assignments WHERE teacher_username=? AND grade_id=? AND class_id IS NULL",
                (username, grade_id),
            )
            result = len(rows) > 0
    if memo is not None:
        memo[mkey] = result
    return result


def is_student_in_teacher_scope(student_username: str, teacher_username: str) -> bool:
    """判断学生是否在教师的管辖范围内"""
    from backend.auth import is_admin
    memo = getattr(_vis_memo_tls, "memo", None)
    mkey = ("scope", student_username, teacher_username)
    if memo is not None and mkey in memo:
        return memo[mkey]
    if is_admin(teacher_username):
        result = True
    else:
        student = execute_query_dict(
            "SELECT grade_id, class_id FROM users WHERE username=?", (student_username,)
        )
        if not student or not student[0].get("grade_id"):
            result = False
        else:
            s = student[0]
            result = can_access_class(teacher_username, s["grade_id"], s.get("class_id") or 0)
    if memo is not None:
        memo[mkey] = result
    return result


def get_students_in_scope(username: str, grade_id: int | None = None, class_id: int | None = None) -> list[dict[str, Any]]:
    """获取用户管辖范围内的学生"""
    from backend.auth import is_admin
    if is_admin(username):
        # 管理员：可筛选
        conditions = ["u.role=2", "IFNULL(u.status,'active')='active'"]
        params = []
        if grade_id:
            conditions.append("u.grade_id=?")
            params.append(grade_id)
        if class_id:
            conditions.append("u.class_id=?")
            params.append(class_id)
        where = " AND ".join(conditions)
        return execute_query_dict(
            f"SELECT u.username, u.name, u.grade, u.class, u.grade_id, u.class_id FROM users u WHERE {where} ORDER BY u.grade, u.class, u.name",
            tuple(params),
        )

    # 教师：只返回自己任教范围内的学生
    assignments = get_teacher_assignments(username)
    if not assignments:
        return []

    result = []
    seen = set()
    for a in assignments:
        gid = a["grade_id"]
        if grade_id and gid != grade_id:
            continue
        cid = a.get("class_id")
        if class_id and cid != class_id:
            continue

        if cid is None:
            # 该年级全部学生
            students = execute_query_dict(
                "SELECT u.username, u.name, u.grade, u.class, u.grade_id, u.class_id FROM users u WHERE u.role=2 AND IFNULL(u.status,'active')='active' AND u.grade_id=?",
                (gid,),
            )
        else:
            students = execute_query_dict(
                "SELECT u.username, u.name, u.grade, u.class, u.grade_id, u.class_id FROM users u WHERE u.role=2 AND IFNULL(u.status,'active')='active' AND u.grade_id=? AND u.class_id=?",
                (gid, cid),
            )
        for s in students:
            if s["username"] not in seen:
                seen.add(s["username"])
                result.append(s)
    return result


def get_teachers_for_student(student_username: str) -> list[str]:
    """获取某学生的所有任教教师用户名列表（通过 teacher_assignments）"""
    student = execute_query_dict(
        "SELECT grade_id, class_id FROM users WHERE username=?",
        (student_username,),
    )
    if not student or not student[0].get("grade_id"):
        return []
    s = student[0]
    gid = s["grade_id"]
    cid = s.get("class_id")
    if cid:
        rows = execute_query_dict(
            """SELECT DISTINCT teacher_username FROM teacher_assignments
               WHERE grade_id=? AND (class_id=? OR class_id IS NULL)""",
            (gid, cid),
        )
    else:
        rows = execute_query_dict(
            """SELECT DISTINCT teacher_username FROM teacher_assignments
               WHERE grade_id=?""",
            (gid,),
        )
    return [r["teacher_username"] for r in rows]


def check_teacher_access_to_student(
    teacher_username: str,
    student_username: str,
) -> bool:
    """判断教师是否有权限访问该学生数据（通过 teacher_assignments）"""
    return is_student_in_teacher_scope(student_username, teacher_username)


# ═══════════════════════════════════════════════════════════════
# 活动目标范围工具（统一入口）
# ═══════════════════════════════════════════════════════════════

def get_students_by_scope(
    creator_username: str,
    target_scope: str = "teacher_classes",
    target_grade: str = "",
    target_class: str = "",
    target_users: str = "",
) -> list[dict[str, Any]]:
    """
    根据目标范围参数获取对应的学生列表

    target_scope 取值:
      'all'             - 全体学生
      'teacher_classes' - 教师任教的所有班级（默认）
      'grade'           - 指定年级（target_grade）
      'class'           - 指定班级（target_grade + target_class）
      'individual'      - 定向学生（target_users，逗号分隔用户名）
    """
    from backend.auth import is_admin

    # 兼容旧数据：target_scope 为 NULL/空字符串时视为 teacher_classes
    if not target_scope:
        target_scope = "teacher_classes"

    # 管理员创建的活动，默认全体可见
    if target_scope == "all" or target_scope == "teacher_classes" and is_admin(creator_username):
        return execute_query_dict(
            "SELECT u.username, u.name, u.grade, u.class, u.grade_id, u.class_id FROM users u WHERE u.role=2 AND IFNULL(u.status,'active')='active' ORDER BY u.grade, u.class, u.name"
        )

    if target_scope == "teacher_classes":
        # 按教师任教班级查询
        return get_students_in_scope(creator_username)

    if target_scope == "grade":
        if not target_grade:
            return get_students_in_scope(creator_username)
        # 指定年级
        grades = [g.strip() for g in target_grade.split(",") if g.strip()]
        students = []
        seen = set()
        for g_name in grades:
            rows = execute_query_dict(
                "SELECT u.username, u.name, u.grade, u.class, u.grade_id, u.class_id FROM users u WHERE u.role=2 AND IFNULL(u.status,'active')='active' AND u.grade=?",
                (g_name,),
            )
            for s in rows:
                if s["username"] not in seen:
                    seen.add(s["username"])
                    students.append(s)
        return students

    if target_scope == "class":
        if not target_grade or not target_class:
            return get_students_in_scope(creator_username)
        # 指定班级（支持多班级逗号分隔）
        grades = [g.strip() for g in target_grade.split(",") if g.strip()]
        classes = [c.strip() for c in target_class.split(",") if c.strip()]
        students = []
        seen = set()
        import re
        for g_name in grades:
            for c_name in classes:
                c_num = re.sub(r'[^\d]', '', c_name) if c_name else ''
                rows = execute_query_dict(
                    """SELECT u.username, u.name, u.grade, u.class, u.grade_id, u.class_id
                       FROM users u WHERE u.role=2 AND IFNULL(u.status,'active')='active' AND u.grade=? AND (u.class=? OR u.class=?)""",
                    (g_name, c_name, c_num),
                )
                for s in rows:
                    if s["username"] not in seen:
                        seen.add(s["username"])
                        students.append(s)
        return students

    if target_scope == "individual":
        if not target_users:
            return get_students_in_scope(creator_username)
        # 定向学生
        usernames = [u.strip() for u in target_users.split(",") if u.strip()]
        if not usernames:
            return get_students_in_scope(creator_username)
        placeholders = ",".join("?" for _ in usernames)
        return execute_query_dict(
            f"SELECT u.username, u.name, u.grade, u.class, u.grade_id, u.class_id FROM users u WHERE u.role=2 AND IFNULL(u.status,'active')='active' AND u.username IN ({placeholders})",
            tuple(usernames),
        )

    # 安全默认值：回退到教师任教班级
    return get_students_in_scope(creator_username)


def get_student_identity(usernames: list) -> dict:
    """批量解析学生的 姓名/年级/班级(规范名)。

    年级班级优先取 grades/classes 规范表, 再回退 users 的遗留文本列;
    遗留列里班级可能只存数字("1"), 统一补成"高一1班"这种可读形式。
    """
    names = [str(x or "").strip() for x in usernames]
    names = [n for n in dict.fromkeys(names) if n]
    out: dict[str, dict[str, str]] = {}
    if not names:
        return out
    ph = ",".join("?" for _ in names)
    rows = execute_query_dict(
        f"""SELECT u.username, u.name,
                   COALESCE(g.name, u.grade, '') AS grade_name,
                   COALESCE(c.display_name, c.name, u.class, '') AS class_name
            FROM users u
            LEFT JOIN grades g ON u.grade_id = g.id
            LEFT JOIN classes c ON u.class_id = c.id
            WHERE u.username IN ({ph})""",
        tuple(names),
    )
    for r in rows or []:
        grade = str(r.get("grade_name") or "").strip()
        cls = str(r.get("class_name") or "").strip()
        if cls.isdigit():
            cls = f"{grade}{cls}班" if grade else f"{cls}班"
        if grade and cls.startswith(grade):
            tag = cls
        elif grade and cls:
            tag = f"{grade}·{cls}"
        else:
            tag = grade or cls
        out[str(r["username"])] = {
            "name": str(r.get("name") or r["username"]),
            "grade": grade, "class": cls, "tag": tag,
        }
    return out


def attach_student_info(rows: list, key: str = "username", prefix: str = "",
                        overwrite: bool = False) -> list:
    """给响应里的每一行补 姓名/年级/班级, 供各管理面直接展示。

    只增列不改语义; 已存在且非空的字段默认不覆盖(overwrite=True 时覆盖,
    用于把 class_name 这类"数字班级"纠正成规范名)。
    """
    if not rows:
        return rows
    ident = get_student_identity([r.get(key) for r in rows if isinstance(r, dict)])
    for r in rows:
        if not isinstance(r, dict):
            continue
        info = ident.get(str(r.get(key) or "")) or {}
        for fld, val in (("name", info.get("name", "")), ("grade", info.get("grade", "")),
                         ("class_name", info.get("class", ""))):
            k = prefix + fld
            if overwrite or not r.get(k):
                r[k] = val
    return rows


def check_activity_visibility(
    student_username: str,
    student_grade: str,
    student_class: str,
    creator_username: str,
    target_scope: str = "teacher_classes",
    target_grade: str = "",
    target_class: str = "",
    target_users: str = "",
) -> bool:
    """
    判断某学生对某个活动的可见性
    用于学生端列表过滤
    """
    from backend.auth import is_admin

    # 兼容旧数据：target_scope 为 NULL/空字符串时视为 teacher_classes
    if not target_scope:
        target_scope = "teacher_classes"

    if target_scope == "all":
        return True

    if target_scope == "teacher_classes":
        # 判断学生是否在教师的任教范围内
        return is_student_in_teacher_scope(student_username, creator_username)

    if target_scope == "grade":
        if not target_grade:
            # 未指定具体年级时回退到教师任教班级
            return is_student_in_teacher_scope(student_username, creator_username)
        target_grades = [g.strip() for g in target_grade.split(",") if g.strip()]
        return student_grade in target_grades

    if target_scope == "class":
        if not target_grade or not target_class:
            # 未指定具体年级/班级时回退到教师任教班级
            return is_student_in_teacher_scope(student_username, creator_username)
        target_grades = [g.strip() for g in target_grade.split(",") if g.strip()]
        target_classes = [c.strip() for c in target_class.split(",") if c.strip()]
        if student_grade not in target_grades:
            return False
        # 班级名支持精确匹配或数字提取
        import re
        for tc in target_classes:
            if student_class == tc:
                return True
            tc_num = re.sub(r'[^\d]', '', tc)
            if tc_num and student_class == tc_num:
                return True
            if tc_num and student_class == f"{tc_num}班":
                return True
        return False

    if target_scope == "individual":
        if not target_users:
            return is_student_in_teacher_scope(student_username, creator_username)
        usernames = [u.strip() for u in target_users.split(",") if u.strip()]
        return student_username in usernames

    # 安全的默认值：回退到教师任教班级匹配（而非全体可见）
    return is_student_in_teacher_scope(student_username, creator_username)


def get_target_students(
    creator_username: str,
    target_scope: str = "",
    target_grade: str = "",
    target_class: str = "",
    target_users: str = "",
    target_students: list | None = None,
) -> list[dict]:
    """活动的目标学生名单 —— 与 check_activity_visibility 完全同口径的"枚举形态"。

    背景：教师端名册/参与率/一键提醒此前各路由自己解析范围，`teacher_classes`
    一律回退成"全校学生"：参与率分母大一个数量级，「提醒未交」会推给全校。
    学生端可见性（check_activity_visibility）一直是对的——本函数把两套口径合一：
    名单 = 能看到这场活动的人。
    """
    import re as _re
    from backend.auth import is_admin

    def _all_active_students() -> list[dict]:
        return execute_query_dict(
            "SELECT username, name, grade, class FROM users "
            "WHERE role=2 AND IFNULL(status,'active')='active'") or []

    def _students_in_grades(grades: list[str]) -> list[dict]:
        ph = ",".join("?" for _ in grades)
        return execute_query_dict(
            f"SELECT username, name, grade, class FROM users "
            f"WHERE role=2 AND IFNULL(status,'active')='active' AND grade IN ({ph})",
            tuple(grades)) or []

    # 1) 显式名单优先（individual / 错题巩固按人推送）
    names = [str(x).strip() for x in (target_students or []) if str(x).strip()]
    if not names:
        names = [s.strip() for s in str(target_users or "").replace("，", ",").split(",") if s.strip()]
    if names:
        ph = ",".join("?" for _ in names)
        return execute_query_dict(
            f"SELECT username, name, grade, class FROM users WHERE role=2 AND username IN ({ph})",
            tuple(names)) or []

    scope = (target_scope or "teacher_classes").strip()
    grades = [g.strip() for g in str(target_grade or "").replace("，", ",").split(",") if g.strip()]
    classes = [c.strip() for c in str(target_class or "").replace("，", ",").split(",") if c.strip()]

    # 2) 明确"全体"
    if scope in ("all", "school"):
        return _all_active_students()

    # 3) 指定年级（含值）/ 指定年级+班级（含值）—— 与可见性一样按 grade 文本 + 班级号匹配
    if scope == "grade" and grades:
        return _students_in_grades(grades)
    if scope == "class" and grades and classes:
        out = []
        for r in _students_in_grades(grades):
            cls = str(r.get("class") or "").strip()
            for tc in classes:
                tc_num = _re.sub(r"[^\d]", "", tc)
                if cls == tc or (tc_num and (cls == tc_num or cls == f"{tc_num}班")):
                    out.append(r)
                    break
        return out

    # 4) 其余一律 = 任教范围（teacher_classes；grade/class 缺值时的回退与可见性一致）
    if is_admin(creator_username):
        return _all_active_students()
    return get_students_in_scope(creator_username) or []


def filter_activities_by_scope(
    activities: list[dict[str, Any]],
    student_username: str,
) -> list[dict[str, Any]]:
    """
    对学生可见的活动列表按目标范围过滤
    每个 activity dict 需包含:
      creator_username, target_scope, target_grade, target_class, target_users
    """
    # 查询学生的年级班级
    student_rows = execute_query_dict(
        "SELECT grade, class FROM users WHERE username=?",
        (student_username,),
    )
    if not student_rows:
        return activities  # 查不到学生信息则全部返回（兼容）
    student_grade = str(student_rows[0].get("grade") or "").strip()
    student_class = str(student_rows[0].get("class") or "").strip()

    result = []
    for act in activities:
        if check_activity_visibility(
            student_username,
            student_grade,
            student_class,
            act.get("creator_username", ""),
            act.get("target_scope", "teacher_classes"),
            act.get("target_grade", ""),
            act.get("target_class", ""),
            act.get("target_users", ""),
        ):
            result.append(act)
    return result


# ═══════════════════════════════════════════════════════════════
# 旧格式兼容（迁移期使用）
# ═══════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════
# 共享资源权限检查（统一入口）
# ═══════════════════════════════════════════════════════════════

def _resolve_class_id_flexible(grade_id: int, class_name: str) -> int | None:
    """灵活解析班级名称到 class_id，支持 name/display_name/纯数字 三种格式"""
    if not class_name:
        return None
    # 1) 精确匹配 name
    row = execute_query_dict(
        "SELECT id FROM classes WHERE grade_id=? AND name=?", (grade_id, class_name)
    )
    if row:
        return row[0]["id"]
    # 2) 精确匹配 display_name
    row = execute_query_dict(
        "SELECT id FROM classes WHERE grade_id=? AND display_name=?", (grade_id, class_name)
    )
    if row:
        return row[0]["id"]
    # 3) 提取数字匹配 name 为 "X班"
    import re
    nums = re.findall(r'\d+', class_name)
    if nums:
        name_candidate = f"{nums[0]}班"
        row = execute_query_dict(
            "SELECT id FROM classes WHERE grade_id=? AND name=?", (grade_id, name_candidate)
        )
        if row:
            return row[0]["id"]
    return None


def _teacher_can_access_scope(
    teacher_username: str,
    target_grades: list[str],
    target_classes: list[str],
) -> bool:
    """检查教师是否有权限看到某个年级/班级范围的共享资源

    教师如果任教该年级（或该年级下的具体班级），则对该范围的资源共享可见。
    班级名称支持 name/display_name/纯数字 三种格式的匹配。
    """
    assignments = get_teacher_assignments(teacher_username)
    if not assignments:
        return False

    # 收集教师任教的年级ID集合和 年级→班级 映射
    teacher_grade_ids = set()
    teacher_grade_classes: dict[int, set[int | None]] = {}
    for a in assignments:
        gid = a["grade_id"]
        teacher_grade_ids.add(gid)
        cid = a.get("class_id")  # None 表示整个年级
        if gid not in teacher_grade_classes:
            teacher_grade_classes[gid] = set()
        teacher_grade_classes[gid].add(cid)

    for g_name in target_grades:
        grade_info = get_grade_by_name(g_name)
        if not grade_info:
            continue
        gid = grade_info["id"]
        # 教师不任教该年级
        if gid not in teacher_grade_ids:
            continue
        # 没有指定班级 → 教师任教该年级（整个年级或部分班级都算）
        if not target_classes:
            return True
        # 有指定班级：检查教师是否任教这些班级
        for c_name in target_classes:
            # 教师在该年级有全部班级权限
            if None in teacher_grade_classes.get(gid, set()):
                return True
            class_id = _resolve_class_id_flexible(gid, c_name)
            if class_id and class_id in teacher_grade_classes.get(gid, set()):
                return True
    return False


def check_share_visibility(
    viewer_username: str,
    share_scope: str,
    target_users_csv: str = "",
    target_grade_csv: str = "",
    target_class_csv: str = "",
) -> bool:
    """
    统一检查共享资源对用户的可见性

    这是共享权限的统一入口函数，所有共享资源的可见性判断都应通过此函数。
    替代 sharing_router 中分散的 _check_share_scope 逻辑。

    参数:
        viewer_username: 查看共享资源的用户名
        share_scope: 共享范围 ('all', 'staff', 'teacher', 'class')
        target_users_csv: 逗号分隔的目标用户名列表
        target_grade_csv: 逗号分隔的目标年级名称列表
        target_class_csv: 逗号分隔的目标班级名称列表

    返回:
        True 表示用户对该资源可见
    """
    from backend.auth import is_admin

    # ── scope='all': 所有人可见 ──
    if share_scope == 'all':
        return True

    # 获取查看者信息
    viewer_rows = execute_query_dict(
        "SELECT username, grade, class, role, grade_id, class_id FROM users WHERE username=?",
        (viewer_username,),
    )
    if not viewer_rows:
        return False
    v = viewer_rows[0]
    viewer_role = v["role"]
    viewer_grade_str = str(v["grade"] or "")
    viewer_class_str = str(v["class"] or "")
    viewer_grade_id = v.get("grade_id")
    viewer_class_id = v.get("class_id")

    # ── scope='staff': 管理员和教师可见 ──
    if share_scope == 'staff':
        return viewer_role in (ROLE_ADMIN, ROLE_TEACHER)

    # 解析 CSV 为目标列表
    target_users = [u.strip() for u in target_users_csv.split(",") if u.strip()] if target_users_csv else []
    target_grades = [g.strip() for g in target_grade_csv.split(",") if g.strip()] if target_grade_csv else []
    target_classes = [c.strip() for c in target_class_csv.split(",") if c.strip()] if target_class_csv else []

    # ── scope='teacher': 检查 target_users 或年级/班级匹配 ──
    if share_scope == 'teacher':
        # 直接用户匹配
        if viewer_username in target_users:
            return True
        # 组合共享: 同时指定了年级和班级时匹配学生
        if viewer_role == ROLE_STUDENT and target_grades and target_classes:
            return _match_grade_class(
                viewer_grade_str, viewer_class_str,
                viewer_grade_id, viewer_class_id,
                target_grades, target_classes,
            )
        return False

    # ── scope='class': 年级/班级匹配 ──
    if share_scope == 'class':
        if not target_grades:
            return False

        # 管理员：可见所有按年级/班级共享的资源
        if viewer_role == ROLE_ADMIN:
            return True

        # 教师：检查是否任教该年级/班级
        if viewer_role == ROLE_TEACHER:
            return _teacher_can_access_scope(
                viewer_username, target_grades, target_classes
            )

        # 学生：按年级/班级匹配
        return _match_grade_class(
            viewer_grade_str, viewer_class_str,
            viewer_grade_id, viewer_class_id,
            target_grades, target_classes,
        )

    return False


def _match_grade_class(
    viewer_grade_str: str,
    viewer_class_str: str,
    viewer_grade_id: int | None,
    viewer_class_id: int | None,
    target_grades: list[str],
    target_classes: list[str],
) -> bool:
    """匹配用户的年级/班级是否在目标列表中（支持名称和 ID 双重匹配）"""
    # 年级匹配（名称）
    grade_ok = viewer_grade_str in target_grades
    # 年级匹配（ID）
    if not grade_ok and viewer_grade_id:
        for g_name in target_grades:
            grade_info = get_grade_by_name(g_name)
            if grade_info and grade_info["id"] == viewer_grade_id:
                grade_ok = True
                break

    if not grade_ok:
        return False

    # 如果未指定班级，表示该年级所有班级可见
    if not target_classes:
        return True

    # 班级匹配（名称）
    class_ok = viewer_class_str in target_classes
    # 班级匹配（ID，支持 name/display_name/纯数字）
    if not class_ok and viewer_class_id and viewer_grade_id:
        for c_name in target_classes:
            resolved_id = _resolve_class_id_flexible(viewer_grade_id, c_name)
            if resolved_id and resolved_id == viewer_class_id:
                class_ok = True
                break

    return class_ok


# ═══════════════════════════════════════════════════════════════
# 批量升年级（V9.4 重写：班级对整体随迁 + 运行留痕 + 按次回滚）
#
# 旧实现只做了一半：users 搬年级、scores/rollcall 搬 grade 字段，而
# class_name / class_id 与 teacher_assignments 原地不动。下游一律按
# (teacher, grade, class_name) 定位（score_utils / rollcall_router），
# 于是「升完年级积分清零、点名权重复位、教师看不见自己学生」，
# 下一次加分还会另起一行，把旧行变成孤儿。
# 现在以「班级对」为迁移单位，一次执行 = 一条可回滚的运行记录。
# ═══════════════════════════════════════════════════════════════

# 随迁数据表登记。group 对应 API 开关：
#   scores     —— sync_scores（课堂积分 + 积分流水）
#   rollcall   —— sync_rollcall（点名权重/临时态/历史 + 抽问状态与台账）
#   activities —— sync_activities（闯关/抢答/白板，默认不动，勾选才随迁）
# 定位键优先 class_id（精确），无该列时退回 (grade, class_name) 文本键；
# 列存在性运行时探测，schema 漂移不会静默漏迁。
# 永不迁移：login_logs —— 它记录登录当时的年级，属于审计快照。
_PROMOTION_DATA_TABLES: tuple[dict[str, str], ...] = (
    {"table": "scores", "group": "scores"},
    {"table": "score_logs", "group": "scores"},
    {"table": "rollcall_weights", "group": "rollcall"},
    {"table": "rollcall_meta", "group": "rollcall"},
    {"table": "rollcall_history", "group": "rollcall"},
    {"table": "pick_state", "group": "rollcall"},
    {"table": "pick_ledger", "group": "rollcall"},
    {"table": "class_drill_sessions", "group": "activities"},
    {"table": "class_drill_records", "group": "activities"},
    {"table": "class_ladder_sessions", "group": "activities"},
    {"table": "quick_quiz_players", "group": "activities"},
    {"table": "whiteboard_rooms", "group": "activities"},
)

_TABLE_COLS_CACHE: dict[str, set[str]] = {}


def _table_columns(table: str, conn=None) -> set[str]:
    """探测表的列名集合（conn 传入则在调用方事务里读，否则自开连接）。"""
    cached = _TABLE_COLS_CACHE.get(table)
    if cached:
        return cached
    if conn is not None:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    else:
        own = sqlite3.connect(str(DB_PATH), timeout=30)
        try:
            rows = own.execute(f"PRAGMA table_info({table})").fetchall()
        finally:
            own.close()
    cols = {str(r[1]) for r in rows}
    if cols:
        _TABLE_COLS_CACHE[table] = cols
    return cols


def _class_name_variants(cls_val) -> list[str]:
    """users.class 的历史写法归一：'3班' / '3' 都能对上 classes.name。"""
    raw = str(cls_val or "").strip()
    if not raw:
        return []
    out = [raw]
    if raw.endswith("班"):
        bare = raw[:-1].strip()
        if bare:
            out.append(bare)
    else:
        out.append(f"{raw}班")
    return out


def _class_key_variants(name: str, display: str) -> list[str]:
    """课堂数据里的 class_name 有两种历史写法：班级名（'1班'）与显示名（'高一1班'）。

    迁移定位必须同时覆盖两者 —— 只带班级名时，score_logs / pick_state / pick_ledger
    这类「只有文本列、没有 class_id」的表会一条都匹配不上，静默漏迁。
    """
    out: list[str] = []
    for v in (display, *_class_name_variants(name)):
        v = str(v or "").strip()
        if v and v not in out:
            out.append(v)
    return out


def build_grade_promotion_map() -> dict[int, dict[str, Any] | None]:
    """构建年级升迁映射

    按学段分组，按 sort_order 排序，相邻年级互为升迁关系。
    返回 {grade_id: next_grade_info | None}
    - next_grade_info: dict {id, name, stage, sort_order} 升级目标年级
    - None: 该年级已是本学段最高级（毕业年级）
    """
    from collections import defaultdict

    rows = execute_query_dict(
        "SELECT id, name, stage, sort_order FROM grades WHERE is_active=1 ORDER BY stage, sort_order"
    )
    stage_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        stage_groups[r["stage"]].append(r)

    promotion_map: dict[int, dict[str, Any] | None] = {}
    for stage, group in stage_groups.items():
        group.sort(key=lambda x: x["sort_order"])
        for i, g in enumerate(group):
            if i + 1 < len(group):
                promotion_map[g["id"]] = group[i + 1]
            else:
                promotion_map[g["id"]] = None  # 毕业年级
    return promotion_map


def _resolve_grade_name(grade_id: int | None, grade_text: str | None) -> str:
    """根据 grade_id 或 grade 文本解析年级名称，兜底返回未知"""
    if grade_id:
        row = execute_query("SELECT name FROM grades WHERE id=?", (grade_id,))
        if row:
            return row[0][0]
    if grade_text:
        return grade_text
    return "未知"


def _grade_meta() -> tuple[dict[int, dict[str, Any]], dict[str, int], dict[int, dict[str, Any]]]:
    """(年级ID→行, 活跃年级名→ID, 班级ID→行) 三份主数据预加载"""
    grades = {r["id"]: r for r in execute_query_dict(
        "SELECT id, name, stage, sort_order FROM grades")}
    grade_name_to_id = {r["name"]: r["id"] for r in execute_query_dict(
        "SELECT id, name FROM grades WHERE is_active=1")}
    classes = {r["id"]: r for r in execute_query_dict(
        "SELECT id, grade_id, name, display_name, sort_order FROM classes")}
    return grades, grade_name_to_id, classes

# 「强行继续」勾选框的文案。后端告警与前端控件都取这一个串，
# 避免出现「提示让勾 A，界面上却写着 B」的死路（上一轮就踩过）。
FORCE_CONTINUE_HINT = "我知道学年状态已到位，仍要强行执行"


def _promotion_failure(direction: str, errors: list[str],
                        warnings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """未执行的统一返回体：键必须与成功路径一致，否则前端逐字段取值会崩。"""
    return {"success": False, "direction": direction, "dry_run": False, "run_id": None,
            "school_year": "", "graduation_year": "",
            "promoted": {}, "not_moved": {}, "graduated": {},
            "updated_users": 0, "updated_scores": 0, "updated_rollcall": 0,
            "data_rows": {}, "unmatched_class": 0, "classes_created": 0,
            "skipped_graduated": 0, "restored": 0, "restore_mode": "",
            "teacher_assignments_moved": 0, "teacher_assignments_merged": 0,
            "conflicts": [], "warnings": warnings or [], "errors": errors}


def _cohort_labels(conn=None) -> dict[int, str]:
    """{class_id: "2025级3班"}。cohort 是可选增强，表/列缺失时返回空字典。"""
    try:
        if conn is not None:
            rows = conn.execute(
                "SELECT c.id, k.label FROM classes c JOIN class_cohorts k ON k.id=c.cohort_id").fetchall()
        else:
            rows = execute_query(
                "SELECT c.id, k.label FROM classes c JOIN class_cohorts k ON k.id=c.cohort_id")
    except sqlite3.OperationalError:
        return {}
    return {int(r[0]): str(r[1] or "") for r in rows}


def plan_grade_promotion(
    direction: str = "up",
    prom_map: dict[int, dict[str, Any] | None] | None = None,
    match_class: bool = True,
    auto_create_classes: bool = True,
    sync_scores: bool = True,
    sync_rollcall: bool = True,
    sync_activities: bool = False,
    sync_teacher_scope: bool = True,
) -> dict[str, Any]:
    """把「每个学生往哪走」算成可执行计划（纯读，不写库）。

    返回:
        moves  —— 按 (旧年级, 旧班级) 归并的班级对位移，数据表随迁的单位。
                  已按「先迁高年级」排序，避免同一事务里被二次迁移。
        items  —— 逐生去向（写快照、算人数、报告用）
        missing_classes / classes_to_create —— 目标年级缺同名班级的明细
        data_rows / teacher_rows            —— 预计随迁的数据行数（确认弹窗用）
        warnings                            —— 分级告警（blocking 时不允许执行）
    """
    if prom_map is None:
        prom_map = (build_grade_promotion_map() if direction == "up"
                    else build_reverse_grade_promotion_map())

    grades, grade_name_to_id, classes = _grade_meta()
    cohort_of = _cohort_labels()
    groups = {"scores": sync_scores, "rollcall": sync_rollcall, "activities": sync_activities}

    students = execute_query_dict(
        """SELECT u.username, u.name, u.grade, u.grade_id, u.class, u.class_id,
                  IFNULL(u.status,'active') AS status
           FROM users u WHERE u.role=2""")

    moves: dict[tuple[int, int | None], dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    skipped: list[str] = []
    skipped_graduated = 0
    active_total = 0

    for stu in students:
        if str(stu.get("status") or "active") == "graduated":
            skipped_graduated += 1
            continue
        active_total += 1

        gid = stu["grade_id"]
        if not gid and stu.get("grade"):
            gid = grade_name_to_id.get(str(stu["grade"]).strip())
        if not gid:
            skipped.append(stu["username"])
            continue

        g_row = grades.get(gid) or {"id": gid, "name": str(stu.get("grade") or "未知"),
                                    "sort_order": 999}
        next_info = prom_map.get(gid)

        if next_info is None:
            # 毕业年级（up）/ 最低年级（down）：原地不动
            items.append({"username": stu["username"],
                          "kind": "archive" if direction == "up" else "stay",
                          "grade": g_row["name"], "grade_id": gid,
                          "class_id": stu["class_id"], "class": stu["class"],
                          "class_text": stu["class"], "status": stu["status"]})
            continue

        to_gid, to_name = next_info["id"], next_info["name"]
        old_cid = stu["class_id"]
        old_cls_row = classes.get(old_cid) if old_cid else None
        if old_cls_row is not None and old_cls_row["grade_id"] != gid:
            old_cls_row = None      # 班级行与年级对不上（历史脏数据）→ 退回文本键
        variants = _class_name_variants(stu["class"])
        cls_name = (old_cls_row["name"] if old_cls_row
                    else (variants[0] if variants else ""))

        mv_key = (gid, old_cid if old_cls_row else None)
        mv = moves.get(mv_key)
        if mv is None:
            mv = {
                "from_grade_id": gid, "from_grade": g_row["name"],
                "from_grade_sort": g_row.get("sort_order", 999),
                "from_class_id": old_cid if old_cls_row else None,
                "from_class": cls_name,
                "from_display": ((old_cls_row["display_name"] if old_cls_row else "")
                                 or (f"{g_row['name']}{cls_name}" if cls_name else "")),
                "from_names": _class_key_variants(cls_name, ""),
                "to_grade_id": to_gid, "to_grade": to_name,
                "to_class_id": None, "to_class": cls_name, "to_display": "",
                "to_class_missing": False, "to_class_will_create": False,
                "from_cohort": cohort_of.get(old_cid, "") if old_cid else "",
                "to_cohort_now": "",
                "students": 0,
            }
            moves[mv_key] = mv
        mv["students"] += 1
        if old_cls_row is not None:
            mv["from_display"] = old_cls_row["display_name"] or mv["from_display"]
            mv["from_names"] = _class_key_variants(mv["from_class"], mv["from_display"])

        if not match_class:
            mv["to_class_missing"] = True          # 一律置空，由管理员手动归班
        else:
            hit = None
            if cls_name:
                for row in classes.values():
                    if row["grade_id"] == to_gid and str(row["name"]) == str(cls_name):
                        hit = row
                        break
            if hit is not None:
                mv["to_class_id"] = hit["id"]
                mv["to_display"] = hit["display_name"] or f"{to_name}{cls_name}"
                mv["to_cohort_now"] = cohort_of.get(hit["id"], "")
            else:
                mv["to_class_missing"] = True
                mv["to_display"] = f"{to_name}{cls_name}" if cls_name else ""
                mv["to_class_will_create"] = bool(auto_create_classes and cls_name)

        items.append({"username": stu["username"], "kind": "promote",
                      "grade": g_row["name"], "grade_id": gid,
                      "class_id": old_cid if old_cls_row else None,
                      "class": stu["class"], "class_text": stu["class"],
                      "to_grade": to_name, "to_grade_id": to_gid, "mv_key": mv_key})

    # 「先迁高年级」：up 时高二先走，写进高二的行不会再被高二→高三搬第二次
    move_list = sorted(moves.values(),
                       key=lambda m: (m["from_grade_sort"], m["from_class_id"] or 0),
                       reverse=(direction == "up"))

    for it in items:
        if it["kind"] != "promote":
            continue
        mv = moves[it["mv_key"]]
        it["to_class_id"] = None if (mv["to_class_missing"] and not mv["to_class_will_create"]) else mv["to_class_id"]
        it["to_class_missing"] = bool(mv["to_class_missing"] and not mv["to_class_will_create"])

    missing = [m for m in move_list if m["to_class_missing"]]
    to_create = [{"grade_id": m["to_grade_id"], "grade": m["to_grade"], "name": m["to_class"],
                  "display_name": m["to_display"], "students": m["students"]}
                 for m in missing if m["to_class"]]

    data_rows: dict[str, int] = {}
    for spec in _PROMOTION_DATA_TABLES:
        if not groups.get(spec["group"]):
            continue
        n = _count_data_rows(spec["table"], move_list)
        if n:
            data_rows[spec["table"]] = n
    teacher_rows = _count_teacher_rows(move_list) if sync_teacher_scope else 0

    warnings: list[dict[str, str]] = []
    if missing and not auto_create_classes:
        warnings.append({"level": "blocking", "code": "missing_classes",
                         "text": (f"{len(missing)} 个班级在目标年级不存在，涉及 "
                                  f"{sum(m['students'] for m in missing)} 人；勾选「自动在新年级建同名班」"
                                  f"或先手工建班，否则这些学生执行后将没有班级")})
    elif missing:
        warnings.append({"level": "info", "code": "will_create_classes",
                         "text": (f"将在目标年级自动新建 {len(to_create)} 个同名班级"
                                  f"（{sum(m['students'] for m in missing)} 人归班）")})
    if skipped:
        warnings.append({"level": "warn", "code": "no_grade",
                         "text": (f"{len(skipped)} 个学生没有年级信息，本次跳过"
                                  f"（账号：{', '.join(skipped[:5])}{'…' if len(skipped) > 5 else ''}）")})
    if skipped_graduated:
        warnings.append({"level": "info", "code": "graduated_excluded",
                         "text": f"{skipped_graduated} 个已归档毕业生不参与本次位移（预览与执行同口径）"})
    if sync_teacher_scope and teacher_rows:
        warnings.append({"level": "info", "code": "teacher_scope",
                         "text": f"{teacher_rows} 条任教范围将随班级一起迁移（教师无需重新排课）"})
    if not sync_scores and any(t in data_rows for t in ("scores", "score_logs")):
        warnings.append({"level": "warn", "code": "scores_off",
                         "text": "未勾选同步课堂积分：升年级后教师端按新班级查不到旧积分"})
    if not sync_rollcall:
        warnings.append({"level": "warn", "code": "rollcall_off",
                         "text": "未勾选同步点名/抽问数据：班级键与年级不一致时，启动清理会把这些行当脏数据删掉"})

    last_run = _latest_promotion_run()
    # 数据学年是状态量：9/1 起新学期、新的一届。执行一次就推进一格，
    # 所以「能不能再执行」不看日期也不看届，只看数据已经走到哪一格。
    data_year = read_data_school_year() or expected_school_year_by_date()
    expected_year = expected_school_year_by_date()
    target_year = target_school_year()
    school_year = f"{data_year}-{data_year + 1}"
    grad_year = str(data_year + 1)
    # 两个方向的判据都是「与当前 direction 无关的事实」，一起报出去：
    # 前端只取 up 的预检，若 demote 只在 down 时才算，降级按钮的禁用条件就永远是 False
    up_blocked = data_year >= target_year
    # 降级是「撤销推进」：只有数据超前于应有学年时才该做，否则一降就把所有学生打回落后一年
    down_blocked = data_year <= expected_year
    already = direction == "up" and up_blocked
    demote_unneeded = direction == "down" and down_blocked
    if already:
        if last_run and last_run["direction"] == "up" and not last_run["rolled_back_at"]:
            who = (f"上次执行：#{last_run['id']} {last_run['created_at']} "
                   f"由 {last_run['operator_username']} 完成，影响 {last_run['students_affected']} 人。")
        else:
            who = ""
        warnings.append({"level": "blocking", "code": "already_run",
                         "text": (f"系统数据已在 {label_of(data_year)}，而按今天本次应有的学年是 "
                                  f"{label_of(target_year)} —— 这一步已经做过（或时机未到：8 月起才该推进）。"
                                  f"再执行会把所有学生多升一个学年。{who}"
                                  f"确需继续请勾选「{FORCE_CONTINUE_HINT}」；"
                                  f"若只是想撤掉上一次执行，请用下方「运行记录」里的回滚")})
    elif demote_unneeded:
        warnings.append({"level": "blocking", "code": "demote_unneeded",
                         "text": (f"系统数据停在 {label_of(data_year)}，并未超前于按今天应有的 "
                                  f"{label_of(expected_year)} —— 没有需要撤销的推进。"
                                  f"此时降级会把所有学生打回落后一个学年。"
                                  f"确需继续请勾选「{FORCE_CONTINUE_HINT}」")})
    elif data_year < expected_year:
        warnings.append({"level": "info", "code": "school_year_lagging",
                         "text": (f"系统数据仍停在 {label_of(data_year)}，按今天已是 {label_of(expected_year)}："
                                  f"这一学年的升年级还没做，本次会把它补上（本届毕业年份记为 {grad_year} 届）")})

    return {"direction": direction, "moves": move_list, "items": items,
            "missing_classes": missing, "classes_to_create": to_create,
            "data_rows": data_rows, "teacher_rows": teacher_rows, "warnings": warnings,
            "skipped": skipped, "skipped_graduated": skipped_graduated,
            "active_students": active_total, "school_year": school_year,
            "school_year_label": label_of(data_year), "graduation_year": grad_year,
            "data_school_year": data_year, "expected_school_year": expected_year,
            "target_school_year": target_year,
            "target_school_year_label": label_of(target_year),
            "last_run": last_run, "already_run_this_year": already,
            "demote_unneeded": demote_unneeded,
            "up_blocked": up_blocked, "down_blocked": down_blocked,
            "force_continue_hint": FORCE_CONTINUE_HINT}

def _move_where_clauses(cols: set[str], mv: dict[str, Any]) -> list[tuple[str, list]]:
    """一个班级对 → 该表的两条定位语句：
       S1 精确按 class_id（带年级标记，保证幂等）
       S2 文本按 (年级, class_name 变体)，兜住 class_id 为空的历史行
       两条都没有时退回整年级定位。
    """
    has_gid, has_cid = "grade_id" in cols, "class_id" in cols
    has_cname = "class_name" in cols
    out: list[tuple[str, list]] = []

    if has_cid and mv.get("from_class_id"):
        if has_gid:
            out.append(("class_id=? AND grade_id=?", [mv["from_class_id"], mv["from_grade_id"]]))
        else:
            out.append(("class_id=?", [mv["from_class_id"]]))
    names = [n for n in (mv.get("from_names") or []) if n]
    if has_cname and names:
        ph = ",".join(["?"] * len(names))
        if has_cid:
            # S2 只兜 class_id 为空的历史行：不加这个条件会与 S1 命中同一批行，
            # 既重复计数（预览里 scores 会显示成两倍），也可能把已归位的行再搬一次
            if has_gid:
                out.append((f"grade_id=? AND class_id IS NULL AND class_name IN ({ph})",
                            [mv["from_grade_id"], *names]))
            else:
                out.append((f"class_id IS NULL AND class_name IN ({ph})", names))
        elif has_gid and "grade" in cols:
            out.append((f"grade=? AND class_name IN ({ph})", [mv["from_grade"], *names]))
            # 年级 FK 与班级 FK 同时缺失的更老数据，靠文本键兜住
            out.append((f"grade_id IS NULL AND grade=? AND class_name IN ({ph})",
                        [mv["from_grade"], *names]))
        elif "grade" in cols:
            out.append((f"grade=? AND class_name IN ({ph})", [mv["from_grade"], *names]))
    if not out:
        if has_gid:
            out.append(("grade_id=?", [mv["from_grade_id"]]))
        elif "grade" in cols:
            out.append(("grade=?", [mv["from_grade"]]))
    return out


def _count_data_rows(table: str, move_list: list[dict[str, Any]]) -> int:
    """按迁移定位键统计将被随迁的行数（预览用，只读）。"""
    cols = _table_columns(table)
    if not cols:
        return 0
    own = sqlite3.connect(str(DB_PATH), timeout=30)
    total = 0
    try:
        for mv in move_list:
            for where, params in _move_where_clauses(cols, mv):
                total += own.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}",
                                     tuple(params)).fetchone()[0]
    except sqlite3.OperationalError as e:
        logger.warning(f"[升年级] 统计 {table} 随迁行数失败: {e}")
    finally:
        own.close()
    return total


def _migrate_data_tables(conn, move_list: list[dict[str, Any]], groups: dict[str, bool],
                         stats: dict[str, Any], conflicts: list[dict[str, Any]]) -> None:
    """把课堂数据表按「班级对」整体随迁：年级 + 班级文本键 + FK 列一次改齐。

    用 UPDATE OR IGNORE：目标键已被同名学生占住时不整批失败，
    把留在旧键上的行记进 conflicts 交给管理员，而不是静默覆盖分数。
    """
    for spec in _PROMOTION_DATA_TABLES:
        table = spec["table"]
        if not groups.get(spec["group"]):
            continue
        cols = _table_columns(table, conn)
        if not cols:
            continue
        has_gid, has_cid = "grade_id" in cols, "class_id" in cols
        has_cname = "class_name" in cols

        sets: list[str] = []
        if "grade" in cols:
            sets.append("grade=?")
        if has_gid:
            sets.append("grade_id=?")
        if has_cname:
            sets.append("class_name=?")
        if has_cid:
            sets.append("class_id=?")
        if not sets:
            continue
        set_sql = ", ".join(sets)

        moved = 0
        for mv in move_list:
            set_vals = []
            if "grade" in cols:
                set_vals.append(mv["to_grade"])
            if has_gid:
                set_vals.append(mv["to_grade_id"])
            if has_cname:
                set_vals.append(mv["to_display"] or mv["to_grade"])
            if has_cid:
                set_vals.append(mv["to_class_id"])
            for where, params in _move_where_clauses(cols, mv):
                try:
                    cur = conn.execute(f"UPDATE OR IGNORE {table} SET {set_sql} WHERE {where}",
                                       tuple(set_vals) + tuple(params))
                except sqlite3.OperationalError as e:
                    logger.warning(f"[升年级] {table} 随迁跳过: {e}")
                    break
                moved += cur.rowcount
                left = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}",
                                    tuple(params)).fetchone()[0]
                if left:
                    conflicts.append({
                        "table": table, "grade": mv["from_grade"],
                        "cls": mv["from_display"] or mv["from_class"], "count": left,
                        "text": (f"{table}：{mv['from_display'] or mv['from_class']} 有 {left} 行"
                                 f"因目标班级已有同名记录未能并入，仍留在旧键上")})
        if moved:
            stats["data_rows"][table] = stats["data_rows"].get(table, 0) + moved


def _count_teacher_rows(move_list: list[dict[str, Any]]) -> int:
    own = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        total = 0
        for mv in move_list:
            if mv["from_class_id"]:
                total += own.execute(
                    "SELECT COUNT(*) FROM teacher_assignments WHERE grade_id=? AND class_id=?",
                    (mv["from_grade_id"], mv["from_class_id"])).fetchone()[0]
            else:
                total += own.execute(
                    "SELECT COUNT(*) FROM teacher_assignments WHERE grade_id=? AND class_id IS NULL",
                    (mv["from_grade_id"],)).fetchone()[0]
        return total
    except sqlite3.OperationalError as e:
        logger.warning(f"[升年级] 统计任教范围随迁行数失败: {e}")
        return 0
    finally:
        own.close()


def _migrate_teacher_scope(conn, move_list: list[dict[str, Any]], direction: str,
                           stats: dict[str, Any], sync_legacy: bool = True) -> None:
    """teacher_assignments 随迁 + 教师 legacy 文本年级同步。

    UNIQUE(teacher_username, grade_id, class_id, subject)：目标行已存在时
    删源留目标（并入），不留悬空授权。
    遍历顺序同 moves（先高年级），否则会把「本该一起走」的行误判成冲突。
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='teacher_assignments'").fetchone():
        return
    pair_map = {(mv["from_grade_id"], mv["from_class_id"]): mv for mv in move_list}
    # class_id IS NULL 表示「该年级全部班级」，它没有班级对可查，只能按年级随迁
    grade_map: dict[int, dict[str, Any]] = {}
    for mv in move_list:
        grade_map.setdefault(mv["from_grade_id"], mv)
    grade_sort = {mv["from_grade_id"]: mv["from_grade_sort"] for mv in move_list}
    rows = conn.execute(
        "SELECT id, grade_id, class_id, teacher_username, subject FROM teacher_assignments").fetchall()
    rows.sort(key=lambda r: grade_sort.get(r[1], -1), reverse=(direction == "up"))

    # 底稿 = 执行前的整表快照。不按行 id 记「变更清单」：连续两次升年级之间
    # 若发生过合并（行被删、回滚重插会拿到新 id），按 id 还原就会错位
    # （实测：某条授权停在高三回不来）。任教表只有几十到几百行，整表底稿最稳。
    snapshot = [{"id": int(r[0]), "teacher_username": r[3], "grade_id": r[1],
                 "class_id": r[2], "subject": r[4] or ""} for r in rows]
    legacy_snapshot = [{"username": u, "grade": str(g or "")} for u, g in conn.execute(
        "SELECT username, grade FROM users WHERE role IN (0,1)").fetchall()]

    moved = merged = 0
    for rid, gid, cid, tuser, subj in rows:
        mv = pair_map.get((gid, cid))
        if mv is None:
            gm = grade_map.get(gid) if cid is None else None
            if gm is None:
                continue
            target = (gm["to_grade_id"], None)
        else:
            target = (mv["to_grade_id"], mv["to_class_id"])
        if target == (gid, cid):
            continue
        try:
            conn.execute("UPDATE teacher_assignments SET grade_id=?, class_id=? WHERE id=?",
                         (target[0], target[1], rid))
            moved += 1
        except sqlite3.IntegrityError:
            # 目标键已存在同一 (教师, 年级, 班级, 学科)：并入目标行，删源不留悬空授权
            conn.execute("DELETE FROM teacher_assignments WHERE id=?", (rid,))
            merged += 1
    stats["teacher_assignments_moved"] = moved
    stats["teacher_assignments_merged"] = merged
    stats["teacher_snapshot"] = snapshot
    stats["legacy_snapshot"] = legacy_snapshot

    # 教师 users.grade 的 legacy 文本（"高一|高二"）同步：映射不到（毕业年级）
    # 的 token 原样保留，不把任教年级清空。
    grade_pair = {mv["from_grade"]: mv["to_grade"] for mv in move_list}
    legacy_changed = 0
    if grade_pair and sync_legacy:
        for uname, gtext in conn.execute(
                "SELECT username, grade FROM users WHERE role IN (0,1) AND IFNULL(grade,'')<>''").fetchall():
            tokens = [t.strip() for t in str(gtext or "").split("|") if t.strip()]
            new_tokens: list[str] = []
            for t in tokens:
                nt = grade_pair.get(t, t)
                if nt not in new_tokens:
                    new_tokens.append(nt)
            new_text = "|".join(new_tokens)
            if new_text and new_text != str(gtext or ""):
                conn.execute("UPDATE users SET grade=? WHERE username=?", (new_text, uname))
                legacy_changed += 1
    stats["teacher_legacy_updated"] = legacy_changed


def _ensure_class_row(conn, grade_id: int, name: str, display_name: str) -> int:
    """在调用方事务里查找/创建班级（不能用 upsert_class，它会另开连接自行提交）"""
    row = conn.execute("SELECT id FROM classes WHERE grade_id=? AND name=?",
                       (grade_id, name)).fetchone()
    if row:
        return int(row[0])
    import re
    nums = re.findall(r"\d+", name)
    sort_order = int(nums[0]) * 2 if nums else 0
    cur = conn.execute(
        "INSERT INTO classes (grade_id, name, display_name, sort_order) VALUES (?, ?, ?, ?)",
        (grade_id, name, display_name or name, sort_order))
    return int(cur.lastrowid)

def preview_grade_promotion() -> dict[str, Any]:
    """预览升年级影响（前端表格与确认弹窗共用同一份计划，杜绝「预览一套、执行一套」）

    保留旧字段 promotion_map / grade_details / total_students，新增 plan 的
    moves / warnings / data_rows / last_run / already_run_this_year 等。
    """
    plan = plan_grade_promotion()
    readable_map: dict[str, str | None] = {}
    agg: dict[str, dict[str, Any]] = {}

    for it in plan["items"]:
        nxt = it["to_grade"] if it["kind"] == "promote" else None
        bucket = agg.setdefault(it["grade"], {"grade": it["grade"], "grade_id": it["grade_id"],
                                             "count": 0, "classes": set(), "next_grade": nxt})
        bucket["count"] += 1
        if it.get("class_text"):
            bucket["classes"].add(str(it["class_text"]))

    grade_details: list[dict[str, Any]] = []
    for g_name, b in agg.items():
        readable_map[g_name] = b["next_grade"]
        try:
            cls_sorted = sorted(b["classes"], key=_class_sort_key)
        except Exception:
            cls_sorted = sorted(b["classes"])
        grade_details.append({
            "grade": g_name, "grade_id": b["grade_id"], "count": b["count"],
            "classes": cls_sorted, "next_grade": b["next_grade"],
            "next_grade_id": next((m["to_grade_id"] for m in plan["moves"]
                                   if m["from_grade"] == g_name), None),
        })

    grades, _n2i, _cls = _grade_meta()
    grade_details.sort(key=lambda x: grades.get(x["grade_id"], {}).get("sort_order", 999))

    return {**{k: plan[k] for k in ("moves", "missing_classes", "classes_to_create", "data_rows",
                                     "teacher_rows", "warnings", "school_year", "school_year_label",
                                     "graduation_year", "data_school_year", "expected_school_year",
                                     "target_school_year", "target_school_year_label",
                                     "last_run", "already_run_this_year", "demote_unneeded",
                                     "up_blocked", "down_blocked", "force_continue_hint")},
            "promotion_map": readable_map, "grade_details": grade_details,
            "total_students": plan["active_students"],
            "archived_students": plan["skipped_graduated"],
            "skipped": plan["skipped"]}


def build_reverse_grade_promotion_map() -> dict[int, dict[str, Any] | None]:
    """构建降级映射（升级的逆操作）

    将 build_grade_promotion_map 的映射倒转，并补齐各学段最低年级（不可再降）：
    - 原映射 {旧年级ID: 新年级信息} → 反映射 {新年级ID: 旧年级信息}
    - 毕业年级（原映射值为 None）不参与降级
    - 起点年级（无更低年级可降）映射为 None
    """
    forward = build_grade_promotion_map()
    reverse: dict[int, dict[str, Any] | None] = {}

    for old_gid, next_info in forward.items():
        if next_info is None:
            continue  # 毕业年级本身不可降
        reverse[next_info["id"]] = {
            "id": old_gid,
            "name": _resolve_grade_name(old_gid, None),
            "stage": next_info.get("stage", ""),
            "sort_order": next_info.get("sort_order", 0) - 2,
        }

    for gid, next_info in forward.items():
        if next_info is not None and gid not in reverse:
            reverse[gid] = None  # 已是最低年级，不可再降

    return reverse


_RUN_SELECT = """SELECT id, operator_username, direction, school_year, graduation_year,
                         students_affected, archived_students, restored_students, classes_created,
                         created_at, rolled_back_at, rolled_back_by
                  FROM grade_promotion_runs"""


def _latest_promotion_run() -> dict[str, Any] | None:
    """最近一次未回滚的运行（防重复与回滚入口都用它）"""
    try:
        rows = execute_query_dict(_RUN_SELECT + " WHERE rolled_back_at IS NULL ORDER BY id DESC LIMIT 1")
    except sqlite3.OperationalError:
        return None  # 表还没建（首次启动前）
    return rows[0] if rows else None


def list_grade_promotion_runs(limit: int = 20) -> list[dict[str, Any]]:
    import json
    try:
        rows = execute_query_dict(_RUN_SELECT + " ORDER BY id DESC LIMIT ?", (int(limit),))
    except sqlite3.OperationalError:
        return []
    out = []
    for r in rows:
        try:
            r["school_year_before"] = (json.loads(r.get("summary_json") or "{}")
                                       .get("school_year_before"))
        except Exception:
            r["school_year_before"] = None
        try:
            r["options"] = json.loads(r.get("options_json") or "{}")
        except Exception:
            r["options"] = {}
        try:
            r["summary"] = json.loads(r.get("summary_json") or "{}")
        except Exception:
            r["summary"] = {}
        r.pop("options_json", None)
        r.pop("summary_json", None)
        out.append(r)
    return out


def _restore_targets_for_reverse(conn, direction: str) -> tuple[list[str], bool]:
    """反向降级要恢复哪些归档生。

    旧实现是 `WHERE status='graduated'` 全表恢复 —— 会把往届毕业生一次性放回
    在校并清空毕业年份。现在只恢复「最近一次升年级归档的那一批」；
    历史数据没有 run 标记时退回旧行为（全量）并说明用了哪种口径。
    """
    if direction != "down":
        return [], False
    last_up = None
    try:
        row = conn.execute(
            "SELECT id FROM grade_promotion_runs WHERE direction='up' AND rolled_back_at IS NULL "
            "ORDER BY id DESC LIMIT 1").fetchone()
        last_up = int(row[0]) if row else None
    except sqlite3.OperationalError:
        last_up = None

    if last_up is not None:
        ids = [r[0] for r in conn.execute(
            "SELECT username FROM users WHERE role=2 AND IFNULL(status,'active')='graduated' "
            "AND graduation_run_id=?", (last_up,))]
        if ids:
            return ids, False
        legacy = [r[0] for r in conn.execute(
            "SELECT username FROM users WHERE role=2 AND IFNULL(status,'active')='graduated' "
            "AND graduation_run_id IS NULL")]
        return legacy, bool(legacy)

    ids = [r[0] for r in conn.execute(
        "SELECT username FROM users WHERE role=2 AND IFNULL(status,'active')='graduated'")]
    return ids, True

def execute_grade_promotion(
    sync_scores: bool = True,
    sync_rollcall: bool = True,
    match_class: bool = True,
    dry_run: bool = False,
    prom_map: dict[int, dict[str, Any] | None] | None = None,
    direction: str = "up",
    auto_create_classes: bool = True,
    sync_activities: bool = False,
    sync_teacher_scope: bool = True,
    allow_repeat_this_year: bool = False,
    operator: str = "",
) -> dict[str, Any]:
    """执行批量升/降年级（一次执行 = 一条可回滚的运行记录）

    参数:
        sync_scores / sync_rollcall: 同步课堂积分 / 点名抽问数据
        sync_activities: 随迁闯关、抢答、白板（默认关）
        sync_teacher_scope: 任教范围随迁（关掉后教师会看不到自己的学生）
        match_class: 按同名班级归班；关闭则一律置空由管理员手动归班
        auto_create_classes: 目标年级缺同名班级时自动建班（推荐开）
        allow_repeat_this_year: 数据已走到本次应有的学年，仍强行再推进一格
        dry_run: 仅返回计划，不写库
        operator: 执行人用户名，写进运行记录
    """
    plan = plan_grade_promotion(
        direction=direction, prom_map=prom_map, match_class=match_class,
        auto_create_classes=auto_create_classes, sync_scores=sync_scores,
        sync_rollcall=sync_rollcall, sync_activities=sync_activities,
        sync_teacher_scope=sync_teacher_scope)

    if dry_run:
        return {"success": True, "direction": direction, "dry_run": True, "errors": [],
                "promoted": {}, "not_moved": {}, "graduated": {}, "updated_users": 0,
                "updated_scores": 0, "updated_rollcall": 0, "data_rows": plan["data_rows"],
                "conflicts": [], "warnings": plan["warnings"],
                "school_year": plan["school_year"], "graduation_year": plan["graduation_year"],
                "moves": plan["moves"], "active_students": plan["active_students"]}

    blocking = [w for w in plan["warnings"] if w.get("level") == "blocking"
                and not (w["code"] in ("already_run", "demote_unneeded") and allow_repeat_this_year)]
    if blocking:
        return _promotion_failure(direction, [w["text"] for w in blocking], plan["warnings"])

    groups = {"scores": sync_scores, "rollcall": sync_rollcall, "activities": sync_activities}
    stats: dict[str, Any] = {"data_rows": {}, "teacher_assignments_moved": 0,
                             "teacher_assignments_merged": 0, "teacher_legacy_updated": 0}
    conflicts: list[dict[str, Any]] = []
    promoted: dict[str, int] = {}
    not_moved: dict[str, int] = {}
    graduated: dict[str, int] = {}
    unmatched_class = 0
    classes_created = 0
    now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    grad_year = plan["graduation_year"]
    move_map = {(m["from_grade_id"], m["from_class_id"]): m for m in plan["moves"]}
    cohort_rows_synced = 0

    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    run_id: int | None = None
    promote_items: list[dict[str, Any]] = []
    archive_items: list[dict[str, Any]] = []
    restore_items: list[dict[str, Any]] = []
    try:
        conn.execute("BEGIN IMMEDIATE")

        # 1) 目标年级缺同名班级 → 先建班再归班（同一事务，失败一起回滚）
        if match_class and auto_create_classes:
            for mv in plan["moves"]:
                if mv["to_class_missing"] and mv["to_class"]:
                    mv["to_class_id"] = _ensure_class_row(
                        conn, mv["to_grade_id"], mv["to_class"],
                        mv["to_display"] or f"{mv['to_grade']}{mv['to_class']}")
                    mv["to_class_will_create"] = True
                    classes_created += 1

        # 2) 逐生位移
        for it in plan["items"]:
            if it["kind"] != "promote":
                continue
            mv = move_map[(it["grade_id"], it["class_id"])]
            to_cid = mv["to_class_id"]
            if mv["to_class_missing"] and to_cid is None:
                unmatched_class += 1
            conn.execute("UPDATE users SET grade=?, grade_id=?, class_id=? WHERE username=?",
                         (mv["to_grade"], mv["to_grade_id"], to_cid, it["username"]))
            it["to_class_id"] = to_cid
            promoted[it["grade"]] = promoted.get(it["grade"], 0) + 1
            promote_items.append(it)

        # 3) 毕业归档：状态 + 届 + 归档时间，数据零改动，并踢掉在线会话
        for it in plan["items"]:
            if it["kind"] == "archive":
                not_moved[it["grade"]] = not_moved.get(it["grade"], 0) + 1
                graduated[it["grade"]] = graduated.get(it["grade"], 0) + 1
                conn.execute(
                    "UPDATE users SET status='graduated', graduated_year=?, graduated_at=?, "
                    "token_version=token_version+1 WHERE username=?",
                    (grad_year, now_text, it["username"]))
                archive_items.append(it)
            elif it["kind"] == "stay":
                not_moved[it["grade"]] = not_moved.get(it["grade"], 0) + 1

        # 4) 反向降级：只恢复「最近一次升年级归档的那一批」
        restore_ids, legacy_mode = _restore_targets_for_reverse(conn, direction)
        for uname in restore_ids:
            row = conn.execute("SELECT graduated_year FROM users WHERE username=?", (uname,)).fetchone()
            conn.execute("UPDATE users SET status='active', graduated_year=NULL, graduated_at=NULL, "
                         "graduation_run_id=NULL WHERE username=?", (uname,))
            restore_items.append({"username": uname,
                                  "old_graduated_year": (row[0] if row else None)})

        # 4.5) 推进数据学年（9/1 新学期、新的一届），再按新学年重算 cohort（级）归属。
        # 顺序不能反：级标签由数据学年决定，先写状态后同步才不会整批算错一年。
        new_data_year = plan["data_school_year"] + (1 if direction == "up" else -1)
        write_data_school_year(new_data_year, conn)
        try:
            from backend.database import _sync_class_cohorts
            cohort_rows_synced = _sync_class_cohorts(conn)
        except sqlite3.OperationalError as e:
            logger.warning(f"[升年级] cohort 归属同步跳过: {e}")

        # 5) 课堂数据按班级对整体随迁（先高年级，避免二次搬运）
        _migrate_data_tables(conn, plan["moves"], groups, stats, conflicts)

        # 6) 任教范围随迁
        if sync_teacher_scope:
            _migrate_teacher_scope(conn, plan["moves"], direction, stats)

        # 7) 运行留痕 + 逐生前后快照
        import json as _json
        summary = {
            "promoted": promoted, "not_moved": not_moved, "graduated": graduated,
            "unmatched_class": unmatched_class, "classes_created": classes_created,
            "skipped": len(plan["skipped"]), "skipped_graduated": plan["skipped_graduated"],
            "data_rows": stats["data_rows"],
            "teacher_assignments_moved": stats["teacher_assignments_moved"],
            "teacher_assignments_merged": stats["teacher_assignments_merged"],
            "conflicts": len(conflicts),
            "cohort_rows_synced": cohort_rows_synced,
            "school_year_before": plan["data_school_year"],
            "school_year_after": new_data_year,
            "warnings": [w["code"] for w in plan["warnings"]],
        }
        options = {"sync_scores": sync_scores, "sync_rollcall": sync_rollcall,
                   "sync_activities": sync_activities, "sync_teacher_scope": sync_teacher_scope,
                   "match_class": match_class, "auto_create_classes": auto_create_classes,
                   "allow_repeat_this_year": allow_repeat_this_year}
        cur = conn.execute(
            """INSERT INTO grade_promotion_runs
               (operator_username, direction, school_year, graduation_year, options_json,
                summary_json, students_affected, archived_students, restored_students,
                classes_created, teacher_json, legacy_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (operator or "", direction, plan["school_year"], grad_year,
             _json.dumps(options, ensure_ascii=False), _json.dumps(summary, ensure_ascii=False),
             len(promote_items), len(archive_items), len(restore_items), classes_created,
             _json.dumps(stats.get("teacher_snapshot") or [], ensure_ascii=False),
             _json.dumps(stats.get("legacy_snapshot") or [], ensure_ascii=False), now_text))
        run_id = int(cur.lastrowid)

        snap: list[tuple] = []
        for it in promote_items:
            snap.append((run_id, it["username"], "promote",
                         it["grade"], it["grade_id"], it["class_id"],
                         it["to_grade"], it["to_grade_id"], it["to_class_id"],
                         "active", "active", None, None))
        for it in archive_items:
            snap.append((run_id, it["username"], "archive",
                         it["grade"], it["grade_id"], it["class_id"],
                         it["grade"], it["grade_id"], it["class_id"],
                         "active", "graduated", None, grad_year))
        for it in restore_items:
            snap.append((run_id, it["username"], "restore",
                         None, None, None, None, None, None,
                         "graduated", "active", it["old_graduated_year"], None))

        if snap:
            conn.executemany(
                """INSERT INTO grade_promotion_run_items
                   (run_id, username, kind, old_grade, old_grade_id, old_class_id,
                    new_grade, new_grade_id, new_class_id, old_status, new_status,
                    old_graduated_year, new_graduated_year)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", snap)
        if archive_items:
            ph = ",".join(["?"] * len(archive_items))
            conn.execute(f"UPDATE users SET graduation_run_id=? WHERE username IN ({ph})",
                         (run_id, *[it["username"] for it in archive_items]))

        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error(f"升年级事务失败，已回滚: {e}", exc_info=True)
        return _promotion_failure(direction, [f"升年级失败，已全部回滚: {str(e)}"], plan["warnings"])
    finally:
        conn.close()

    dr = stats["data_rows"]
    result = {
        "success": True, "direction": direction, "dry_run": False, "run_id": run_id,
        "school_year": plan["school_year"], "graduation_year": grad_year,
        "data_school_year_after": new_data_year,
        "promoted": promoted, "not_moved": not_moved,
        "updated_users": sum(promoted.values()),
        "updated_scores": dr.get("scores", 0) + dr.get("score_logs", 0),
        "updated_rollcall": sum(v for k, v in dr.items()
                                if k in ("rollcall_weights", "rollcall_meta", "rollcall_history",
                                         "pick_state", "pick_ledger")),
        "data_rows": dr, "graduated": graduated,
        "unmatched_class": unmatched_class, "classes_created": classes_created,
        "skipped_graduated": plan["skipped_graduated"], "restored": len(restore_items),
        "restore_mode": (("legacy_all" if legacy_mode else "last_run")
                         if direction == "down" else ""),
        "teacher_assignments_moved": stats["teacher_assignments_moved"],
        "teacher_assignments_merged": stats["teacher_assignments_merged"],
        "cohort_rows_synced": cohort_rows_synced,
        "conflicts": conflicts, "warnings": plan["warnings"], "errors": [],
    }
    if plan["skipped"]:
        result["skipped"] = plan["skipped"]
        logger.warning(f"升年级跳过 {len(plan['skipped'])} 个无年级信息的学生: {plan['skipped'][:10]}...")
    logger.info(f"批量升/降年级完成 run=#{run_id} direction={direction} "
                f"promoted={sum(promoted.values())} archived={len(archive_items)} "
                f"restored={len(restore_items)} data_rows={dr}")
    return result

def rollback_grade_promotion(run_id: int, operator: str = "") -> dict[str, Any]:
    """按次回滚：只把这一次运行影响的学生与数据键退回原位。

    只允许回滚「最近一次未回滚的运行」—— 多次位移叠加后单独回退中间某次，
    会把年级体系搅乱（先升后降再撤销更早那次 = 不可名状的中间态）。
    """
    rows = execute_query_dict("SELECT * FROM grade_promotion_runs WHERE id=?", (int(run_id),))
    if not rows:
        raise ValueError(f"查不到运行记录 #{run_id}")
    run = rows[0]
    if run.get("rolled_back_at"):
        raise ValueError(f"运行 #{run_id} 已在 {run['rolled_back_at']} "
                         f"由 {run.get('rolled_back_by') or '—'} 回滚过")
    latest = _latest_promotion_run()
    if not latest or int(latest["id"]) != int(run_id):
        raise ValueError(f"只能回滚最近一次未回滚的批量升/降级"
                         f"（当前最近为 #{latest['id'] if latest else '—'}）")

    items = execute_query_dict(
        "SELECT * FROM grade_promotion_run_items WHERE run_id=? ORDER BY id", (int(run_id),))
    if not items:
        raise ValueError(f"运行 #{run_id} 没有逐生快照，无法精确回滚"
                         f"（旧版本执行的记录请用数据库备份恢复）")

    grades, _n2i, classes = _grade_meta()
    rev: dict[tuple, dict[str, Any]] = {}
    unplaceable = 0
    for it in items:
        if it["kind"] != "promote":
            continue
        new_cid = it["new_class_id"]
        new_cls = classes.get(new_cid) if new_cid else None
        old_cls = classes.get(it["old_class_id"]) if it["old_class_id"] else None
        old_grade = grades.get(it["old_grade_id"], {}).get("name") or it["old_grade"] or "未知"
        new_grade = grades.get(it["new_grade_id"], {}).get("name") or it["new_grade"] or old_grade
        if new_cls is None:
            # 目标班级行已不存在（多为「清理空壳班级」），数据键无从反查
            unplaceable += 1
            continue
        key = (it["new_grade_id"], new_cid)
        if key in rev:
            rev[key]["students"] += 1
            continue
        rev[key] = {
            "from_grade_id": it["new_grade_id"], "from_grade": new_grade,
            "from_grade_sort": grades.get(it["new_grade_id"], {}).get("sort_order", 999),
            "from_class_id": new_cid,
            "from_class": new_cls["name"],
            "from_display": new_cls["display_name"] or f"{new_grade}{new_cls['name']}",
            "from_names": _class_key_variants(new_cls["name"],
                                              new_cls["display_name"] or ""),
            "to_grade_id": it["old_grade_id"], "to_grade": old_grade,
            "to_class_id": it["old_class_id"],
            "to_class": (old_cls["name"] if old_cls else ""),
            "to_display": (old_cls["display_name"] if old_cls else ""),
            "students": 1,
        }
    move_list = sorted(rev.values(),
                       key=lambda m: (m["from_grade_sort"], m["from_class_id"] or 0),
                       reverse=True)  # 回滚是反向位移，同样先处理高年级

    import json as _json
    try:
        opts = _json.loads(run.get("options_json") or "{}")
    except Exception:
        opts = {}
    groups = {"scores": bool(opts.get("sync_scores", True)),
              "rollcall": bool(opts.get("sync_rollcall", True)),
              "activities": bool(opts.get("sync_activities", False))}

    stats: dict[str, Any] = {"data_rows": {}, "teacher_assignments_moved": 0,
                             "teacher_assignments_merged": 0, "teacher_legacy_updated": 0}
    conflicts: list[dict[str, Any]] = []
    cohort_rows_synced = 0
    school_year_restored = None
    now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        conn.execute("BEGIN IMMEDIATE")
        users_restored = 0
        legacy_restored = 0
        for it in items:
            if it["kind"] == "promote":
                conn.execute("UPDATE users SET grade=?, grade_id=?, class_id=? WHERE username=?",
                             (it["old_grade"], it["old_grade_id"], it["old_class_id"], it["username"]))
                users_restored += 1
            elif it["kind"] == "archive":
                conn.execute(
                    "UPDATE users SET status=?, graduated_year=?, graduated_at=NULL, "
                    "graduation_run_id=NULL WHERE username=?",
                    (it["old_status"] or "active", it["old_graduated_year"], it["username"]))
                users_restored += 1
            elif it["kind"] == "restore":
                conn.execute(
                    "UPDATE users SET status='graduated', graduated_year=?, graduated_at=?, "
                    "graduation_run_id=?, token_version=token_version+1 WHERE username=?",
                    (it["old_graduated_year"], now_text, int(run_id), it["username"]))
                users_restored += 1
            elif it["kind"] == "teacher":
                # 兼容早期把 legacy 变更塞进逐生快照的记录
                cur = conn.execute("UPDATE users SET grade=? WHERE username=? AND grade=?",
                                   (it["old_grade"], it["username"], it["new_grade"]))
                legacy_restored += cur.rowcount

        _migrate_data_tables(conn, move_list, groups, stats, conflicts)

        # 学年状态退回执行前，再重算 cohort（级）归属 —— 顺序反了级标签会按新学年算
        try:
            run_summary = _json.loads(run.get("summary_json") or "{}")
        except Exception:
            run_summary = {}
        year_before = run_summary.get("school_year_before")
        if isinstance(year_before, int) and 1990 <= year_before <= 2999:
            write_data_school_year(year_before, conn)
            school_year_restored = year_before
        try:
            from backend.database import _sync_class_cohorts
            cohort_rows_synced = _sync_class_cohorts(conn)
        except sqlite3.OperationalError as e:
            logger.warning(f"[升年级回滚] cohort 归属同步跳过: {e}")

        # 任教范围与教师 legacy 年级：按执行前底稿整体还原。
        # 不靠「反向位移表」重算 —— class_id IS NULL 的整年级授权会在两个年级之间
        # 互相认领，重算会把本该留在高二的行再降回高一（实测踩过）。
        # 代价：回滚之后手工改过的任教安排会被覆盖，前端要写清楚。
        try:
            ta_snapshot = _json.loads(run.get("teacher_json") or "[]")
        except Exception:
            ta_snapshot = []
        if ta_snapshot:
            conn.execute("DELETE FROM teacher_assignments")
            conn.executemany(
                "INSERT INTO teacher_assignments (id, teacher_username, grade_id, class_id, subject) "
                "VALUES (?, ?, ?, ?, ?)",
                [(r["id"], r["teacher_username"], r["grade_id"], r["class_id"], r.get("subject") or "")
                 for r in ta_snapshot])
        try:
            legacy_snapshot = _json.loads(run.get("legacy_json") or "[]")
        except Exception:
            legacy_snapshot = []
        for ch in legacy_snapshot:
            cur = conn.execute("UPDATE users SET grade=? WHERE username=?",
                               (ch.get("grade") or "", ch.get("username")))
            legacy_restored += cur.rowcount

        conn.execute("UPDATE grade_promotion_runs SET rolled_back_at=?, rolled_back_by=? WHERE id=?",
                     (now_text, operator or "", int(run_id)))
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error(f"升年级回滚失败，已回滚: {e}", exc_info=True)
        raise ValueError(f"回滚失败，已全部回滚: {e}")
    finally:
        conn.close()

    moved_rows = sum(stats["data_rows"].values())
    logger.info(f"批量升/降级回滚完成 run=#{run_id} users={users_restored} data_rows={stats['data_rows']}")
    notes = []
    if school_year_restored is None:
        notes.append("这次运行没有记录执行前的数据学年，学年状态未回退（级标签可能仍偏一年）")
    if unplaceable:
        notes.append(f"{unplaceable} 个班级对的课堂数据无法自动回位（目标班级记录已被删除），"
                     f"这部分请用执行前的备份恢复")
    if conflicts:
        notes.append(f"{len(conflicts)} 处键位冲突未并入，详见 conflicts")
    if ta_snapshot:
        notes.append("任教范围与教师任教文本按执行前底稿整体还原，"
                     "回滚之后手工改过的任教安排需要重做")
    return {"success": True, "run_id": int(run_id), "users_restored": users_restored,
            "cohort_rows_synced": cohort_rows_synced,
            "school_year_restored": school_year_restored,
            "teacher_legacy_restored": legacy_restored,
            "data_rows": stats["data_rows"],
            "teacher_assignments_restored": bool(ta_snapshot),
            "unplaceable_moves": unplaceable, "conflicts": conflicts,
            "notes": notes,
            "message": f"运行 #{run_id} 已回滚（{users_restored} 个账号、{moved_rows} 行课堂数据回到原位）"}


def parse_legacy_teacher_grade_class(grade: str, class_str: str) -> dict[str, list[str]]:
    """
    解析旧格式的教师年级/班级字符串
    输入: grade="高一|高二", class_str="1,2,3|4,5"
    输出: {"高一": ["1","2","3"], "高二": ["4","5"]}
    """
    result = {}
    if not grade or not grade.strip():
        return result
    grade_parts = [g.strip() for g in grade.split("|")]
    class_parts = [c.strip() for c in class_str.split("|")] if class_str else []
    for i, g in enumerate(grade_parts):
        if not g:
            continue
        if i < len(class_parts) and class_parts[i]:
            classes = [c.strip() for c in class_parts[i].split(",") if c.strip()]
            result[g] = classes
        else:
            result[g] = []
    return result


def migrate_legacy_teacher(username: str):
    """
    将旧格式的教师年级班级数据迁移到新表结构
    读取 users.grade 和 users.class 的管道格式，写入 teacher_assignments
    """
    rows = execute_query("SELECT grade, class FROM users WHERE username=?", (username,))
    if not rows:
        return
    grade_str = (rows[0][0] or "").strip()
    class_str = str(rows[0][1] or "").strip()

    if not grade_str:
        return

    gcm = parse_legacy_teacher_grade_class(grade_str, class_str)
    for grade_name, class_names in gcm.items():
        grade_id = upsert_grade(grade_name)
        if not class_names:
            # 该年级所有班级
            assign_teacher(username, grade_id, None)
        else:
            for cls_name in class_names:
                # 规范化班级名（补"班"后缀）
                if "班" not in cls_name:
                    cls_name = f"{cls_name}班"
                class_id = upsert_class(grade_id, cls_name)
                assign_teacher(username, grade_id, class_id)

    logger.info(f"教师 '{username}' 旧格式数据已迁移到 teacher_assignments")


# ══════════════════════════════════════════════════════════════
# 「是不是学生」的唯一判据
# ══════════════════════════════════════════════════════════════

def is_student_account(username: str) -> bool:
    """账号是否存在、是学生(role=2)且处于启用状态。

    积分、称号、徽章、一周之星、荣耀殿堂这套「学生荣誉体系」只对真实学生开放，
    判据必须只有一份：过去各榜单查询里 `u.role=2 AND IFNULL(u.status,'active')='active'`
    抄了十几处，而发分的 20+ 个 award_* 调用点一处都没判 —— 于是教师/管理员真的攒了分、
    长了称号，还挤进首页「一周之星」（2026-10 实测 youufis 教师排第 4）。

    刻意不加缓存：账号可能刚建好就来答题，缓存会让新学生一段时间拿不到分；
    本函数所在路径本来就要读写数据库，多一次 SELECT 的代价可以忽略。
    """
    if not username:
        return False
    rows = execute_query(
        """SELECT 1 FROM users
           WHERE username=? AND role=2 AND IFNULL(status,'active')='active'""",
        (username,),
    )
    return bool(rows)


# ══════════════════════════════════════════════════════════════
# 「绑定即授权」：知识点绑定资源的教师只读查看权
# ══════════════════════════════════════════════════════════════

def can_view_bound_resource(
    resource_type: str,
    resource_id: str | int,
    viewer_role: int,
) -> bool:
    """资源绑定到课程知识点后，教师获得该资源的只读查看权。

    背景：同步练习/随堂测试/考试等资源默认「创建者私有」，但绑定到课程知识点后
    会出现在所有能看到该课程的教师面前（课程层不做范围过滤，见 curriculum_router
    的 /tree 注释），只给名字不给内容就会造成「看得到、点开 403」的割裂体验。

    规则（与资源注册表 resource_registry 的类型 key 对齐）：
    - 仅对教师 (role=1) 放行只读查看；管理员/创建者的放行由调用方原有逻辑处理，
      学生不经过本函数（活动类资源对学生的可见性走各自的分配/共享范围逻辑）。
    - 课程对所有教师可见，因此判定只看「是否已绑定到任一知识点」，
      不再逐课程查编辑权。
    - 只读：编辑/删除/发布/批改/成绩等管理操作不经过本函数，仍保持创建者限定。

    参数:
        resource_type: 绑定类型 key（practice / exam / interaction_quiz / task ...）
        resource_id:   资源主键（curriculum_bindings.resource_id 为 TEXT，统一按字符串比对）
        viewer_role:   查看者角色
    """
    if viewer_role != ROLE_TEACHER:
        return False
    rid = str(resource_id if resource_id is not None else "").strip()
    if not resource_type or not rid:
        return False
    try:
        rows = execute_query_dict(
            "SELECT 1 AS ok FROM curriculum_bindings"
            " WHERE resource_type=? AND resource_id=? LIMIT 1",
            (resource_type, rid),
        )
    except Exception as e:
        # 绑定表缺失/查询异常时按无权处理，不能因为授权检查挂掉而放大权限
        logger.warning(f"can_view_bound_resource 查询失败 ({resource_type}:{rid}): {e}")
        return False
    return bool(rows)


# ═══════════════════════════════════════════════════════════════
# 知识点可达性（课程停用 = 对学生下架）
# ═══════════════════════════════════════════════════════════════

def kp_access_state(kp_id: int) -> str:
    """知识点所在课程是否还开着：'missing' | 'closed' | 'open'。

    课程「停用」的语义是下架——文案写着"学生端和课程树里都不会出现这门课"，
    所以学生拿着旧的 kp_id 走接口也不该读到内容或写进进度/成绩。
    """
    rows = execute_query(
        """SELECT COALESCE(c.status, 'active') FROM knowledge_points kp
           JOIN chapters ch ON ch.id = kp.chapter_id
           JOIN courses c ON c.id = ch.course_id
           WHERE kp.id = ?""",
        (kp_id,),
    )
    if not rows:
        return "missing"
    return "open" if str(rows[0][0] or "active") == "active" else "closed"
