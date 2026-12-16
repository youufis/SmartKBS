"""
知识闯关 API 路由
学生端：AI 即时出题的百科答题挑战
教师端：闯关记录查看 + 闯关题库管理
"""
import asyncio
import hashlib
import json
import random
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Request, Query, UploadFile, File
from pydantic import BaseModel

from backend.api.dependencies import get_current_user
from backend.database import execute_query, execute_query_dict, execute_insert_update, execute_query_one
from backend.permission_service import get_teacher_classes, get_teacher_grades, check_teacher_access_to_student
from backend.api.chat_router import get_api_keys
from backend.api.ai_service import call_ai_sync_direct
from backend.api.config_router import get_config_value
from backend.prompts.quest import (
    QUEST_GENERATE_PROMPT,
    PHONE_FRIEND_PROMPT,
    AUDIENCE_VOTE_PROMPT,
)
from backend.prompts.chat import (IMAGE_GEN_PROMPT_TEMPLATE,
                                       SVG_GENERATE_SPEC_PROMPT)
from backend.question_media import (
    SOURCE_QUEST,
    attach_media,
    cleanup_quest_media,
    delete_media_file,
    dump_json,
    ensure_media_dir,
    media_summary,
    normalize_media_files,
    resolve_media_path,
    url_for,
    versioned_url,
)
from backend.svg_safety import extract_svg
from backend.logger import logger
from backend.image_orientation import normalize_image_bytes, rotate_image_file
from backend.reward_engine import award_participation, award_grade, update_student_total
from backend.title_system import check_and_unlock_badges

router = APIRouter()

# 后台补题任务引用（防止 asyncio.create_task 裸协程被 GC 中途回收）
_bg_tasks: set[asyncio.Task] = set()


def _schedule_bg(coro) -> asyncio.Task:
    """调度后台任务并持有引用，完成后自动释放"""
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return task


# ── 常量 ──
DEFAULT_MAX_QUESTIONS = 15

#: 每题限时（秒）：计时真值改由服务端维护（旧版只在浏览器里倒数，刷新即续命）
DEFAULT_TIME_LIMIT = 30
LIFELINE_TYPES = {"remove_one", "phone_friend", "audience_vote"}

# 各题号基础分
SCORE_TABLE = {
    1: 10, 2: 15, 3: 15,
    4: 20, 5: 20, 6: 20,
    7: 25, 8: 25, 9: 25,
    10: 30, 11: 30, 12: 30,
    13: 50, 14: 50, 15: 50,
}

# 锦囊折减系数
LIFELINE_DISCOUNT = {
    "remove_one": 0.85,
    "phone_friend": 0.70,
    "audience_vote": 0.70,
}

DEFAULT_LIVES = 3  # 三命制默认生命数（系统配置 QUEST_LIVES 可覆盖）


def _cfg_int(key: str, default: int) -> int:
    """读整型系统配置，非法/缺失回退默认值"""
    from backend.api.config_router import get_config_value
    try:
        v = int(get_config_value(key, default))
        return v if v > 0 else default
    except Exception:
        return default


def _time_limit() -> int:
    """每题限时（秒）：对战页经 /quest/config 消费同一真值（M2/E8）"""
    return _cfg_int("QUEST_TIME_LIMIT", DEFAULT_TIME_LIMIT)


def _max_questions() -> int:
    """每局总题数"""
    return _cfg_int("QUEST_MAX_QUESTIONS", DEFAULT_MAX_QUESTIONS)


def _lives() -> int:
    """每局生命数"""
    return _cfg_int("QUEST_LIVES", DEFAULT_LIVES)


# 里程碑徽章配置（按累计成功闯关次数）
MILESTONE_BADGES = [
    {"id": "quest_first", "name": "初出茅庐", "emoji": "🥉", "min_count": 1},
    {"id": "quest_novice", "name": "闯关新秀", "emoji": "🥈", "min_count": 5},
    {"id": "quest_expert", "name": "闯关达人", "emoji": "🥇", "min_count": 10},
    {"id": "quest_master", "name": "闯关大师", "emoji": "💎", "min_count": 20},
    {"id": "quest_legend", "name": "闯关传奇", "emoji": "👑", "min_count": 50},
]

# ── 辅助函数 ──

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _calc_question_score(question_index: int, lifelines: list[str]) -> int:
    """计算单题得分（含锦囊折减）"""
    base = SCORE_TABLE.get(question_index, 10)
    discount = 1.0
    for lf in lifelines:
        discount *= LIFELINE_DISCOUNT.get(lf, 1.0)
    return max(1, round(base * discount))


def _lenient_json_loads(text: str) -> dict[str, Any]:
    """宽容解析模型 JSON：把 LaTeX 单反斜杠非法转义（$\frac{1}{2}$ 等）修复为双反斜杠"""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        _bs = chr(92)
        _pat = _bs + _bs + '(?![' + _bs + _bs + '"/bfnru])'
        try:
            return json.loads(re.sub(_pat, lambda m: _bs + _bs, text))
        except json.JSONDecodeError:
            # 最后兜底：统一容错层；仍失败则抛原始异常走既有错误路径
            from backend import ai_json
            parsed = ai_json.try_parse(text)
            if isinstance(parsed, dict):
                return parsed
            raise

def _call_ai_generate_question(api_key: str, used_categories: list[str],
                                 question_index: int) -> dict[str, Any]:
    """调用 AI 生成一道题目，支持公式($...$)和SVG配图(svg_content)"""
    used_cats_str = json.dumps(used_categories, ensure_ascii=False)
    prompt = QUEST_GENERATE_PROMPT.format(
        used_categories=used_cats_str,
        question_index=question_index,
    )
    # 注意：不注入技能 — 技能的结构化输出指令与 JSON 格式要求冲突
    try:
        from backend.api.ai_service import _ai_thread_pool, call_ai_sync_direct
        # 直连大模型并关闭思考链：出题只要严格 JSON，无需推理链。
        # （实测思考链会把单次调用拖到 20-30s，3 题串行直接打爆前端 30s 超时）
        # 在共享线程池中运行同步调用，避免阻塞事件循环
        future = _ai_thread_pool.submit(call_ai_sync_direct, prompt, api_key, False, json_mode=True)
        text = future.result(timeout=45)
        # 清理可能的 markdown 代码块
        text = text.strip()
        if text.startswith("```"):
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                text = text[start:end + 1]
        result = _lenient_json_loads(text)
        for key in ("category", "question", "options", "answer", "explanation"):
            if key not in result:
                raise ValueError(f"AI 返回缺少字段: {key}")
        result.setdefault("svg_content", "")
        result.setdefault("has_svg", 1 if result.get("svg_content") else 0)
        result.setdefault("media_files", "")
        result.setdefault("media_placeholders", "")
        # 与题库出题同一条闸（backend.question_media.resolve_svg）：安全清洗之外，
        # 还要公式自动排版 + 几何体检 + 泄答案检查。以前这里只 sanitize，于是
        # "同一张错图在题库被拦、在闯关照样入库" —— 两条出题链两套标准。
        #
        # 判据必须是"有 svg_code **或** 有 figure_spec"：spec-first 的响应里
        # svg_content 就是空的，只判 svg 会让整道闸被跳过、spec 永远不会被渲染
        # （2026-11-25 口径自查实测到的真 bug：模型给了 figure_spec，结果 0 字节）。
        svg = result.get("svg_content") or ""
        spec = result.get("figure_spec")
        if svg or spec:
            from backend.question_media import resolve_svg

            _notes: list[str] = []
            result["svg_content"] = resolve_svg({
                "svg_code": svg,
                "figure_spec": spec,
                "question": result.get("question") or "",
                "options": _loads_options(result.get("options")),
                "answer": result.get("answer") or "",
            }, notes=_notes)
            for _n in _notes:
                logger.info("闯关出题配图处理: %s", _n)
        result["has_svg"] = 1 if result.get("svg_content") else 0
        return result
    except Exception as e:
        logger.error(f"AI 出题失败: {e}，尝试从题库取备用题")
        bank_q = _get_question_from_bank([])
        if bank_q:
            return bank_q
        return {
            "category": "综合",
            "question": "以下哪项不是中国的四大发明？",
            "options": {"A": "造纸术", "B": "火药", "C": "电灯", "D": "印刷术"},
            "answer": "C",
            "explanation": "中国的四大发明是造纸术、火药、印刷术和指南针。电灯是爱迪生发明的。",
            "svg_content": "", "has_svg": 0, "media_files": "", "media_placeholders": "",
        }


def _save_question_to_bank(question_data: dict[str, Any]):
    """将 AI 生成的题目持久化到题库表（按 question_text 去重）"""
    if not question_data.get("question"):
        return
    try:
        # 统一查重(B): 规范化题干比对(旧口径为精确等值, 空格/标点变体会漏网)
        from backend.question_select import find_duplicate_question
        _rows = execute_query("SELECT id, question_text FROM quest_question_bank") or []
        _pairs = [((r["id"] if isinstance(r, dict) else r[0]),
                   (r["question_text"] if isinstance(r, dict) else r[1])) for r in _rows]
        if find_duplicate_question(_pairs, question_data["question"]) is not None:
            return  # 已存在，跳过
        execute_insert_update(
            """INSERT INTO quest_question_bank
               (category, question_text, options, correct_answer, explanation, used_count, created_at,
                svg_content, has_svg, media_files, media_placeholders)
               VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)""",
            (
                question_data.get("category", "综合"),
                question_data["question"],
                json.dumps(question_data["options"], ensure_ascii=False),
                question_data["answer"],
                question_data.get("explanation", ""),
                _now(),
                question_data.get("svg_content", ""),
                question_data.get("has_svg", 0),
                question_data.get("media_files", ""),
                question_data.get("media_placeholders", ""),
            ),
        )
    except Exception as e:
        logger.warning(f"保存题目到题库失败: {e}")


def _get_question_from_bank(used_categories: list[str]) -> dict[str, Any] | None:
    """从题库中随机选取一道适合的题目（未使用过的类别优先）"""
    # 找可用类别（不在 used_categories 中）
    available_cats = execute_query(
        """SELECT category, COUNT(*) as cnt FROM quest_question_bank
           GROUP BY category ORDER BY cnt DESC"""
    )
    if not available_cats:
        return None

    # 优先选没用过的类别
    chosen_cat = None
    for row in available_cats:
        cat = row[0] if isinstance(row, (list, tuple)) else row["category"]
        if cat not in used_categories:
            chosen_cat = cat
            break

    if not chosen_cat:
        # 所有类别都用过了，随便选一个使用次数最少的
        chosen_cat = available_cats[0][0] if isinstance(available_cats[0], (list, tuple)) else available_cats[0]["category"]

    # 从该类别中按 used_count 升序取一道题（优先使用次数少的）
    rows = execute_query(
        """SELECT id, category, question_text, options, correct_answer, explanation,
                   svg_content, has_svg, media_files, media_placeholders
           FROM quest_question_bank
           WHERE category=?
           ORDER BY used_count ASC, RANDOM()
           LIMIT 1""",
        (chosen_cat,),
    )
    if not rows:
        return None

    r = rows[0]
    result = {
        "category": r[1] if isinstance(r, (list, tuple)) else r["category"],
        "question": r[2] if isinstance(r, (list, tuple)) else r["question_text"],
        "options": json.loads(r[3] if isinstance(r, (list, tuple)) else r["options"]),
        "answer": r[4] if isinstance(r, (list, tuple)) else r["correct_answer"],
        "explanation": r[5] if isinstance(r, (list, tuple)) else r["explanation"],
        "svg_content": r[6] if isinstance(r, (list, tuple)) else r.get("svg_content", ""),
        "has_svg": r[7] if isinstance(r, (list, tuple)) else r.get("has_svg", 0),
        "media_files": r[8] if isinstance(r, (list, tuple)) else r.get("media_files", ""),
        "media_placeholders": r[9] if isinstance(r, (list, tuple)) else r.get("media_placeholders", ""),
    }

    # 更新使用次数
    qid = r[0] if isinstance(r, (list, tuple)) else r["id"]
    execute_insert_update(
        "UPDATE quest_question_bank SET used_count = used_count + 1 WHERE id=?",
        (qid,),
    )
    return result


BATCH_SIZE = 3  # 预生成缓存量（开局 + 答题中补货）


async def _generate_question_async(api_key: str, used_categories: list[str],
                                    question_index: int, use_bank: int = 0) -> dict[str, Any]:
    """异步生成一道题（AI 调用放到线程池避免阻塞）"""
    return await asyncio.to_thread(
        _generate_question, api_key, used_categories, question_index, use_bank
    )


async def _batch_generate(api_key: str, count: int,
                           used_categories: list[str],
                           start_index: int, use_bank: int = 0) -> list[dict[str, Any]]:
    """批量生成 count 道题（逐个生成，确保领域随机分布）"""
    questions = []
    for i in range(count):
        idx = start_index + i
        q = await _generate_question_async(api_key, list(used_categories), idx, use_bank)
        if isinstance(q, Exception):
            logger.error(f"批量生成中某题失败: {q}")
            continue
        # 将新领域加入已用列表，确保后续题目选择不同领域
        cat = q.get("category", "综合")
        if cat not in used_categories:
            used_categories.append(cat)
        questions.append(q)
    return questions


async def _async_refill_buffer(quest_id: int, api_key: str,
                                used_categories: list[str],
                                start_index: int, use_bank: int = 0):
    """后台异步补充题目缓存（答对后触发，不阻塞用户）"""
    try:
        count = min(BATCH_SIZE, _max_questions() - start_index + 1)
        if count <= 0:
            return
        questions = await _batch_generate(api_key, count, used_categories, start_index, use_bank)
        for i, q_data in enumerate(questions):
            cat = q_data.get("category", "综合")
            options_json = json.dumps(q_data["options"], ensure_ascii=False)
            try:
                execute_insert_update(
                    """INSERT OR IGNORE INTO quest_question_records
                       (quest_id, sort_order, category, question_text, options, correct_answer,
                        student_answer, is_correct, lifeline_used, time_spent, score, explanation,
                        svg_content, has_svg, media_files, media_placeholders)
                       VALUES (?, ?, ?, ?, ?, ?, '', -1, '', 0, 0, ?, ?, ?, ?, ?)""",
                    (quest_id, start_index + i, cat, q_data["question"],
                     options_json, q_data["answer"], q_data.get("explanation", ""),
                     q_data.get("svg_content", ""), q_data.get("has_svg", 0),
                     q_data.get("media_files", ""), q_data.get("media_placeholders", "")),
                )
            except Exception:
                pass  # 已存在则跳过
    except Exception as e:
        logger.error(f"后台补题失败 (quest={quest_id}): {e}")


def _generate_question(api_key: str, used_categories: list[str],
                        question_index: int, use_bank: int = 0) -> dict[str, Any]:
    """生成一道题：优先从题库取（use_bank=1 且题库有足够题），否则 AI 生成"""
    if use_bank:
        bank_q = _get_question_from_bank(used_categories)
        if bank_q:
            return bank_q

    # AI 生成并保存到题库
    q = _call_ai_generate_question(api_key, used_categories, question_index)
    _save_question_to_bank(q)
    return q


def _call_ai_phone_friend(api_key: str, question: str, options: dict[str, Any]) -> str:
    """调用 AI 模拟电话朋友提示"""
    opts = options
    prompt = PHONE_FRIEND_PROMPT.format(
        question=question,
        option_a=opts.get("A", ""),
        option_b=opts.get("B", ""),
        option_c=opts.get("C", ""),
        option_d=opts.get("D", ""),
    )
    # 注意：不注入技能 — 技能段与「30-50字纯文本、无格式标记」要求冲突；json_mode 一并改回文本模式
    try:
        from backend.api.ai_service import _ai_thread_pool, call_ai_sync_direct
        future = _ai_thread_pool.submit(call_ai_sync_direct, prompt, api_key, False)
        text = future.result(timeout=30)
        return text.strip().strip('"').strip("'")
    except Exception as e:
        logger.error(f"电话朋友 AI 调用失败: {e}")
        return "朋友说：这个题有点难，我也不敢确定，你相信自己的直觉吧！"


def _call_ai_audience_vote(api_key: str, question: str, options: dict[str, Any]) -> dict[str, Any]:
    """调用 AI 模拟现场观众投票"""
    prompt = AUDIENCE_VOTE_PROMPT.format(
        question=question,
        option_a=options.get("A", ""),
        option_b=options.get("B", ""),
        option_c=options.get("C", ""),
        option_d=options.get("D", ""),
    )
    # 注意：不注入技能 — 技能的结构化输出指令与 JSON 格式要求冲突
    try:
        from backend.api.ai_service import _ai_thread_pool, call_ai_sync_direct
        future = _ai_thread_pool.submit(call_ai_sync_direct, prompt, api_key, False, json_mode=True)
        text = future.result(timeout=30)
        text = text.strip()
        if text.startswith("```"):
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                text = text[start:end + 1]
        result = _lenient_json_loads(text)
        votes = result.get("votes", {})
        # 确保四个选项都有值且总和为 100
        for k in ("A", "B", "C", "D"):
            if k not in votes:
                votes[k] = 0
        total = sum(votes.values())
        if total != 100 and total > 0:
            # 按比例缩放
            for k in votes:
                votes[k] = round(votes[k] / total * 100)
        return votes
    except Exception as e:
        logger.error(f"观众投票 AI 调用失败: {e}")
        return {"A": 25, "B": 25, "C": 25, "D": 25}


def _get_or_init_badge_count(student_username: str) -> int:
    """获取或初始化学生闯关徽章计数"""
    row = execute_query_one(
        "SELECT total_success_count FROM quest_badge_counts WHERE student_username=?",
        (student_username,),
    )
    if row:
        return row["total_success_count"]
    execute_insert_update(
        "INSERT OR IGNORE INTO quest_badge_counts (student_username, total_success_count, updated_at) VALUES (?, 0, ?)",
        (student_username, _now()),
    )
    return 0


def _increment_badge_count(student_username: str) -> int:
    """增加一次成功闯关计数，返回新计数"""
    _get_or_init_badge_count(student_username)
    execute_insert_update(
        "UPDATE quest_badge_counts SET total_success_count = total_success_count + 1, updated_at=? WHERE student_username=?",
        (_now(), student_username),
    )
    row = execute_query_one(
        "SELECT total_success_count FROM quest_badge_counts WHERE student_username=?",
        (student_username,),
    )
    return row["total_success_count"] if row else 1


def _check_milestone_badges(student_username: str, total_count: int) -> list[dict[str, Any]]:
    """检测里程碑徽章是否解锁"""
    newly = []
    for badge in MILESTONE_BADGES:
        if total_count >= badge["min_count"]:
            # 检查是否已解锁
            existing = execute_query(
                "SELECT id FROM student_badges WHERE student_username=? AND badge_id=?",
                (student_username, badge["id"]),
            )
            if not existing:
                now = _now()
                execute_insert_update(
                    "INSERT INTO student_badges (student_username, badge_id, badge_name, unlocked_at) VALUES (?, ?, ?, ?)",
                    (student_username, badge["id"], badge["name"], now),
                )
                # 写入升级历史
                execute_insert_update(
                    """INSERT INTO title_upgrade_history
                       (student_username, old_title, new_title, title_type, created_at)
                       VALUES (?, '', ?, 'badge', ?)""",
                    (student_username, badge["name"], now),
                )
                # 创建通知
                try:
                    execute_insert_update(
                        """INSERT INTO notifications
                           (recipient_username, type, title, content, is_read, created_at)
                           VALUES (?, 'badge_unlock', ?, ?, 0, ?)""",
                        (student_username,
                         f"🏅 解锁徽章：{badge['emoji']} {badge['name']}",
                         f"恭喜达成 {badge['min_count']} 次闯关成功，获得 {badge['emoji']} {badge['name']} 徽章！",
                         now),
                    )
                except Exception:
                    pass
                newly.append(badge)
    return newly


def _check_honor_badges(student_username: str, correct_count: int) -> list[dict[str, Any]]:
    """检测荣誉徽章（一次性，额外条件）"""
    newly = []
    honor_checks = [
        {"id": "quest_all_15", "name": "一站到底", "condition": correct_count >= 15},
        {"id": "quest_10_plus", "name": "十连斩", "condition": correct_count >= 10},
    ]
    for badge in honor_checks:
        if badge["condition"]:
            existing = execute_query(
                "SELECT id FROM student_badges WHERE student_username=? AND badge_id=?",
                (student_username, badge["id"]),
            )
            if not existing:
                now = _now()
                execute_insert_update(
                    "INSERT INTO student_badges (student_username, badge_id, badge_name, unlocked_at) VALUES (?, ?, ?, ?)",
                    (student_username, badge["id"], badge["name"], now),
                )
                execute_insert_update(
                    """INSERT INTO title_upgrade_history
                       (student_username, old_title, new_title, title_type, created_at)
                       VALUES (?, '', ?, 'badge', ?)""",
                    (student_username, badge["name"], now),
                )
                try:
                    execute_insert_update(
                        """INSERT INTO notifications
                           (recipient_username, type, title, content, is_read, created_at)
                           VALUES (?, 'badge_unlock', ?, ?, 0, ?)""",
                        (student_username,
                         f"🏅 解锁荣誉徽章：{badge['name']}",
                         f"单轮答对 {correct_count} 题，获得 {badge['name']} 荣誉徽章！",
                         now),
                    )
                except Exception:
                    pass
                newly.append(badge)
    return newly


class QuestBulkDeleteRequest(BaseModel):
    ids: list[int]


# ════════════════════════════════════════════
# API 端点
# ════════════════════════════════════════════

@router.post("/quest/start", summary="开始新闯关")
async def start_quest(request: Request):
    """开始一轮新的闯关——可选 use_bank 从题库出题"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role != 2:
        raise HTTPException(status_code=403, detail="仅学生可参与闯关")

    # 从系统配置读取出题模式（不由学生控制，始终遵循开关）
    from backend.api.config_router import get_config_value
    use_bank = 1 if get_config_value("QUEST_USE_BANK", False) else 0

    # B3：先清掉本人超时未结算的僵尸局，再检查"未完成"（避免被旧局顶掉新状态）
    sweep_stale_quests(username)

    # 检查是否有未完成的闯关
    existing = execute_query_one(
        "SELECT id FROM quest_records WHERE student_username=? AND completed=0",
        (username,),
    )
    if existing:
        # B4：开新局顶掉旧局＝"放弃"（-2），不再与"答错失败"（-1）混用同一状态
        execute_insert_update(
            "UPDATE quest_records SET completed=-2, completed_at=? WHERE id=?",
            (_now(), existing["id"]),
        )

    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置")

    now = _now()

    # 创建闯关记录（execute_insert_update 返回自增 ID）
    quest_id = execute_insert_update(
        """INSERT INTO quest_records
           (student_username, total_questions, answered_count, correct_count, score,
            wrong_question_index, lifelines_used, current_question_index, used_categories,
            completed, created_at, completed_at, use_bank, lives_left)
           VALUES (?, ?, 0, 0, 0, 0, '[]', 0, '[]', 0, ?, NULL, ?, ?)""",
        (username, _max_questions(), now, use_bank, _lives()),
    )

    # 只同步生成第 1 题即返回。旧实现要在一个请求里串行生成 3 题，
    # AI 稍慢就超过前端 30s axios 超时 —— 学生盯着“AI 出题中”久等后报
    # “提交答案失败”，且从未进入答题页。其余缓冲题交给后台任务补货，
    # 答对推进时命中缓冲零等待。
    first = await _generate_question_async(api_key, [], 1, use_bank)
    if not first or not first.get("question"):
        raise HTTPException(status_code=500, detail="出题失败，请重试")

    questions_batch = [first]
    used_cats = []
    for i, q_data in enumerate(questions_batch):
        cat = q_data.get("category", "综合")
        used_cats.append(cat)
        options_json = json.dumps(q_data["options"], ensure_ascii=False)
        execute_insert_update(
            """INSERT INTO quest_question_records
               (quest_id, sort_order, category, question_text, options, correct_answer,
                student_answer, is_correct, lifeline_used, time_spent, score, explanation,
                svg_content, has_svg, media_files, media_placeholders, served_at)
               VALUES (?, ?, ?, ?, ?, ?, '', -1, '', 0, 0, ?, ?, ?, ?, ?, ?)""",
            (quest_id, i + 1, cat, q_data["question"], options_json,
             q_data["answer"], q_data.get("explanation", ""),
             q_data.get("svg_content", ""), q_data.get("has_svg", 0),
             q_data.get("media_files", ""), q_data.get("media_placeholders", ""),
             time.time()),
        )

    execute_insert_update(
        "UPDATE quest_records SET used_categories=?, current_question_index=1 WHERE id=?",
        (json.dumps(used_cats, ensure_ascii=False), quest_id),
    )

    # 后台补齐第 2..BATCH_SIZE+1 题（INSERT OR IGNORE 幂等，与答题推进互不冲突）
    _schedule_bg(_async_refill_buffer(
        quest_id, api_key, list(used_cats), 2, use_bank
    ))

    return {
        "quest_id": quest_id,
        "use_bank": bool(use_bank),
        "question": {
            "sort_order": 1,
            "category": first.get("category", "综合"),
            "question_text": first["question"],
            "options": first["options"],
            "remaining": _time_limit(),
            "svg_content": first.get("svg_content", ""),
            "has_svg": first.get("has_svg", 0),
            "media_files": first.get("media_files", ""),
            "media_placeholders": first.get("media_placeholders", ""),
        },
        "quest_info": {
            "answered_count": 0,
            "correct_count": 0,
            "score": 0,
            "current_question_index": 1,
            "total_questions": _max_questions(),
            "lifelines_used": [],
            "completed": 0,
            "lives_left": _lives(),
        }
    }


@router.get("/quest/{quest_id}/question", summary="获取当前题目")
async def get_current_question(quest_id: int, request: Request):
    """获取闯关的当前题目"""
    user = get_current_user(request)
    username = user["username"]

    quest = _get_quest(quest_id, username)
    if quest["completed"] != 0:
        raise HTTPException(status_code=400, detail="该闯关已结束")

    current_idx = quest["current_question_index"]
    question = execute_query_one(
        """SELECT id, sort_order, category, question_text, options, correct_answer,
                  explanation, lifeline_used,
                  svg_content, has_svg, media_files, media_placeholders, served_at
           FROM quest_question_records
           WHERE quest_id=? AND sort_order=?""",
        (quest_id, current_idx),
    )
    if not question:
        # 缓冲未命中（页面刷新时后台补题尚未写入该题）：按需生成后重取
        api_key, _ = get_api_keys(username)
        if api_key and 1 <= current_idx <= _max_questions():
            use_bank = quest.get("use_bank", 0) or 0
            used_cats = json.loads(quest.get("used_categories") or "[]")
            q_data = await _generate_question_async(api_key, used_cats, current_idx, use_bank)
            options_json = json.dumps(q_data["options"], ensure_ascii=False)
            execute_insert_update(
                """INSERT OR IGNORE INTO quest_question_records
                   (quest_id, sort_order, category, question_text, options, correct_answer,
                    student_answer, is_correct, lifeline_used, time_spent, score, explanation,
                    svg_content, has_svg, media_files, media_placeholders)
                   VALUES (?, ?, ?, ?, ?, ?, '', -1, '', 0, 0, ?, ?, ?, ?, ?)""",
                (quest_id, current_idx, q_data.get("category", "综合"), q_data["question"],
                 options_json, q_data["answer"], q_data.get("explanation", ""),
                 q_data.get("svg_content", ""), q_data.get("has_svg", 0),
                 q_data.get("media_files", ""), q_data.get("media_placeholders", "")),
            )
            question = execute_query_one(
                """SELECT id, sort_order, category, question_text, options, correct_answer,
                          explanation, lifeline_used,
                          svg_content, has_svg, media_files, media_placeholders, served_at
                   FROM quest_question_records
                   WHERE quest_id=? AND sort_order=?""",
                (quest_id, current_idx),
            )
        if not question:
            raise HTTPException(status_code=404, detail="题目不存在")

    # 如果该题已使用锦囊，返回锦囊效果信息
    lifeline_used = question["lifeline_used"] or ""

    # 首次下发（含刷新重取）才起表；已记时的题保持原到期时刻，刷新不再续命
    _served = float(question.get("served_at") or 0)
    if _served <= 0:
        _served = time.time()
        execute_insert_update(
            "UPDATE quest_question_records SET served_at=? WHERE id=?",
            (_served, question["id"]))
    result = {
        "sort_order": question["sort_order"],
        "category": question["category"],
        "question_text": question["question_text"],
        "options": json.loads(question["options"]),
        # 解析不再随题面下发（等于提前泄题）；作答后由 /answer 返回
        "lifeline_used": lifeline_used,
        "lifeline_data": None,
        "remaining": max(0.0, round(_time_limit() - (time.time() - _served), 1)),
        "svg_content": question.get("svg_content", ""),
        "has_svg": question.get("has_svg", 0),
        "media_files": question.get("media_files", ""),
        "media_placeholders": question.get("media_placeholders", ""),
        # 刷新恢复：旧版只回题面，前端拿不到比分/锦囊状态，直接"加载失败"丢局
        "quest_info": {
            "answered_count": quest["answered_count"],
            "correct_count": quest["correct_count"],
            "score": quest["score"],
            "current_question_index": quest["current_question_index"],
            "total_questions": int(quest.get("total_questions") or _max_questions()),
            "lifelines_used": json.loads(quest["lifelines_used"] or "[]"),
            "completed": quest["completed"],
            "lives_left": quest.get("lives_left") if quest.get("lives_left") is not None else _lives(),
        },
    }

    # 如果使用过去伪存真，返回剩余选项
    if lifeline_used == "remove_one":
        options = json.loads(question["options"])
        result["lifeline_data"] = {"remaining_options": options}

    return result


# ════════════════════════════════════════════
# M2 辅助：三命制 + 域内错题集（百科线专用，绝不触碰课程 wrong_book）
# ════════════════════════════════════════════

def _quest_wrong_key(question: dict) -> str:
    """域内错题集去重键：优先题库 id，其次题干哈希"""
    try:
        bid = int(question.get("bank_question_id") or 0)
    except (TypeError, ValueError):
        bid = 0
    if bid:
        return f"b#{bid}"
    text = (question.get("question_text") or "").strip()
    return "t#" + hashlib.md5(text.encode("utf-8")).hexdigest()[:16]


def _record_quest_wrong(username: str, question: dict) -> None:
    """答错的题进 quest 域内错题集（定位红线：不写课程错题本）"""
    try:
        key = _quest_wrong_key(question)
        existing = execute_query_one(
            "SELECT id FROM quest_wrong_book WHERE student_username=? AND question_key=?",
            (username, key))
        if existing:
            execute_insert_update(
                "UPDATE quest_wrong_book SET wrong_count=wrong_count+1, last_wrong_at=? WHERE id=?",
                (_now(), existing["id"]))
        else:
            execute_insert_update(
                """INSERT INTO quest_wrong_book
                   (student_username, bank_question_id, question_key, category, question_text,
                    options, correct_answer, explanation, wrong_count, last_wrong_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                (username, int(question.get("bank_question_id") or 0), key,
                 question.get("category") or "", question.get("question_text") or "",
                 json.dumps(_loads_options(question.get("options")), ensure_ascii=False),
                 str(question.get("correct_answer") or ""),
                 question.get("explanation") or "", _now()))
    except Exception as e:
        logger.warning(f"闯关错题入域内错题集失败: {e}")


def _resolve_quest_wrong(username: str, question: dict) -> None:
    """再次答对同一题＝自然订正：从域内错题集移除"""
    try:
        execute_insert_update(
            "DELETE FROM quest_wrong_book WHERE student_username=? AND question_key=?",
            (username, _quest_wrong_key(question)))
    except Exception as e:
        logger.debug(f"错题集订正失败: {e}")


async def _prepare_next_question(quest_id: int, api_key: str, used_categories: list[str],
                                 next_idx: int, use_bank: int,
                                 total_q: int | None = None) -> dict[str, Any]:
    """答错仍有命时推进下一题——与答对推进共用缓冲/生成链（M2/C1）"""
    buffered = execute_query_one(
        """SELECT id, sort_order, category, question_text, options,
                  svg_content, has_svg, media_files, media_placeholders
           FROM quest_question_records
           WHERE quest_id=? AND sort_order=? AND is_correct=-1""",
        (quest_id, next_idx),
    )
    new_category = ""
    if buffered:
        new_category = buffered["category"]
        execute_insert_update("UPDATE quest_question_records SET served_at=? WHERE id=?",
                              (time.time(), buffered["id"]))
    else:
        question_data = await _generate_question_async(api_key, list(used_categories), next_idx, use_bank)
        new_category = question_data.get("category", "综合")
        execute_insert_update(
            """INSERT OR IGNORE INTO quest_question_records
               (quest_id, sort_order, category, question_text, options, correct_answer,
                student_answer, is_correct, lifeline_used, time_spent, score, explanation,
                svg_content, has_svg, media_files, media_placeholders, served_at)
               VALUES (?, ?, ?, ?, ?, ?, '', -1, '', 0, 0, ?, ?, ?, ?, ?, ?)""",
            (quest_id, next_idx, new_category, question_data["question"],
             json.dumps(question_data["options"], ensure_ascii=False), question_data["answer"],
             question_data.get("explanation", ""), question_data.get("svg_content", ""),
             question_data.get("has_svg", 0), question_data.get("media_files", ""),
             question_data.get("media_placeholders", ""), time.time()))
        buffered = execute_query_one(
            """SELECT id, sort_order, category, question_text, options,
                      svg_content, has_svg, media_files, media_placeholders
               FROM quest_question_records WHERE quest_id=? AND sort_order=?""",
            (quest_id, next_idx))
        if not buffered:
            return {}

    if new_category and new_category not in used_categories:
        used_categories.append(new_category)
    execute_insert_update("UPDATE quest_records SET used_categories=? WHERE id=?",
                          (json.dumps(used_categories, ensure_ascii=False), quest_id))

    remaining = execute_query_one(
        """SELECT COUNT(*) as cnt FROM quest_question_records
           WHERE quest_id=? AND is_correct=-1 AND sort_order>?""",
        (quest_id, next_idx))
    if remaining and remaining["cnt"] <= 1 and next_idx < int(total_q or _max_questions()):
        _schedule_bg(_async_refill_buffer(quest_id, api_key, list(used_categories),
                                          next_idx + 1, use_bank))

    return {
        "sort_order": buffered["sort_order"],
        "category": buffered["category"],
        "question_text": buffered["question_text"],
        "options": json.loads(buffered["options"]),
        "svg_content": buffered.get("svg_content", "") or "",
        "has_svg": buffered.get("has_svg", 0) or 0,
        "media_files": buffered.get("media_files", "") or "",
        "media_placeholders": buffered.get("media_placeholders", "") or "",
    }


async def _handle_wrong_answer(quest_id: int, quest: dict, username: str, api_key: str,
                               current_idx: int, correct_answer: str, question: dict,
                               is_timeout: bool = False) -> dict[str, Any]:
    """M2/C1 三命制核心：答错/超时消耗一命。

    - 命尽 → 终止（completed=-1，记终止题号）；
    - 末题答完（仍有命）→ 通关（completed=1）；
    - 其余 → 扣命推进下一题。错题一律进域内错题集（C2）。
    """
    answered_count = quest["answered_count"] + 1
    _lv = quest.get("lives_left")
    lives_now = int(_lv) if _lv is not None else _lives()
    lives_left = max(0, lives_now - 1)
    total_q = int(quest.get("total_questions") or _max_questions())

    _record_quest_wrong(username, question)

    options = _loads_options(question.get("options"))
    payload: dict[str, Any] = {
        "is_correct": False,
        "lives_left": lives_left,
        "correct_answer": correct_answer,
        "correct_answer_text": options.get(correct_answer, "") if isinstance(options, dict) else "",
        "explanation": question.get("explanation") or "",
        "total_correct": quest["correct_count"],
        "total_score": quest["score"],
    }
    if is_timeout:
        payload["reason"] = "timeout"

    if lives_left <= 0:
        execute_insert_update(
            """UPDATE quest_records SET answered_count=?, wrong_question_index=?,
                      lives_left=0, completed=-1, completed_at=? WHERE id=?""",
            (answered_count, current_idx, _now(), quest_id))
        _award_quest_rewards(username, quest_id, quest["correct_count"], quest["score"],
                             answered_count=answered_count, total_q=total_q)
        payload["terminated"] = True
        return payload

    if current_idx >= total_q:
        execute_insert_update(
            """UPDATE quest_records SET answered_count=?, lives_left=?,
                      completed=1, completed_at=? WHERE id=?""",
            (answered_count, lives_left, _now(), quest_id))
        _award_quest_rewards(username, quest_id, quest["correct_count"], quest["score"],
                             answered_count=answered_count, success=True, total_q=total_q)
        payload["terminated"] = True
        payload["completed"] = True
        return payload

    execute_insert_update(
        "UPDATE quest_records SET answered_count=?, lives_left=?, current_question_index=? WHERE id=?",
        (answered_count, lives_left, current_idx + 1, quest_id))
    next_payload = await _prepare_next_question(
        quest_id, api_key,
        json.loads(quest["used_categories"]) if quest["used_categories"] else [],
        current_idx + 1, quest.get("use_bank", 0) or 0, total_q)
    payload["terminated"] = False
    payload["completed"] = False
    payload["remaining"] = _time_limit()
    payload["next_question"] = next_payload
    return payload


@router.post("/quest/{quest_id}/answer", summary="提交答案")
async def submit_answer(quest_id: int, request: Request):
    """提交当前题目的答案"""
    user = get_current_user(request)
    username = user["username"]
    body = await request.json()
    answer = body.get("answer", "").strip().upper()
    submitted_order = body.get("sort_order")

    quest = _get_quest(quest_id, username)
    if quest["completed"] != 0:
        raise HTTPException(status_code=400, detail="该闯关已结束")

    current_idx = quest["current_question_index"]
    # 二轮审查修：通关判定统一用本局题数（局中途改配置不分裂两条路径）
    total_q = int(quest.get("total_questions") or _max_questions())
    # A1 防重放：客户端必须声明所答题号。题号与服务端当前题不一致＝重复提交/错序请求，
    # 直接拒绝——旧版双击/弱网重发会把同一个字母"顺手"答到下一题上，一次误杀整局。
    if submitted_order is not None:
        try:
            _so = int(submitted_order)
        except (TypeError, ValueError):
            _so = -1
        if _so != int(current_idx):
            raise HTTPException(status_code=409, detail="题目已更新，请作答当前题目")

    api_key, _ = get_api_keys(username)

    # 获取当前题目
    question = execute_query_one(
        """SELECT id, category, question_text, correct_answer, lifeline_used, options,
                  explanation, served_at, student_answer, is_correct, score
           FROM quest_question_records
           WHERE quest_id=? AND sort_order=?""",
        (quest_id, current_idx),
    )
    if not question:
        raise HTTPException(status_code=404, detail="题目不存在")

    # A1 幂等回放：该题已有作答（上一请求已结算但响应丢失/重发）→ 返回首次判定，绝不推进
    if (question["student_answer"] or "") != "":
        _rp_ca = str(question["correct_answer"] or "")
        _rp_opts = _loads_options(question["options"])
        return {
            "is_correct": bool(question["is_correct"] == 1),
            "score": question["score"],
            "replay": True,
            "terminated": quest["completed"] != 0,
            "completed": quest["completed"] == 1,
            "correct_answer": _rp_ca,
            "correct_answer_text": _rp_opts.get(_rp_ca, ""),
            "explanation": question.get("explanation") or "",
            "total_correct": quest["correct_count"],
            "total_score": quest["score"],
        }

    correct_answer = str(question["correct_answer"] or "").strip()
    from backend.answer_norm import answers_equal  # 统一判分口径（判断题/字母/大小写）
    try:
        _q_opts = json.loads(question["options"]) if question.get("options") else None
    except (json.JSONDecodeError, TypeError):
        _q_opts = None
    is_correct = 1 if answers_equal(answer, correct_answer, _q_opts, "") else 0
    # 服务端计时已截止：迟到答案直接按超时结算（旧版刷新即可无限续命）
    _served = float(question.get("served_at") or 0)
    _elapsed = round(max(0.0, time.time() - _served), 1) if _served > 0 else 0.0
    if _served > 0 and _elapsed > _time_limit() + 3:
        execute_insert_update(
            "UPDATE quest_question_records SET student_answer='__timeout__', is_correct=0, "
            "time_spent=?, score=0 WHERE id=?",
            (min(_elapsed, float(_time_limit())), question["id"]))
        # M2/C1：迟到答案按超时消耗一命处理，命未尽仍可继续
        return await _handle_wrong_answer(quest_id, quest, username, api_key, current_idx,
                                          correct_answer, question, is_timeout=True)
    time_spent = round(min(_elapsed, _time_limit()), 1) if _served > 0 else 0
    lifeline_used = question["lifeline_used"] or ""
    lifelines_on_this = [l.strip() for l in lifeline_used.split(",") if l.strip()]

    # 计算得分
    score = _calc_question_score(current_idx, lifelines_on_this) if is_correct else 0

    # 更新题目记录
    execute_insert_update(
        """UPDATE quest_question_records
           SET student_answer=?, is_correct=?, time_spent=?, score=?
           WHERE id=?""",
        (answer, is_correct, time_spent, score, question["id"]),
    )

    if is_correct:
        # 答对：更新闯关记录；该题若在域内错题集则视为已订正（C2）
        _resolve_quest_wrong(username, question)
        correct_count = quest["correct_count"] + 1
        answered_count = quest["answered_count"] + 1
        total_score = quest["score"] + score

        if current_idx >= total_q:
            # 已答完所有题，闯关成功
            execute_insert_update(
                """UPDATE quest_records
                   SET answered_count=?, correct_count=?, score=?,
                       current_question_index=?, completed=1, completed_at=?
                   WHERE id=?""",
                (answered_count, correct_count, total_score,
                 current_idx, _now(), quest_id),
            )
            # 发放奖励（通关局：success=True 才累计闯关徽章，见 B2 口径统一）
            _award_quest_rewards(username, quest_id, correct_count, total_score,
                                 answered_count=answered_count, success=True, total_q=total_q)
            return {
                "is_correct": True,
                "score": score,
                "total_score": total_score,
                "terminated": False,
                "completed": True,
                "correct_answer": correct_answer,
                "explanation": question.get("explanation") or "",
                "message": f"🎉 恭喜你完成了全部 {total_q} 题！通关成功！",
            }
        else:
            next_idx = current_idx + 1
            used_categories = json.loads(quest["used_categories"]) if quest["used_categories"] else []
            use_bank = quest.get("use_bank", 0) or 0

            # 检查是否已有预生成的下一题
            buffered = execute_query_one(
                """SELECT id, sort_order, category, question_text, options,
                          correct_answer, explanation,
                          svg_content, has_svg, media_files, media_placeholders
                   FROM quest_question_records
                   WHERE quest_id=? AND sort_order=? AND is_correct=-1""",
                (quest_id, next_idx),
            )

            if buffered:
                # ✅ 缓存命中，直接返回（零等待）
                new_category = buffered["category"]
                used_categories.append(new_category)
                execute_insert_update(
                    """UPDATE quest_records
                       SET answered_count=?, correct_count=?, score=?,
                           current_question_index=?, used_categories=?
                       WHERE id=?""",
                    (answered_count, correct_count, total_score,
                     next_idx, json.dumps(used_categories, ensure_ascii=False), quest_id),
                )

                # 缓存即将耗尽时，后台补货
                remaining = execute_query_one(
                    """SELECT COUNT(*) as cnt FROM quest_question_records
                       WHERE quest_id=? AND is_correct=-1 AND sort_order>?""",
                    (quest_id, next_idx),
                )
                if remaining and remaining["cnt"] <= 1 and next_idx < total_q:
                    _schedule_bg(_async_refill_buffer(
                        quest_id, api_key, used_categories, next_idx + 1, use_bank
                    ))

                execute_insert_update(
                    "UPDATE quest_question_records SET served_at=? WHERE id=?",
                    (time.time(), buffered["id"]))
                return {
                    "is_correct": True, "score": score, "total_score": total_score,
                    "lives_left": quest.get("lives_left") if quest.get("lives_left") is not None else _lives(),
                    "terminated": False, "completed": False,
                    # 只返回刚答这题的讲解；下一题解析不再提前下发
                    "correct_answer": correct_answer,
                    "correct_answer_text": (_q_opts.get(correct_answer, "") if isinstance(_q_opts, dict) else ""),
                    "explanation": question.get("explanation") or "",
                    "remaining": _time_limit(),
                    "next_question": {
                        "sort_order": buffered["sort_order"],
                        "category": buffered["category"],
                        "question_text": buffered["question_text"],
                        "options": json.loads(buffered["options"]),
                        "svg_content": buffered.get("svg_content", "") or "",
                        "has_svg": buffered.get("has_svg", 0) or 0,
                        "media_files": buffered.get("media_files", "") or "",
                        "media_placeholders": buffered.get("media_placeholders", "") or "",
                    },
                }
            else:
                # ❌ 缓存未命中（极少发生），按需生成（放线程池，避免阻塞事件循环）
                question_data = await _generate_question_async(
                    api_key, used_categories, next_idx, use_bank
                )
                new_category = question_data.get("category", "综合")
                used_categories.append(new_category)
                options_json = json.dumps(question_data["options"], ensure_ascii=False)
                execute_insert_update(
                    """INSERT OR IGNORE INTO quest_question_records
                       (quest_id, sort_order, category, question_text, options, correct_answer,
                        student_answer, is_correct, lifeline_used, time_spent, score, explanation,
                        svg_content, has_svg, media_files, media_placeholders, served_at)
                       VALUES (?, ?, ?, ?, ?, ?, '', -1, '', 0, 0, ?, ?, ?, ?, ?, ?)""",
                    (quest_id, next_idx, new_category, question_data["question"],
                     options_json, question_data["answer"], question_data.get("explanation", ""),
                     question_data.get("svg_content", ""), question_data.get("has_svg", 0),
                     question_data.get("media_files", ""), question_data.get("media_placeholders", ""),
                     time.time()),
                )
                # 与后台补货竞态时 OR IGNORE 可能未插入，取已存在的行兜底
                exist = execute_query_one(
                    """SELECT sort_order, category, question_text, options, explanation,
                              svg_content, has_svg
                       FROM quest_question_records
                       WHERE quest_id=? AND sort_order=?""",
                    (quest_id, next_idx),
                )
                if exist:
                    question_data = {
                        "category": exist["category"],
                        "question": exist["question_text"],
                        "options": json.loads(exist["options"]),
                        "answer": "",
                        "explanation": exist["explanation"],
                        "svg_content": exist["svg_content"] or "",
                        "has_svg": exist["has_svg"] or 0,
                        "media_files": "", "media_placeholders": "",
                    }

                execute_insert_update(
                    """UPDATE quest_records
                       SET answered_count=?, correct_count=?, score=?,
                           current_question_index=?, used_categories=?
                       WHERE id=?""",
                    (answered_count, correct_count, total_score,
                     next_idx, json.dumps(used_categories, ensure_ascii=False), quest_id),
                )

                return {
                    "is_correct": True, "score": score, "total_score": total_score,
                    "lives_left": quest.get("lives_left") if quest.get("lives_left") is not None else _lives(),
                    "terminated": False, "completed": False,
                    "correct_answer": correct_answer,
                    "correct_answer_text": (_q_opts.get(correct_answer, "") if isinstance(_q_opts, dict) else ""),
                    "explanation": question.get("explanation") or "",
                    "remaining": _time_limit(),
                    "next_question": {
                        "sort_order": next_idx,
                        "category": new_category,
                        "question_text": question_data["question"],
                        "options": question_data["options"],
                        "svg_content": question_data.get("svg_content", ""),
                        "has_svg": question_data.get("has_svg", 0),
                        "media_files": question_data.get("media_files", ""),
                        "media_placeholders": question_data.get("media_placeholders", ""),
                    },
                }
    else:
        # M2/C1 三命制：答错扣一命，有命继续，命尽才终止
        return await _handle_wrong_answer(quest_id, quest, username, api_key, current_idx,
                                          correct_answer, question)


@router.post("/quest/{quest_id}/timeout", summary="超时提交")
async def timeout_question(quest_id: int, request: Request):
    """超时（视为答错，闯关终止）"""
    user = get_current_user(request)
    username = user["username"]

    quest = _get_quest(quest_id, username)
    if quest["completed"] != 0:
        raise HTTPException(status_code=400, detail="该闯关已结束")

    current_idx = quest["current_question_index"]

    # 用时按服务端计时（旧版写死 20 秒，和 30 秒规则对不上）
    _row = execute_query_one(
        "SELECT id, category, question_text, explanation, correct_answer, options, served_at, "
        "student_answer FROM quest_question_records WHERE quest_id=? AND sort_order=?",
        (quest_id, current_idx))
    if not _row:
        raise HTTPException(status_code=404, detail="题目不存在")
    # 审查修 A：该题已作答（提交成功后响应丢失、倒计时又归零上报）→ 绝不二次扣命
    if (_row.get("student_answer") or "") != "":
        return {"ignored": True, "answered": True, "remaining": 0}
    _served = float(_row.get("served_at") or 0)
    _elapsed = round(max(0.0, time.time() - _served), 1) if _served > 0 else 0.0
    # 审查修 A：题面从未下发（served_at=0）→ 只起表，不算超时（防"没打开题就被扣命"）
    if _served <= 0:
        execute_insert_update("UPDATE quest_question_records SET served_at=? WHERE id=?",
                              (time.time(), _row["id"]))
        return {"ignored": True, "remaining": float(_time_limit())}
    # F1：未到时的"超时"上报无效（防提前交卷式操纵），忽略并回剩余时间
    if _elapsed < _time_limit() - 5:
        return {"ignored": True, "remaining": round(_time_limit() - _elapsed, 1)}
    _spent = min(float(_time_limit()), _elapsed) if _served > 0 else float(_time_limit())
    execute_insert_update(
        """UPDATE quest_question_records
           SET student_answer='__timeout__', is_correct=0, time_spent=?, score=0
           WHERE quest_id=? AND sort_order=?""",
        (_spent, quest_id, current_idx),
    )
    # M2/C1：超时=答错，走三命制（命未尽则继续下一题）
    api_key, _ = get_api_keys(username)
    return await _handle_wrong_answer(quest_id, quest, username, api_key, current_idx,
                                      str(_row.get("correct_answer") or ""), dict(_row),
                                      is_timeout=True)


@router.post("/quest/{quest_id}/lifeline", summary="使用锦囊")
async def use_lifeline(quest_id: int, request: Request):
    """使用锦囊"""
    user = get_current_user(request)
    username = user["username"]
    body = await request.json()
    lifeline_type = body.get("type", "")

    if lifeline_type not in LIFELINE_TYPES:
        raise HTTPException(status_code=400, detail=f"无效的锦囊类型: {lifeline_type}")

    quest = _get_quest(quest_id, username)
    if quest["completed"] != 0:
        raise HTTPException(status_code=400, detail="该闯关已结束")

    current_idx = quest["current_question_index"]
    lifelines_used = json.loads(quest["lifelines_used"]) if quest["lifelines_used"] else []

    # 检查该锦囊是否已使用
    if lifeline_type in lifelines_used:
        raise HTTPException(status_code=400, detail=f"锦囊「{lifeline_type}」已使用过")

    api_key, _ = get_api_keys(username)

    # 获取当前题目
    question = execute_query_one(
        """SELECT id, question_text, options, lifeline_used, served_at
           FROM quest_question_records
           WHERE quest_id=? AND sort_order=?""",
        (quest_id, current_idx),
    )
    if not question:
        raise HTTPException(status_code=404, detail="题目不存在")

    options = json.loads(question["options"]) if isinstance(question["options"], str) else {}
    question_text = question["question_text"]

    # F1：锦囊限时——本题计时已耗尽则不再发放（旧版超时可白嫖提示）
    _sv = float(question.get("served_at") or 0)
    if _sv > 0 and time.time() - _sv > _time_limit() + 3:
        raise HTTPException(status_code=400, detail="本题时间已到，请先作答")

    # 记录锦囊使用
    lifelines_used.append(lifeline_type)
    previous_lifeline = question["lifeline_used"] or ""
    new_lifeline = f"{previous_lifeline},{lifeline_type}" if previous_lifeline else lifeline_type

    execute_insert_update(
        "UPDATE quest_question_records SET lifeline_used=? WHERE id=?",
        (new_lifeline, question["id"]),
    )
    execute_insert_update(
        "UPDATE quest_records SET lifelines_used=? WHERE id=?",
        (json.dumps(lifelines_used, ensure_ascii=False), quest_id),
    )

    result = {
        "type": lifeline_type, "success": True,
        "discount": LIFELINE_DISCOUNT.get(lifeline_type, 1.0),
    }

    if lifeline_type == "remove_one":
        # 去掉一个错误答案
        correct = execute_query_one(
            "SELECT correct_answer FROM quest_question_records WHERE id=?",
            (question["id"],),
        )["correct_answer"]  # type: ignore[index]
        wrong_options = [k for k in options.keys() if k != correct]
        if wrong_options:
            removed = random.choice(wrong_options)
            del options[removed]
            # F1：删项持久化（旧版只改响应，刷新后被删项复活）
            execute_insert_update(
                "UPDATE quest_question_records SET options=? WHERE id=?",
                (json.dumps(options, ensure_ascii=False), question["id"]))
            result["remaining_options"] = options
            result["removed_option"] = removed

    elif lifeline_type == "phone_friend":
        # A3：同步 AI 调用挪出事件循环——旧版一次锦囊能把整个服务冻住最长 30s
        advice = await asyncio.to_thread(_call_ai_phone_friend, api_key, question_text, options)
        result["advice"] = advice

    elif lifeline_type == "audience_vote":
        votes = await asyncio.to_thread(_call_ai_audience_vote, api_key, question_text, options)
        result["votes"] = votes

    return result


@router.post("/quest/{quest_id}/abandon", summary="[学生] 放弃本局")
async def abandon_quest(quest_id: int, request: Request):
    """M2/D1：显式放弃，替代"浏览器后退把局悬成进行中"。

    放弃置 completed=-2（区别于答错失败 -1，B4）；已作答的局正常结算，
    零作答的局不发参与分（B1）。
    """
    user = get_current_user(request)
    username = user["username"]
    quest = _get_quest(quest_id, username)
    if quest["completed"] != 0:
        return {"ok": True, "already": True, "completed": quest["completed"]}
    execute_insert_update(
        "UPDATE quest_records SET completed=-2, completed_at=? WHERE id=? AND completed=0",
        (_now(), quest_id))
    if (quest["answered_count"] or 0) > 0:
        _award_quest_rewards(username, quest_id, quest["correct_count"], quest["score"],
                             answered_count=quest["answered_count"],
                             total_q=int(quest.get("total_questions") or _max_questions()))
    return {"ok": True, "completed": -2}


@router.get("/quest/wrong", summary="[学生] 闯关域内错题集")
async def get_quest_wrong(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=50),
):
    """M2/C2（选项A）：只读回顾错过的百科题（含解析）。

    域内集合，与课程错题本 wrong_book 无关；"重练模式"视数据表现再进 M3。
    """
    user = get_current_user(request)
    username = user["username"]
    total_row = execute_query_one(
        "SELECT COUNT(*) as cnt FROM quest_wrong_book WHERE student_username=?", (username,))
    total = int(total_row["cnt"] or 0) if total_row else 0
    rows = execute_query_dict(
        """SELECT id, category, question_text, options, correct_answer, explanation,
                  wrong_count, last_wrong_at
           FROM quest_wrong_book WHERE student_username=?
           ORDER BY last_wrong_at DESC LIMIT ? OFFSET ?""",
        (username, page_size, (page - 1) * page_size)) or []
    items = [{
        "id": r["id"],
        "category": r["category"],
        "question_text": r["question_text"],
        "options": _loads_options(r["options"]),
        "correct_answer": r["correct_answer"],
        "explanation": r["explanation"],
        "wrong_count": r["wrong_count"],
        "last_wrong_at": r["last_wrong_at"],
    } for r in rows]
    return {"total": total, "page": page, "page_size": page_size, "items": items}


@router.get("/quest/{quest_id}/result", summary="获取闯关结果")
async def get_quest_result(quest_id: int, request: Request):
    """获取闯关结算结果"""
    user = get_current_user(request)
    username = user["username"]

    quest = _get_quest(quest_id, username)
    if quest["completed"] == 0:
        raise HTTPException(status_code=400, detail="该闯关尚未结束")

    # 获取所有题目记录（排除预生成但未作答的题目）
    questions = execute_query_dict(
        """SELECT sort_order, category, question_text, options, correct_answer,
                  student_answer, is_correct, lifeline_used, time_spent, score, explanation,
                  svg_content, has_svg, media_files, media_placeholders
           FROM quest_question_records
           WHERE quest_id=? AND is_correct != -1
           ORDER BY sort_order""",
        (quest_id,),
    )

    questions_list = []
    for q in questions:
        questions_list.append({
            "sort_order": q["sort_order"],
            "category": q["category"],
            "question_text": q["question_text"],
            "options": json.loads(q["options"]) if isinstance(q["options"], str) else q["options"],
            "correct_answer": q["correct_answer"],
            "student_answer": q["student_answer"] if q["student_answer"] else None,
            "is_correct": q["is_correct"],
            "lifeline_used": q["lifeline_used"] or "",
            "time_spent": q["time_spent"],
            "score": q["score"],
            "explanation": q["explanation"],
            "svg_content": q.get("svg_content", ""),
            "has_svg": q.get("has_svg", 0),
            "media_files": q.get("media_files", ""),
            "media_placeholders": q.get("media_placeholders", ""),
        })

    lifelines_used = json.loads(quest["lifelines_used"]) if quest["lifelines_used"] else []

    # 获取徽章计数
    badge_count = _get_or_init_badge_count(username)
    total_badge_count = execute_query_one(
        "SELECT COUNT(*) as cnt FROM student_badges WHERE student_username=?",
        (username,),
    )
    total_badges = total_badge_count["cnt"] if total_badge_count else 0

    return {
        "quest_id": quest_id,
        "completed": quest["completed"],
        "correct_count": quest["correct_count"],
        "answered_count": quest["answered_count"],
        "total_score": quest["score"],
        "wrong_question_index": quest["wrong_question_index"],
        "lifelines_used": lifelines_used,
        "lives_left": quest.get("lives_left") if quest.get("lives_left") is not None else _lives(),
        "total_questions": int(quest.get("total_questions") or _max_questions()),
        "questions": questions_list,
        "badge_count": badge_count,
        "total_badges": total_badges,
        "unlocked": json.loads(quest.get("unlocked_json") or "[]"),
        "created_at": quest["created_at"],
        "completed_at": quest["completed_at"],
    }


@router.get("/quest/history", summary="闯关历史记录")
async def get_quest_history(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
):
    """获取个人闯关历史"""
    user = get_current_user(request)
    username = user["username"]

    offset = (page - 1) * page_size
    rows = execute_query_dict(
        """SELECT id, answered_count, correct_count, score, wrong_question_index,
                  completed, created_at, completed_at
           FROM quest_records
           WHERE student_username=?
           ORDER BY created_at DESC
           LIMIT ? OFFSET ?""",
        (username, page_size, offset),
    )

    total = execute_query_one(
        "SELECT COUNT(*) as cnt FROM quest_records WHERE student_username=?",
        (username,),
    )
    total_count = total["cnt"] if total else 0

    return {
        "records": [{
            "id": r["id"],
            "answered_count": r["answered_count"],
            "correct_count": r["correct_count"],
            "score": r["score"],
            "wrong_question_index": r["wrong_question_index"],
            "completed": r["completed"],
            "created_at": r["created_at"],
            "completed_at": r["completed_at"],
        } for r in rows],
        "total": total_count,
        "page": page,
        "page_size": page_size,
    }


@router.get("/quest/stats", summary="个人闯关统计")
async def get_quest_stats(request: Request):
    """获取个人闯关统计数据"""
    user = get_current_user(request)
    username = user["username"]

    # B3：读统计前兜底清扫本人僵尸局，"进行中"不会再挂 4 周
    sweep_stale_quests(username)

    # 总参与次数
    total_quests = execute_query_one(
        "SELECT COUNT(*) as cnt FROM quest_records WHERE student_username=?",
        (username,),
    )["cnt"]  # type: ignore[index]

    # 成功次数（答对≥1题）
    success_count = execute_query_one(
        "SELECT COUNT(*) as cnt FROM quest_records WHERE student_username=? AND completed=1 AND correct_count>=1",
        (username,),
    )["cnt"]  # type: ignore[index]

    # 总答对题数
    total_correct = execute_query_one(
        "SELECT COALESCE(SUM(correct_count), 0) as total FROM quest_records WHERE student_username=? AND completed!=0",
        (username,),
    )["total"]  # type: ignore[index]

    # 最佳战绩（最高答对题数）
    best = execute_query_one(
        "SELECT MAX(correct_count) as max_correct, MAX(score) as max_score FROM quest_records WHERE student_username=? AND completed!=0",
        (username,),
    )

    # 闯关徽章计数
    badge_count = _get_or_init_badge_count(username)

    # 总徽章数
    total_badges = execute_query_one(
        "SELECT COUNT(*) as cnt FROM student_badges WHERE student_username=?",
        (username,),
    )["cnt"]  # type: ignore[index]

    return {
        "total_quests": total_quests,
        "success_count": success_count,
        "total_correct": total_correct,
        "best_correct": best["max_correct"] if best else 0,
        "best_score": best["max_score"] if best else 0,
        "badge_count": badge_count,
        "total_badges": total_badges,
    }


@router.get("/quest/bank/stats", summary="题库统计")
async def get_bank_stats(request: Request):
    """获取闯关题库的统计数据"""
    user = get_current_user(request)
    _ = user  # 仅需登录

    total_row = execute_query_one("SELECT COUNT(*) as cnt FROM quest_question_bank")
    total = total_row["cnt"] if total_row else 0

    by_category = execute_query(
        """SELECT category, COUNT(*) as cnt, SUM(used_count) as total_used
           FROM quest_question_bank
           GROUP BY category ORDER BY cnt DESC"""
    )

    return {
        "total_questions": total,
        "by_category": [
            {
                "category": r[0] if isinstance(r, (list, tuple)) else r["category"],
                "count": r[1] if isinstance(r, (list, tuple)) else r["cnt"],
                "total_used": r[2] if isinstance(r, (list, tuple)) else r["total_used"],
            }
            for r in (by_category or [])
        ],
    }


@router.get("/quest/config", summary="获取闯关系统配置")
async def get_quest_config():
    """返回闯关挑战的系统配置（无需登录）"""
    from backend.api.config_router import get_config_value
    return {
        "use_bank": bool(get_config_value("QUEST_USE_BANK", False)),
        "time_limit_sec": _time_limit(),
        "max_questions": _max_questions(),
        "base_scores": [SCORE_TABLE.get(i, 10) for i in range(1, _max_questions() + 1)],
        "lifeline_discounts": LIFELINE_DISCOUNT,
        "lives": _lives(),
    }


@router.get("/quest/admin/grades", summary="[教师] 可查看的年级列表")
async def get_admin_quest_grades(request: Request):
    """管理员基于实际学生数据，教师基于任教范围"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role == 0:
        from backend.database import execute_query
        rows = execute_query(
            "SELECT DISTINCT grade FROM users WHERE role=2 AND grade IS NOT NULL AND grade!='' ORDER BY grade"
        )
        return [row[0] for row in rows]
    grades = get_teacher_grades(user["username"])
    return [g["name"] for g in grades]


@router.get("/quest/admin/classes", summary="[教师] 可查看的班级列表")
async def get_admin_quest_classes(
    request: Request,
    grade: str = Query("", description="年级"),
):
    """返回当前教师在某个年级可查看的班级列表（复用 score_router 统一函数）"""
    user = get_current_user(request)
    username = user["username"]

    rows = execute_query(
        "SELECT DISTINCT class FROM users WHERE role=2 AND grade=? ORDER BY class",
        (grade,),
    )
    all_classes = [r[0] for r in rows] if rows else []

    if username == "root":
        return all_classes

    from backend.permission_service import get_grade_by_name
    grade_info = get_grade_by_name(grade)
    allowed = []
    if grade_info:
        classes = get_teacher_classes(username, grade_info["id"])
        allowed = [c["name"].replace("班", "") for c in classes]
    if allowed:
        allowed_set = {int(a) for a in allowed if a.isdigit()}
        return [c for c in all_classes if c in allowed_set]
    return all_classes


@router.get("/quest/admin/records", summary="[教师] 查看学生闯关记录")
async def get_admin_quest_records(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    grade: str = Query("", description="年级筛选"),
    class_name: str = Query("", description="班级筛选"),
    student_name: str = Query("", description="学生姓名搜索"),
    status: str = Query("", description="结果筛选: ongoing/success/terminated"),
    date_from: str = Query("", description="开始日期 YYYY-MM-DD"),
    date_to: str = Query("", description="结束日期 YYYY-MM-DD"),
):
    """教师/管理员查看学生闯关记录（自动按教师任课班级过滤）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可查看")

    # B3：教师打开记录页时全量兜底清扫，summary 的"进行中"只反映真实在玩的局
    sweep_stale_quests()

    conditions = ["qr.student_username = u.username"]
    params: list[str] = []

    # 非管理员：按 teacher_assignments 统一口径限制到任教班级
    if role != 0:
        conditions.append(
            "EXISTS (SELECT 1 FROM teacher_assignments ta "
            "WHERE ta.teacher_username=? AND ta.grade_id=u.grade_id "
            "AND (ta.class_id IS NULL OR ta.class_id=u.class_id))"
        )
        params.append(username)

    if grade:
        conditions.append("u.grade=?")
        params.append(grade)
    if class_name:
        # 统一格式：从 "高一1班" 提取 "1"，兼容 "1" 和 "1班"
        cls_num = re.sub(r'[^\d]', '', str(class_name))
        conditions.append("(u.class=? OR u.class=?)")
        params.extend([cls_num, f"{cls_num}班"])
    if student_name:
        conditions.append("u.name LIKE ?")
        params.append(f"%{student_name}%")
    if status == "ongoing":
        conditions.append("qr.completed=0")
    elif status == "success":
        conditions.append("qr.completed=1")
    elif status == "terminated":
        conditions.append("qr.completed=-1")
    elif status == "abandoned":
        conditions.append("qr.completed=-2")
    if date_from:
        conditions.append("qr.created_at>=?")
        params.append(f"{date_from} 00:00:00")
    if date_to:
        conditions.append("qr.created_at<=?")
        params.append(f"{date_to} 23:59:59")

    where_clause = " AND ".join(conditions)

    count_row = execute_query_one(
        f"SELECT COUNT(*) as cnt FROM quest_records qr, users u WHERE {where_clause}",
        tuple(params),
    )
    total_count = count_row["cnt"] if count_row else 0

    # 同筛选口径的结果分布与平均答对（前端顶部统计条）
    agg_rows = execute_query_dict(
        f"SELECT qr.completed AS completed, COUNT(*) AS cnt, AVG(qr.correct_count) AS avg_correct "
        f"FROM quest_records qr, users u WHERE {where_clause} GROUP BY qr.completed",
        tuple(params),
    )
    summary = {"total": total_count, "success": 0, "terminated": 0, "ongoing": 0, "abandoned": 0, "avg_correct": 0}
    _wsum = 0.0
    for a in agg_rows:
        _c = int(a["cnt"] or 0)
        _k = int(a["completed"] or 0)
        if _k == 1:
            summary["success"] += _c
        elif _k == -1:
            summary["terminated"] += _c
        elif _k == -2:
            summary["abandoned"] += _c
        else:
            summary["ongoing"] += _c
        _wsum += float(a.get("avg_correct") or 0) * _c
    if total_count:
        summary["avg_correct"] = round(_wsum / total_count, 1)

    offset = (page - 1) * page_size

    rows = execute_query_dict(
        f"""SELECT qr.id, qr.student_username, u.name as student_name, u.grade, u.class as class_name,
                   qr.answered_count, qr.correct_count, qr.score, qr.wrong_question_index,
                   qr.lifelines_used, qr.completed, qr.created_at, qr.completed_at
           FROM quest_records qr, users u
           WHERE {where_clause}
           ORDER BY qr.created_at DESC
           LIMIT ? OFFSET ?""",
        tuple(params + [page_size, offset]),
    )

    records = []
    for r in rows:
        q_rows = execute_query_dict(
            """SELECT sort_order, category, question_text, options, correct_answer,
                      student_answer, is_correct, lifeline_used, time_spent, score, explanation
               FROM quest_question_records
               WHERE quest_id=? AND is_correct != -1
               ORDER BY sort_order""",
            (r["id"],),
        )
        questions = []
        for q in q_rows:
            questions.append({
                "sort_order": q["sort_order"],
                "category": q["category"],
                "question_text": q["question_text"],
                "options": json.loads(q["options"]) if isinstance(q["options"], str) else q["options"],
                "correct_answer": q["correct_answer"],
                "student_answer": q["student_answer"] if q["student_answer"] and q["student_answer"] != "__timeout__" else ("超时" if q["student_answer"] == "__timeout__" else "未答"),
                "is_correct": q["is_correct"],
                "lifeline_used": q["lifeline_used"] or "",
                "time_spent": q["time_spent"],
                "score": q["score"],
                "explanation": q["explanation"],
            })

        lifelines = json.loads(r["lifelines_used"]) if r["lifelines_used"] else []

        records.append({
            "id": r["id"],
            "student_username": r["student_username"],
            "student_name": r["student_name"],
            "grade": r["grade"],
            "class_name": r["class_name"],
            "answered_count": r["answered_count"],
            "correct_count": r["correct_count"],
            "score": r["score"],
            "wrong_question_index": r["wrong_question_index"],
            "completed": r["completed"],
            "lifelines_used": lifelines,
            "questions": questions,
            "created_at": r["created_at"],
            "completed_at": r["completed_at"],
        })

    # 班级列此前直出 users.class 裸数字(如 1), 统一纠正为规范班级名并补全身份
    from backend.permission_service import attach_student_info
    attach_student_info(records, key="student_username", prefix="", overwrite=True)
    return {
        "records": records,
        "total": total_count,
        "page": page,
        "page_size": page_size,
        "summary": summary,
    }


def _recompute_quest_badge_count(student_username: str) -> None:
    """删除记录后按剩余成功记录重算徽章计数。"""
    try:
        row = execute_query_one(
            "SELECT COUNT(*) AS cnt FROM quest_records "
            "WHERE student_username=? AND completed=1 AND correct_count>=1",
            (student_username,),
        )
        count = int(row["cnt"] or 0) if row else 0
        existing = execute_query_one(
            "SELECT id FROM quest_badge_counts WHERE student_username=?",
            (student_username,),
        )
        if existing:
            execute_insert_update(
                "UPDATE quest_badge_counts SET total_success_count=?, updated_at=? "
                "WHERE student_username=?",
                (count, _now(), student_username),
            )
        elif count > 0:
            execute_insert_update(
                "INSERT INTO quest_badge_counts (student_username, total_success_count, updated_at) "
                "VALUES (?, ?, ?)",
                (student_username, count, _now()),
            )
    except Exception as e:
        logger.warning(f"重算闯关徽章计数失败 user={student_username}: {e}")


STALE_QUEST_HOURS = 24


def sweep_stale_quests(username: str | None = None) -> int:
    """B3：把超过 STALE_QUEST_HOURS 仍未结算的"进行中"局置为放弃/过期（completed=-2，B4 语义）。

    超时结算原先只靠前端倒计时上报（/timeout）；页面崩溃、断网、后台标签被节流
    都会让局永远悬在 completed=0（实测有挂了 4 周的僵尸局，教师端"进行中"口径被污染）。
    已作答的局正常发奖（参与分按 quest_id 幂等，不会重复），零作答的局不发分。
    """
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(hours=STALE_QUEST_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    sql = ("SELECT id, student_username, answered_count, correct_count, score, total_questions "
           "FROM quest_records WHERE completed=0 AND created_at<=?")
    params: list[Any] = [cutoff]
    if username:
        sql += " AND student_username=?"
        params.append(username)
    rows = execute_query_dict(sql + " LIMIT 50", tuple(params)) or []
    n = 0
    for r in rows:
        # B4：超时未结算=放弃/过期（-2），与"答错失败"（-1）分开统计
        execute_insert_update(
            "UPDATE quest_records SET completed=-2, completed_at=? WHERE id=? AND completed=0",
            (_now(), r["id"]),
        )
        if (r["answered_count"] or 0) > 0:
            try:
                _award_quest_rewards(
                    r["student_username"], r["id"], r["correct_count"] or 0,
                    r["score"] or 0, answered_count=r["answered_count"],
                    total_q=int(r.get("total_questions") or 0) or None,
                )
            except Exception as e:
                logger.warning(f"清理僵尸局发奖失败 quest={r['id']}: {e}")
        n += 1
    if n:
        logger.info(f"闯关僵尸局清理: {n} 局超时判负")
    return n


async def quest_stale_sweep_loop():
    """B3：进程内每小时兜底清扫一次（与教学简报调度同模式）"""
    import asyncio as _a
    while True:
        try:
            await _a.to_thread(sweep_stale_quests)
        except Exception as e:
            logger.warning(f"闯关僵尸局定时清理失败: {e}")
        await _a.sleep(3600)


def _delete_quest_records(quest_ids: list[int]) -> tuple[int, set[str]]:
    """统一清理闯关记录、作答明细、积分流水、通知与徽章计数。"""
    ids = list(dict.fromkeys(int(x) for x in quest_ids if int(x) > 0))
    if not ids:
        return 0, set()
    placeholders = ",".join("?" for _ in ids)
    rows = execute_query_dict(
        f"SELECT id, student_username FROM quest_records WHERE id IN ({placeholders})",
        tuple(ids),
    )
    existing_ids = [int(r["id"]) for r in rows]
    students = {str(r["student_username"]) for r in rows}
    if not existing_ids:
        return 0, set()

    from backend.reward_engine import activity_reward_students, recompute_students
    affected = activity_reward_students([("quest", qid) for qid in existing_ids])
    str_ids = [str(qid) for qid in existing_ids]
    in_ids = ",".join("?" for _ in str_ids)

    from backend.database import get_connection
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            f"DELETE FROM quest_question_records WHERE quest_id IN ({placeholders})",
            tuple(existing_ids),
        )
        cur.execute(
            f"DELETE FROM activity_rewards WHERE activity_type='quest' AND activity_id IN ({in_ids})",
            tuple(str_ids),
        )
        cur.execute(
            f"DELETE FROM notifications WHERE source_type='quest' AND source_id IN ({in_ids})",
            tuple(str_ids),
        )
        cur.execute(
            f"DELETE FROM quest_records WHERE id IN ({placeholders})",
            tuple(existing_ids),
        )
        conn.commit()

    recompute_students(affected)
    for student in students:
        _recompute_quest_badge_count(student)
    logger.info(
        f"[闯关管理] 删除记录 {len(existing_ids)} 条 ids={existing_ids} "
        f"影响学生={len(students)}"
    )
    return len(existing_ids), students


@router.delete("/quest/admin/records/{quest_id}", summary="[教师] 删除闯关记录")
async def delete_quest_record(quest_id: int, request: Request):
    """教师/管理员删除指定的闯关记录及其题目（教师限任教班级）。"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可删除")

    record = execute_query_one(
        "SELECT id, student_username FROM quest_records WHERE id=?", (quest_id,)
    )
    if not record:
        raise HTTPException(status_code=404, detail="闯关记录不存在")
    if role == 1 and not check_teacher_access_to_student(
        user["username"], record["student_username"]
    ):
        raise HTTPException(status_code=403, detail="无权删除非任教班级的闯关记录")

    _delete_quest_records([quest_id])
    return {"success": True, "message": f"闯关记录 #{quest_id} 已删除"}


@router.post("/quest/admin/records/bulk-delete", summary="[教师] 批量删除闯关记录")
async def bulk_delete_quest_records(req: QuestBulkDeleteRequest, request: Request):
    """教师/管理员批量删除闯关记录；教师逐条校验任教范围。"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可删除")
    ids = list(dict.fromkeys(int(x) for x in req.ids if int(x) > 0))[:200]
    if not ids:
        raise HTTPException(status_code=400, detail="请选择至少一条闯关记录")

    placeholders = ",".join("?" for _ in ids)
    rows = execute_query_dict(
        f"SELECT id, student_username FROM quest_records WHERE id IN ({placeholders})",
        tuple(ids),
    )
    found = {int(r["id"]): str(r["student_username"]) for r in rows}
    allowed: list[int] = []
    failed: list[dict[str, Any]] = []
    for qid in ids:
        student = found.get(qid)
        if not student:
            failed.append({"id": qid, "reason": "记录不存在"})
            continue
        if role == 1 and not check_teacher_access_to_student(user["username"], student):
            failed.append({"id": qid, "reason": "不在任教班级"})
            continue
        allowed.append(qid)

    deleted, _students = _delete_quest_records(allowed)
    return {
        "success": True,
        "deleted": deleted,
        "failed": failed,
    }


# ═══════════════════════════════════════════════════════════
# 闯关题库管理（教师端 CRUD）
# ═══════════════════════════════════════════════════════════

class QuestBankCreate(BaseModel):
    """添加闯关题目请求"""
    category: str = "综合"
    question_text: str
    options: dict[str, str]
    correct_answer: str
    explanation: str = ""
    svg_content: str = ""
    has_svg: int = 0
    media_files: str = ""
    media_placeholders: str = ""


class QuestBankUpdate(BaseModel):
    """更新闯关题目请求"""
    category: str | None = None
    question_text: str | None = None
    options: dict[str, str] | None = None
    correct_answer: str | None = None
    explanation: str | None = None
    svg_content: str | None = None
    has_svg: int | None = None
    media_files: str | None = None
    media_placeholders: str | None = None


@router.get("/quest/admin/bank", summary="[教师] 获取闯关题库列表")
async def list_quest_bank(
    request: Request,
    category: str = Query("", description="分类筛选"),
    keyword: str = Query("", description="关键词搜索(题目)"),
    media: str = Query("", description="配图筛选: svg/image/placeholder/none"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    """教师/管理员查看闯关题库列表，支持筛选和分页"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可管理闯关题库")

    conditions: list[str] = []
    params: list[Any] = []

    if category:
        conditions.append("category = ?")
        params.append(category)
    if keyword:
        conditions.append("question_text LIKE ?")
        params.append(f"%{keyword}%")
    if media == "svg":
        conditions.append("has_svg=1")
    elif media == "image":
        conditions.append("(media_files IS NOT NULL AND media_files NOT IN ('', '[]'))")
    elif media == "placeholder":
        conditions.append("(media_placeholders IS NOT NULL AND media_placeholders NOT IN ('', '[]'))")
    elif media == "none":
        conditions.append("has_svg=0")
        conditions.append("(media_files IS NULL OR media_files IN ('', '[]'))")
        conditions.append("(media_placeholders IS NULL OR media_placeholders IN ('', '[]'))")

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    count_row = execute_query_one(
        f"SELECT COUNT(*) as cnt FROM quest_question_bank {where}",
        tuple(params),
    )
    total = count_row["cnt"] if count_row else 0

    offset = (page - 1) * page_size
    rows = execute_query_dict(
        f"""SELECT id, category, question_text, options, correct_answer, explanation,
                   used_count, svg_content, has_svg, media_files, media_placeholders,
                   created_at
           FROM quest_question_bank {where}
           ORDER BY id DESC
           LIMIT ? OFFSET ?""",
        tuple(params + [page_size, offset]),
    )

    questions = []
    for r in rows:
        # 解析 JSON 字符串字段
        media_files = r.get("media_files", "")
        if isinstance(media_files, str):
            try: media_files = json.loads(media_files) if media_files else []
            except: media_files = []
        media_placeholders = r.get("media_placeholders", "")
        if isinstance(media_placeholders, str):
            try: media_placeholders = json.loads(media_placeholders) if media_placeholders else []
            except: media_placeholders = []
        questions.append({
            "id": r["id"],
            "category": r["category"],
            "question_text": r["question_text"],
            "options": json.loads(r["options"]) if isinstance(r["options"], str) else r["options"],
            "correct_answer": r["correct_answer"],
            "explanation": r["explanation"],
            "used_count": r["used_count"],
            "svg_content": r.get("svg_content", ""),
            "has_svg": r.get("has_svg", 0),
            "media_files": media_files,
            "media_placeholders": media_placeholders,
            "created_at": r["created_at"],
        })

    # 同时返回分类列表供筛选
    categories = execute_query_dict(
        "SELECT category, COUNT(*) as cnt FROM quest_question_bank GROUP BY category ORDER BY cnt DESC"
    )

    return {
        "questions": questions,
        "total": total,
        "page": page,
        "page_size": page_size,
        "categories": [{"name": c["category"], "count": c["cnt"]} for c in categories],
    }


@router.get("/quest/admin/bank/{question_id}", summary="[教师] 获取单道闯关题")
async def get_quest_bank_question(question_id: int, request: Request):
    """获取单道闯关题库题目详情"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可查看闯关题库")

    row = execute_query_one(
        "SELECT * FROM quest_question_bank WHERE id=?",
        (question_id,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="题目不存在")

    result = dict(row)
    if isinstance(result.get("options"), str):
        result["options"] = json.loads(result["options"])
    for field in ["media_files", "media_placeholders"]:
        val = result.get(field, "")
        if isinstance(val, str):
            try: result[field] = json.loads(val) if val else []
            except: result[field] = []
    return result


@router.post("/quest/admin/bank", summary="[教师] 添加闯关题")
async def create_quest_bank_question(req: QuestBankCreate, request: Request):
    """教师手动添加一道闯关题到题库"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可添加")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    options_json = json.dumps(req.options, ensure_ascii=False)

    # 检查是否已存在相同题目
    existing = execute_query_one(
        "SELECT id FROM quest_question_bank WHERE question_text=?",
        (req.question_text,),
    )
    if existing:
        raise HTTPException(status_code=400, detail="该题目已存在于题库中")

    qid = execute_insert_update(
        """INSERT INTO quest_question_bank
           (category, question_text, options, correct_answer, explanation,
            used_count, created_at, svg_content, has_svg, media_files, media_placeholders)
           VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)""",
        (req.category, req.question_text, options_json, req.correct_answer,
         req.explanation, now,
         req.svg_content, req.has_svg, req.media_files, req.media_placeholders),
    )

    return {"id": qid, "message": "添加成功"}


@router.put("/quest/admin/bank/{question_id}", summary="[教师] 更新闯关题")
async def update_quest_bank_question(question_id: int, req: QuestBankUpdate, request: Request):
    """更新闯关题库中的题目"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可编辑")

    # 带上 media_files：删除闯关题时要靠它精确清理"历史平铺目录"里的旧配图
    row = execute_query_one(
        "SELECT id, media_files FROM quest_question_bank WHERE id=?",
        (question_id,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="题目不存在")

    updates: list[str] = []
    params: list[Any] = []

    for field in ["category", "question_text", "correct_answer", "explanation",
                   "svg_content", "has_svg", "media_files", "media_placeholders"]:
        val = getattr(req, field, None)
        if val is not None:
            updates.append(f"{field} = ?")
            params.append(val)

    if req.options is not None:
        updates.append("options = ?")
        params.append(json.dumps(req.options, ensure_ascii=False))

    if not updates:
        raise HTTPException(status_code=400, detail="没有需要更新的字段")

    params.append(question_id)
    execute_insert_update(
        f"UPDATE quest_question_bank SET {', '.join(updates)} WHERE id=?",
        tuple(params),
    )

    return {"success": True, "message": "更新成功"}


@router.delete("/quest/admin/bank/{question_id}", summary="[教师] 删除闯关题")
async def delete_quest_bank_question(question_id: int, request: Request):
    """删除闯关题库中的一道题"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可删除")

    deleted, failed = _delete_quest_bank_questions([question_id])
    if not deleted:
        reason = failed[0]["reason"] if failed else "题目不存在"
        raise HTTPException(status_code=404, detail=reason)

    return {"success": True, "message": "删除成功"}


def _delete_quest_bank_questions(question_ids: list[int]) -> tuple[int, list[dict[str, Any]]]:
    """批量删除题库题目并清理各自配图，返回 (删除数, 失败明细)。"""
    ids = list(dict.fromkeys(int(x) for x in question_ids if int(x) > 0))
    if not ids:
        return 0, []

    placeholders = ",".join("?" for _ in ids)
    rows = execute_query_dict(
        f"SELECT id, media_files FROM quest_question_bank WHERE id IN ({placeholders})",
        tuple(ids),
    )
    found = {int(r["id"]): r for r in rows}
    failed: list[dict[str, Any]] = []
    deletable: list[int] = []
    for qid in ids:
        if qid not in found:
            failed.append({"id": qid, "reason": "题目不存在"})
        else:
            deletable.append(qid)

    if not deletable:
        return 0, failed

    del_placeholders = ",".join("?" for _ in deletable)
    execute_insert_update(
        f"DELETE FROM quest_question_bank WHERE id IN ({del_placeholders})",
        tuple(deletable),
    )

    # 清理配图：闯关自己的命名空间整目录删；历史平铺目录只删本题 manifest 记过的文件。
    # 不能 rmtree(question_media/<id>)，闯关与题库各自独立自增 id，同号会误删他人配图。
    for qid in deletable:
        try:
            removed = cleanup_quest_media(qid, found[qid].get("media_files"))
            if removed:
                logger.info(f"闯关题 {qid} 配图已清理: {removed} 项")
        except Exception as e:
            logger.warning(f"清理闯关题配图失败 (id={qid}): {e}")

    logger.info(f"[闯关管理] 删除题库题目 {len(deletable)} 条 ids={deletable}")
    return len(deletable), failed


@router.post("/quest/admin/bank/bulk-delete", summary="[教师] 批量删除闯关题")
async def bulk_delete_quest_bank_questions(req: QuestBulkDeleteRequest, request: Request):
    """教师/管理员批量删除题库题目，逐条清理配图。"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可删除")
    ids = list(dict.fromkeys(int(x) for x in req.ids if int(x) > 0))[:200]
    if not ids:
        raise HTTPException(status_code=400, detail="请选择至少一道题目")

    deleted, failed = _delete_quest_bank_questions(ids)
    return {"success": True, "deleted": deleted, "failed": failed}


@router.post("/quest/admin/bank/ai-generate", summary="[教师] AI批量生题")
async def ai_generate_quest_bank_questions(request: Request, body: dict):
    """AI 批量生成题目并自动存入题库"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    count = body.get("count", 1)
    if count < 1 or count > 20:
        raise HTTPException(status_code=400, detail="生成数量范围为 1~20")

    username = user.get("username", "")
    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，请在系统配置中设置")

    # 查询题库已有分类作为 used_categories
    existing = execute_query(
        "SELECT DISTINCT category FROM quest_question_bank"
    )
    used_categories = [row[0] for row in existing] if existing else []

    questions = await _batch_generate(api_key, count, used_categories, 1, 0)

    saved = 0
    for q in questions:
        if isinstance(q, Exception):
            continue
        try:
            _save_question_to_bank(q)
            saved += 1
        except Exception:
            continue

    return {"success": True, "saved": saved, "total": len(questions)}


# ═══════════════════════════════════════════════════════════
# 闯关题库配图管理（教师端）
# ═══════════════════════════════════════════════════════════


def _loads_options(raw: Any) -> dict[str, Any]:
    """闯关题的 options 存的是 JSON 文本，坏值一律回空字典（验算跳过即可，不能抛）"""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _get_quest_bank_question(question_id: int) -> dict[str, Any]:
    """获取闯关题库单题并校验存在"""
    row = execute_query_one(
        "SELECT * FROM quest_question_bank WHERE id=?", (question_id,)
    )
    if not row:
        raise HTTPException(status_code=404, detail="题目不存在")
    return row


@router.post("/quest/admin/bank/{question_id}/generate-svg", summary="[教师] 生成SVG配图")
async def quest_bank_generate_svg(question_id: int, request: Request):
    """为闯关题库题目生成 SVG 配图（统一安全清洗）"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    row = _get_quest_bank_question(question_id)
    api_key, _ = get_api_keys(user["username"])
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置")

    prompt = SVG_GENERATE_SPEC_PROMPT.format(
        description=row["question_text"],
        subject=row.get("category", "百科")
    )
    # 注意：不注入技能 — 技能的结构化输出指令与 JSON 格式要求冲突
    try:
        # 同步 AI 调用放线程里跑, 避免阻塞事件循环（同闯关出题口径）
        text = await asyncio.to_thread(call_ai_sync_direct, prompt, api_key, json_mode=True)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"AI 生成 SVG 失败: {str(e)}")

    # 与题库「重新生成 SVG」同一条链路：模型优先回 figure_spec，像素由后端确定性
    # 渲染，再用同一道质量闸。以前这里只做安全清洗、模型手绘什么就存什么，于是
    # 同一道错题在题库里被拦住、在闯关里却照样出图 —— 两个入口两套标准。
    from backend.ai_json import try_parse
    from backend.question_media import resolve_svg

    payload = try_parse(text)
    if isinstance(payload, dict) and ("figure_spec" in payload or "svg_code" in payload):
        figure_spec, hand_drawn = payload.get("figure_spec"), payload.get("svg_code")
    else:
        figure_spec, hand_drawn = None, extract_svg(text)

    notes: list[str] = []
    svg_code = resolve_svg({
        "figure_spec": figure_spec,
        "svg_code": hand_drawn,
        "question": row["question_text"],
        "options": _loads_options(row.get("options")),
        "answer": row.get("correct_answer") or "",
    }, notes=notes)
    for note in notes:
        logger.info("闯关配图处理 qid=%s: %s", question_id, note)
    if not svg_code:
        reason = next((n for n in notes if "拒收" in n), "")
        raise HTTPException(
            status_code=422 if reason else 502,
            detail=(reason.replace("配图被拒收：", "配图与题目不符，已拒收：")
                    + "。请修正题目数据后重试" if reason else
                    "AI 未能生成有效的 SVG 代码"),
        )

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_insert_update(
        "UPDATE quest_question_bank SET svg_content=?, has_svg=1 WHERE id=?",
        (svg_code, question_id),
    )

    return {"message": "SVG 配图已生成", "svg_code": svg_code}


@router.post("/quest/admin/bank/{question_id}/generate-image", summary="[教师] 万相生图")
async def quest_bank_generate_image(question_id: int, request: Request):
    """为闯关题库题目生成 AI 配图"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    row = _get_quest_bank_question(question_id)
    if not get_config_value("IMAGE_GEN_ENABLED", True):
        raise HTTPException(status_code=400, detail="系统未开启 AI 生图功能（系统配置 → IMAGE_GEN_ENABLED）")

    q_text = (row.get("question_text") or "")[:200]
    if len(q_text) < 10:
        raise HTTPException(status_code=400, detail="题干过短，无法生成配图")

    prompt = IMAGE_GEN_PROMPT_TEMPLATE.format(
        subject=row.get("category", "百科") or "通用",
        purpose="示意图",
        description=f"与「{q_text}」相关的教学插图",
    )

    from backend.api.image_gen_service import generate_and_save_image

    media_dir = ensure_media_dir(SOURCE_QUEST, question_id)
    errors: list[str] = []
    local_path = await generate_and_save_image(prompt, media_dir, error_sink=errors)
    if not local_path:
        reason = (errors[0] if errors else "生图服务未返回图片")[:180]
        logger.warning(f"闯关配图失败 (id={question_id}): {reason}")
        raise HTTPException(status_code=502, detail=f"AI 生图失败：{reason}")

    relative_url = url_for(SOURCE_QUEST, question_id, Path(local_path).name)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    media_files = normalize_media_files(row.get("media_files"))
    placeholders = [ph for ph in _quest_rows(row.get("media_placeholders")) if isinstance(ph, dict)]
    key = "wanxiang"
    existing = next((f for f in media_files if f.get("key") == key), None)
    if existing:
        old_url = existing.get("url") or ""
        if old_url and old_url != relative_url:
            delete_media_file(old_url, SOURCE_QUEST, question_id)   # 新图已落盘，才清旧图
        existing.update({"url": relative_url, "type": "image",
                         "alt": q_text[:100], "created_at": now})
    else:
        media_files.append({
            "key": key, "type": "image", "url": relative_url,
            "alt": q_text[:100], "created_at": now,
        })

    placeholders = attach_media(placeholders, media_files)

    execute_insert_update(
        "UPDATE quest_question_bank SET media_placeholders=?, media_files=? WHERE id=?",
        (dump_json(placeholders), dump_json(media_files), question_id),
    )
    return {"message": "配图已生成", "url": relative_url, "key": key,
            "media_summary": media_summary(placeholders, media_files)}


@router.post("/quest/admin/bank/{question_id}/generate-media/{placeholder_key}", summary="[教师] 占位符生图")
async def quest_bank_generate_media(question_id: int, placeholder_key: str, request: Request):
    """为闯关题目的占位符生成图片"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    row = _get_quest_bank_question(question_id)
    if not get_config_value("IMAGE_GEN_ENABLED", True):
        raise HTTPException(status_code=400, detail="系统未开启 AI 生图功能（系统配置 → IMAGE_GEN_ENABLED）")

    placeholders = [ph for ph in _quest_rows(row.get("media_placeholders")) if isinstance(ph, dict)]
    target = next((ph for ph in placeholders if ph.get("key") == placeholder_key), None)
    if not target:
        raise HTTPException(status_code=404, detail="占位符不存在")

    description = str(target.get("description") or "").strip()
    if not description:
        raise HTTPException(status_code=400,
                            detail="该占位符缺少图片描述，请改用「万相生图」或直接上传图片")

    prompt = IMAGE_GEN_PROMPT_TEMPLATE.format(
        subject=row.get("category", "百科") or "通用",
        purpose=target.get("purpose") or "示意图",
        description=description,
    )

    from backend.api.image_gen_service import generate_and_save_image

    media_dir = ensure_media_dir(SOURCE_QUEST, question_id)
    media_files = normalize_media_files(row.get("media_files"))

    errors: list[str] = []
    local_path = await generate_and_save_image(prompt, media_dir, error_sink=errors)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if not local_path:
        target["status"] = "failed"
        execute_insert_update(
            "UPDATE quest_question_bank SET media_placeholders=? WHERE id=?",
            (dump_json(placeholders), question_id),
        )
        reason = (errors[0] if errors else "生图服务未返回图片")[:180]
        logger.warning(f"闯关占位符生图失败 (id={question_id} key={placeholder_key}): {reason}")
        raise HTTPException(status_code=502, detail=f"AI 生图失败：{reason}")

    relative_url = url_for(SOURCE_QUEST, question_id, Path(local_path).name)

    old_entry = next((f for f in media_files if f.get("key") == placeholder_key), None)
    if old_entry:
        old_url = old_entry.get("url") or ""
        if old_url and old_url != relative_url:
            delete_media_file(old_url, SOURCE_QUEST, question_id)
        old_entry.update({"url": relative_url, "type": "image",
                          "alt": description[:300], "created_at": now})
    else:
        media_files.append({
            "key": placeholder_key, "type": "image", "url": relative_url,
            "alt": description[:300], "created_at": now,
        })

    target["status"] = "generated"
    execute_insert_update(
        "UPDATE quest_question_bank SET media_placeholders=?, media_files=? WHERE id=?",
        (dump_json(placeholders), dump_json(media_files), question_id),
    )
    return {"message": "图片已生成", "url": relative_url,
            "placeholder_key": placeholder_key, "status": "generated"}


@router.post("/quest/admin/bank/{question_id}/upload-media/{placeholder_key}", summary="[教师] 上传图片")
async def quest_bank_upload_media(
    question_id: int, placeholder_key: str,
    request: Request, file: UploadFile = File(...),
):
    """上传图片替换闯关题目的占位符"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    row = _get_quest_bank_question(question_id)

    name = file.filename or ""
    declared_ext = ("." + name.rsplit(".", 1)[-1]).lower() if "." in name else ""
    allowed = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp'}
    if declared_ext not in allowed:
        raise HTTPException(status_code=400, detail=f"不支持的图片格式: {declared_ext or '（无扩展名）'}")

    max_size_mb = get_config_value("MAX_IMAGE_SIZE_MB", 5)
    max_size = max_size_mb * 1024 * 1024
    content = await file.read()
    if len(content) > max_size:
        raise HTTPException(status_code=400, detail=f"图片大小超过 {max_size_mb}MB 限制")

    # 按字节魔数判定真实格式，改名成 .png 的非图片文件进不来
    from backend.api.image_gen_service import _sniff_image_format
    import uuid

    fmt = _sniff_image_format(content)
    if not fmt:
        raise HTTPException(status_code=400, detail="上传内容不是可识别的图片文件")
    ext = ".jpg" if fmt == "jpg" else f".{fmt}"

    content, _rotated = await asyncio.to_thread(
        normalize_image_bytes, content, label=file.filename or "")

    media_dir = ensure_media_dir(SOURCE_QUEST, question_id)
    file_id = uuid.uuid4().hex
    save_path = media_dir / f"{file_id}{ext}"
    try:
        save_path.write_bytes(content)
    except OSError as e:
        logger.warning(f"闯关配图上传写盘失败 (id={question_id}): {e}")
        raise HTTPException(status_code=500, detail="配图保存失败，请稍后重试")

    placeholders = [ph for ph in _quest_rows(row.get("media_placeholders")) if isinstance(ph, dict)]
    target = next((ph for ph in placeholders if ph.get("key") == placeholder_key), None)
    if target:
        target["status"] = "uploaded"

    relative_url = url_for(SOURCE_QUEST, question_id, save_path.name)
    alt_text = (target.get("description") if target else "") or (file.filename or "上传图片")
    media_files = normalize_media_files(row.get("media_files"))
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    file_entry = next((f for f in media_files if f.get("key") == placeholder_key), None)
    if file_entry:
        old_url = file_entry.get("url") or ""
        if old_url and old_url != relative_url:
            delete_media_file(old_url, SOURCE_QUEST, question_id)
        file_entry.update({"url": relative_url, "type": "image",
                           "alt": str(alt_text)[:300], "created_at": now})
    else:
        media_files.append({
            "key": placeholder_key, "type": "image", "url": relative_url,
            "alt": str(alt_text)[:300], "created_at": now,
        })

    placeholders = attach_media(placeholders, media_files)

    execute_insert_update(
        "UPDATE quest_question_bank SET media_placeholders=?, media_files=? WHERE id=?",
        (dump_json(placeholders), dump_json(media_files), question_id),
    )
    return {"message": "图片上传成功", "url": relative_url,
            "placeholder_key": placeholder_key, "status": "uploaded"}


@router.delete("/quest/admin/bank/{question_id}/svg", summary="[教师] 删除SVG配图")
async def quest_bank_delete_svg(question_id: int, request: Request):
    """删除闯关题目的 SVG 配图"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")
    _get_quest_bank_question(question_id)
    execute_insert_update(
        "UPDATE quest_question_bank SET svg_content='', has_svg=0 WHERE id=?",
        (question_id,),
    )
    return {"message": "SVG 配图已删除"}


@router.delete("/quest/admin/bank/{question_id}/media/{placeholder_key}", summary="[教师] 删除配图")
async def quest_bank_delete_media(question_id: int, placeholder_key: str, request: Request):
    """删除闯关题目的配图（先改库再删文件，避免 manifest 指向已消失的文件）"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    row = _get_quest_bank_question(question_id)

    placeholders = [ph for ph in _quest_rows(row.get("media_placeholders")) if isinstance(ph, dict)]
    target = next((ph for ph in placeholders if ph.get("key") == placeholder_key), None)
    if target:
        target["status"] = "pending"

    old_files = normalize_media_files(row.get("media_files"))
    media_files = [f for f in old_files if f.get("key") != placeholder_key]

    execute_insert_update(
        "UPDATE quest_question_bank SET media_placeholders=?, media_files=? WHERE id=?",
        (dump_json(placeholders), dump_json(media_files), question_id),
    )

    deleted_file = next((f for f in old_files if f.get("key") == placeholder_key), None)
    if deleted_file:
        delete_media_file(deleted_file.get("url", ""), SOURCE_QUEST, question_id)

    return {"message": "配图已删除", "placeholder_key": placeholder_key,
            "media_summary": media_summary(placeholders, media_files)}


def _quest_rows(raw: Any) -> list[Any]:
    """读取闯关题的 media_placeholders（JSON 字符串或列表），脏数据不抛异常"""
    from backend.question_media import _as_list
    return _as_list(raw)


# ── 内部辅助 ──

def _get_quest(quest_id: int, username: str) -> dict[str, Any]:
    """获取闯关记录并校验所有权"""
    quest = execute_query_one(
        """SELECT * FROM quest_records WHERE id=? AND student_username=?""",
        (quest_id, username),
    )
    if not quest:
        raise HTTPException(status_code=404, detail="闯关记录不存在")
    return quest


def _award_quest_rewards(student_username: str, quest_id: int,
                          correct_count: int, total_score: int,
                          answered_count: int = 1, success: bool = False,
                          total_q: int | None = None):
    """发放闯关奖励。

    - answered_count=0 的局（开了题一题没答就放弃）不发参与分——"开局即走"不再是刷分路径；
    - success=True（completed=1 通关）才累计闯关徽章计数，与 stats.success_count
      和删除记录后的重算口径完全一致（B2：同一学生的徽章数不会再凭空变小）。
    """
    quest_id_str = str(quest_id)

    # 1. 参与基础分：每轮一次，幂等键就是本轮 quest_id。
    # 旧口径"每天只发一次"与学生端公布的规则（每次闯关 +1）自相矛盾：
    # 学生做第二轮确实没有那 1 分，又没有任何提示。防刷改由每日额度池负责。
    if answered_count > 0:
        try:
            award_participation(
                student_username=student_username,
                activity_type="quest",
                activity_id=quest_id_str,
                activity_title=f"知识闯关 #{quest_id}",
            )
        except Exception as e:
            logger.warning(f"发放闯关参与分失败: {e}")

    # 2. 成绩等级奖励
    if correct_count > 0:
        try:
            award_grade(
                student_username=student_username,
                activity_type="quest",
                activity_id=quest_id_str,
                score=float(correct_count),
                total_score=float(total_q or _max_questions()),
                activity_title=f"知识闯关 #{quest_id}",
            )
        except Exception as e:
            logger.warning(f"发放闯关成绩奖励失败: {e}")

    # 3/4. 徽章检测：新解锁的记进本场明细，结算页直接展示"刚解锁了什么"
    unlocked: list[dict[str, Any]] = []
    if success and correct_count >= 1:
        try:
            new_count = _increment_badge_count(student_username)
            for b in _check_milestone_badges(student_username, new_count):
                unlocked.append({"id": b.get("id"), "name": b.get("name"),
                                 "emoji": b.get("emoji", "🏅"), "kind": "milestone"})
        except Exception as e:
            logger.warning(f"发放闯关徽章失败: {e}")

    try:
        for b in _check_honor_badges(student_username, correct_count):
            unlocked.append({"id": b.get("id"), "name": b.get("name"),
                             "emoji": "🏅", "kind": "honor"})
    except Exception as e:
        logger.warning(f"检测荣誉徽章失败: {e}")
    if unlocked:
        try:
            execute_insert_update("UPDATE quest_records SET unlocked_json=? WHERE id=?",
                                  (json.dumps(unlocked, ensure_ascii=False), quest_id))
        except Exception as e:
            logger.warning(f"记录本场解锁徽章失败: {e}")

    # 5. 称号升级检测（由 reward_engine 自动触发）
    try:
        update_student_total(student_username)
    except Exception as e:
        logger.warning(f"更新学生总积分失败: {e}")

    # 6. 徽章检测（现有徽章系统）
    try:
        check_and_unlock_badges(student_username)
    except Exception as e:
        logger.warning(f"检测现有徽章失败: {e}")


@router.post("/quest/admin/bank/{question_id}/media/{placeholder_key}/rotate", summary="[教师] 旋转配图")
async def quest_bank_rotate_media(
    question_id: int,
    placeholder_key: str,
    request: Request,
    payload: dict[str, Any] = Body(...),
):
    """闯关题库配图的手动旋转兜底（90/180/270 度）。"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    try:
        degrees = int(payload.get("degrees") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="旋转角度不合法")
    if abs(degrees) not in (90, 180, 270):
        raise HTTPException(status_code=400, detail="只支持旋转 90/180/270 度")

    row = _get_quest_bank_question(question_id)
    media_files = normalize_media_files(row.get("media_files"))
    entry = next((f for f in media_files if f.get("key") == placeholder_key), None)
    if not entry or not str(entry.get("url") or ""):
        raise HTTPException(status_code=404, detail="该配图不存在")

    old_url = str(entry["url"])
    path = resolve_media_path(old_url, question_id)
    if not path:
        raise HTTPException(status_code=404, detail="配图文件不存在，可能已被清理")

    ok = await asyncio.to_thread(rotate_image_file, path, degrees)
    if not ok:
        raise HTTPException(status_code=400, detail="旋转失败：仅支持 JPEG/PNG/WebP 静态图")

    new_url = versioned_url(old_url, datetime.now().strftime("%Y%m%d%H%M%S%f"))
    entry["url"] = new_url
    execute_insert_update(
        "UPDATE quest_question_bank SET media_files=? WHERE id=?",
        (dump_json(media_files), question_id),
    )
    return {"message": "配图已旋转", "url": new_url, "placeholder_key": placeholder_key,
            "degrees": degrees}
