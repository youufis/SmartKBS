"""资源内容类型（小类）的唯一读写入口 —— C 档第 1+2 步。

背景：网页资源没有主数据表（`/api/resources/list` 是磁盘扫描），内容类型此前每次请求
现算 —— `resource_registry.sub_kind_of()` 按文件名后缀猜。代价有两条：

  · 改个文件名，分类就掉；
  · 同一个值散落在后端 3 个读取点 + 前端 2 个判定里，加一类漏一处 —— 历史上真漏了两次：
    界面上先把 AI 课件显示成「其它网页」，后来又露出裸键 kind.courseware。

现在的口径：

  1. 显式标注（表 resource_kind_marks）优先于文件名推断；
  2. 标注分三档来源，低优先级不覆盖人工：manual(3) > ai(2) > rule(1)；
  3. 键是「相对项目根的 POSIX 物理路径」（本身已含属主目录，如 root/html/x.html），
     同一个物理文件被多人「再共享」也只有一个内容类型；
  4. 所有读取点都走本模块，前端拿 GET /api/resources/kinds 判「哪些值属于内容类型」，
     不再各自硬列名单。

标注表只存"人 / 机器明确说过"的记录，不做清理：文件删了留一行脏记录无害，同名文件
重建时沿用旧标注反而符合直觉。
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
from typing import Iterable

from backend.config import STORAGE_DIR, STU_DIR
from backend.database import execute_query, execute_insert_update, get_connection
from backend.logger import logger
from backend.resource_registry import SUBKIND_LABELS, sub_kind_of

# 生效优先级：人工标注压过 AI 补标，AI 补标压过生成时按来源写入的值
PRIORITY: dict[str, int] = {"manual": 3, "ai": 2, "rule": 1}

_IN_CHUNK = 400   # 分片 IN 的上限，避开 SQLite 变量数限制


def canon_path(row_owner: str, file_path: object, resource_type: str) -> str:
    """共享行里的路径 -> 相对项目根的物理路径（内容类型标注的唯一键）。

    入库形态混着 x.html / html/x.html / <owner>/html/x.html / stu/<owner>/html/x.html，
    「再共享」还会出现「行 owner=root、路径却是 youufis/html/x.html」这种 owner 与文件属主
    不一致的行，所以只看路径自己是否已带 <谁>/html|downloads/ 前缀，不能一律再拼一遍 owner。
    """
    _dir = "html" if resource_type == "html" else "downloads"
    p = str(file_path or "").replace("\\", "/").strip().lstrip("/")
    if not p:
        return f"{row_owner}/{_dir}/"
    if p.startswith(f"{STU_DIR}/"):
        return p
    if p.startswith(f"{_dir}/"):
        return f"{row_owner}/{p}"
    if f"/{_dir}/" in f"/{p}":       # 已带 <某账号>/html|downloads/ 前缀 -> 本身就是物理路径
        return p
    return f"{row_owner}/{_dir}/{p}"


def valid_kind(kind: object) -> bool:
    return str(kind or "") in SUBKIND_LABELS


def norm_path(path: object) -> str:
    # 任意写法（绝对 / 相对项目根 / 相对 html 目录 / 带前导斜杠）-> 相对项目根的 POSIX 路径
    raw = str(path or "").strip()
    if not raw:
        return ""
    is_abs_win = bool(re.match(r"^[A-Za-z]:[/\\]", raw))
    if raw.startswith("/") and "://" not in raw and not is_abs_win:
        raw = raw.lstrip("/")           # 前端偶尔会带个前导斜杠
    if os.path.isabs(raw) or is_abs_win:
        try:
            return os.path.relpath(os.path.normpath(raw), str(STORAGE_DIR)).replace("\\", "/")
        except ValueError:              # 跨盘符无法相对化：原样收敛分隔符
            return raw.replace("\\", "/")
    return raw.replace("\\", "/").lstrip("/")


def mark_file(path: object, sub_kind: str, set_by: str = "manual", by_user: str = "",
              render: str = "") -> bool:
    # 按任意写法的路径写标注（产物落盘后调用，不用调用方自己算相对路径）
    return set_mark(norm_path(path), sub_kind, set_by, by_user, render=render)


def remap_mark(old_path: object, new_path: object) -> int:
    # 文件/目录改名后把标注搬过去 —— 这正是「落盘即定类」的价值：改名不掉标。
    # 先读出来、删干净、再按新路径写回：比在 SQL 里做子树字符串拼接更好核对。
    old, new = norm_path(old_path), norm_path(new_path)
    if not old or not new or old == new:
        return 0
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            rows = cur.execute(
                "SELECT file_path, sub_kind, set_by, set_by_user FROM resource_kind_marks "
                "WHERE file_path=? OR file_path LIKE ?", (old, old + "/%"),
            ).fetchall()
            if not rows:
                return 0
            cur.execute("DELETE FROM resource_kind_marks WHERE file_path=? OR file_path LIKE ?",
                        (old, old + "/%"))
            moved = 0
            for fp, kind, set_by, by_user in rows:
                target = new if fp == old else new + fp[len(old):]
                cur.execute(
                    "INSERT OR REPLACE INTO resource_kind_marks "
                    "(file_path, sub_kind, set_by, set_by_user, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (target, kind, set_by or "manual", by_user or "", now),
                )
                moved += 1
            conn.commit()
        return moved
    except Exception as e:
        logger.warning(f"搬迁资源内容类型标注失败 ({old} -> {new}): {e}")
        return 0


def marks_for(paths: Iterable[str]) -> dict[str, tuple[str, str]]:
    # 批量取显式标注：物理路径 -> (sub_kind, set_by)。一次查完，不做 N+1。
    want = {str(p or "").replace("\\", "/") for p in paths if p}
    if not want:
        return {}
    out: dict[str, tuple[str, str]] = {}
    ordered = sorted(want)
    try:
        for i in range(0, len(ordered), _IN_CHUNK):
            chunk = ordered[i:i + _IN_CHUNK]
            ph = ",".join("?" for _ in chunk)
            for fp, kind, set_by in execute_query(
                f"SELECT file_path, sub_kind, set_by FROM resource_kind_marks WHERE file_path IN ({ph})",
                tuple(chunk),
            ) or []:
                key = str(fp or "").replace("\\", "/")
                if key in want and valid_kind(kind):
                    out[key] = (str(kind), str(set_by or "manual"))
    except Exception as e:   # 老库首启、表还没建等情况：退回文件名推断，绝不阻断页面
        logger.warning(f"读取资源内容类型标注失败，本请求退回文件名推断: {e}")
        return {}
    return out


def marks_under(prefix: str) -> dict[str, tuple[str, str]]:
    # 整批取某个目录下的标注（资源管理树一次扫几十个文件，不能逐个查）
    root = norm_path(prefix).rstrip("/")
    if not root:
        return {}
    try:
        return {
            str(fp or "").replace("\\", "/"): (str(kind), str(set_by or "manual"))
            for fp, kind, set_by in execute_query(
                "SELECT file_path, sub_kind, set_by FROM resource_kind_marks WHERE file_path LIKE ?",
                (root + "/%",),
            ) or [] if valid_kind(kind)
        }
    except Exception as e:
        logger.warning(f"读取资源内容类型标注失败（本请求退回文件名推断）: {e}")
        return {}


def resolve(path: str, name: object, marks: dict[str, tuple[str, str]] | None = None) -> str:
    """一条资源的内容类型：显式标注优先，其次按文件名推断。"""
    key = str(path or "").replace("\\", "/")
    hit = (marks or {}).get(key)
    if hit:
        return hit[0]
    return sub_kind_of(name)


def set_mark(path: str, sub_kind: str, set_by: str = "manual", by_user: str = "",
             render: str = "") -> bool:
    """写一条标注。低优先级不覆盖更高优先级的既有标注（人工标注不会被 AI 冲掉）。

    render（呈现方式）跟着同一条记录走：内容类型与「是不是 3D」是同一个物理文件的
    两个属性，分两处写就会出现「类型改了、3D 标记还留在旧值」。
    """
    key = str(path or "").replace("\\", "/")
    if not key or not valid_kind(sub_kind):
        return False
    who = set_by if set_by in PRIORITY else "manual"
    render = (render or "").strip()
    try:
        rows = execute_query(
            "SELECT sub_kind, set_by, render FROM resource_kind_marks WHERE file_path=?", (key,)
        ) or []
        if rows:
            cur_kind = str(rows[0][0] or "")
            cur_by = str(rows[0][1] or "manual")
            cur_render = str(rows[0][2] or "") if len(rows[0]) > 2 else ""
            if PRIORITY.get(cur_by, 3) > PRIORITY.get(who, 3):
                return False
            if cur_kind == sub_kind and cur_by == who:
                # 类型没变但呈现方式变了（同一份文件重生成成 3D），render 仍要落
                if render and render != cur_render:
                    execute_insert_update(
                        "UPDATE resource_kind_marks SET render=?, updated_at=? WHERE file_path=?",
                        (render, time.strftime("%Y-%m-%d %H:%M:%S"), key))
                return True
        execute_insert_update(
            "INSERT INTO resource_kind_marks "
            "(file_path, sub_kind, set_by, set_by_user, render, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(file_path) DO UPDATE SET sub_kind=excluded.sub_kind, "
            "set_by=excluded.set_by, set_by_user=excluded.set_by_user, "
            "render=CASE WHEN excluded.render='' THEN resource_kind_marks.render ELSE excluded.render END, "
            "updated_at=excluded.updated_at",
            (key, sub_kind, who, by_user or "", render, time.strftime("%Y-%m-%d %H:%M:%S")),
        )
        return True
    except Exception as e:
        logger.warning(f"写入资源内容类型标注失败 ({key} -> {sub_kind}): {e}")
        return False


def renders_for(paths: Iterable[str]) -> dict[str, str]:
    """批量取呈现方式：物理路径 -> render（'' = 普通网页）。一次查完，不做 N+1。"""
    keys = [norm_path(p) for p in paths if p]
    keys = [k for k in dict.fromkeys(keys) if k]
    if not keys:
        return {}
    from backend.database import execute_query_dict
    out: dict[str, str] = {}
    ph = ",".join("?" * len(keys))
    try:
        for row in execute_query_dict(
            f"SELECT file_path, render FROM resource_kind_marks WHERE file_path IN ({ph})", tuple(keys)
        ) or []:
            out[str(row.get("file_path") or "")] = str(row.get("render") or "")
    except Exception as e:
        logger.warning(f"批量读取资源呈现方式失败: {e}")
    return out


def mark_render(path: object, render: str, set_by: str = "rule", by_user: str = "") -> bool:
    """只写呈现方式，不动内容类型 —— 两者的优先级规则本来就不该混在一起。

    为什么单独一个入口：内容类型有 manual > ai > rule 的压制关系（人工标的不能被机器冲掉），
    而呈现方式是「这份文件是 3D 生成的」这个事实。走 set_mark 的话，
    老师只要先前手工把某个文件标成「课件」，之后把它重生成成 3D，
    rule 级的写入会被整条挡掉 —— 结果不是标错，而是这个 3D 资源在报表里**根本不存在**。
    """
    key = norm_path(path)
    if not key:
        return False
    render = (render or "").strip()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        rows = execute_query("SELECT sub_kind FROM resource_kind_marks WHERE file_path=?", (key,)) or []
        if rows:
            execute_insert_update(
                "UPDATE resource_kind_marks SET render=?, updated_at=? WHERE file_path=?",
                (render, now, key))
            return True
        # 没有标注行：按文件名给个初值把行建起来，render 才有地方待
        kind = sub_kind_of(os.path.basename(key))
        if not valid_kind(kind):
            kind = "custom"
        execute_insert_update(
            "INSERT INTO resource_kind_marks "
            "(file_path, sub_kind, set_by, set_by_user, render, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(file_path) DO UPDATE SET render=excluded.render, updated_at=excluded.updated_at",
            (key, kind, set_by, by_user or "", render, now))
        return True
    except Exception as e:
        logger.warning(f"写入资源呈现方式失败 ({key} -> {render}): {e}")
        return False


def renders_under(prefix: str) -> dict[str, str]:
    """整批取某目录下的呈现方式。与 marks_under 同口径：一次查完，不做 N+1。"""
    root = norm_path(prefix).rstrip("/")
    if not root:
        return {}
    try:
        return {
            str(fp or "").replace("\\", "/"): str(r or "")
            for fp, r in execute_query(
                "SELECT file_path, render FROM resource_kind_marks WHERE file_path LIKE ? "
                "AND render <> ''", (root + "/%",),
            ) or []
        }
    except Exception as e:
        logger.warning(f"读取资源呈现方式失败（本请求不显示 3D 标记）: {e}")
        return {}


def three_stats(owner_prefix: str = "") -> dict[str, int]:
    """3D 占比。口径：标注表里 render='three' 的文件数 / 已标注内容类型的网页数。

    分母用「已标注的网页资源」而不是「磁盘上所有 html」：没进过标注体系的旧文件
    既不知道是不是 3D、也不该被算进分母，否则占比会被历史数据稀释成假数字。
    owner_prefix 传账号目录（如 "youufis/"）时只统计该账号名下的。
    """
    from backend.database import execute_query_dict
    where, args = ("WHERE render='three'", ())
    try:
        three = len(execute_query_dict(
            "SELECT file_path FROM resource_kind_marks " + where, args) or [])
        total = len(execute_query_dict("SELECT file_path FROM resource_kind_marks", ()) or [])
        if owner_prefix:
            like = owner_prefix.rstrip("/") + "/%"
            three = len(execute_query_dict(
                "SELECT file_path FROM resource_kind_marks WHERE render='three' AND file_path LIKE ?",
                (like,)) or [])
            total = len(execute_query_dict(
                "SELECT file_path FROM resource_kind_marks WHERE file_path LIKE ?", (like,)) or [])
        return {"three_total": three, "marked_total": total}
    except Exception as e:
        logger.warning(f"统计 3D 占比失败: {e}")
        return {"three_total": 0, "marked_total": 0}

def clear_mark(path: str) -> int:
    """撤销标注，把这一条交回给文件名推断。"""
    key = str(path or "").replace("\\", "/")
    if not key:
        return 0
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM resource_kind_marks WHERE file_path=?", (key,))
            n = cur.rowcount
            conn.commit()
        return n
    except Exception as e:
        logger.warning(f"撤销资源内容类型标注失败 ({key}): {e}")
        return 0



def purge_mark(path: object) -> int:
    # 删文件/删目录时清掉标注（含整棵子树），不留指向已删资源的脏记录
    key = norm_path(path)
    if not key:
        return 0
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            n = cur.execute(
                "DELETE FROM resource_kind_marks WHERE file_path=? OR file_path LIKE ?",
                (key, key + "/%"),
            ).rowcount
            conn.commit()
        return n
    except Exception as e:
        logger.warning(f"清理资源内容类型标注失败 ({key}): {e}")
        return 0

def label(kind: str) -> str:
    """小类的中文兜底标签（未知值原样返回，绝不返回键路径）。"""
    return SUBKIND_LABELS.get(str(kind or ""), str(kind or ""))


def kinds_payload() -> list[dict[str, str]]:
    """给前端的唯一清单：键 + 中文兜底标签（前端 i18n 命中时优先用 i18n 文案）。"""
    return [{"key": k, "label": v} for k, v in SUBKIND_LABELS.items()]