# -*- coding: utf-8 -*-
"""课堂参与快照：只读聚合登录、抽人台账与点名结果。

对外只暴露 build_participation_snapshot()；不写业务表、不调用模型。
"""
from __future__ import annotations

from typing import Any

from backend.database import execute_query_dict
from backend.logger import logger

ACTIVITY_LABELS = {
    "rollcall": "智能点名",
    "class_drill": "课堂抽问",
    "class_ladder": "课堂闯关",
}

MAX_FOCUS = 8
MAX_ABSENT = 15
MAX_STUDENT_ROWS = 20


def _ph(n: int) -> str:
    return ",".join("?" for _ in range(max(1, n)))


def _activity_label(key: str) -> str:
    return ACTIVITY_LABELS.get(key or "", key or "其他")


def _rate(correct: int, wrong: int) -> float | None:
    total = correct + wrong
    return round(correct * 100.0 / total, 1) if total else None


def _reason(login_days: int, picks: int, rate: float | None,
            activities: int, pending: int) -> str:
    reasons: list[str] = []
    if login_days <= 0:
        reasons.append("平台无登录记录")
    elif login_days <= 1:
        reasons.append("仅登录 1 天")
    if picks <= 0:
        reasons.append("从未被抽到")
    if picks >= 3 and rate is not None and rate < 50:
        reasons.append("作答正确率偏低")
    if pending > 0:
        reasons.append("有点名未判定")
    if activities <= 0:
        reasons.append("未参与任何课堂活动")
    return "；".join(reasons) or "参与度正常"


def build_participation_snapshot(scope: dict[str, Any], from_date: str,
                                 to_date: str) -> dict[str, Any]:
    """scope 来自 analytics_service.resolve_class_scope()。"""
    students: dict[str, str] = scope.get("students") or {}
    variants: list[str] = scope.get("variants") or []
    grade = str(scope.get("grade") or "")
    display = str(scope.get("display_name") or scope.get("cls") or "")
    total_students = len(students)

    snapshot: dict[str, Any] = {
        "scope": {
            "grade": grade,
            "cls": str(scope.get("cls") or ""),
            "display": display,
            "from": from_date,
            "to": to_date,
        },
        "total_students": total_students,
        "active_students": 0,
        "login_rate": 0.0,
        "never_login_count": 0,
        "login_times": 0,
        "pick_total": 0,
        "picked_students": 0,
        "never_picked_count": 0,
        "rollcall_answered": 0,
        "rollcall_correct": 0,
        "rollcall_rate": None,
        "activities": [],
        "focus_students": [],
        "absent_names": [],
        "sources": [],
        "tables": [],
        "legacy_rollcall": False,
    }
    if not students:
        return snapshot

    usernames = list(students.keys())
    name_to_username: dict[str, str] = {}
    for username, name in students.items():
        name_to_username.setdefault(str(name), str(username))

    # ── 1) 登录 ──
    login_map: dict[str, dict[str, Any]] = {}
    login_rows = 0
    try:
        rows = execute_query_dict(
            f"""SELECT username,
                       COUNT(DISTINCT date(login_time)) AS days,
                       COUNT(*) AS times,
                       MAX(login_time) AS last_login
                FROM login_logs
                WHERE username IN ({_ph(len(usernames))})
                  AND date(login_time) BETWEEN ? AND ?
                GROUP BY username""",
            tuple(usernames) + (from_date, to_date),
        )
        for r in rows:
            login_map[str(r["username"])] = {
                "days": int(r.get("days") or 0),
                "times": int(r.get("times") or 0),
                "last": r.get("last_login") or "",
            }
            login_rows += int(r.get("times") or 0)
    except Exception as e:  # noqa: BLE001
        logger.warning("[参与周报] 查询登录记录失败: %s", e)

    # ── 2) 抽人台账（含点名/抽问/闯关）──
    pick_total = 0
    pick_by_student: dict[str, dict[str, Any]] = {}
    activity_agg: dict[str, dict[str, Any]] = {}
    if variants:
        try:
            rows = execute_query_dict(
                f"""SELECT student_username, student_name, activity, result
                    FROM pick_ledger
                    WHERE grade=?
                      AND class_name IN ({_ph(len(variants))})
                      AND date(created_at) BETWEEN ? AND ?""",
                (grade, *variants, from_date, to_date),
            )
            for r in rows:
                uname = str(r.get("student_username") or "")
                if not uname:
                    uname = name_to_username.get(str(r.get("student_name") or ""), "")
                if not uname or uname not in students:
                    continue
                pick_total += 1
                item = pick_by_student.setdefault(
                    uname, {"picks": 0, "activities": set(), "pending": 0},
                )
                item["picks"] += 1
                act = str(r.get("activity") or "")
                if act:
                    item["activities"].add(act)
                    agg = activity_agg.setdefault(
                        act, {"key": act, "name": _activity_label(act),
                              "count": 0, "students": set()},
                    )
                    agg["count"] += 1
                    agg["students"].add(uname)
                if str(r.get("result") or "") == "pending":
                    item["pending"] += 1
        except Exception as e:  # noqa: BLE001
            logger.warning("[参与周报] 查询抽人台账失败: %s", e)

    # ── 3) 点名结果（正确率；台账为空时也作为参与次数的兜底）──
    roll_by_student: dict[str, dict[str, int]] = {}
    roll_rows = 0
    if variants:
        try:
            rows = execute_query_dict(
                f"""SELECT student_name, result, COUNT(*) AS c
                    FROM rollcall_history
                    WHERE grade=?
                      AND class_name IN ({_ph(len(variants))})
                      AND date(created_at) BETWEEN ? AND ?
                    GROUP BY student_name, result""",
                (grade, *variants, from_date, to_date),
            )
            for r in rows:
                name = str(r.get("student_name") or "")
                uname = name_to_username.get(name, "")
                if not uname or uname not in students:
                    continue
                cnt = int(r.get("c") or 0)
                roll_rows += cnt
                item = roll_by_student.setdefault(uname, {"correct": 0, "wrong": 0})
                if str(r.get("result") or "") == "correct":
                    item["correct"] += cnt
                elif str(r.get("result") or "") == "incorrect":
                    item["wrong"] += cnt
        except Exception as e:  # noqa: BLE001
            logger.warning("[参与周报] 查询点名记录失败: %s", e)

    # 历史数据：pick_ledger 还没有行时，用 rollcall_history 当参与口径
    if pick_total == 0 and roll_rows > 0:
        snapshot["legacy_rollcall"] = True
        for uname, item in roll_by_student.items():
            cnt = item["correct"] + item["wrong"]
            if cnt <= 0:
                continue
            pick_by_student.setdefault(uname, {"picks": 0, "activities": set(), "pending": 0})
            pick_by_student[uname]["picks"] += cnt
            pick_by_student[uname]["activities"].add("rollcall")
        pick_total = roll_rows
        activity_agg["rollcall"] = {
            "key": "rollcall", "name": "智能点名",
            "count": roll_rows, "students": set(roll_by_student.keys()),
        }

    # ── 4) 逐个学生汇总 ──
    active_students = 0
    picked_students = 0
    login_times = 0
    never_login = 0
    never_picked = 0
    roll_answered = 0
    roll_correct = 0
    focus: list[dict[str, Any]] = []
    absent: list[str] = []

    for uname, name in students.items():
        login = login_map.get(uname) or {}
        login_days = int(login.get("days") or 0)
        times = int(login.get("times") or 0)
        pick = pick_by_student.get(uname) or {}
        picks = int(pick.get("picks") or 0)
        acts = pick.get("activities") or set()
        pending = int(pick.get("pending") or 0)
        roll = roll_by_student.get(uname) or {"correct": 0, "wrong": 0}
        correct = int(roll.get("correct") or 0)
        wrong = int(roll.get("wrong") or 0)
        answered = correct + wrong
        rate = _rate(correct, wrong)

        if login_days > 0:
            active_students += 1
        else:
            never_login += 1
            if len(absent) < MAX_ABSENT:
                absent.append(str(name))
        if picks <= 0:
            never_picked += 1
        else:
            picked_students += 1
        login_times += times
        roll_answered += answered
        roll_correct += correct

        score = 0
        if login_days <= 0:
            score += 3
        elif login_days <= 1:
            score += 2
        if picks <= 0:
            score += 2
        if picks >= 3 and rate is not None and rate < 50:
            score += 2
        if pending > 0:
            score += 1
        if len(acts) <= 0:
            score += 1
        if score > 0:
            focus.append({
                "name": str(name),
                "login_days": login_days,
                "picks": picks,
                "rate": rate,
                "activities": len(acts),
                "reason": _reason(login_days, picks, rate, len(acts), pending),
                "_score": score,
            })

    focus.sort(key=lambda x: (-int(x.get("_score") or 0), x["picks"], x["name"]))
    focus = focus[:MAX_FOCUS]
    for item in focus:
        item.pop("_score", None)

    activities = []
    for agg in activity_agg.values():
        activities.append({
            "key": agg["key"],
            "name": agg["name"],
            "count": int(agg["count"]),
            "students": len(agg["students"]),
        })
    activities.sort(key=lambda x: (-x["count"], x["name"]))

    snapshot.update({
        "active_students": active_students,
        "login_rate": round(active_students * 100.0 / total_students, 1) if total_students else 0.0,
        "never_login_count": never_login,
        "login_times": login_times,
        "pick_total": pick_total,
        "picked_students": picked_students,
        "never_picked_count": never_picked,
        "rollcall_answered": roll_answered,
        "rollcall_correct": roll_correct,
        "rollcall_rate": round(roll_correct * 100.0 / roll_answered, 1) if roll_answered else None,
        "activities": activities,
        "focus_students": focus,
        "absent_names": absent,
        "sources": [
            {"name": "登录记录", "count": login_rows},
            {"name": "抽人台账", "count": pick_total},
            {"name": "点名记录", "count": roll_rows},
        ],
    })

    # 导出附表：学生明细 + 活动分布
    snapshot["tables"] = [
        {
            "heading": "学生参与明细",
            "columns": ["姓名", "登录天数", "被抽次数", "作答正确率", "参与活动数", "触发原因"],
            "rows": [
                [
                    x["name"], x["login_days"], x["picks"],
                    "-" if x["rate"] is None else f"{x['rate']}%",
                    x["activities"], x["reason"],
                ]
                for x in focus[:MAX_STUDENT_ROWS]
            ],
            "note": "仅列出规则筛出的重点关注学生；完整名单以页面统计为准。",
        },
        {
            "heading": "活动分布",
            "columns": ["活动", "次数", "涉及学生数"],
            "rows": [[a["name"], a["count"], a["students"]] for a in activities],
        },
    ]
    return snapshot