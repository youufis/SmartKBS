"""统一活动目标范围（ActivityScopeSelector 口径）→ 具体年级/班级/用户解析。

target_scope: all | teacher_classes | grade | class | individual
- teacher_classes：解析为创建者实际任教年级+班级（管理员=全校，与 permission_service 同口径）
- grade/class：透传 CSV；individual：透传用户 CSV
"""
from __future__ import annotations

VALID_SCOPES = ("all", "teacher_classes", "grade", "class", "individual")


def resolve(owner: str, scope: str, grades_csv: str, classes_csv: str,
            users_csv: str) -> tuple[str, str, str]:
    """返回 (grades, classes, users) CSV。teacher_classes 展开为任教范围。"""
    if scope == "teacher_classes":
        from backend.permission_service import get_teacher_grades, get_teacher_classes
        gs, cs = [], []
        for g in get_teacher_grades(owner) or []:
            gname = str(g.get("name") or "").strip()
            gid = g.get("id")
            if gname:
                gs.append(gname)
            if gid is not None:
                for c in get_teacher_classes(owner, gid) or []:
                    cname = str(c.get("name") or "").strip()
                    if cname:
                        cs.append(cname)
        return ",".join(dict.fromkeys(gs)), ",".join(dict.fromkeys(cs)), users_csv
    return grades_csv, classes_csv, users_csv


def describe(scope: str, grades_csv: str, classes_csv: str, users_csv: str) -> str:
    """给任务卡/发布摘要用的一行人话。"""
    if scope == "all":
        return "全体学生"
    if scope == "teacher_classes":
        return "我的任教班级"
    if scope == "individual":
        n = len([x for x in users_csv.split(",") if x.strip()])
        return f"指定学生 {n} 人"
    g = "、".join([x.strip() for x in grades_csv.split(",") if x.strip()])
    c = "、".join([x.strip() for x in classes_csv.split(",") if x.strip()])
    if scope == "grade":
        return (g or "年级")
    return f"{g}（{c}）" if c else (g or "班级")
