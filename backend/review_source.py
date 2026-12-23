# -*- coding: utf-8 -*-
"""试卷评讲：三类活动 -> 统一 ReviewPaper 适配器。

设计约束（docs/paper-review/01-方案优化-v2.md）：
  1. 一场活动一份评讲；同一场考试多个班时按 class_scope 过滤。
  2. 只读源数据，不修改考试/练习/测验；创建评讲时由调用方做快照。
  3. 统计以 graded 留痕为准，批改中的题不计入分母（与 exam_stats/quiz_stats 同口径）。
  4. 输出统一 question_key：考试/练习用 qid，测验用题号 index。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any, Callable

from backend.question_db import execute_query, execute_query_one
from backend.database import (
    execute_query_dict as user_query_dict,
    execute_query_one as main_query_one,
)
from backend.exam_stats import (
    exam_graded,
    is_pending as exam_pending,
    is_question_correct as exam_correct,
    question_stats as exam_question_stats,
)
from backend.answer_norm import normalize_answer
from backend.quiz_stats import (
    answer_index_map,
    build_question_stats as quiz_question_stats,
    is_pending as quiz_pending,
    is_question_correct as quiz_correct,
    quiz_graded,
    quiz_questions,
    quiz_total,
)


SOURCE_LABELS = {"exam": "考试", "practice": "同步练习", "quiz": "随堂测验"}
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


# ── 小工具 ────────────────────────────────────────────────────────────────

def _json_dict(raw: Any) -> dict[str, Any]:
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except (json.JSONDecodeError, TypeError):
        data = {}
    return data if isinstance(data, dict) else {}


def _json_list(raw: Any) -> list[Any]:
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except (json.JSONDecodeError, TypeError):
        data = []
    return data if isinstance(data, list) else []


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _class_display(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.isdigit():
        return f"{text}班"
    return text


def _same_class(left: Any, right: Any) -> bool:
    a, b = _class_display(left), _class_display(right)
    if not a or not b:
        return False
    if a == b:
        return True
    # "1班" 与 "高一1班" 视为同一班；避免只按数字匹配把高一1班和高二1班混在一起
    return a.endswith(b) or b.endswith(a)


def _full_class(grade: Any, cls: Any) -> str:
    """把 grade + class 组合成可展示的完整班名：高一 + 1班 -> 高一1班。"""
    text = _class_display(cls)
    if not text:
        return ""
    grade_text = str(grade or "").strip()
    if grade_text and not text.startswith(grade_text):
        return f"{grade_text}{text}"
    return text


_GRADE_PREFIX = re.compile(r"^(高[一二三]|初[一二三]|[一二三四五六七八九]年级|小学[一二三四五六])")


def _same_scope(grade: Any, cls: Any, class_scope: str) -> bool:
    """班级范围匹配：优先完整班名；scope 自带年级时不允许跨年级误配。"""
    scope = _class_display(class_scope)
    if not scope:
        return True
    full = _full_class(grade, cls)
    if full and full == scope:
        return True
    if _GRADE_PREFIX.match(scope) and str(grade or "").strip() and str(grade) not in scope:
        return False
    return _same_class(cls, scope)


def _student_map(usernames: list[str]) -> dict[str, dict[str, str]]:
    """username -> {name, grade, class_name}。班级优先 classes.display_name。"""
    ids = sorted({str(u) for u in usernames if u})
    if not ids:
        return {}
    rows: list[dict[str, Any]] = []
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        ph = ",".join("?" * len(chunk))
        rows.extend(user_query_dict(
            f"SELECT username, name, grade, class, class_id FROM users WHERE username IN ({ph})",
            tuple(chunk),
        ) or [])
    class_ids = sorted({r.get("class_id") for r in rows if r.get("class_id")})
    class_names: dict[Any, str] = {}
    for i in range(0, len(class_ids), 400):
        chunk = class_ids[i:i + 400]
        ph = ",".join("?" * len(chunk))
        for row in user_query_dict(
            f"SELECT id, display_name FROM classes WHERE id IN ({ph})", tuple(chunk)
        ) or []:
            class_names[row.get("id")] = str(row.get("display_name") or "")
    out: dict[str, dict[str, str]] = {}
    for row in rows:
        username = str(row.get("username") or "")
        cls = class_names.get(row.get("class_id")) or _class_display(row.get("class"))
        out[username] = {
            "name": str(row.get("name") or username),
            "grade": str(row.get("grade") or ""),
            "class_name": _full_class(row.get("grade"), cls),
        }
    return out


def _roster(creator: str, target_scope: str, target_grade: str, target_class: str,
            target_users: str, target_students: list | None = None) -> list[dict[str, Any]]:
    try:
        from backend.permission_service import get_target_students
        return get_target_students(
            creator or "", target_scope or "", target_grade or "", target_class or "",
            target_users or "", target_students,
        ) or []
    except Exception:
        return []


def _roster_for_class(roster: list[dict[str, Any]], class_scope: str) -> list[dict[str, Any]]:
    if not class_scope:
        return roster
    return [
        row for row in roster
        if _same_scope(row.get("grade"), row.get("class_name") or row.get("class"), class_scope)
    ]


def _picked_grade(default: str, stu_map: dict[str, dict[str, str]], roster: list[dict[str, Any]]) -> str:
    if default:
        return default
    counter: Counter[str] = Counter()
    for info in stu_map.values():
        if info.get("grade"):
            counter[info["grade"]] += 1
    for row in roster:
        if row.get("grade"):
            counter[str(row["grade"])] += 1
    return counter.most_common(1)[0][0] if counter else ""


def _base_stats(entries: list[dict[str, Any]], total_score: float, pass_score: float,
                expected: int | None, show_participation: bool = True) -> dict[str, Any]:
    """entries: [{score, rate, pending}]；rate 为百分制得分率，pending 的卷不参与均分。"""
    graded = [e for e in entries if not e.get("pending") and e.get("rate") is not None]
    rates = [float(e["rate"]) for e in graded]
    scores = [float(e.get("score") or 0) for e in graded]
    n = len(rates)
    expected_n = int(expected) if expected else 0
    return {
        "submitted_count": len(entries),
        "graded_count": n,
        "pending_count": len(entries) - n,
        "expected_count": expected_n,
        "participation_rate": (round(len(entries) / expected_n * 100, 1)
                               if show_participation and expected_n > 0 and len(entries) > 0 else None),
        "total_score": round(float(total_score or 0), 1),
        "pass_score": round(float(pass_score or 0), 1),
        "avg_score": round(sum(scores) / n, 1) if n else None,
        "avg_rate": round(sum(rates) / n, 1) if n else None,
        "pass_rate": (round(sum(1 for r in rates if r >= pass_score) / n * 100, 1)
                      if n and pass_score else None),
        "max_rate": max(rates) if rates else None,
        "min_rate": min(rates) if rates else None,
    }


_CHOICE_TYPES = ("single", "multiple", "true_false", "judge")


def _option_meta(options: Any) -> tuple[list[str], dict[str, str]]:
    """统一取出选项键与选项文字；列表选项按 A/B/C… 映射。"""
    keys: list[str] = []
    texts: dict[str, str] = {}
    if isinstance(options, dict):
        for key, text in options.items():
            name = str(key).strip()
            if name:
                keys.append(name)
                texts[name] = str(text if text is not None else "")
    elif isinstance(options, (list, tuple)):
        for i, text in enumerate(options[:len(LETTERS)]):
            name = LETTERS[i]
            keys.append(name)
            texts[name] = str(text if text is not None else "")
    return keys, texts


def _choice_parts(raw: Any, qtype: str, options: Any, keys: list[str],
                  texts: dict[str, str]) -> list[str]:
    """把作答解析成选项键：兼容 'AC' / 'A,C' / 对错 / 选项文字。"""
    text = str(raw or "").strip()
    if not text or not keys:
        return []
    key_map = {k.upper(): k for k in keys}
    if qtype == "multiple":
        norm = normalize_answer(text, options, "multiple")
        chars = list(norm or "")
        if chars and all(ch.upper() in key_map for ch in chars):
            return [key_map[ch.upper()] for ch in chars]
        return []
    norm = normalize_answer(text, options, qtype)
    up = str(norm or "").strip().upper()
    if up in key_map:
        return [key_map[up]]
    if text.upper() in key_map:
        return [key_map[text.upper()]]
    # 判断题列表选项：作答为「对/错」等文字，normalize 后一般已映射为 A/B；
    # 这里再兜底一次，防止旧数据或自定义选项文字没命中。
    for key in keys:
        label = texts.get(key, "").strip()
        if label and (text == label or label.startswith(text)):
            return [key]
    return []


def _answer_distribution(item: dict[str, Any], parsed: list[tuple[Any, dict[str, str], dict[str, Any]]],
                         key: str, correct_fn: Callable[..., bool],
                         pending_fn: Callable[[Any], bool]) -> tuple[dict[str, int], list[dict[str, Any]], list[dict[str, Any]]]:
    """返回 (option_stats, answer_clusters, wrong_answers)。"""
    options = item.get("options") or {}
    qtype = str(item.get("type") or "")
    answer = str(item.get("answer") or "")
    option_keys, option_texts = _option_meta(options)
    is_choice = qtype in _CHOICE_TYPES and bool(option_keys)
    option_stats = {str(k): 0 for k in option_keys}
    wrong_options = {str(k): 0 for k in option_keys}
    clusters: Counter[str] = Counter()
    wrong_clusters: Counter[str] = Counter()
    for _who, ans_map, graded in parsed:
        entry = (graded or {}).get(key)
        if pending_fn(entry):
            continue
        user_ans = str(ans_map.get(key, "") or "").strip()
        parts = _choice_parts(user_ans, qtype, options, option_keys, option_texts) if is_choice else []
        if parts:
            for part in parts:
                if part in option_stats:
                    option_stats[part] += 1
                else:
                    clusters[str(part)[:80]] += 1
        elif user_ans:
            clusters[user_ans[:80]] += 1
        if correct_fn(entry, user_ans, answer, qtype, options):
            continue
        if not user_ans:
            wrong_clusters["（未答）"] += 1
        elif is_choice and parts:
            for part in parts:
                if part in wrong_options:
                    wrong_options[part] += 1
                else:
                    wrong_clusters[str(part)[:80]] += 1
        else:
            wrong_clusters[user_ans[:80]] += 1
    wrong: list[dict[str, Any]] = [
        {"answer": k, "count": v} for k, v in wrong_options.items() if v > 0
    ]
    wrong.extend({"answer": k, "count": v} for k, v in wrong_clusters.items())
    wrong.sort(key=lambda x: -x["count"])
    answer_clusters = [{"answer": k, "count": v} for k, v in clusters.most_common(5)]
    return option_stats, answer_clusters, wrong[:5]


def _enrich(items: list[dict[str, Any]],
            parsed: list[tuple[Any, dict[str, str], dict[str, Any]]],
            correct_fn: Callable[..., bool], pending_fn: Callable[[Any], bool],
            total_score: float) -> list[dict[str, Any]]:
    total = float(total_score or 0)
    for item in items:
        key = str(item.get("question_key") or "")
        stats = item.setdefault("stats", {})
        option_stats, clusters, wrong = _answer_distribution(item, parsed, key, correct_fn, pending_fn)
        graded_n = int(stats.get("total_count") or 0)
        correct_n = int(stats.get("correct_count") or 0)
        wrong_n = max(graded_n - correct_n, 0)
        # 未答也是有效的错误类型：全班都没答的题不能被「集中度=0」漏掉；
        # 有明确错选项时仍优先按最高频错选项计算。
        nonblank = next((w for w in wrong if str(w.get("answer")) not in ("（未答）", "")), None)
        blank = next((w for w in wrong if str(w.get("answer")) in ("（未答）", "")), None)
        top = nonblank or blank
        concentration = round(top["count"] / wrong_n, 3) if (top and wrong_n) else 0.0
        score = _num(item.get("score"))
        score_share = score / total if total > 0 else 0.0
        error_rate = max(0.0, min(1.0, 1 - float(stats.get("correct_rate") or 0) / 100.0))
        value = round(error_rate * score_share * concentration, 4)
        stats.update({
            "wrong_count": wrong_n,
            "option_stats": option_stats,
            "answer_clusters": clusters,
            "wrong_answers": wrong,
            "concentration": concentration,
            "review_value": value,
        })
        item["review_value"] = value
    return items


# ── 考试 ──────────────────────────────────────────────────────────────────

def _load_exam(exam_id: int, class_scope: str) -> dict[str, Any]:
    exam = execute_query_one("SELECT * FROM exams WHERE id=?", (exam_id,))
    if not exam:
        raise ValueError("考试不存在")
    raw_questions = execute_query(
        """SELECT eq.score as question_score, qb.id as qid, qb.type, qb.question_text,
                  qb.options, qb.correct_answer, qb.explanation, qb.knowledge_points,
                  qb.difficulty, qb.svg_content, qb.has_svg, qb.media_files, qb.media_placeholders
           FROM exam_questions eq JOIN question_bank qb ON eq.question_id = qb.id
           WHERE eq.exam_id=? ORDER BY eq.sort_order""",
        (exam_id,),
    )
    questions = []
    for i, q in enumerate(raw_questions):
        questions.append({
            "question_key": str(q.get("qid")),
            "qid": str(q.get("qid") or ""),
            "index": i,
            "type": q.get("type") or "single",
            "text": q.get("question_text") or "",
            "options": _json_dict(q.get("options")),
            "answer": str(q.get("correct_answer") or ""),
            "explanation": str(q.get("explanation") or ""),
            "knowledge_points": str(q.get("knowledge_points") or ""),
            "difficulty": str(q.get("difficulty") or ""),
            "score": _num(q.get("question_score")),
            "svg_content": q.get("svg_content") or "",
            "has_svg": int(q.get("has_svg") or 0),
            "media_files": q.get("media_files") or "",
            "media_placeholders": q.get("media_placeholders") or "",
        })

    attempts = execute_query(
        """SELECT student_username, student_name, score, total_score, answers
           FROM exam_attempts WHERE exam_id=? AND status IN ('submitted','graded')""",
        (exam_id,),
    )
    stu_map = _student_map([a.get("student_username") for a in attempts])
    total_score = _num(exam.get("total_score")) or sum(q["score"] for q in questions)
    parsed: list[tuple[str, dict[str, str], dict[str, Any]]] = []
    entries: list[dict[str, Any]] = []
    for a in attempts:
        who = str(a.get("student_username") or "")
        info = stu_map.get(who) or {}
        if class_scope and not _same_scope(info.get("grade"), info.get("class_name"), class_scope):
            continue
        graded = exam_graded(a.get("answers"))
        ans_map = {
            str(k): (v.get("student_answer", "") if isinstance(v, dict) else str(v or ""))
            for k, v in (graded or {}).items()
        }
        parsed.append((who, ans_map, graded))
        pending = any(exam_pending(v) for v in (graded or {}).values())
        score = _num(a.get("score"))
        entries.append({
            "score": score,
            "rate": (round(score / total_score * 100, 1) if total_score > 0 and not pending else None),
            "pending": pending,
        })
    roster = _roster_for_class(_roster(
        exam.get("creator_username", ""), exam.get("target_scope", ""),
        exam.get("target_grade", ""), exam.get("target_class", ""),
        exam.get("target_users", ""),
    ), class_scope)
    mapped = [{
        "qid": q["qid"], "type": q["type"], "question_text": q["text"],
        "options": q["options"], "correct_answer": q["answer"],
        "question_score": q["score"], "knowledge_points": q["knowledge_points"],
        "difficulty": q["difficulty"],
    } for q in questions]
    base = exam_question_stats(mapped, parsed) if questions else []
    for item, b in zip(questions, base):
        item["stats"] = {
            "correct_count": b.get("correct_count", 0),
            "total_count": b.get("total_count", 0),
            "submitted_count": b.get("submitted_count", 0),
            "pending_count": b.get("pending_count", 0),
            "correct_rate": b.get("correct_rate", 0),
        }
    items = _enrich(questions, parsed, exam_correct, exam_pending, total_score)
    attempt_classes = {i.get("class_name") for i in stu_map.values() if i.get("class_name")}
    roster_classes = {_full_class(r.get("grade"), r.get("class_name") or r.get("class")) for r in roster if r.get("class_name") or r.get("class")}
    classes = sorted(attempt_classes or roster_classes)
    return {
        "source_type": "exam", "source_id": exam_id,
        "title": exam.get("title") or f"考试 #{exam_id}",
        "subject": exam.get("subject") or "",
        "grade": _picked_grade(exam.get("target_grade") or "", stu_map, roster),
        "class_scope": class_scope,
        "total_score": total_score,
        "pass_score": _num(exam.get("pass_score"), 60),
        "creator_username": exam.get("creator_username") or "",
        "source_status": exam.get("status") or "",
        "questions": items,
        "stats": _base_stats(entries, total_score, _num(exam.get("pass_score"), 60), len(roster), bool(class_scope)),
        "classes": [c for c in classes if c],
        "expected_count": len(roster),
    }


# ── 同步练习 ──────────────────────────────────────────────────────────────

def _load_practice(session_id: int, class_scope: str) -> dict[str, Any]:
    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise ValueError("练习不存在")
    raw_questions = execute_query(
        """SELECT psq.question_id, psq.score, qb.type, qb.question_text, qb.options,
                  qb.correct_answer, qb.explanation, qb.knowledge_points, qb.difficulty,
                  qb.svg_content, qb.has_svg, qb.media_files, qb.media_placeholders
           FROM practice_session_questions psq JOIN question_bank qb ON qb.id = psq.question_id
           WHERE psq.session_id=? ORDER BY psq.sort_order""",
        (session_id,),
    )
    questions = []
    for i, q in enumerate(raw_questions):
        questions.append({
            "question_key": str(q.get("question_id")),
            "qid": str(q.get("question_id") or ""),
            "index": i,
            "type": q.get("type") or "single",
            "text": q.get("question_text") or "",
            "options": _json_dict(q.get("options")),
            "answer": str(q.get("correct_answer") or ""),
            "explanation": str(q.get("explanation") or ""),
            "knowledge_points": str(q.get("knowledge_points") or ""),
            "difficulty": str(q.get("difficulty") or ""),
            "score": _num(q.get("score")),
            "svg_content": q.get("svg_content") or "",
            "has_svg": int(q.get("has_svg") or 0),
            "media_files": q.get("media_files") or "",
            "media_placeholders": q.get("media_placeholders") or "",
        })
    attempts = execute_query("SELECT * FROM practice_attempts WHERE session_id=?", (session_id,))
    stu_map = _student_map([a.get("student_username") for a in attempts])
    total_score = _num(sess.get("total_score")) or sum(q["score"] for q in questions)
    parsed: list[tuple[str, dict[str, str], dict[str, Any]]] = []
    entries: list[dict[str, Any]] = []
    for a in attempts:
        who = str(a.get("student_username") or "")
        info = stu_map.get(who) or {}
        if class_scope and not _same_scope(info.get("grade"), info.get("class_name"), class_scope):
            continue
        graded = exam_graded(a.get("answers"))
        ans_map = {
            str(k): (v.get("student_answer", "") if isinstance(v, dict) else str(v or ""))
            for k, v in (graded or {}).items()
        }
        parsed.append((who, ans_map, graded))
        pending = any(exam_pending(v) for v in (graded or {}).values())
        score = _num(a.get("score"))
        entries.append({
            "score": score,
            "rate": (round(score / total_score * 100, 1) if total_score > 0 and not pending else None),
            "pending": pending,
        })
    target_students = _json_list(sess.get("target_students")) if isinstance(sess.get("target_students"), str) else (sess.get("target_students") or [])
    roster = _roster_for_class(_roster(
        sess.get("creator_username", ""), sess.get("target_scope", ""),
        sess.get("target_grade", ""), sess.get("target_class", ""),
        sess.get("target_users", ""), target_students if isinstance(target_students, list) else [],
    ), class_scope)
    mapped = [{
        "qid": q["qid"], "type": q["type"], "question_text": q["text"],
        "options": q["options"], "correct_answer": q["answer"],
        "question_score": q["score"], "knowledge_points": q["knowledge_points"],
        "difficulty": q["difficulty"],
    } for q in questions]
    base = exam_question_stats(mapped, parsed) if questions else []
    for item, b in zip(questions, base):
        item["stats"] = {
            "correct_count": b.get("correct_count", 0),
            "total_count": b.get("total_count", 0),
            "submitted_count": b.get("submitted_count", 0),
            "pending_count": b.get("pending_count", 0),
            "correct_rate": b.get("correct_rate", 0),
        }
    items = _enrich(questions, parsed, exam_correct, exam_pending, total_score)
    attempt_classes = {i.get("class_name") for i in stu_map.values() if i.get("class_name")}
    roster_classes = {_full_class(r.get("grade"), r.get("class_name") or r.get("class")) for r in roster if r.get("class_name") or r.get("class")}
    classes = sorted(attempt_classes or roster_classes)
    return {
        "source_type": "practice", "source_id": session_id,
        "title": sess.get("title") or f"练习 #{session_id}",
        "subject": sess.get("subject") or "",
        "grade": _picked_grade(sess.get("target_grade") or "", stu_map, roster),
        "class_scope": class_scope,
        "total_score": total_score,
        "pass_score": 60.0,
        "creator_username": sess.get("creator_username") or "",
        "source_status": sess.get("status") or "",
        "source": sess.get("source") or "",
        "questions": items,
        "stats": _base_stats(entries, total_score, 60.0, len(roster), bool(class_scope)),
        "classes": [c for c in classes if c],
        "expected_count": len(roster),
    }


# ── 随堂测验 ──────────────────────────────────────────────────────────────

def _load_quiz(quiz_id: int, class_scope: str) -> dict[str, Any]:
    quiz_row = main_query_one("SELECT * FROM interaction_quizzes WHERE id=?", (quiz_id,))
    if not quiz_row:
        raise ValueError("测验不存在")
    questions = quiz_questions(quiz_row)
    answers = user_query_dict(
        """SELECT student_username, answers, score, graded
           FROM interaction_quiz_answers WHERE quiz_id=?""",
        (quiz_id,),
    )
    stu_map = _student_map([a.get("student_username") for a in answers])
    raw_total = quiz_total(questions)
    total_score = 100.0 if raw_total > 0 else 0.0
    parsed: list[tuple[Any, dict[int, str], dict[str, Any]]] = []
    parsed_enrich: list[tuple[Any, dict[str, str], dict[str, Any]]] = []
    entries: list[dict[str, Any]] = []
    for a in answers:
        who = str(a.get("student_username") or "")
        info = stu_map.get(who) or {}
        if class_scope and not _same_scope(info.get("grade"), info.get("class_name"), class_scope):
            continue
        gm = quiz_graded(a.get("graded"))
        ans_int = answer_index_map(a.get("answers"))
        parsed.append((a, ans_int, gm))
        parsed_enrich.append((a, {str(k): v for k, v in ans_int.items()}, gm))
        pending = any(quiz_pending(v) for v in gm.values())
        raw_score = _num(a.get("score"))
        rate = (round(max(0.0, min(raw_score / raw_total, 1.0)) * 100, 1)
                if raw_total > 0 and not pending else None)
        cent_score = (round(max(0.0, min(raw_score / raw_total, 1.0)) * 100, 1)
                      if raw_total > 0 else raw_score)
        entries.append({"score": cent_score, "rate": rate, "pending": pending})
    roster = _roster_for_class(_roster(
        quiz_row.get("creator_username", ""), quiz_row.get("target_scope", ""),
        quiz_row.get("target_grade", ""), quiz_row.get("target_class", ""),
        quiz_row.get("target_users", ""),
    ), class_scope)
    base = quiz_question_stats(questions, parsed) if questions else []
    items = []
    for i, q in enumerate(questions):
        b = base[i] if i < len(base) else {}
        items.append({
            "question_key": str(i),
            "qid": str(q.get("id") or ""),
            "index": i,
            "type": q.get("type") or "single",
            "text": q.get("question") or q.get("question_text") or "",
            "options": q.get("options") or [],
            "answer": str(q.get("answer") or ""),
            "explanation": str(q.get("explanation") or ""),
            "knowledge_points": str(q.get("knowledge_points") or ""),
            "difficulty": str(q.get("difficulty") or ""),
            "score": _num(q.get("score"), 1),
            "svg_content": q.get("svg_content") or q.get("svg_code") or "",
            "has_svg": int(q.get("has_svg") or 0),
            "media_files": q.get("media_files") or "",
            "media_placeholders": q.get("media_placeholders") or [],
            "stats": {
                "correct_count": b.get("correct_count", 0),
                "total_count": b.get("total_count", 0),
                "submitted_count": b.get("submitted_count", len(parsed)),
                "pending_count": b.get("pending_count", 0),
                "correct_rate": b.get("correct_rate", 0),
                "wrong_options": b.get("wrong_options", []),
            },
        })
    items = _enrich(items, parsed_enrich, quiz_correct, quiz_pending, total_score or 100.0)
    attempt_classes = {i.get("class_name") for i in stu_map.values() if i.get("class_name")}
    roster_classes = {_full_class(r.get("grade"), r.get("class_name") or r.get("class")) for r in roster if r.get("class_name") or r.get("class")}
    classes = sorted(attempt_classes or roster_classes)
    return {
        "source_type": "quiz", "source_id": quiz_id,
        "title": quiz_row.get("title") or f"测验 #{quiz_id}",
        "subject": quiz_row.get("subject") or "",
        "grade": _picked_grade(quiz_row.get("target_grade") or "", stu_map, roster),
        "class_scope": class_scope,
        "total_score": total_score,
        "pass_score": 60.0,
        "creator_username": quiz_row.get("creator_username") or "",
        "source_status": quiz_row.get("status") or "",
        "questions": items,
        "stats": _base_stats(entries, total_score, 60.0, len(roster), bool(class_scope)),
        "classes": [c for c in classes if c],
        "expected_count": len(roster),
    }


def load_review_paper(source_type: str, source_id: int, class_scope: str = "") -> dict[str, Any]:
    source_type = (source_type or "").strip().lower()
    if source_type == "exam":
        paper = _load_exam(int(source_id), class_scope.strip())
    elif source_type == "practice":
        paper = _load_practice(int(source_id), class_scope.strip())
    elif source_type == "quiz":
        paper = _load_quiz(int(source_id), class_scope.strip())
    else:
        raise ValueError("source_type 仅支持 exam / practice / quiz")
    paper["source_label"] = SOURCE_LABELS.get(source_type, source_type)
    paper["weak_points"] = _weak_points(paper.get("questions") or [])
    return paper


def _weak_points(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for item in items:
        stats = item.get("stats") or {}
        if not stats.get("total_count"):
            continue
        names = [s.strip() for s in re.split(r"[,，、;；]", str(item.get("knowledge_points") or "")) if s.strip()]
        for name in names:
            b = buckets.setdefault(name, {"name": name, "loss": 0.0, "question_keys": []})
            b["loss"] += max(0.0, 1 - float(stats.get("correct_rate") or 0) / 100.0) * _num(item.get("score"))
            b["question_keys"].append(str(item.get("question_key")))
    out = sorted(buckets.values(), key=lambda x: -x["loss"])[:6]
    for b in out:
        b["loss"] = round(b["loss"], 1)
    return out


def select_review_questions(paper: dict[str, Any], count: int = 3, kp_cap: int = 2) -> list[str]:
    """按“错误率 × 分值占比 × 错误集中度”挑题；同知识点最多 kp_cap 题。"""
    candidates = []
    for item in paper.get("questions") or []:
        stats = item.get("stats") or {}
        if not stats.get("total_count") or int(stats.get("pending_count") or 0) > 0:
            continue
        if float(stats.get("review_value") or 0) <= 0:
            continue
        candidates.append(item)
    candidates.sort(key=lambda x: (-float((x.get("stats") or {}).get("review_value") or 0),
                                   int(x.get("index") or 0)))
    selected: list[str] = []
    kp_count: Counter[str] = Counter()
    for item in candidates:
        names = [s.strip() for s in re.split(r"[,，、;；]", str(item.get("knowledge_points") or "")) if s.strip()]
        kp = names[0] if names else "__none__"
        if kp != "__none__" and kp_count[kp] >= kp_cap:
            continue
        selected.append(str(item.get("question_key")))
        kp_count[kp] += 1
        if len(selected) >= max(1, int(count or 3)):
            break
    return selected


def build_review_items(paper: dict[str, Any], selected: list[str]) -> list[dict[str, Any]]:
    chosen = set(str(k) for k in (selected or []))
    out: list[dict[str, Any]] = []
    for item in paper.get("questions") or []:
        key = str(item.get("question_key"))
        out.append({
            "question_key": key,
            "sort_order": int(item.get("index") or 0),
            "included": key in chosen,
            "must_teach": False,
            "snapshot": {
                "qid": item.get("qid", ""),
                "index": item.get("index", 0),
                "type": item.get("type", "single"),
                "text": item.get("text", ""),
                "options": item.get("options") or {},
                "answer": item.get("answer", ""),
                "explanation": item.get("explanation", ""),
                "knowledge_points": item.get("knowledge_points", ""),
                "difficulty": item.get("difficulty", ""),
                "score": item.get("score", 0),
                "svg_content": item.get("svg_content", ""),
                "has_svg": item.get("has_svg", 0),
                "media_files": item.get("media_files", ""),
                "media_placeholders": item.get("media_placeholders", []),
            },
            "stats": item.get("stats") or {},
            "ai": {},
            "teacher_note": "",
            "taught_at": "",
            "taught_seconds": 0,
        })
    return out

