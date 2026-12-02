# -*- coding: utf-8 -*-
"""学年 / 届 / 级 口径的唯一来源。

学年 **9 月 1 日起算**，跨到次年 8 月 31 日；9/1 就是新学期、新的一届入学。
届 = 学年结束年（2025–2026 学年出口 = 2026 届）。级 = 入学年（2025 年 9 月入学 = 2025 级）。

关键区分（这是本轮想通的事）：
  · expected_school_year_by_date() —— 按今天「应该」在哪个学年；
  · data_school_year()            —— 系统数据「实际」停在哪个学年（存在 system_state）。

数据学年是**状态量**：升年级执行一次就 +1，回滚就退回去。忘记执行时它会落后于日期，
而这不是 bug，是事实 —— 学生记录确实还停在上一个学年。两者一不一致，就是「该升年级了」
的信号；届、级、毕业年份全部从数据学年派生，不按日期硬推，也不需要管理员手改届别。

与 backend/briefing_service.py 的 _year_bounds(school_year) 同一套 9 月起算规则；
简报按日期取周期（它算的是「现在这个学年」），这里算的是「数据停在哪个学年」，
两者在正常节奏下一致，不一致时以这里为准来做升年级决策。
"""
from __future__ import annotations

from datetime import date, datetime

# 学年起始月（9 月起算）
SCHOOL_YEAR_START_MONTH = 9

# 系统数据实际所处学年的存储键（system_state）
DATA_SCHOOL_YEAR_KEY = "grade_data.school_year"


def _today_of(today=None) -> date:
    if isinstance(today, datetime):
        return today.date()
    if isinstance(today, date):
        return today
    if isinstance(today, str) and today.strip():
        raw = today.strip().replace("/", "-")
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(raw[:19], fmt).date()
            except ValueError:
                continue
    return datetime.now().date()


def expected_school_year_by_date(today=None) -> int:
    """按今天推算「现在应该在哪个学年」：9 月及以后是当年起始，8 月及以前是上一年起始。"""
    d = _today_of(today)
    return d.year if d.month >= SCHOOL_YEAR_START_MONTH else d.year - 1


# 兼容旧调用名（纯粹按日期取学年起始年的场景用它）
school_start_year = expected_school_year_by_date


def read_data_school_year(c=None) -> int | None:
    """读数据学年。没有记录、值不合法或表还没建都返回 None，由调用方回落到日期推算。

    传入 c（调用方事务的游标）时绝不另开连接：升年级事务里刚写完的新学年，
    用新连接去读会读到旧值，cohort（级）归属就会按执行前的学年算错。
    """
    try:
        if c is not None:
            row = c.execute("SELECT value FROM system_state WHERE key=?",
                            (DATA_SCHOOL_YEAR_KEY,)).fetchone()
            raw = str(row[0] if row else "").strip()
        else:
            from backend.database import execute_query
            rows = execute_query("SELECT value FROM system_state WHERE key=?",
                                 (DATA_SCHOOL_YEAR_KEY,))
            raw = str(rows[0][0] if rows else "").strip()
        if raw.isdigit() and 1990 <= int(raw) <= 2999:
            return int(raw)
    except Exception:
        return None
    return None


def data_school_year(today=None) -> int:
    """系统数据当前代表的学年起始年；没有标记时按日期播种。"""
    return read_data_school_year() or expected_school_year_by_date(today)


def write_data_school_year(year: int, c=None) -> None:
    """写数据学年。传 c 时在调用方事务内写，与年级位移一起提交或回滚。"""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    sql = ("INSERT INTO system_state (key, value, updated_at) VALUES (?, ?, ?) "
           "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at")
    try:
        if c is not None:
            c.execute(sql, (DATA_SCHOOL_YEAR_KEY, str(int(year)), ts))
        else:
            from backend.database import execute_insert_update
            execute_insert_update(sql, (DATA_SCHOOL_YEAR_KEY, str(int(year)), ts))
    except Exception:
        pass


def target_school_year(today=None) -> int:
    """这一次升年级要把数据推进到哪个学年（起始年）。

    分界取 **8 月**：7 月春季学期还没收尾（期末考试、成绩、结业都在 7 月上旬），
    这时把数据推到新学年为时过早；8 月暑期过半、新生月底入校，升年级在这一步做才合理。

      2026-07（学期未结束）    → 2025 → 数据已在 2025 就拦下（时机未到）
      2026-08（暑假，毕业已发生）→ 2026 → 允许，推进到 2026–2027
      2026-09/12（新学期已开始） → 2026 → 允许（忘了做也能补）
      2027-02（学年进行中）      → 2026 → 数据已在 2026 就拦下

    执行条件始终是：data_school_year() < target_school_year()。
    """
    d = _today_of(today)
    return d.year if d.month >= 8 else d.year - 1


def school_year_key(today=None) -> str:
    """机器可读的学年键，如 "2025-2026"。"""
    start = data_school_year(today)
    return f"{start}-{start + 1}"


def label_of(start: int) -> str:
    """给定起始年出人读学年（与简报同用 en dash）。"""
    return f"{start}\u2013{start + 1} 学年"


def school_year_label(today=None) -> str:
    """人读学年，如 "2025–2026 学年"。"""
    return label_of(data_school_year(today))


def school_year_span(today=None) -> tuple[int, int]:
    start = data_school_year(today)
    return start, start + 1


def graduation_year(today=None) -> str:
    """本届毕业年份 = 数据学年 + 1，即该学年的出口。

      · 数据停在 2025–2026（暑假执行，或开学后忘了执行）→ 2026 届 ✓
      · 数据已到 2026–2027（9/1 之后升过年级）        → 2027 届 ✓（明年 6 月毕业）

    届不给手改口子：学年状态对了届自然对；学年不对就改学年
    （POST /api/users/promote-grades/school-year），别改届。
    """
    return str(data_school_year(today) + 1)


def graduation_label(year) -> str:
    """"2026" -> "2026 届"；空值原样返回空串。"""
    y = str(year or "").strip()
    return f"{y} 届" if y else ""


def cohort_anchor_year(today=None) -> int:
    """班级 cohort（级）的入学年锚点 = 数据学年。

    数据停在 2025–2026 时：高一=2025级、高二=2024级、高三=2023级
      （2023 级 2026 年 6 月毕业 = 2026 届 = 数据学年+1，自洽）。
    升年级把数据学年推到 2026–2027 后：高一槽位=2026级（9/1 新生）、
      高二=2025级（刚升上来那批）、高三=2024级 ✓。
    """
    return data_school_year(today)


def cohort_entry_year(grade_index_in_stage: int, today=None) -> int:
    """某年级（学段内序号，0=该学段最低年级）当前槽位属于哪一级。"""
    return cohort_anchor_year(today) - int(grade_index_in_stage)


def cohort_graduation_year(entry_year: int, years_in_stage: int) -> int:
    """已知入学年与该学段学制长度，反推毕业年份（届）。"""
    return int(entry_year) + int(years_in_stage)
