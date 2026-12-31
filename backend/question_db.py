"""
试题库数据库连接管理
独立于 smartkb.db，使用单独的 questions.db 文件
"""
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from typing import Any

from backend.config import DB_DIR
from backend.logger import logger

# 数据库文件路径：落在 DB_DIR（Web 版 = <项目根>/backend，桌面版 = <userData>/backend）
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DB_DIR / "questions.db"


def init_question_db():
    """初始化试题库数据库（如果表不存在则创建）"""
    try:
        with get_connection() as conn:
            c = conn.cursor()

            # ── 试题库表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS question_bank (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                type TEXT NOT NULL,              -- single|multiple|true_false|short|fill|essay|subjective
                question_text TEXT NOT NULL,
                options TEXT,                    -- JSON，选择题: {"A":"选项","B":"选项",...}
                correct_answer TEXT NOT NULL,    -- 单选:"A"; 多选:"A,B,C"; 判断:"对"/"错"; 简答:参考答案
                explanation TEXT,
                knowledge_points TEXT,           -- 知识点标签（逗号分隔）
                subject TEXT DEFAULT '',         -- 信息技术 / 通用技术
                difficulty TEXT DEFAULT 'medium', -- easy | medium | hard
                creator_username TEXT NOT NULL,
                creator_name TEXT DEFAULT '',
                source TEXT DEFAULT 'ai',        -- ai | manual
                status TEXT DEFAULT 'active',    -- active | deleted
                created_at TEXT,
                updated_at TEXT
            )""")

            # 索引
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qb_type ON question_bank(type)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qb_creator ON question_bank(creator_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qb_knowledge ON question_bank(knowledge_points)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qb_status ON question_bank(status)")
                # 列表默认按创建时间倒序；没有这个索引时每次翻页都要临时排序
                c.execute("CREATE INDEX IF NOT EXISTS idx_qb_created ON question_bank(created_at DESC)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qb_subject ON question_bank(subject)")
            except sqlite3.OperationalError:
                pass

            # 题库创建者归属审计：转移/归档留痕
            c.execute("""CREATE TABLE IF NOT EXISTS question_bank_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL,
                from_username TEXT DEFAULT '',
                to_username TEXT DEFAULT '',
                question_ids TEXT DEFAULT '',
                affected_count INTEGER DEFAULT 0,
                operator TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )""")

            # ── 多媒体/公式配图字段迁移 ──
            for col in ['svg_content', 'has_svg', 'media_placeholders', 'media_files']:
                try:
                    if col == 'has_svg':
                        c.execute(f"ALTER TABLE question_bank ADD COLUMN {col} INTEGER DEFAULT 0")
                    else:
                        c.execute(f"ALTER TABLE question_bank ADD COLUMN {col} TEXT DEFAULT ''")
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # ── S-GRADING(C4): 每题"评分要点/给分分配"(可选), 批改 prompt 优先按它逐条计分 ──
            try:
                c.execute("ALTER TABLE question_bank ADD COLUMN rubric TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass  # 字段已存在

            # ── 考试表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS exams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                subject TEXT DEFAULT '',
                duration INTEGER DEFAULT 45,
                total_score REAL DEFAULT 100,
                pass_score REAL DEFAULT 60,
                shuffle_questions INTEGER DEFAULT 1,
                shuffle_options INTEGER DEFAULT 1,
                show_result_immediately INTEGER DEFAULT 0,
                max_attempts INTEGER DEFAULT 1,
                start_time TEXT,
                end_time TEXT,
                status TEXT DEFAULT 'draft',
                creator_username TEXT NOT NULL,
                creator_name TEXT DEFAULT '',
                created_at TEXT,
                updated_at TEXT,
                school_name TEXT DEFAULT '',
                semester TEXT DEFAULT ''
            )""")

            # ── 字段迁移：exams 新增试卷抬头信息（兼容旧表）──
            # 学校名与学期此前只存在于导出请求的 query 参数里，从不落库：老师每次导出
            # 都要重填，而页面顶部的"快捷导出"干脆不传 —— 同一份卷子从两个入口导出
            # 会得到不同的页眉。
            for col_def in [
                ("school_name", "TEXT DEFAULT ''"),
                ("semester", "TEXT DEFAULT ''"),
                # 考试列表的手动排序（NULL=未调整，保持"新的在前"）
                ("sort_order", "INTEGER DEFAULT NULL"),
            ]:
                try:
                    c.execute(f"ALTER TABLE exams ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # ── 考试-试题关联表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS exam_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                sort_order INTEGER DEFAULT 0,
                score REAL DEFAULT 5,
                FOREIGN KEY (exam_id) REFERENCES exams(id),
                FOREIGN KEY (question_id) REFERENCES question_bank(id)
            )""")

            # ── 考试记录表（学生答题记录） ──
            c.execute("""CREATE TABLE IF NOT EXISTS exam_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                student_name TEXT DEFAULT '',
                started_at TEXT,
                submitted_at TEXT,
                status TEXT DEFAULT 'in_progress',
                score REAL DEFAULT 0,
                total_score REAL DEFAULT 0,
                answers TEXT,
                auto_graded INTEGER DEFAULT 0,
                graded_by TEXT DEFAULT '',          -- 批改人: 'ai' | 教师用户名
                grading_details TEXT DEFAULT '',    -- AI 详细批改结果 JSON（含多维评分、评语等）
                teacher_reviewed INTEGER DEFAULT 0, -- 教师是否已复核
                teacher_score REAL DEFAULT -1,      -- 教师手动调整后的分数（-1 表示未调整）
                teacher_comment TEXT DEFAULT '',    -- 教师评语
                FOREIGN KEY (exam_id) REFERENCES exams(id)
            )""")

            # 索引
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_exam_creator ON exams(creator_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_exam_status ON exams(status)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_eq_exam ON exam_questions(exam_id)")
                # 题库列表按 question_id IN (...) 查引用；没有它只能全表扫
                c.execute("CREATE INDEX IF NOT EXISTS idx_eq_question ON exam_questions(question_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ea_exam ON exam_attempts(exam_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ea_student ON exam_attempts(student_username)")
            except sqlite3.OperationalError:
                pass

            # ── 同一份卷子不允许同一道题出现两次 ──
            # 业务层已在事务里二次查重，这条唯一索引是并发下的最后一道闸：
            # 两个请求同时点「自动选题」时，只靠"先 SELECT 再 INSERT"是会双双通过的。
            # 老库若已有历史重复行，建唯一索引会失败 —— 降级为普通索引并记日志，
            # 绝不在迁移里静默删教师卷子上的题（那是破坏性动作，需要人工确认）。
            try:
                c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_eq_exam_question ON exam_questions(exam_id, question_id)")
            except sqlite3.OperationalError:
                logger.warning("exam_questions(exam_id,question_id) 存在历史重复题，唯一索引未建成；"
                               "请在「管理题目」里移除重复题后重启")
                try:
                    c.execute("CREATE INDEX IF NOT EXISTS idx_eq_exam_question_qid ON exam_questions(exam_id, question_id)")
                except sqlite3.OperationalError:
                    pass

            # ── 字段迁移：exam_attempts 新增字段 ──
            for col_def in [
                ("graded_by", "TEXT DEFAULT ''"),
                ("grading_details", "TEXT DEFAULT ''"),
                ("teacher_reviewed", "INTEGER DEFAULT 0"),
                ("teacher_score", "REAL DEFAULT -1"),
                ("teacher_comment", "TEXT DEFAULT ''"),
                # S-GRADING(P2): 主观题转入后台批量批改的标记(status 仍为 submitted,
                # 不影响「按 status 统计已交人数/未交名单」的一堆查询)
                ("ai_pending", "INTEGER DEFAULT 0"),
                # S-GRADING(P3): 结算幂等标记。后台批改器在多进程下会把同一份答卷收敛两遍
                # (2026-09-22 实例: 学生与教师各收到 2 条完全相同的成绩通知),
                # _settle_exam_attempt 用 "空串 → 时间戳" 的 CAS 抢占保证只结算一次。
                ("settled_at", "TEXT DEFAULT ''"),
                # B1 考试完整性: 中途答案草稿。单独成列而不是复用 answers ——
                # answers 只在交卷时写入，「已交人数/未交名单/AI 批改扫描」全按
                # status + answers 口径统计，混用会污染这些查询。
                ("draft_answers", "TEXT DEFAULT ''"),
                ("draft_saved_at", "TEXT DEFAULT ''"),
            ]:
                try:
                    c.execute(f"ALTER TABLE exam_attempts ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在
            # S-GRADING: 后台批改器扫描待判答卷, 用部分索引避免全表扫
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ea_ai_pending "
                          "ON exam_attempts(submitted_at) WHERE ai_pending=1")
            except sqlite3.OperationalError:
                pass

            # ── 字段迁移：exams 新增目标范围字段 ──
            for col_def in [
                ("target_scope", "TEXT DEFAULT 'teacher_classes'"),
                ("target_grade", "TEXT DEFAULT ''"),
                ("target_class", "TEXT DEFAULT ''"),
                ("target_users", "TEXT DEFAULT ''"),
            ]:
                try:
                    c.execute(f"ALTER TABLE exams ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_exam_target ON exams(target_scope, target_grade, target_class)")
            except sqlite3.OperationalError:
                pass

            # ── 同步练习：练习任务表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS practice_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                knowledge_points TEXT NOT NULL,
                creator_username TEXT NOT NULL,
                subject TEXT DEFAULT '信息科技',
                question_count INTEGER DEFAULT 0,
                total_score INTEGER DEFAULT 0,
                target_grade TEXT DEFAULT '',
                target_class TEXT DEFAULT '',
                target_students TEXT DEFAULT '',
                source TEXT DEFAULT 'teacher',
                status TEXT DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("ALTER TABLE practice_sessions ADD COLUMN target_students TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE practice_sessions ADD COLUMN target_scope TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE practice_sessions ADD COLUMN target_users TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE practice_sessions ADD COLUMN source TEXT DEFAULT 'teacher'")
            except sqlite3.OperationalError:
                pass
            # 手动排序（NULL=未调整，列表仍按 created_at DESC）
            try:
                c.execute("ALTER TABLE practice_sessions ADD COLUMN sort_order INTEGER DEFAULT NULL")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ps_creator ON practice_sessions(creator_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ps_target ON practice_sessions(target_grade, target_class)")
            except sqlite3.OperationalError:
                pass

            # ── 同步练习：练习题目关联表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS practice_session_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                sort_order INTEGER DEFAULT 0,
                score INTEGER DEFAULT 10
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_psq_session ON practice_session_questions(session_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_psq_question ON practice_session_questions(question_id)")
            except sqlite3.OperationalError:
                pass

            # ── 同步练习：学生答题记录表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS practice_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                answers TEXT NOT NULL,
                score INTEGER DEFAULT 0,
                total_score INTEGER DEFAULT 0,
                status TEXT DEFAULT 'submitted',
                submitted_at TEXT NOT NULL,
                UNIQUE(session_id, student_username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_pa_student ON practice_attempts(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_pa_session ON practice_attempts(session_id)")
            except sqlite3.OperationalError:
                pass
            # ── 字段迁移：practice_attempts 教师复核字段(S-GRADE, 对齐 exam_attempts) ──
            # 练习此前「AI 判完即定稿」, 误判无人可纠; 这四列支撑教师端逐题改分与评语
            for col_def in [
                ("graded_by", "TEXT DEFAULT ''"),
                ("teacher_reviewed", "INTEGER DEFAULT 0"),
                ("teacher_score", "REAL DEFAULT -1"),
                ("teacher_comment", "TEXT DEFAULT ''"),
                # S-GRADING: 主观题转入后台批量批改的标记（不占用 status, 避免影响
                # 活动监测/仪表盘按 status='submitted' 做的参与人数统计）
                ("ai_pending", "INTEGER DEFAULT 0"),
            ]:
                try:
                    c.execute(f"ALTER TABLE practice_attempts ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # S-GRADING: 后台批改器按 ai_pending 标记扫描, 部分索引避免全表扫
            # (建在上面的字段迁移之后, 保证「刚加完列的那一次启动」就能建上)
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_pa_ai_pending "
                          "ON practice_attempts(submitted_at) WHERE ai_pending=1")
            except sqlite3.OperationalError:
                pass

            # ── AI 练习独立成绩表（不依赖 practice_sessions）──
            c.execute("""CREATE TABLE IF NOT EXISTS ai_practice_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kp_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                score INTEGER DEFAULT 0,
                total_score INTEGER DEFAULT 0,
                accuracy REAL DEFAULT 0,
                evaluation TEXT DEFAULT '',
                reward_points INTEGER DEFAULT 0,
                answers TEXT DEFAULT '',
                questions TEXT DEFAULT '',
                submitted_at TEXT NOT NULL,
                UNIQUE(kp_id, student_username)
            )""")
            try:
                c.execute("ALTER TABLE ai_practice_results ADD COLUMN evaluation TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE ai_practice_results ADD COLUMN reward_points INTEGER DEFAULT 0")
            except sqlite3.OperationalError:
                pass
            # G3: AI 练习答案键(按知识点保存本次生成的题目顺序), 用于服务端判分
            # 题目 ↔ 教材知识点 的 ID 级关联（智能选题的 ground truth）
            # 由 kp_link 从"题目标签文本 = 教材知识点名"的精确相等关系构建，
            # 一对多/歧义一律不写，避免拿猜出来的关联去出题。
            c.execute("""CREATE TABLE IF NOT EXISTS question_kp_map (
                question_id INTEGER NOT NULL,
                kp_id INTEGER NOT NULL,
                kp_name TEXT DEFAULT '',
                source TEXT DEFAULT 'exact_tag',
                created_at TEXT DEFAULT (datetime('now', 'localtime')),
                PRIMARY KEY (question_id, kp_id)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qkm_kp ON question_kp_map(kp_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qkm_q ON question_kp_map(question_id)")
            except Exception:
                pass

            c.execute("""CREATE TABLE IF NOT EXISTS ai_practice_keys (
                kp_id INTEGER PRIMARY KEY,
                question_ids TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_apr_kp ON ai_practice_results(kp_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_apr_student ON ai_practice_results(student_username)")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════════════════
            # 代码练习：独立表（不再依赖 question_bank）
            # ═══════════════════════════════════════════════════════════

            # ── 代码题主表（独立，不再关联 question_bank）──
            # 先检查旧表结构，如有 question_id 列则迁移
            try:
                c.execute("SELECT question_id FROM code_problems LIMIT 1")
                # 旧表存在，删除重建（新功能尚无生产数据）
                c.execute("DROP TABLE IF EXISTS code_problems")
                c.execute("DROP TABLE IF EXISTS code_test_cases")
                c.execute("DROP TABLE IF EXISTS code_submissions")
                c.execute("DROP TABLE IF EXISTS code_runs")
            except sqlite3.OperationalError:
                pass  # 新表或不存在

            c.execute("""CREATE TABLE IF NOT EXISTS code_problems (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                subject TEXT DEFAULT '信息科技',
                knowledge_points TEXT DEFAULT '',
                difficulty TEXT DEFAULT 'medium',
                creator_username TEXT NOT NULL,
                creator_name TEXT DEFAULT '',
                language TEXT NOT NULL DEFAULT 'python',
                template_code TEXT DEFAULT '',
                starter_code TEXT DEFAULT '',
                time_limit INTEGER DEFAULT 5,
                status TEXT DEFAULT 'active',
                target_scope TEXT DEFAULT 'teacher_classes',
                target_grade TEXT DEFAULT '',
                target_class TEXT DEFAULT '',
                target_users TEXT DEFAULT '',
                reference_solution TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")

            # ── 测试用例表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS code_test_cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                problem_id INTEGER NOT NULL,
                input TEXT DEFAULT '',
                expected_output TEXT NOT NULL,
                is_sample INTEGER DEFAULT 0,
                score REAL DEFAULT 1.0,
                sort_order INTEGER DEFAULT 0,
                description TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (problem_id) REFERENCES code_problems(id)
            )""")

            # ── 学生提交记录表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS code_submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                problem_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                language TEXT NOT NULL DEFAULT 'python',
                source_code TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                passed_cases INTEGER DEFAULT 0,
                total_cases INTEGER DEFAULT 0,
                score REAL DEFAULT 0,
                execution_time REAL,
                error_message TEXT DEFAULT '',
                ai_review TEXT DEFAULT '',
                ai_review_status TEXT DEFAULT 'pending',
                ai_review_error TEXT DEFAULT '',
                max_score REAL DEFAULT 0,
                created_at TEXT NOT NULL,
                is_best INTEGER DEFAULT 0,
                FOREIGN KEY (problem_id) REFERENCES code_problems(id)
            )""")

            # ── 逐用例判题明细（独立表：详情可能很长，不能再塞 error_message）──
            c.execute("""CREATE TABLE IF NOT EXISTS code_submission_cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                submission_id INTEGER NOT NULL,
                student_username TEXT DEFAULT '',
                case_id INTEGER,
                case_index INTEGER DEFAULT 0,
                description TEXT DEFAULT '',
                is_sample INTEGER DEFAULT 0,
                input TEXT DEFAULT '',
                expected TEXT DEFAULT '',
                actual TEXT DEFAULT '',
                is_pass INTEGER DEFAULT 0,
                score REAL DEFAULT 0,
                execution_time REAL DEFAULT 0,
                error TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (submission_id) REFERENCES code_submissions(id)
            )""")

            # ── 运行记录表（非评分的「运行一下」功能）──
            c.execute("""CREATE TABLE IF NOT EXISTS code_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                problem_id INTEGER,
                student_username TEXT NOT NULL,
                language TEXT NOT NULL DEFAULT 'python',
                source_code TEXT NOT NULL,
                input_data TEXT DEFAULT '',
                output_data TEXT DEFAULT '',
                execution_time REAL,
                error_message TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )""")

            # 索引
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_cp_creator ON code_problems(creator_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_cp_status ON code_problems(status)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ctc_problem ON code_test_cases(problem_id, sort_order)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_cs_student ON code_submissions(student_username, problem_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_cs_best ON code_submissions(problem_id, is_best)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_cr_student ON code_runs(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_csc_submission ON code_submission_cases(submission_id, case_index)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_csc_student ON code_submission_cases(student_username)")
            except sqlite3.OperationalError:
                pass

            # ── 字段迁移：code_problems 新增目标范围字段（兼容旧表）──
            for col_def in [
                ("target_scope", "TEXT DEFAULT 'teacher_classes'"),
                ("target_grade", "TEXT DEFAULT ''"),
                ("target_class", "TEXT DEFAULT ''"),
                ("target_users", "TEXT DEFAULT ''"),
                ("reference_solution", "TEXT DEFAULT ''"),
            ]:
                try:
                    c.execute(f"ALTER TABLE code_problems ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # ── 字段迁移：code_submission_cases 补学生列（活动重置按学生清理要用）──
            try:
                c.execute("ALTER TABLE code_submission_cases ADD COLUMN student_username TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            # 旧明细补学生名，活动重置按学生清理时才不会漏
            try:
                c.execute(
                    """UPDATE code_submission_cases
                       SET student_username=COALESCE(
                           (SELECT cs.student_username FROM code_submissions cs
                            WHERE cs.id=code_submission_cases.submission_id), '')
                       WHERE IFNULL(student_username,'')=''"""
                )
            except sqlite3.OperationalError:
                pass

            # ── 字段迁移：code_submissions 新增判题元数据（兼容旧表）──
            for col_def in [
                ("max_score", "REAL DEFAULT 0"),
                ("ai_review_error", "TEXT DEFAULT ''"),
            ]:
                try:
                    c.execute(f"ALTER TABLE code_submissions ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_cp_target ON code_problems(target_scope, target_grade, target_class)")
            except sqlite3.OperationalError:
                pass

            conn.commit()
            logger.debug("试题库数据库初始化完成")
    except Exception as e:
        logger.error(f"试题库数据库初始化失败: {e}")
        raise


_wal_ready_paths: set[str] = set()

# ── 连接复用（线程本地长连接）——与 backend/database.py 同一套做法 ──────────────
# 每次 execute_* 新开连接实测 4.7–6.9 ms（新连接首次触文件 5–7 ms），复用后 ~0.01 ms。
# 语义与旧版一致：退出时有未提交事务 → rollback；嵌套调用仍开一次性新连接；
# 本库连接固定 row_factory=sqlite3.Row（旧版每次连接都设）。
_qdb_tls = threading.local()


def _open_sqlite(path: str):
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row  # 支持按列名访问
    if path not in _wal_ready_paths:
        conn.execute("PRAGMA journal_mode=WAL")
        _wal_ready_paths.add(path)
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _thread_db_state() -> dict:
    st = getattr(_qdb_tls, "state", None)
    if st is None:
        st = {"conn": None, "path": "", "depth": 0}
        _qdb_tls.state = st
    return st


def close_thread_connections() -> None:
    """关闭【本线程】持有的长连接（备份 / 升级替换 DB 文件前调用）。"""
    st = getattr(_qdb_tls, "state", None)
    if not st or st.get("conn") is None:
        return
    conn = st["conn"]
    try:
        if conn.in_transaction:
            conn.rollback()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        conn.close()
    except Exception:
        pass
    st["conn"] = None
    st["path"] = ""


@contextmanager
def get_connection():
    """获取试题库数据库连接的上下文管理器（线程本地长连接复用）。
    已启用 WAL 模式和 30 秒超时，支持并发读写。
    """
    path = str(DB_PATH)
    st = _thread_db_state()

    if st["depth"] > 0 or (st["conn"] is not None and st["path"] != path):
        # 嵌套调用 / DB_PATH 变化：一次性新连接（旧语义）
        conn = _open_sqlite(path)
        try:
            yield conn
        except sqlite3.Error as e:
            logger.error(f"试题库数据库操作失败: {e}")
            raise
        finally:
            conn.close()
        return

    conn = st["conn"]
    if conn is None:
        conn = _open_sqlite(path)
        st["conn"] = conn
        st["path"] = path
    saved_factory = conn.row_factory
    st["depth"] = 1
    try:
        yield conn
    except sqlite3.Error as e:
        if conn.in_transaction:
            conn.rollback()
        logger.error(f"试题库数据库操作失败: {e}")
        raise
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        st["depth"] = 0
        conn.row_factory = saved_factory
        if conn.in_transaction:
            conn.rollback()
            logger.warning("[question_db] get_connection 退出时仍有未提交事务，已回滚（调用方漏 commit？）")


def execute_query(sql: str, params: tuple[Any, ...] = ()):
    """执行查询并返回所有结果（字典格式）"""
    with get_connection() as conn:
        c = conn.cursor()
        c.execute(sql, params)
        rows = c.fetchall()
        return [dict(row) for row in rows]


def execute_query_one(sql: str, params: tuple[Any, ...] = ()):
    """执行查询并返回单条结果（字典格式）"""
    with get_connection() as conn:
        c = conn.cursor()
        c.execute(sql, params)
        row = c.fetchone()
        return dict(row) if row else None


def execute_insert(sql: str, params: tuple[Any, ...] = ()):
    """执行插入操作并返回自增 ID"""
    with get_connection() as conn:
        c = conn.cursor()
        c.execute(sql, params)
        conn.commit()
        return c.lastrowid


def execute_update(sql: str, params: tuple[Any, ...] = ()):
    """执行更新/删除操作"""
    with get_connection() as conn:
        c = conn.cursor()
        c.execute(sql, params)
        conn.commit()
        return c.rowcount
