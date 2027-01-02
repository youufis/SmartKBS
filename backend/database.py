"""
数据库连接管理
替代 AgentSmartKBXS.py 中裸 sqlite3.connect() 调用
提供上下文管理器，自动管理连接生命周期
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from typing import Any

from backend.config import DATA_DIR, DB_DIR, ROOT_DIR, STU_DIR
from backend.logger import logger
from backend.sync_identity import node_key_sql

# 数据库文件路径：落在 DB_DIR（Web 版 = <项目根>/backend，桌面版 = <userData>/backend）
# 关键：绝不能再按 Path(__file__).parent 算 —— 桌面版那等于放在安装目录里，覆盖安装即丢库
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DB_DIR / "smartkb.db"


def _ensure_column(c, table: str, column: str, ddl_type: str, attempts: int = 5) -> None:
    """幂等加列：仅吞「duplicate column」（列已存在=成功）；

    数据库被其他进程占用（locked/busy）时每秒重试——uvicorn --reload 或双实例
    并存的新老进程交接窗口里，旧实现把锁异常一并吞掉，导致列没建上又无人知晓，
    下游所有引用该列的查询集体报错（登录 500 的根因）。
    """
    import time as _t
    for i in range(attempts):
        try:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}")
            return
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if "duplicate column" in msg:
                return
            if ("locked" in msg or "busy" in msg) and i < attempts - 1:
                _t.sleep(1)
                continue
            logger.error(f"迁移失败(重试{attempts}次后): {table}.{column} -> {e}")
            return


def init_db():
    """初始化用户数据库（如果表不存在则创建）"""
    try:
        with get_connection() as conn:
            c = conn.cursor()
            c.execute(
                """CREATE TABLE IF NOT EXISTS users
                 (username TEXT PRIMARY KEY,
                  password BLOB,
                  class TEXT,
                  name TEXT,
                  gender INTEGER,
                  role INTEGER DEFAULT 2,
                  grade TEXT)"""
            )
            # 兼容旧表：添加 grade 列（如果不存在）
            try:
                c.execute("ALTER TABLE users ADD COLUMN grade TEXT")
            except sqlite3.OperationalError:
                pass  # 列已存在

            # 兼容旧表：毕业归档 status（active/graduated）与毕业学年（V6.9）
            _ensure_column(c, "users", "status", "TEXT DEFAULT 'active'")
            _ensure_column(c, "users", "graduated_year", "TEXT")
            # V9.4 毕业归档补全：归档时间 + 归档批次。
            # graduated_year 口径同时从「执行那天的自然年」改为「届 = 学年结束年」
            # （见 backend/school_year.py）；存量值不动，由下一次升年级覆盖。
            _ensure_column(c, "users", "graduated_at", "TEXT")
            _ensure_column(c, "users", "graduation_run_id", "INTEGER")

            # 兼容旧表：添加 token_version 列（单点登录用）
            try:
                c.execute("ALTER TABLE users ADD COLUMN token_version INTEGER DEFAULT 0")
            except sqlite3.OperationalError:
                pass  # 列已存在

            # 兼容旧表：class 列从 INTEGER 转为 TEXT（SQLite 类型宽松，无需实际更改）
            # 但确保旧数据能被正确读取：无需操作

            # 课堂积分查询优化索引（role + grade 联合索引）
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_users_role_grade ON users(role, grade)")
            except sqlite3.OperationalError:
                pass
            # 用户姓名搜索索引
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_users_name ON users(name)")
            except sqlite3.OperationalError:
                pass
            # 毕业归档按届筛选（用户管理「毕业归档」页签）
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_users_graduated "
                          "ON users(role, status, graduated_year)")
            except sqlite3.OperationalError:
                pass

            # ── 兼容旧表：添加 grade_id / class_id 外键列（新年级班级体系）──
            try:
                c.execute("ALTER TABLE users ADD COLUMN grade_id INTEGER REFERENCES grades(id)")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE users ADD COLUMN class_id INTEGER REFERENCES classes(id)")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_users_grade_id ON users(grade_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_users_class_id ON users(class_id)")
            except sqlite3.OperationalError:
                pass

            # ── 兼容旧表：添加密保问题/答案字段（忘记密码用）──
            try:
                c.execute("ALTER TABLE users ADD COLUMN security_question TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE users ADD COLUMN security_answer_hash BLOB DEFAULT NULL")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE users ADD COLUMN security_question2 TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE users ADD COLUMN security_answer_hash2 BLOB DEFAULT NULL")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE users ADD COLUMN security_failed_attempts INTEGER DEFAULT 0")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE users ADD COLUMN security_locked_until TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE users ADD COLUMN portrait_theme TEXT DEFAULT 'auto'")
            except sqlite3.OperationalError:
                pass

            # ── 年级主数据表（全学段：小学/初中/高中）──
            c.execute("""CREATE TABLE IF NOT EXISTS grades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                stage TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER DEFAULT 1
            )""")
            # 预置默认年级数据（幂等）
            default_grades = [
                ("一年级", "小学", 10),
                ("二年级", "小学", 12),
                ("三年级", "小学", 14),
                ("四年级", "小学", 16),
                ("五年级", "小学", 18),
                ("六年级", "小学", 20),
                ("初一", "初中", 30),
                ("初二", "初中", 32),
                ("初三", "初中", 34),
                ("高一", "高中", 50),
                ("高二", "高中", 52),
                ("高三", "高中", 54),
            ]
            for g_name, g_stage, g_order in default_grades:
                try:
                    c.execute(
                        "INSERT OR IGNORE INTO grades (name, stage, sort_order) VALUES (?, ?, ?)",
                        (g_name, g_stage, g_order),
                    )
                except sqlite3.OperationalError:
                    pass

            # ── 班级主数据表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS classes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                grade_id INTEGER NOT NULL REFERENCES grades(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                display_name TEXT NOT NULL,
                sort_order INTEGER DEFAULT 0,
                UNIQUE(grade_id, name)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_classes_grade ON classes(grade_id)")
            except sqlite3.OperationalError:
                pass

            # ── 班级 cohort（「级 + 班号」，跨学年稳定的那群孩子）V9.5 ──
            # 背景：classes 行是「某年级的某个班槽位」，升年级靠同名匹配延续，
            # 班号一改/并班就静默错位，也回答不了「2025 级还有几个班在系统里」。
            # cohort_id 把槽位与「级」绑定；归属是位置的纯函数（见 _sync_class_cohorts），
            # 因此启动、升年级、回滚三处共用同一个幂等同步，不需要在执行时维护快照。
            c.execute("""CREATE TABLE IF NOT EXISTS class_cohorts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stage TEXT NOT NULL DEFAULT '',
                entry_year INTEGER NOT NULL,      -- 入学年：2025 = 2025 级（2025-09 入学）
                class_no TEXT NOT NULL,           -- 班号（"3"；无数字时存去「班」后的名）
                label TEXT DEFAULT '',            -- "2025级3班"
                created_at TEXT NOT NULL,
                UNIQUE(stage, entry_year, class_no)
            )""")
            _ensure_column(c, "classes", "cohort_id", "INTEGER REFERENCES class_cohorts(id)")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_classes_cohort ON classes(cohort_id)")
            except sqlite3.OperationalError:
                pass

            # ── 教师任教关系表（核心：解耦多年级多班级）──
            c.execute("""CREATE TABLE IF NOT EXISTS teacher_assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                grade_id INTEGER NOT NULL REFERENCES grades(id) ON DELETE CASCADE,
                class_id INTEGER,
                subject TEXT DEFAULT '',
                UNIQUE(teacher_username, grade_id, class_id, subject)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ta_teacher ON teacher_assignments(teacher_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ta_grade ON teacher_assignments(grade_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ta_class ON teacher_assignments(class_id)")
            except sqlite3.OperationalError:
                pass

            # 兼容旧表：迁移 teacher_assignments 的唯一约束（旧表 UNIQUE 不含 subject）
            try:
                c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='teacher_assignments'")
                tbl_sql = (c.fetchone() or [None])[0] or ''
                if 'UNIQUE(teacher_username, grade_id, class_id)' in tbl_sql and 'UNIQUE(teacher_username, grade_id, class_id, subject)' not in tbl_sql:
                    logger.info("检测到旧版 teacher_assignments 约束，正在迁移至含 subject 的唯一约束...")
                    c.execute("PRAGMA table_info(teacher_assignments)")
                    columns = [row[1] for row in c.fetchall()]
                    if 'subject' in columns:
                        c.execute("""CREATE TABLE IF NOT EXISTS teacher_assignments_new (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            teacher_username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                            grade_id INTEGER NOT NULL REFERENCES grades(id) ON DELETE CASCADE,
                            class_id INTEGER,
                            subject TEXT DEFAULT '',
                            UNIQUE(teacher_username, grade_id, class_id, subject)
                        )""")
                        c.execute("INSERT OR IGNORE INTO teacher_assignments_new SELECT * FROM teacher_assignments")
                        c.execute("DROP TABLE teacher_assignments")
                        c.execute("ALTER TABLE teacher_assignments_new RENAME TO teacher_assignments")
                        c.execute("CREATE INDEX IF NOT EXISTS idx_ta_teacher ON teacher_assignments(teacher_username)")
                        c.execute("CREATE INDEX IF NOT EXISTS idx_ta_grade ON teacher_assignments(grade_id)")
                        c.execute("CREATE INDEX IF NOT EXISTS idx_ta_class ON teacher_assignments(class_id)")
                        logger.info("teacher_assignments 表约束迁移完成")
            except Exception as e:
                logger.warning(f"teacher_assignments 约束迁移跳过（首次创建或无变化）: {e}")

            # ── 每日使用量统计表（限流用，与日志解耦） ──
            c.execute(
                """CREATE TABLE IF NOT EXISTS daily_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL,
                    date TEXT NOT NULL,
                    count INTEGER DEFAULT 0,
                    UNIQUE(username, date)
                )"""
            )

            # ── 共享资源表 ──
            c.execute(
                """CREATE TABLE IF NOT EXISTS shared_resources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_username TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    resource_type TEXT NOT NULL CHECK(resource_type IN ('html', 'download')),
                    share_scope TEXT NOT NULL DEFAULT 'all',
                    target_users TEXT DEFAULT '',
                    target_grade TEXT DEFAULT '',
                    target_class TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(owner_username, file_path, resource_type)
                )"""
            )
            # 迁移旧表：仅在缺列/带旧 CHECK 时重建，并保留 target_users 数据
            # （旧实现每次启动都无条件重建并把整表 target_users 清空，导致共享目标教师丢失）
            _sr_cols = [r[1] for r in c.execute("PRAGMA table_info(shared_resources)").fetchall()]
            _sr_sql = str((c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='shared_resources'").fetchone() or [""])[0])
            _sr_scope_check = "check(share_scope" in _sr_sql.replace(" ", "").replace("\n", "").replace("\r", "").lower()
            if _sr_cols and ("target_users" not in _sr_cols or _sr_scope_check):
                try:
                    c.execute("DROP TABLE IF EXISTS shared_resources_old")
                    c.execute("ALTER TABLE shared_resources RENAME TO shared_resources_old")
                    c.execute("""CREATE TABLE shared_resources (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        owner_username TEXT NOT NULL,
                        file_path TEXT NOT NULL,
                        file_name TEXT NOT NULL,
                        resource_type TEXT NOT NULL CHECK(resource_type IN ('html', 'download')),
                        share_scope TEXT NOT NULL DEFAULT 'all',
                        target_users TEXT DEFAULT '',
                        target_grade TEXT DEFAULT '',
                        target_class TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(owner_username, file_path, resource_type)
                    )""")
                    _tu_expr = "target_users" if "target_users" in _sr_cols else "''"
                    c.execute(f"""INSERT INTO shared_resources
                        (id, owner_username, file_path, file_name, resource_type, share_scope, target_users, target_grade, target_class, created_at, updated_at)
                        SELECT id, owner_username, file_path, file_name, resource_type, share_scope, {_tu_expr}, target_grade, target_class, created_at, updated_at
                        FROM shared_resources_old""")
                    c.execute("DROP TABLE shared_resources_old")
                except sqlite3.OperationalError:
                    pass  # 首次创建或已迁移
            # 兼容旧表：添加 target_users 列（如果不存在）
            try:
                c.execute("ALTER TABLE shared_resources ADD COLUMN target_users TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass

            # ── question_bank 多媒体字段迁移已随题库拆分迁走 ──
            # 真实题表在 questions.db（见 backend/question_db.py），主库里的同名表只是空壳，
            # 由 _drop_legacy_question_shell_tables() 统一清理，这里不再 ALTER。

            # ── 课堂积分表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS scores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_username TEXT NOT NULL,
                grade TEXT NOT NULL,
                class_name TEXT NOT NULL,
                student_name TEXT NOT NULL,
                score INTEGER DEFAULT 0,
                updated_at TEXT,
                UNIQUE(teacher_username, grade, class_name, student_name)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_scores_teacher ON scores(teacher_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_scores_lookup ON scores(teacher_username, grade, class_name)")
            except sqlite3.OperationalError:
                pass
            # ── 兼容：scores 表增加 FK 列 ──
            for col in ["grade_id", "class_id"]:
                try:
                    c.execute(f"ALTER TABLE scores ADD COLUMN {col} INTEGER")
                except sqlite3.OperationalError:
                    pass

            # ── L2: scores 增加学号列并回填存量（姓名+年级+班级唯一匹配才写, 同名歧义留空）──
            try:
                c.execute("ALTER TABLE scores ADD COLUMN student_username TEXT")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_scores_student ON scores(student_username)")
            except sqlite3.OperationalError:
                pass
            # L2: 唯一约束迁入学号维度 —— 同班同名学生可各有一行（老数据学号空, 仍按姓名唯一）。
            # SQLite 不支持改约束, 走建表-拷贝-改名（与 teacher_assignments 迁移同一套路）。
            try:
                c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='scores'")
                _scores_sql = (c.fetchone() or [""])[0] or ""
                if "UNIQUE(teacher_username, grade, class_name, student_name)" in _scores_sql:
                    c.execute("""CREATE TABLE scores_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        teacher_username TEXT NOT NULL,
                        grade TEXT NOT NULL,
                        class_name TEXT NOT NULL,
                        student_name TEXT NOT NULL,
                        score INTEGER DEFAULT 0,
                        updated_at TEXT,
                        grade_id INTEGER,
                        class_id INTEGER,
                        student_username TEXT
                    )""")
                    c.execute("""INSERT INTO scores_new
                        (id, teacher_username, grade, class_name, student_name, score, updated_at, grade_id, class_id, student_username)
                        SELECT id, teacher_username, grade, class_name, student_name, score, updated_at, grade_id, class_id, student_username
                        FROM scores""")
                    c.execute("DROP TABLE scores")
                    c.execute("ALTER TABLE scores_new RENAME TO scores")
                    c.execute("CREATE INDEX IF NOT EXISTS idx_scores_teacher ON scores(teacher_username)")
                    c.execute("CREATE INDEX IF NOT EXISTS idx_scores_lookup ON scores(teacher_username, grade, class_name)")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_scores_student ON scores(student_username)")
                c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ux_scores_key
                             ON scores(teacher_username, grade, class_name, student_name, COALESCE(student_username,''))""")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("""
                    UPDATE scores SET student_username = (
                        SELECT u.username FROM users u
                        WHERE u.role=2 AND u.name=scores.student_name AND u.grade=scores.grade
                          AND (u.class=scores.class_name
                               OR u.class_id IN (SELECT cc.id FROM classes cc
                                                 WHERE cc.display_name=scores.class_name))
                        LIMIT 1
                    )
                    WHERE IFNULL(student_username,'')=''
                      AND (SELECT COUNT(*) FROM users u2
                           WHERE u2.role=2 AND u2.name=scores.student_name AND u2.grade=scores.grade
                             AND (u2.class=scores.class_name
                                  OR u2.class_id IN (SELECT cc.id FROM classes cc
                                                     WHERE cc.display_name=scores.class_name))) = 1
                """)
            except sqlite3.OperationalError:
                pass

            # ── 课堂积分流水表（S-LOG）──
            # scores 只存"当前总分"，改一次就覆盖一次：老师无法回答"这分谁什么时候加的"，
            # 也无法撤销。每次加减/重置都在这里落一行，op_id 把一次操作（单个/批量/整班重置）
            # 归成一组，撤销 = 把最近一组按相反数再应用一遍（见 score_utils.apply_score_delta）。
            c.execute("""CREATE TABLE IF NOT EXISTS score_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                op_id TEXT NOT NULL,
                teacher_username TEXT NOT NULL,
                student_username TEXT,
                grade TEXT,
                class_name TEXT,
                student_name TEXT NOT NULL,
                points INTEGER NOT NULL DEFAULT 0,
                reason TEXT,
                undone INTEGER DEFAULT 0,
                created_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_score_logs_teacher ON score_logs(teacher_username, id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_score_logs_op ON score_logs(op_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_score_logs_student ON score_logs(student_username, id)")
            except sqlite3.OperationalError:
                pass

            # ── 点名权重表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS rollcall_weights (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_username TEXT NOT NULL,
                grade TEXT NOT NULL,
                class_name TEXT NOT NULL,
                student_name TEXT NOT NULL,
                weight REAL DEFAULT 10,
                UNIQUE(teacher_username, grade, class_name, student_name)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_rcw_class ON rollcall_weights(teacher_username, grade, class_name)")
            except sqlite3.OperationalError:
                pass
            # ── 兼容：rollcall_weights 表增加 FK 列 ──
            for col in ["grade_id", "class_id"]:
                try:
                    c.execute(f"ALTER TABLE rollcall_weights ADD COLUMN {col} INTEGER")
                except sqlite3.OperationalError:
                    pass

            # ── 点名轮次元数据 ──
            c.execute("""CREATE TABLE IF NOT EXISTS rollcall_meta (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_username TEXT NOT NULL,
                grade TEXT NOT NULL,
                class_name TEXT NOT NULL,
                last_time REAL,
                picked_in_round TEXT DEFAULT '[]',
                updated_at TEXT,
                UNIQUE(teacher_username, grade, class_name)
            )""")
            # ── 兼容：rollcall_meta 表增加 FK 列 ──
            for col in ["grade_id", "class_id"]:
                try:
                    c.execute(f"ALTER TABLE rollcall_meta ADD COLUMN {col} INTEGER")
                except sqlite3.OperationalError:
                    pass

            # ── 点名历史记录表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS rollcall_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_username TEXT NOT NULL,
                grade TEXT NOT NULL,
                class_name TEXT NOT NULL,
                student_name TEXT,
                result TEXT,
                points INTEGER DEFAULT 0,
                created_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_rch_class ON rollcall_history(teacher_username, grade, class_name)")
            except sqlite3.OperationalError:
                pass
            # ── 兼容：rollcall_history 表增加 FK 列 ──
            for col in ["grade_id", "class_id"]:
                try:
                    c.execute(f"ALTER TABLE rollcall_history ADD COLUMN {col} INTEGER")
                except sqlite3.OperationalError:
                    pass

            # ── 抽人共用引擎：智能点名 / 课堂抽问 / 课堂闯关 共用一份权重、一张台账 ──
            # 作用域是班级（grade + class_name），不含 teacher：同班换老师/管理员代课
            # 不该各有一套权重。学生主键 student_key = 学号，缺学号退化成 "NAME:姓名"。
            c.execute("""CREATE TABLE IF NOT EXISTS pick_state (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                grade TEXT NOT NULL,
                class_name TEXT NOT NULL,
                student_key TEXT NOT NULL,
                student_username TEXT DEFAULT '',
                student_name TEXT DEFAULT '',
                weight REAL DEFAULT 10,
                last_picked_at TEXT,
                updated_at TEXT,
                UNIQUE(grade, class_name, student_key)
            )""")
            # 本轮覆盖标记：三个活动读写同一行，覆盖 60% 自动 +1 轮
            c.execute("""CREATE TABLE IF NOT EXISTS pick_round (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                grade TEXT NOT NULL,
                class_name TEXT NOT NULL,
                round_no INTEGER DEFAULT 1,
                picked TEXT DEFAULT '[]',
                last_time REAL,
                updated_at TEXT,
                UNIQUE(grade, class_name)
            )""")
            # 抽人台账：一行 = 一次抽人。抽问的题目快照、闯关的关卡轨迹仍留在各自明细表，
            # 这里只记"谁、何时、哪个活动、结果如何"，并用 ref_table/ref_id 指回明细。
            c.execute("""CREATE TABLE IF NOT EXISTS pick_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                activity TEXT NOT NULL,
                teacher_username TEXT DEFAULT '',
                grade TEXT DEFAULT '',
                class_name TEXT DEFAULT '',
                student_key TEXT DEFAULT '',
                student_username TEXT DEFAULT '',
                student_name TEXT DEFAULT '',
                round_no INTEGER DEFAULT 1,
                result TEXT DEFAULT 'pending',
                points INTEGER DEFAULT 0,
                ref_table TEXT DEFAULT '',
                ref_id INTEGER DEFAULT 0,
                note TEXT DEFAULT '',
                created_at TEXT
            )""")
            for _idx in (
                "CREATE INDEX IF NOT EXISTS idx_pick_state_class ON pick_state(grade, class_name)",
                "CREATE INDEX IF NOT EXISTS idx_pick_ledger_class ON pick_ledger(grade, class_name, created_at)",
                "CREATE INDEX IF NOT EXISTS idx_pick_ledger_activity ON pick_ledger(activity, created_at)",
                "CREATE INDEX IF NOT EXISTS idx_pick_ledger_student ON pick_ledger(student_username, created_at)",
            ):
                try:
                    c.execute(_idx)
                except sqlite3.OperationalError:
                    pass


            # ── 课堂抽问（随机抽问）会话表 ──
            # 抽人权重与本轮覆盖标记自 2026-10 起改由 backend.pick_engine 统一保管
            # （点名/抽问/闯关共用一份），本表 weights/picked_in_round 仅作历史遗留列保留；
            # 题目与判定流水仍在 class_drill_records，点名记录不被混入。
            c.execute("""CREATE TABLE IF NOT EXISTS class_drill_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_username TEXT NOT NULL,
                grade TEXT NOT NULL,
                class_name TEXT NOT NULL,
                subject TEXT DEFAULT '',
                topic TEXT DEFAULT '',
                ai_enabled INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                weights TEXT DEFAULT '{}',
                picked_in_round TEXT DEFAULT '[]',
                last_time REAL,
                current_question TEXT DEFAULT '',
                correct_count INTEGER DEFAULT 0,
                incorrect_count INTEGER DEFAULT 0,
                skip_count INTEGER DEFAULT 0,
                created_at TEXT,
                updated_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_cds_active ON class_drill_sessions(teacher_username, grade, class_name, status)")
            except sqlite3.OperationalError:
                pass

            # 多选知识点（课堂抽问/闯关）：topics 存 JSON 数组，是多选的真源；
            # topic 列保留为展示串，老会话/老客户端只给它也能照常工作
            _ensure_column(c, "class_drill_sessions", "topics", "TEXT DEFAULT '[]'")

            # ── 课堂抽问流水表（一条 = 一道题 × 一名学生 × 一个判定）──
            c.execute("""CREATE TABLE IF NOT EXISTS class_drill_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                teacher_username TEXT NOT NULL,
                grade TEXT NOT NULL,
                class_name TEXT NOT NULL,
                student_name TEXT,
                question_id INTEGER,
                question_text TEXT DEFAULT '',
                question_type TEXT DEFAULT '',
                options TEXT DEFAULT '',
                correct_answer TEXT DEFAULT '',
                student_answer TEXT DEFAULT '',
                explanation TEXT DEFAULT '',
                source TEXT DEFAULT 'bank',
                result TEXT,
                points INTEGER DEFAULT 0,
                created_at TEXT
            )""")
            # 兼容已有部署：老库里的 class_drill_records 没有 student_answer 列
            _ensure_column(c, "class_drill_records", "student_answer", "TEXT DEFAULT ''")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_cdr_session ON class_drill_records(session_id)")
            except sqlite3.OperationalError:
                pass

            # ── 课堂闯关（大屏版）· 会话 / 题池 / 局 / 主题包 ──
            # 规则与学生端「知识闯关」同口径（15 关阶梯 + 3 锦囊 + 答错终止），
            # 抽人与出题复用课堂抽问；会话/题池/局自成一套，不写进点名或抽问的表。
            c.execute("""CREATE TABLE IF NOT EXISTS class_ladder_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_username TEXT NOT NULL,
                grade TEXT NOT NULL,
                class_name TEXT NOT NULL,
                subject TEXT DEFAULT '',
                topic TEXT DEFAULT '',

                ai_enabled INTEGER DEFAULT 0,
                question_type TEXT DEFAULT 'single',
                time_limit_sec INTEGER DEFAULT 90,
                pool_size INTEGER DEFAULT 30,
                safe_mode INTEGER DEFAULT 0,
                skin TEXT DEFAULT '',
                lifelines TEXT DEFAULT '[]',
                status TEXT DEFAULT 'ready',
                weights TEXT DEFAULT '{}',
                picked_in_round TEXT DEFAULT '[]',
                last_time REAL,
                build_note TEXT DEFAULT '',
                created_at TEXT,
                updated_at TEXT
            )""")
            _ensure_column(c, "class_ladder_sessions", "lifelines", "TEXT DEFAULT '[]'")
            _ensure_column(c, "class_ladder_sessions", "topics", "TEXT DEFAULT '[]'")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_cls_active ON class_ladder_sessions(teacher_username, grade, class_name, status)")
            except sqlite3.OperationalError:
                pass

            # 题池：一场一次生成、每局抽 15 题（跨局去重）；level 决定难度与分值档
            c.execute("""CREATE TABLE IF NOT EXISTS class_ladder_pool (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                level INTEGER NOT NULL,
                difficulty TEXT DEFAULT '',
                question_id INTEGER,
                question_text TEXT DEFAULT '',
                question_type TEXT DEFAULT 'single',
                options TEXT DEFAULT '[]',
                correct_answer TEXT DEFAULT '',
                explanation TEXT DEFAULT '',
                source TEXT DEFAULT 'bank',
                svg_content TEXT DEFAULT '',
                has_svg INTEGER DEFAULT 0,
                media_files TEXT DEFAULT '',
                media_placeholders TEXT DEFAULT '',
                used_count INTEGER DEFAULT 0,
                created_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_clp_session ON class_ladder_pool(session_id, level, used_count)")
            except sqlite3.OperationalError:
                pass

            # 一局 = 一名学生的一次闯关（含 15 题快照与逐关作答明细）
            c.execute("""CREATE TABLE IF NOT EXISTS class_ladder_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                student_name TEXT NOT NULL,
                status TEXT DEFAULT 'playing',
                reached_level INTEGER DEFAULT 0,
                correct_count INTEGER DEFAULT 0,
                ladder_score INTEGER DEFAULT 0,
                points_awarded INTEGER DEFAULT 0,
                lifelines_used TEXT DEFAULT '[]',
                lifeline_by_level TEXT DEFAULT '{}',
                questions TEXT DEFAULT '[]',
                answers TEXT DEFAULT '[]',
                created_at TEXT,
                ended_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_clr_session ON class_ladder_runs(session_id, created_at)")
            except sqlite3.OperationalError:
                pass

            # ── 课堂实况（学生端只读）· 直播频道 ──
            # 只保存「是否向学生端推送」这一层薄状态：业务会话/成绩仍由各自原表负责。
            # 学生端绝不按 class_drill_sessions.status='active' / ladder_runs.status='playing'
            # 推断直播（历史脏状态太多），必须显式开播 + 心跳过期。
            c.execute("""CREATE TABLE IF NOT EXISTS class_live_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                activity TEXT NOT NULL,
                session_id INTEGER NOT NULL,
                teacher_username TEXT NOT NULL DEFAULT '',
                grade TEXT NOT NULL DEFAULT '',
                class_name TEXT NOT NULL DEFAULT '',
                subject TEXT DEFAULT '',
                topic TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'live',
                seq INTEGER NOT NULL DEFAULT 0,
                state_json TEXT NOT NULL DEFAULT '{}',
                started_at REAL NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL DEFAULT 0,
                expires_at REAL NOT NULL DEFAULT 0,
                ended_at REAL,
                UNIQUE(activity, session_id)
            )""")
            for _live_idx in (
                "CREATE INDEX IF NOT EXISTS idx_clc_class ON class_live_channels(grade, class_name, status, expires_at)",
                "CREATE INDEX IF NOT EXISTS idx_clc_teacher ON class_live_channels(activity, teacher_username, grade, class_name, status)",
            ):
                try:
                    c.execute(_live_idx)
                except sqlite3.OperationalError:
                    pass

            # 三张抽人记录表原本只按姓名记账，同班同名会互相顶记录；统一补学号列，
            # 存量由 scripts/backfill_pick_shared_state.py 回填。放在这几张表建好之后，
            # 否则新库首启会先 ALTER 一张还不存在的表。
            _ensure_column(c, "rollcall_history", "student_username", "TEXT DEFAULT ''")
            _ensure_column(c, "class_drill_records", "student_username", "TEXT DEFAULT ''")
            _ensure_column(c, "class_ladder_runs", "student_username", "TEXT DEFAULT ''")
            _ensure_column(c, "class_ladder_runs", "level_served_at", "REAL DEFAULT 0")

            # ── 任务表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                creator_username TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                status TEXT DEFAULT 'active',
                created_at TEXT,
                updated_at TEXT,
                ai_summary TEXT DEFAULT ''
            )""")
            try:
                c.execute("ALTER TABLE tasks ADD COLUMN ai_summary TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass  # 列已存在
            # ── 字段迁移：tasks 新增目标范围字段 ──
            for col_def in [
                ("target_scope", "TEXT DEFAULT 'teacher_classes'"),
                ("target_grade", "TEXT DEFAULT ''"),
                ("target_class", "TEXT DEFAULT ''"),
                ("target_users", "TEXT DEFAULT ''"),
                # 学科：对话作业的创建弹窗原先没有这一项，活动监控/列表的"学科"只能显示"-"
                ("subject", "TEXT DEFAULT ''"),
                # ── 文件提交类作业（方案 A：提交形态是同一类作业的一个维度，不新建活动类型）──
                # 注意：只能往末尾追加。_task_row_to_dict 与各查询都按「显式列清单」的顺序取值，
                # 中间插列会静默错位。
                ("submit_mode", "TEXT DEFAULT 'conversation'"),   # conversation|file|mixed
                ("allowed_exts", "TEXT DEFAULT ''"),              # 空=用系统默认白名单
                ("max_files", "INTEGER DEFAULT 3"),
                ("max_file_mb", "INTEGER DEFAULT 10"),
                ("deadline_at", "TEXT DEFAULT ''"),               # 截止时间(本地时间,与全站一致)
                ("resubmit_limit", "INTEGER DEFAULT 3"),          # 可提交次数, 0=不限
                ("allow_late", "INTEGER DEFAULT 1"),              # 截止后仍可提交(只标记迟交,不扣分)
                ("total_score", "REAL DEFAULT 100"),
                ("rubric", "TEXT DEFAULT ''"),                    # 评分维度 JSON
                ("grading_policy", "TEXT DEFAULT 'ai_then_review'"),  # ai_then_review|manual_only|ai_auto_publish
                ("publish_status", "TEXT DEFAULT 'draft'"),       # draft|published
                # 2026-12-10 拍板：像主观题一样，学生提交后自动批改。
                # off=关闭 | on_submit=提交/重交后自动 | on_deadline=截止后统一补批
                ("auto_grade_mode", "TEXT DEFAULT 'on_submit'"),
            ]:
                try:
                    c.execute(f"ALTER TABLE tasks ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_tasks_target ON tasks(target_scope, target_grade, target_class)")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_tasks_creator ON tasks(creator_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
            except sqlite3.OperationalError:
                pass

            # ── 本节课学习清单（LessonList）──
            # 设计见 docs/lesson-list/00-方案建议.md：
            # 清单头 = 一节课；环节(lesson_stages)有序；条目只引用资源(resource_type+resource_id)，
            # 链接/便签/活动的自有内容放 payload(JSON)；完成度量不落库（读取时按各业务表现算）。
            c.execute("""CREATE TABLE IF NOT EXISTS lesson_lists (
                id TEXT PRIMARY KEY,
                creator_username TEXT NOT NULL,
                subject TEXT DEFAULT '',
                title TEXT NOT NULL,
                note TEXT DEFAULT '',
                course_id INTEGER DEFAULT 0,
                kp_ids TEXT DEFAULT '',
                target_scope TEXT DEFAULT 'teacher_classes',
                target_grade TEXT DEFAULT '',
                target_class TEXT DEFAULT '',
                target_users TEXT DEFAULT '',
                status TEXT DEFAULT 'draft',
                live_status TEXT DEFAULT '',
                current_stage_id INTEGER DEFAULT 0,
                live_started_at TEXT DEFAULT '',
                version INTEGER DEFAULT 1,
                published_at TEXT DEFAULT '',
                closed_at TEXT DEFAULT '',
                created_at TEXT,
                updated_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ll_status ON lesson_lists(status, subject)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ll_creator ON lesson_lists(creator_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ll_target ON lesson_lists(target_scope, target_grade, target_class)")
            except sqlite3.OperationalError:
                pass

            c.execute("""CREATE TABLE IF NOT EXISTS lesson_stages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                list_id TEXT NOT NULL,
                seq INTEGER DEFAULT 0,
                type TEXT DEFAULT 'custom',
                name TEXT NOT NULL,
                minutes INTEGER DEFAULT 0,
                note TEXT DEFAULT '',
                created_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ls_list ON lesson_stages(list_id, seq)")
            except sqlite3.OperationalError:
                pass

            c.execute("""CREATE TABLE IF NOT EXISTS lesson_list_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                list_id TEXT NOT NULL,
                stage_id INTEGER DEFAULT 0,
                seq INTEGER DEFAULT 0,
                resource_type TEXT NOT NULL,
                resource_id TEXT DEFAULT '',
                payload TEXT DEFAULT '{}',
                title TEXT DEFAULT '',
                instruction TEXT DEFAULT '',
                minutes INTEGER DEFAULT 0,
                required INTEGER DEFAULT 1,
                done_kind TEXT DEFAULT 'auto',
                done_rule TEXT DEFAULT '{}',
                created_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_lii_list ON lesson_list_items(list_id, stage_id, seq)")
            except sqlite3.OperationalError:
                pass

            _ensure_column(c, "lesson_list_items", "done_rule", "TEXT")
            # 老清单补齐默认完成规则：html/download 按阅读达标，外链/便签按确认完成
            try:
                for row in c.execute(
                        "SELECT id, resource_type FROM lesson_list_items "
                        "WHERE IFNULL(done_rule,'') IN ('','{}')").fetchall():
                    rt = str(row[1] or '')
                    if rt == 'html':
                        rule = '{"v":1,"mode":"read","min_seconds":60,"min_scroll_pct":80,"respect_minutes":true,"media_pct":80}'
                    elif rt in ('download', 'link'):
                        rule = '{"v":1,"mode":"confirm","min_seconds":0,"min_scroll_pct":0}'
                    elif rt == 'note':
                        rule = '{"v":1,"mode":"confirm","min_seconds":0,"min_scroll_pct":0}'
                    else:
                        continue
                    c.execute("UPDATE lesson_list_items SET done_rule=? WHERE id=?", (rule, row[0]))
                # 外链/便签天然是确认类，done_kind 同步为 manual（旧库遗留 auto）
                c.execute("UPDATE lesson_list_items SET done_kind='manual' "
                          "WHERE resource_type IN ('link','note') AND done_kind='auto'")
            except sqlite3.OperationalError:
                pass
            _ensure_column(c, "lesson_lists", "auto_minutes", "INTEGER")
            _ensure_column(c, "lesson_lists", "sort_order", "INTEGER")
            try:
                c.execute("UPDATE lesson_lists SET sort_order=0 WHERE sort_order IS NULL")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("UPDATE lesson_lists SET auto_minutes=NULL WHERE auto_minutes=0")
            except sqlite3.OperationalError:
                pass

            c.execute("""CREATE TABLE IF NOT EXISTS lesson_stage_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_username TEXT NOT NULL DEFAULT '',
                subject TEXT NOT NULL,
                stages_json TEXT NOT NULL DEFAULT '[]',
                updated_by TEXT DEFAULT '',
                updated_at TEXT NOT NULL,
                UNIQUE(owner_username, subject)
            )""")
            try:
                _tpl_sql = str((c.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='lesson_stage_templates'"
                ).fetchone() or [""])[0])
                if "owner_username" not in _tpl_sql:
                    c.execute("ALTER TABLE lesson_stage_templates RENAME TO lesson_stage_templates_old")
                    c.execute("""CREATE TABLE lesson_stage_templates (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        owner_username TEXT NOT NULL DEFAULT '',
                        subject TEXT NOT NULL,
                        stages_json TEXT NOT NULL DEFAULT '[]',
                        updated_by TEXT DEFAULT '',
                        updated_at TEXT NOT NULL,
                        UNIQUE(owner_username, subject)
                    )""")
                    c.execute("""INSERT INTO lesson_stage_templates
                        (id, owner_username, subject, stages_json, updated_by, updated_at)
                        SELECT id, '', subject, stages_json, updated_by, updated_at
                        FROM lesson_stage_templates_old""")
                    c.execute("DROP TABLE lesson_stage_templates_old")
            except sqlite3.OperationalError:
                pass

            c.execute("""CREATE TABLE IF NOT EXISTS lesson_list_done (
                item_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                done_at TEXT NOT NULL,
                UNIQUE(item_id, student_username)
            )""")

            # HTML/文件类条目的学习证据（与 resource_view_logs 的“浏览统计”分开）
            c.execute("""CREATE TABLE IF NOT EXISTS lesson_item_progress (
                item_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                list_id TEXT NOT NULL,
                state TEXT DEFAULT 'opened',
                active_seconds INTEGER DEFAULT 0,
                max_scroll_pct REAL DEFAULT 0,
                media_pct REAL DEFAULT 0,
                has_media INTEGER DEFAULT 0,
                interactions INTEGER DEFAULT 0,
                check_score REAL,
                check_passed INTEGER DEFAULT 0,
                first_opened_at TEXT,
                last_heartbeat_at TEXT,
                completed_at TEXT,
                evidence TEXT DEFAULT '{}',
                PRIMARY KEY (item_id, student_username)
            )""")
            _ensure_column(c, "lesson_item_progress", "check_score", "REAL")
            _ensure_column(c, "lesson_item_progress", "check_passed", "INTEGER DEFAULT 0")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_lip_student ON lesson_item_progress(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_lip_list ON lesson_item_progress(list_id)")
            except sqlite3.OperationalError:
                pass

            # AI 检测题：教师生成后存这里；学生端只拿题干与选项，提交时服务端判分
            c.execute("""CREATE TABLE IF NOT EXISTS lesson_item_checks (
                item_id INTEGER PRIMARY KEY,
                questions_json TEXT NOT NULL DEFAULT '[]',
                pass_score INTEGER DEFAULT 80,
                created_by TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )""")

            c.execute("""CREATE TABLE IF NOT EXISTS lesson_list_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                list_id TEXT NOT NULL,
                list_title TEXT DEFAULT '',
                actor TEXT NOT NULL,
                actor_name TEXT DEFAULT '',
                action TEXT NOT NULL,
                detail TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_lla_list ON lesson_list_audit(list_id, id)")
            except sqlite3.OperationalError:
                pass

            # ── 任务提交记录表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS task_submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                student_username TEXT NOT NULL,
                submitted_at TEXT,
                UNIQUE(task_id, student_username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ts_task ON task_submissions(task_id)")
            except sqlite3.OperationalError:
                pass
            # mixed 模式（文件 + 文字说明）的说明正文；对话作业一直不用这一列
            _ensure_column(c, "task_submissions", "note", "TEXT DEFAULT ''")
            # 教师「允许再交一次」给单个学生的额外次数（P0-5）。
            # 限额口径 = resubmit_limit + extra_times；不额外给时恒为 0，老行为一字不变。
            _ensure_column(c, "task_submissions", "extra_times", "INTEGER DEFAULT 0")

            # ── 对话历史索引表（替代文件扫描） ──
            c.execute("""CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                session_id TEXT DEFAULT '',
                date TEXT NOT NULL,
                filename TEXT NOT NULL,
                title TEXT DEFAULT '',
                message_count INTEGER DEFAULT 0,
                file_size INTEGER DEFAULT 0,
                created_at TEXT,
                UNIQUE(username, date, filename)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_conv_user ON conversations(username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_conv_date ON conversations(username, date)")
            except sqlite3.OperationalError:
                pass

            # ── 直连模式多轮记忆：会话轮次表（治理见 backend/chat_memory.py）──
            c.execute("""CREATE TABLE IF NOT EXISTS chat_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL,
                username TEXT NOT NULL,
                scene TEXT NOT NULL DEFAULT 'chat',
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                tokens INTEGER DEFAULT 0,
                partial INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_chat_turns_session ON chat_turns(session_key, id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_chat_turns_created ON chat_turns(created_at)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_chat_turns_user ON chat_turns(username)")
            except sqlite3.OperationalError:
                pass

            # ── 通知消息表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipient_username TEXT NOT NULL,
                type TEXT NOT NULL DEFAULT 'info',
                title TEXT NOT NULL,
                content TEXT DEFAULT '',
                related_link TEXT DEFAULT '',
                is_read INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_notif_recipient ON notifications(recipient_username, is_read)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_notif_time ON notifications(recipient_username, created_at)")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE notifications ADD COLUMN source_type TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE notifications ADD COLUMN source_id TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE notifications ADD COLUMN payload TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_notif_source ON notifications(source_type, source_id)")
            except sqlite3.OperationalError:
                pass

            # ── AI 批改结果表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS task_grades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                student_username TEXT NOT NULL,
                ai_score REAL,
                ai_comment TEXT DEFAULT '',
                ai_feedback TEXT DEFAULT '',
                ai_strengths TEXT DEFAULT '',
                ai_weaknesses TEXT DEFAULT '',
                ai_criteria TEXT DEFAULT '',
                ai_graded_at TEXT,
                UNIQUE(task_id, student_username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_tg_task ON task_grades(task_id)")
            except sqlite3.OperationalError:
                pass
            # 按教师要求逐条判定的「要求点核对表」（旧库补列）
            _ensure_column(c, "task_grades", "ai_criteria", "TEXT DEFAULT ''")

            # ── 文件作业：批改状态机（照考试侧 ai_pending / needs_review / teacher_reviewed 的范式）──
            # 只有 AI 分一列是不够的：教师改分要留痕、发布前学生不能看到 AI 分、
            # 取不到内容的卷子必须标"转人工"而不是给 0 分。
            for _col, _ddl in [
                ("dim_scores", "TEXT DEFAULT ''"),        # 各评分维度得分 JSON
                ("teacher_score", "REAL"),                # 教师改分(非空即以它为准)
                ("teacher_comment", "TEXT DEFAULT ''"),
                ("graded_by", "TEXT DEFAULT 'ai'"),       # ai|teacher|none
                ("needs_review", "INTEGER DEFAULT 0"),    # 1=机器判不准, 等教师
                ("published", "INTEGER DEFAULT 1"),       # 1=已发布, 学生可见
                # 默认 1 是刻意的：对话作业历来批完学生就能看，加列后存量行必须保持可见；
                # 文件作业批完由代码显式写 0，教师点「发布」才改 1。
                ("late_submitted", "INTEGER DEFAULT 0"),
                ("similarity", "TEXT DEFAULT ''"),        # 同班相似提示 JSON
            ]:
                _ensure_column(c, "task_grades", _col, _ddl)

            # ── 文件作业：一次提交 → N 个文件 ──
            c.execute("""CREATE TABLE IF NOT EXISTS homework_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                student_username TEXT NOT NULL,
                submission_seq INTEGER DEFAULT 1,
                filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                ext TEXT DEFAULT '',
                mime TEXT DEFAULT '',
                kind TEXT DEFAULT '',
                size INTEGER DEFAULT 0,
                sha256 TEXT DEFAULT '',
                text_digest TEXT DEFAULT '',
                vl_digest TEXT DEFAULT '',
                extract_status TEXT DEFAULT 'pending',
                chars INTEGER DEFAULT 0,
                error TEXT DEFAULT '',
                created_at TEXT,
                UNIQUE(task_id, student_username, submission_seq, filename)
            )""")
            for _idx, _ddl in [
                ("idx_hwf_task", "CREATE INDEX IF NOT EXISTS idx_hwf_task ON homework_files(task_id, student_username)"),
                ("idx_hwf_sha", "CREATE INDEX IF NOT EXISTS idx_hwf_sha ON homework_files(sha256)"),
                ("idx_hwf_student", "CREATE INDEX IF NOT EXISTS idx_hwf_student ON homework_files(student_username, created_at)"),
            ]:
                try:
                    c.execute(_ddl)
                except sqlite3.OperationalError:
                    pass

            # ── 作业自动批改队列（2026-12-10）──
            # 为什么不用 ai_task_manager：它是内存字典，完成 5 分钟后清理、进程重启即丢；
            # 自动批改必须能扛住重启与重交，队列状态落库才谈得上"提交后一定会批"。
            c.execute("""CREATE TABLE IF NOT EXISTS homework_grade_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                student_username TEXT NOT NULL,
                submission_seq INTEGER DEFAULT 0,
                submitted_at TEXT DEFAULT '',
                state TEXT DEFAULT 'queued',
                attempts INTEGER DEFAULT 0,
                next_at TEXT DEFAULT '',
                last_error TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now','localtime')),
                updated_at TEXT DEFAULT (datetime('now','localtime')),
                UNIQUE(task_id, student_username)
            )""")
            for _ddl in [
                "CREATE INDEX IF NOT EXISTS idx_hgq_pick ON homework_grade_queue(state, next_at)",
                "CREATE INDEX IF NOT EXISTS idx_hgq_task ON homework_grade_queue(task_id)",
            ]:
                try:
                    c.execute(_ddl)
                except sqlite3.OperationalError:
                    pass

            # ── 公告表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS announcements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                creator_username TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                target_role TEXT DEFAULT 'all',
                target_grade TEXT DEFAULT '',
                target_class TEXT DEFAULT '',
                priority TEXT DEFAULT 'normal',
                is_pinned INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ann_target ON announcements(target_role, target_grade, target_class)")
            except sqlite3.OperationalError:
                pass
            # ── 字段迁移：announcements 新增目标范围字段 ──
            for col_def in [
                ("target_scope", "TEXT DEFAULT 'teacher_classes'"),
                ("target_users", "TEXT DEFAULT ''"),
            ]:
                try:
                    c.execute(f"ALTER TABLE announcements ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass

            # ── 公告阅读追踪表（谁读过了哪条公告）──
            c.execute("""CREATE TABLE IF NOT EXISTS announcement_reads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                announcement_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                read_at TEXT NOT NULL,
                UNIQUE(announcement_id, username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ann_read ON announcement_reads(announcement_id)")
            except sqlite3.OperationalError:
                pass

            # ── 试卷评讲：一场考试/练习/测验一份，items 用 JSON 存 ──
            # 评讲是跨三类活动的教学流程对象，放主库；源数据仍从 questions.db 只读加载。
            c.execute("""CREATE TABLE IF NOT EXISTS paper_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_type TEXT NOT NULL,
                source_id INTEGER NOT NULL,
                class_scope TEXT DEFAULT '',
                title TEXT NOT NULL,
                subject TEXT DEFAULT '',
                grade TEXT DEFAULT '',
                teacher_username TEXT NOT NULL,
                status TEXT DEFAULT 'draft',
                mode TEXT DEFAULT 'quick',
                items_json TEXT NOT NULL,
                meta_json TEXT DEFAULT '{}',
                summary_md TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT DEFAULT '',
                finished_at TEXT DEFAULT ''
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_pr_source ON paper_reviews(source_type, source_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_pr_teacher ON paper_reviews(teacher_username, updated_at)")
            except sqlite3.OperationalError:
                pass

            # ── 课堂互动：随堂测验表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS interaction_quizzes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                creator_username TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                questions TEXT NOT NULL,      -- JSON 数组
                status TEXT DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_iq_creator ON interaction_quizzes(creator_username)")
            except sqlite3.OperationalError:
                pass
            # ── 字段迁移：interaction_quizzes 新增目标范围字段 ──
            for col_def in [
                ("target_scope", "TEXT DEFAULT 'teacher_classes'"),
                ("target_grade", "TEXT DEFAULT ''"),
                ("target_class", "TEXT DEFAULT ''"),
                ("target_users", "TEXT DEFAULT ''"),
                # 学科：AI 建测验的弹窗里一直有"学科"下拉，但以前没落库，
                # 于是活动监控/测验列表都显示不出学科（只能显示"-"）。这里补列。
                ("subject", "TEXT DEFAULT ''"),
                # 知识点：AI 建测验的"主题"就是知识点（2026-10-17 起统一成一个字段），
                # 手动建卷也加了这个字段 —— 落库后可按知识点统计/复用
                ("knowledge_points", "TEXT DEFAULT ''"),
                # 随堂测验列表的手动排序（NULL=未调整，保持"新的在前"）
                ("sort_order", "INTEGER DEFAULT NULL"),
            ]:
                try:
                    c.execute(f"ALTER TABLE interaction_quizzes ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_iq_target ON interaction_quizzes(target_scope, target_grade, target_class)")
            except sqlite3.OperationalError:
                pass

            # ── 课堂互动：随堂测验答案表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS interaction_quiz_answers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quiz_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                answers TEXT NOT NULL,        -- JSON
                score REAL DEFAULT 0,
                submitted_at TEXT NOT NULL,
                UNIQUE(quiz_id, student_username)
            )""")

            # ── 字段迁移：interaction_quiz_answers 逐题批改结果 + 待批改标记(S-GRADING P3) ──
            # 旧表只有一个总分, 简答题判了多少分、谁判的、还剩几题没判 全都无处可查,
            # 前端只能"再精确匹配一遍"猜 → 简答题永远显示答错。
            for col_def in [
                ("graded", "TEXT DEFAULT ''"),
                ("ai_pending", "INTEGER DEFAULT 0"),
            ]:
                try:
                    c.execute(f"ALTER TABLE interaction_quiz_answers ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_iqa_ai_pending "
                          "ON interaction_quiz_answers(submitted_at) WHERE ai_pending=1")
            except sqlite3.OperationalError:
                pass

            # ── 课堂互动：快速投票表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS interaction_polls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                creator_username TEXT NOT NULL,
                question TEXT NOT NULL,
                options TEXT NOT NULL,         -- JSON 数组
                status TEXT DEFAULT 'active',
                created_at TEXT NOT NULL
            )""")
            # ── 字段迁移：interaction_polls 新增目标范围字段 ──
            for col_def in [
                ("target_scope", "TEXT DEFAULT 'teacher_classes'"),
                ("target_grade", "TEXT DEFAULT ''"),
                ("target_class", "TEXT DEFAULT ''"),
                ("target_users", "TEXT DEFAULT ''"),
                # 学科：投票的创建弹窗原先没有这一项，活动监控/列表的"学科"只能显示"-"
                ("subject", "TEXT DEFAULT ''"),
                # 课堂投票增强：匿名展示、截止时间、多选上限（0=不限）
                ("anonymous", "INTEGER DEFAULT 0"),
                ("ends_at", "TEXT DEFAULT ''"),
                ("max_choices", "INTEGER DEFAULT 0"),
            ]:
                try:
                    c.execute(f"ALTER TABLE interaction_polls ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ip_target ON interaction_polls(target_scope, target_grade, target_class)")
            except sqlite3.OperationalError:
                pass

            # ── 课堂互动：投票记录表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS interaction_poll_votes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                poll_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                selected_option INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(poll_id, student_username, selected_option)
            )""")

            # ── 课堂互动：学生提问表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS interaction_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                content TEXT NOT NULL,
                is_anonymous INTEGER DEFAULT 0,
                status TEXT DEFAULT 'pending',
                answer TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                answered_at TEXT,
                answered_by TEXT DEFAULT '',
                client_request_id TEXT,
                content_hash TEXT,
                dedup_bucket INTEGER DEFAULT 0,
                grade_id INTEGER,
                class_id INTEGER,
                subject TEXT DEFAULT '',
                knowledge_point TEXT DEFAULT '',
                is_pinned INTEGER DEFAULT 0,
                is_featured INTEGER DEFAULT 0,
                is_resolved INTEGER DEFAULT 0,
                resolved_at TEXT DEFAULT '',
                resolved_by TEXT DEFAULT ''
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_iq_student ON interaction_questions(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_iq_status ON interaction_questions(status)")
            except sqlite3.OperationalError:
                pass

            # ── 迁移：interaction_polls 添加 poll_type 列 ──
            try:
                c.execute("ALTER TABLE interaction_polls ADD COLUMN poll_type TEXT DEFAULT 'single'")
            except sqlite3.OperationalError:
                pass

            # ── 迁移：interaction_poll_votes 唯一约束改为 (poll_id, student_username, selected_option) ──
            # 支持多选投票：同一学生可对同一投票选择多个不同选项
            try:
                c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='interaction_poll_votes'")
                row = c.fetchone()
                if row and row[0]:
                    # 旧约束: UNIQUE(poll_id, student_username)
                    # 新约束: UNIQUE(poll_id, student_username, selected_option)
                    if "UNIQUE(poll_id, student_username)" in row[0] and "selected_option" not in row[0]:
                        c.execute("ALTER TABLE interaction_poll_votes RENAME TO interaction_poll_votes_old")
                        c.execute("""CREATE TABLE interaction_poll_votes (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            poll_id INTEGER NOT NULL,
                            student_username TEXT NOT NULL,
                            selected_option INTEGER NOT NULL,
                            created_at TEXT NOT NULL,
                            UNIQUE(poll_id, student_username, selected_option)
                        )""")
                        c.execute("""INSERT INTO interaction_poll_votes
                            (id, poll_id, student_username, selected_option, created_at)
                            SELECT id, poll_id, student_username, selected_option, created_at
                            FROM interaction_poll_votes_old""")
                        c.execute("DROP TABLE interaction_poll_votes_old")
            except sqlite3.OperationalError:
                pass

            # ── 迁移：interaction_questions 添加 answered_by 列（学生互答功能） ──
            try:
                c.execute("ALTER TABLE interaction_questions ADD COLUMN answered_by TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass

            # ── 迁移：提问幂等 / 短时去重字段 ──
            # client_request_id：前端提交时生成，网络重试复用同一个值 → 只入库一次
            # content_hash + dedup_bucket：同一学生 2 分钟内相同内容只入库一次
            for _ddl in (
                "ALTER TABLE interaction_questions ADD COLUMN client_request_id TEXT",
                "ALTER TABLE interaction_questions ADD COLUMN content_hash TEXT",
                "ALTER TABLE interaction_questions ADD COLUMN dedup_bucket INTEGER DEFAULT 0",
                "ALTER TABLE interaction_questions ADD COLUMN grade_id INTEGER",
                "ALTER TABLE interaction_questions ADD COLUMN class_id INTEGER",
                "ALTER TABLE interaction_questions ADD COLUMN subject TEXT DEFAULT ''",
                "ALTER TABLE interaction_questions ADD COLUMN knowledge_point TEXT DEFAULT ''",
                "ALTER TABLE interaction_questions ADD COLUMN is_pinned INTEGER DEFAULT 0",
                "ALTER TABLE interaction_questions ADD COLUMN is_featured INTEGER DEFAULT 0",
                "ALTER TABLE interaction_questions ADD COLUMN is_resolved INTEGER DEFAULT 0",
                "ALTER TABLE interaction_questions ADD COLUMN resolved_at TEXT DEFAULT ''",
                "ALTER TABLE interaction_questions ADD COLUMN resolved_by TEXT DEFAULT ''",
            ):
                try:
                    c.execute(_ddl)
                except sqlite3.OperationalError:
                    pass

            # 历史提问回填“提问时班级”快照：只补空值，不覆盖已写入的快照
            try:
                c.execute(
                    """UPDATE interaction_questions
                       SET grade_id = COALESCE(grade_id, (
                               SELECT u.grade_id FROM users u
                               WHERE u.username = interaction_questions.student_username)),
                           class_id = COALESCE(class_id, (
                               SELECT u.class_id FROM users u
                               WHERE u.username = interaction_questions.student_username))
                       WHERE grade_id IS NULL OR class_id IS NULL"""
                )
            except sqlite3.OperationalError:
                pass
            try:
                c.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_iq_client_req "
                    "ON interaction_questions(student_username, client_request_id) "
                    "WHERE client_request_id IS NOT NULL AND client_request_id <> ''"
                )
                c.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_iq_content_dedup "
                    "ON interaction_questions(student_username, content_hash, dedup_bucket) "
                    "WHERE content_hash IS NOT NULL AND content_hash <> ''"
                )
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_iq_scope_created "
                    "ON interaction_questions(grade_id, class_id, created_at)"
                )
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_iq_subject_created "
                    "ON interaction_questions(subject, created_at)"
                )
            except (sqlite3.OperationalError, sqlite3.IntegrityError):
                pass

            # ── 课堂提问：我也想问 / 追问 ──
            c.execute("""CREATE TABLE IF NOT EXISTS interaction_question_votes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(question_id, student_username)
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS interaction_question_followups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_iqv_qid "
                    "ON interaction_question_votes(question_id)"
                )
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_iqf_qid "
                    "ON interaction_question_followups(question_id, created_at)"
                )
            except sqlite3.OperationalError:
                pass

            # ── 课堂互动：多学生回答表（每个学生限答一次） ──
            c.execute("""CREATE TABLE IF NOT EXISTS interaction_question_answers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                answer TEXT NOT NULL,
                status TEXT DEFAULT 'pending_approval',
                created_at TEXT NOT NULL,
                UNIQUE(question_id, student_username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_iqa_qid ON interaction_question_answers(question_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_iqa_status ON interaction_question_answers(status)")
            except sqlite3.OperationalError:
                pass

            # ── 分组讨论表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS discussions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                creator_username TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                subject TEXT DEFAULT '',
                group_mode TEXT DEFAULT 'auto',
                group_count INTEGER DEFAULT 0,
                members_per_group INTEGER DEFAULT 0,
                ai_role TEXT DEFAULT 'guide',
                duration_minutes INTEGER DEFAULT 0,
                status TEXT DEFAULT 'pending',
                grade TEXT DEFAULT '',
                classes TEXT DEFAULT '',
                require_summary INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_disc_creator ON discussions(creator_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_disc_status ON discussions(status)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_disc_created ON discussions(created_at)")
            except sqlite3.OperationalError:
                pass
            # ── 字段迁移：discussions 新增目标范围字段 ──
            for col_def in [
                ("target_scope", "TEXT DEFAULT 'teacher_classes'"),
                ("target_grade", "TEXT DEFAULT ''"),
                ("target_class", "TEXT DEFAULT ''"),
                ("target_users", "TEXT DEFAULT ''"),
            ]:
                try:
                    c.execute(f"ALTER TABLE discussions ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在
            # ── 字段迁移：AI 助教自动引导开关 + 灵敏度 ──
            for col_def in [
                ("auto_guide", "INTEGER DEFAULT 1"),
                ("auto_guide_level", "TEXT DEFAULT 'standard'"),
            ]:
                try:
                    c.execute(f"ALTER TABLE discussions ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass  # 字段已存在
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_disc_target ON discussions(target_scope, target_grade, target_class)")
            except sqlite3.OperationalError:
                pass

            # ── 讨论小组表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS discussion_groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                discussion_id INTEGER NOT NULL REFERENCES discussions(id),
                group_index INTEGER NOT NULL,
                name TEXT DEFAULT ''
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_dg_disc ON discussion_groups(discussion_id)")
            except sqlite3.OperationalError:
                pass

            # ── 讨论组成员表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS discussion_members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL REFERENCES discussion_groups(id),
                username TEXT NOT NULL,
                role TEXT DEFAULT 'member',
                joined_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_dm_group ON discussion_members(group_id)")
                c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_dm_user_disc ON discussion_members(group_id, username)")
            except sqlite3.OperationalError:
                pass
            # 预分配花名册 vs 实到：开始讨论时按范围一次性写入 joined=0，
            # 学生真正进入讨论室时置 1；「参与人数」只统计实到，
            # 否则按「任教班级」=全校范围开始讨论会把 1400+ 名单当参与数。
            try:
                c.execute("ALTER TABLE discussion_members ADD COLUMN joined INTEGER DEFAULT 1")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_dm_group_joined ON discussion_members(group_id, joined)")
            except sqlite3.OperationalError:
                pass

            # ── 讨论消息表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS discussion_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL REFERENCES discussion_groups(id),
                username TEXT,
                content TEXT NOT NULL,
                msg_type TEXT DEFAULT 'text',
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_dmsg_group ON discussion_messages(group_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_dmsg_time ON discussion_messages(created_at)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_dmsg_type ON discussion_messages(msg_type)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_dmsg_group_id ON discussion_messages(group_id, id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_dm_username ON discussion_members(username)")
            except sqlite3.OperationalError:
                pass
            # 发言幂等键：网络超时重试时不产生重复消息
            try:
                c.execute("ALTER TABLE discussion_messages ADD COLUMN client_request_id TEXT")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_dmsg_client_request "
                    "ON discussion_messages(group_id, client_request_id) "
                    "WHERE client_request_id IS NOT NULL AND client_request_id != ''"
                )
            except sqlite3.OperationalError:
                pass

            # ── 讨论报告表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS discussion_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                discussion_id INTEGER NOT NULL REFERENCES discussions(id),
                group_id INTEGER,
                report_content TEXT NOT NULL,
                generated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_dr_disc ON discussion_reports(discussion_id)")
            except sqlite3.OperationalError:
                pass

            # ── AI 教案缓存表（G8: 导出教案不再重复调用大模型）──
            c.execute("""CREATE TABLE IF NOT EXISTS ai_lesson_plan_cache (
                kp_id INTEGER PRIMARY KEY,
                content TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")

            # ═══════════════════════════════════════════════
            # 课程大纲模块（v2.3）
            # ═══════════════════════════════════════════════

            # ── 课程表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS courses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                code TEXT DEFAULT '',
                description TEXT DEFAULT '',
                grade TEXT DEFAULT '',
                cover_image TEXT DEFAULT '',
                sort_order INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                subject TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            # 兼容旧表：添加 subject 列（学科）
            try:
                c.execute("ALTER TABLE courses ADD COLUMN subject TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass  # 列已存在

            # ── 章/节表（自引用 parent_id，支持无限嵌套） ──
            c.execute("""CREATE TABLE IF NOT EXISTS chapters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id INTEGER NOT NULL REFERENCES courses(id),
                parent_id INTEGER DEFAULT NULL REFERENCES chapters(id),
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                sort_order INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")

            # ── 知识点表（叶子节点） ──
            c.execute("""CREATE TABLE IF NOT EXISTS knowledge_points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chapter_id INTEGER NOT NULL REFERENCES chapters(id),
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                learning_objectives TEXT DEFAULT '',
                difficulty TEXT DEFAULT 'medium',
                estimated_minutes INTEGER DEFAULT 0,
                sort_order INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")

            # ── 课程资源绑定表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS curriculum_bindings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                knowledge_point_id INTEGER NOT NULL REFERENCES knowledge_points(id),
                resource_type TEXT NOT NULL,
                resource_id INTEGER NOT NULL,
                sort_order INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(knowledge_point_id, resource_type, resource_id)
            )""")

            # ── 迁移：curriculum_bindings.resource_id INTEGER → TEXT ──
            # 「作业」的主键本来就是 TEXT（tasks.id 形如 root_xxx_1792666468_100b7b43），
            # 旧声明 INTEGER 让作业从上线起就绑不上：候选列表能列出来，提交必 422。
            # 现在所有类型统一按字符串主键存取，历史数字行 CAST 成文本一次迁完。
            # 重建手法与上面 shared_resources 的「带旧 CHECK 就重建」一致：
            # rename → create → copy → drop，索引由后面的 CREATE INDEX IF NOT EXISTS 补回。
            _cb_ddl = str((c.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='curriculum_bindings'"
            ).fetchone() or [""])[0])
            if "resource_id INTEGER" in _cb_ddl:
                try:
                    c.execute("DROP TABLE IF EXISTS curriculum_bindings_old")
                    c.execute("ALTER TABLE curriculum_bindings RENAME TO curriculum_bindings_old")
                    c.execute("""CREATE TABLE curriculum_bindings (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        knowledge_point_id INTEGER NOT NULL REFERENCES knowledge_points(id),
                        resource_type TEXT NOT NULL,
                        resource_id TEXT NOT NULL,
                        sort_order INTEGER DEFAULT 0,
                        created_at TEXT NOT NULL,
                        UNIQUE(knowledge_point_id, resource_type, resource_id)
                    )""")
                    c.execute(
                        """INSERT INTO curriculum_bindings
                           (id, knowledge_point_id, resource_type, resource_id, sort_order, created_at)
                           SELECT id, knowledge_point_id, resource_type,
                                  CAST(resource_id AS TEXT), sort_order, created_at
                           FROM curriculum_bindings_old""")
                    c.execute("DROP TABLE curriculum_bindings_old")
                except sqlite3.OperationalError:
                    pass  # 首次创建或已迁移

            # ── 学生学习进度表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS learning_progress (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL REFERENCES users(username),
                knowledge_point_id INTEGER NOT NULL REFERENCES knowledge_points(id),
                status TEXT DEFAULT 'not_started',
                score REAL DEFAULT 0,
                completed_at TEXT DEFAULT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(student_username, knowledge_point_id)
            )""")

            # ── 课程大纲索引 ──
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_courses_status ON courses(status)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_chapters_course ON chapters(course_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_chapters_parent ON chapters(parent_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_kp_chapter ON knowledge_points(chapter_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_cb_kp ON curriculum_bindings(knowledge_point_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_cb_type ON curriculum_bindings(resource_type, resource_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_lp_student ON learning_progress(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_lp_kp ON learning_progress(knowledge_point_id)")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════
            # AI 讲演模块（知识点级「音频 + 分页画面」）
            # 设计见 docs/ai-lessoncast/00-方案建议.md
            # ═══════════════════════════════════════════════

            # ── 讲演主表：一个知识点每种讲述风格最多一版（换档位=覆盖当前版）──
            # pages_json 存分页大纲（含未合成的台词），segments_json 存音频段
            # （page/speaker/text/url/seconds）。页面由前端版式模板渲染，不落 HTML 文件。
            c.execute("""CREATE TABLE IF NOT EXISTS lesson_casts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kp_id INTEGER NOT NULL REFERENCES knowledge_points(id),
                course_id INTEGER DEFAULT NULL,
                chapter_id INTEGER DEFAULT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'draft',
                speaker_mode TEXT NOT NULL DEFAULT 'duo',
                title TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                name_a TEXT DEFAULT '主讲',
                name_b TEXT DEFAULT '互动',
                voice_a TEXT DEFAULT '',
                voice_b TEXT DEFAULT '',
                minutes INTEGER DEFAULT 5,
                pages_json TEXT DEFAULT '[]',
                segments_json TEXT DEFAULT '[]',
                total_seconds REAL DEFAULT 0,
                plan_hash TEXT DEFAULT '',
                audio_hash TEXT DEFAULT '',
                created_by TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")

            # ── 播放断点：与学生「知识点掌握状态」分开，避免污染进度统计口径 ──
            # 不加 users 外键：断点是可随时重建的附属数据，不该挡住用户删除。
            c.execute("""CREATE TABLE IF NOT EXISTS cast_playback (
                kp_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                cast_id INTEGER NOT NULL,
                page_idx INTEGER DEFAULT 0,
                seg_idx INTEGER DEFAULT 0,
                pos REAL DEFAULT 0,
                done_pages TEXT DEFAULT '[]',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (kp_id, username)
            )""")

            # ── 播客（html 页）收听进度：只记"实际听到的媒体秒数"折算的百分比 ──
            c.execute("""CREATE TABLE IF NOT EXISTS resource_listen_progress (
                student_username TEXT NOT NULL,
                file_path TEXT NOT NULL,
                percent REAL DEFAULT 0,
                completed INTEGER DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (student_username, file_path)
            )""")

            try:
                c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cast_kp_mode_ver "
                          "ON lesson_casts(kp_id, speaker_mode, version)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_cast_kp_status ON lesson_casts(kp_id, status)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_cast_course ON lesson_casts(course_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_cast_play_user ON cast_playback(username)")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════
            # 资源分组模块（v2.7）
            # ═══════════════════════════════════════════════

            c.execute("""CREATE TABLE IF NOT EXISTS resource_groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                group_name TEXT NOT NULL,
                sort_order INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(username, group_name)
            )""")

            c.execute("""CREATE TABLE IF NOT EXISTS resource_group_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL REFERENCES resource_groups(id),
                file_path TEXT NOT NULL,
                sort_order INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(group_id, file_path)
            )""")

            # 回收站：删除只把字节挪进 <账号目录>/_resource_trash，原路径与元信息留在这里。
            # 内容类型标注与分组引用故意不在这里清 —— 还原后按原路径自动复用。
            # scope = 来源目录：html（网页管理）/ downloads（文件中心），两者共用一个回收站
            c.execute("""CREATE TABLE IF NOT EXISTS resource_trash (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                scope TEXT NOT NULL DEFAULT 'html',
                rel_path TEXT NOT NULL,
                trash_rel TEXT NOT NULL,
                is_dir INTEGER DEFAULT 0,
                size INTEGER DEFAULT 0,
                deleted_at TEXT NOT NULL,
                deleted_by TEXT NOT NULL
            )""")
            # 老库补列（表已存在但没有 scope）
            _trash_cols = {r[1] for r in c.execute("PRAGMA table_info(resource_trash)").fetchall()}
            if "scope" not in _trash_cols:
                c.execute("ALTER TABLE resource_trash ADD COLUMN scope TEXT NOT NULL DEFAULT 'html'")
                logger.info("[db-migrate] resource_trash 增加 scope 列")
            c.execute(
                "CREATE INDEX IF NOT EXISTS idx_resource_trash_user "
                "ON resource_trash(username, deleted_at)"
            )

            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_rg_username ON resource_groups(username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_rgi_group ON resource_group_items(group_id)")
            except sqlite3.OperationalError:
                pass

            # 资源内容类型标注（v8.9 C 档）：网页资源没有主数据表（列表是磁盘扫描出来的），
            # 所以单独存一份显式标注。键是相对项目根的 POSIX 物理路径（本身已含属主目录，
            # 如 root/html/x.html），同一个物理文件被多人共享也只有一份内容类型。
            # set_by：manual(人工) > ai(AI 补标) > rule(生成时写入)，见 backend/resource_kind.py。
            c.execute("""CREATE TABLE IF NOT EXISTS resource_kind_marks (
                file_path TEXT PRIMARY KEY,
                sub_kind TEXT NOT NULL,
                set_by TEXT NOT NULL DEFAULT 'manual',
                set_by_user TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            )""")
            # render：呈现方式（'' = 普通网页 / 'three' = 3D 场景）。
            # 为什么不新建一张表：这条信息和 sub_kind 一样是「同一个物理文件只有一个口径」，
            # 分表就要处理两边不同步；加列的成本只是旧行为空串（= 不是 3D），语义天然正确。
            _ensure_column(c, "resource_kind_marks", "render", "TEXT DEFAULT ''")

            # ═══════════════════════════════════════════════
            # 资源查看日志表（v6.7）
            # ═══════════════════════════════════════════════

            c.execute("""CREATE TABLE IF NOT EXISTS resource_view_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id INTEGER DEFAULT 0,
                knowledge_point_id INTEGER DEFAULT NULL,
                binding_id INTEGER DEFAULT NULL,
                source TEXT DEFAULT 'curriculum',
                file_path TEXT NOT NULL,
                owner_username TEXT DEFAULT '',
                viewed_at TEXT NOT NULL,
                ip_address TEXT DEFAULT ''
            )""")

            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_rvl_student ON resource_view_logs(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_rvl_resource ON resource_view_logs(resource_type, resource_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_rvl_kp ON resource_view_logs(knowledge_point_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_rvl_time ON resource_view_logs(viewed_at)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_rvl_owner ON resource_view_logs(owner_username)")
            except sqlite3.OperationalError:
                pass

            # ── 同步练习相关表（practice_sessions / practice_session_questions /
            #     practice_attempts）住在 questions.db，由 question_db.init_question_db()
            #     负责建表建索引；主库不再创建同名表，免得"查错库还静默返回空"。

            # ═══════════════════════════════════════════════
            # 积分奖励模块（v4.1）
            # ═══════════════════════════════════════════════

            # ── 活动积分记录表（每次活动的奖励流水） ──
            c.execute("""CREATE TABLE IF NOT EXISTS activity_rewards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                activity_type TEXT NOT NULL,
                activity_id TEXT NOT NULL,
                activity_title TEXT DEFAULT '',
                reward_type TEXT NOT NULL,
                points INTEGER NOT NULL,
                reason TEXT DEFAULT '',
                teacher_username TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ar_student ON activity_rewards(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_tuh_student ON title_upgrade_history(student_username, created_at)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ar_activity ON activity_rewards(activity_type, activity_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ar_created ON activity_rewards(created_at)")
            except sqlite3.OperationalError:
                pass

            # ── 积分幂等唯一索引（先归位重复行，再建索引） ──
            # award_participation/award_grade 的幂等靠"先查后插"，并发双击或前端重试
            # 会插进两行同键流水。这里用唯一索引把幂等交给数据库，失败必须留日志：
            # 静默 pass 会让"约束其实没建成"这件事永远没人知道。
            try:
                dupes = c.execute(
                    """SELECT student_username, activity_type, activity_id, reward_type,
                              COUNT(*), MIN(id), GROUP_CONCAT(id)
                       FROM activity_rewards
                       GROUP BY 1, 2, 3, 4 HAVING COUNT(*) > 1"""
                ).fetchall()
                affected: set[str] = set()
                if dupes:
                    drop_ids: list[int] = []
                    for stu, _t, _i, _r, _n, keep_id, ids in dupes:
                        affected.add(stu)
                        for i in str(ids).split(","):
                            if int(i) != int(keep_id):     # 保留最早那条（首次真实发放）
                                drop_ids.append(int(i))
                    if drop_ids:
                        c.executemany("DELETE FROM activity_rewards WHERE id=?",
                                      [(i,) for i in drop_ids])
                        for stu in affected:               # 删了流水必须同步回总分，否则榜虚高
                            c.execute(
                                """UPDATE student_total_points SET total_points =
                                       (SELECT COALESCE(SUM(points), 0) FROM activity_rewards ar
                                        WHERE ar.student_username = student_total_points.student_username)
                                   WHERE student_username = ?""", (stu,))
                        logger.warning(
                            f"[db] activity_rewards 幂等键重复 {len(dupes)} 组，已删除多余 {len(drop_ids)} 行"
                            f"（保留最早一条并重算 {len(affected)} 名学生总分）")
                c.execute(
                    """CREATE UNIQUE INDEX IF NOT EXISTS uq_ar_student_key
                       ON activity_rewards(student_username, activity_type, activity_id, reward_type)"""
                )
            except sqlite3.OperationalError as e:
                logger.error(f"[db] 积分幂等唯一索引创建失败（幂等仍只靠应用层先查后插）: {e}")

            # ── 学生积分汇总表（缓存，避免每次都 SUM） ──
            c.execute("""CREATE TABLE IF NOT EXISTS student_total_points (
                student_username TEXT PRIMARY KEY,
                total_points INTEGER DEFAULT 0,
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_stp_points ON student_total_points(total_points DESC)")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════
            # 称号系统模块（v4.5）
            # ═══════════════════════════════════════════════

            # ── 学生主称号表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS student_titles (
                student_username TEXT PRIMARY KEY,
                title_level INTEGER DEFAULT 1,
                title_name TEXT DEFAULT '初窥门径',
                unlocked_at TEXT,
                updated_at TEXT
            )""")

            # ── 称号升级历史表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS title_upgrade_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                old_title TEXT DEFAULT '',
                new_title TEXT NOT NULL,
                title_type TEXT DEFAULT 'main',
                subject TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_tuh_student ON title_upgrade_history(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_tuh_created ON title_upgrade_history(created_at)")
            except sqlite3.OperationalError:
                pass

            # ── 学生学科称号表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS student_subject_titles (
                student_username TEXT NOT NULL,
                subject TEXT NOT NULL,
                question_count INTEGER DEFAULT 0,
                score_earned REAL DEFAULT 0,
                score_total REAL DEFAULT 0,
                title_level INTEGER DEFAULT 1,
                title_name TEXT DEFAULT '入门',
                updated_at TEXT,
                PRIMARY KEY (student_username, subject)
            )""")
            # 存量库补列：学科称号现在要看正确率（答得少但答对，比乱答更值得鼓励）
            _ensure_column(c, "student_subject_titles", "score_earned", "REAL DEFAULT 0")
            _ensure_column(c, "student_subject_titles", "score_total", "REAL DEFAULT 0")

            # ── 学生成就徽章表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS student_badges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                badge_id TEXT NOT NULL,
                badge_name TEXT NOT NULL,
                unlocked_at TEXT NOT NULL,
                UNIQUE(student_username, badge_id)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_sb_student ON student_badges(student_username)")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════
            # 考勤统计模块（v4.3）
            # ═══════════════════════════════════════════════

            # ── 登录日志表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS login_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                student_name TEXT DEFAULT '',
                grade TEXT DEFAULT '',
                class_name TEXT DEFAULT '',
                login_time TEXT NOT NULL,
                login_ip TEXT DEFAULT '',
                user_agent TEXT DEFAULT '',
                logout_time TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_ll_username ON login_logs(username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ll_class ON login_logs(grade, class_name)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_ll_time ON login_logs(login_time)")
            except sqlite3.OperationalError:
                pass

            # ── 配置同步节点记录表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS config_sync_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                node_id TEXT NOT NULL,
                hostname TEXT DEFAULT '',
                caller_ip TEXT DEFAULT '',
                public_ip TEXT DEFAULT '',
                country TEXT DEFAULT '',
                region TEXT DEFAULT '',
                city TEXT DEFAULT '',
                isp TEXT DEFAULT '',
                app_version TEXT DEFAULT '',
                platform_info TEXT DEFAULT '',
                python_version TEXT DEFAULT '',
                raw_body TEXT DEFAULT '',
                first_sync TEXT DEFAULT (datetime('now', 'localtime')),
                last_sync TEXT DEFAULT (datetime('now', 'localtime')),
                sync_count INTEGER DEFAULT 1
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_csl_node ON config_sync_logs(node_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_csl_last ON config_sync_logs(last_sync)")
            except sqlite3.OperationalError:
                pass

            # ── 站点计数器（只增不减）：登录页"累计访问"用它，与下面 IP 账本同一套设计 ──
            #    （独立于明细清理、永久累计，实现见 backend/site_stats.py）
            #    为什么不用 COUNT(login_logs)：管理员可批量删除登录历史，那样累计数会倒退。
            c.execute("""CREATE TABLE IF NOT EXISTS site_counter (
                key TEXT PRIMARY KEY,
                value INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT
            )""")
            try:
                # 首次建档：基线取当前留存的明细条数。启用前被删过的历史追不回来，
                # 但只偏低一次，之后严格只增。已有计数器时 INSERT OR IGNORE 不动它。
                c.execute("""INSERT OR IGNORE INTO site_counter (key, value, updated_at)
                             SELECT 'login_total', COUNT(*), datetime('now', 'localtime')
                             FROM login_logs""")
            except sqlite3.OperationalError:
                pass

            # ── IP 活跃日账本（每 IP 一行，跨天自增；独立于明细清理，永久累计）──
            c.execute("""CREATE TABLE IF NOT EXISTS ip_active_ledger (
                ip TEXT PRIMARY KEY,
                active_days INTEGER NOT NULL DEFAULT 1,
                last_active TEXT NOT NULL,
                first_seen TEXT NOT NULL,
                total_hits INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT
            )""")
            try:
                # 回填：仅账本里没有的 IP，从现存明细按自然日去重建档
                c.execute("""INSERT OR IGNORE INTO ip_active_ledger
                             (ip, active_days, last_active, first_seen, total_hits, updated_at)
                             SELECT caller_ip, COUNT(DISTINCT date(first_sync)),
                                    MAX(date(first_sync)), MIN(date(first_sync)),
                                    COUNT(*), datetime('now', 'localtime')
                             FROM config_sync_logs
                             WHERE caller_ip NOT IN ('', 'unknown', 'no-ip')
                             GROUP BY caller_ip""")
            except sqlite3.OperationalError:
                pass

            # ── 主机活跃日账本（每主机名一行；动态出口 IP 场景下与 IP 账本并行累计）──
            c.execute("""CREATE TABLE IF NOT EXISTS host_active_ledger (
                hostname TEXT PRIMARY KEY,
                active_days INTEGER NOT NULL DEFAULT 1,
                last_active TEXT NOT NULL,
                first_seen TEXT NOT NULL,
                total_hits INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT
            )""")
            try:
                c.execute("""INSERT OR IGNORE INTO host_active_ledger
                             (hostname, active_days, last_active, first_seen, total_hits, updated_at)
                             SELECT hostname, COUNT(DISTINCT date(first_sync)),
                                    MAX(date(first_sync)), MIN(date(first_sync)),
                                    COUNT(*), datetime('now', 'localtime')
                             FROM config_sync_logs
                             WHERE hostname IS NOT NULL AND hostname <> ''
                             GROUP BY hostname""")
            except sqlite3.OperationalError:
                pass

            # ── 节点注册表（控制台统计唯一口径：一台设备一行）──
            c.execute("""CREATE TABLE IF NOT EXISTS node_registry (
                node_key TEXT PRIMARY KEY,
                first_seen TEXT DEFAULT '',
                last_seen TEXT DEFAULT '',
                active_days INTEGER NOT NULL DEFAULT 0,
                total_hits INTEGER NOT NULL DEFAULT 0,
                first_version TEXT DEFAULT '',
                last_version TEXT DEFAULT '',
                country TEXT DEFAULT '',
                region TEXT DEFAULT '',
                city TEXT DEFAULT '',
                isp TEXT DEFAULT '',
                is_test INTEGER NOT NULL DEFAULT 0
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_nr_last ON node_registry(last_seen)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_nr_active ON node_registry(active_days)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_nr_test ON node_registry(is_test)")
            except sqlite3.OperationalError:
                pass

            # ── 节点日汇总（今日/7日/30日/趋势用，365 天保留）──
            c.execute("""CREATE TABLE IF NOT EXISTS node_daily_active (
                node_key TEXT NOT NULL,
                day TEXT NOT NULL,
                hits INTEGER NOT NULL DEFAULT 1,
                is_test INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (node_key, day)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_nda_day ON node_daily_active(day)")
            except sqlite3.OperationalError:
                pass

            # 首次建档：从现存明细/主机账本回填（只跑一次；否则每次 reload 都会做重度回填）
            _sync_done = c.execute("SELECT 1 FROM site_counter WHERE key='sync_registry_backfill_v1'").fetchone()
            if not _sync_done:
                # 首次建档：从现存明细回填（明细只有约 7 天，回填仅作起点）
                try:
                    _k = node_key_sql()
                    c.execute(f"""INSERT OR IGNORE INTO node_registry
                                 (node_key, first_seen, last_seen, active_days, total_hits)
                                 SELECT k.node_key, MIN(k.day), MAX(k.day),
                                        COUNT(DISTINCT k.day), COUNT(*)
                                 FROM (SELECT {_k} AS node_key, date(first_sync) AS day
                                       FROM config_sync_logs) k
                                 GROUP BY k.node_key""")
                    # 主机账本里有、但当前明细已滚掉的历史节点也补进注册表。
                    c.execute("""INSERT OR IGNORE INTO node_registry
                                 (node_key, first_seen, last_seen, active_days, total_hits)
                                 SELECT 'h:' || LOWER(TRIM(hostname)), first_seen, last_active,
                                        active_days, total_hits
                                 FROM host_active_ledger
                                 WHERE hostname IS NOT NULL AND TRIM(hostname) <> ''""")
                    _ks = node_key_sql("s")
                    c.execute(f"""UPDATE node_registry SET
                        first_version = COALESCE((SELECT s.app_version FROM config_sync_logs s
                            WHERE {_ks}=node_registry.node_key ORDER BY s.id ASC LIMIT 1), first_version),
                        last_version = COALESCE((SELECT s.app_version FROM config_sync_logs s
                            WHERE {_ks}=node_registry.node_key ORDER BY s.id DESC LIMIT 1), last_version),
                        country = COALESCE((SELECT s.country FROM config_sync_logs s
                            WHERE {_ks}=node_registry.node_key ORDER BY s.id DESC LIMIT 1), country),
                        region = COALESCE((SELECT s.region FROM config_sync_logs s
                            WHERE {_ks}=node_registry.node_key ORDER BY s.id DESC LIMIT 1), region),
                        city = COALESCE((SELECT s.city FROM config_sync_logs s
                            WHERE {_ks}=node_registry.node_key ORDER BY s.id DESC LIMIT 1), city),
                        isp = COALESCE((SELECT s.isp FROM config_sync_logs s
                            WHERE {_ks}=node_registry.node_key ORDER BY s.id DESC LIMIT 1), isp)
                    """)
                    c.execute(f"""INSERT OR IGNORE INTO node_daily_active (node_key, day, hits)
                                 SELECT k.node_key, k.day, COUNT(*)
                                 FROM (SELECT {_k} AS node_key, date(first_sync) AS day
                                       FROM config_sync_logs) k
                                 GROUP BY k.node_key, k.day""")
                except sqlite3.OperationalError:
                    pass

                try:
                    # 回填历史活跃天数/心跳次数：主机账本比 7 天明细更完整。
                    c.execute("""UPDATE node_registry SET
                        active_days = MAX(active_days, COALESCE((
                            SELECT h.active_days FROM host_active_ledger h
                            WHERE 'h:' || LOWER(TRIM(h.hostname)) = node_registry.node_key), active_days)),
                        total_hits = MAX(total_hits, COALESCE((
                            SELECT h.total_hits FROM host_active_ledger h
                            WHERE 'h:' || LOWER(TRIM(h.hostname)) = node_registry.node_key), total_hits)),
                        last_seen = MAX(last_seen, COALESCE((
                            SELECT h.last_active FROM host_active_ledger h
                            WHERE 'h:' || LOWER(TRIM(h.hostname)) = node_registry.node_key), last_seen))
                        WHERE node_key LIKE 'h:%'""")
                except sqlite3.OperationalError:
                    pass

                try:
                    # 历史地区写法归一（与 backend/sync_identity.normalize_country 同口径）
                    c.execute("UPDATE node_registry SET country='中国' WHERE country IN ('中華人民共和國','中华人民共和国','China','中国大陆','中国内地')")
                    c.execute("UPDATE node_registry SET country='中国香港' WHERE country IN ('香港','Hong Kong')")
                    c.execute("UPDATE node_registry SET country='中国澳门' WHERE country IN ('澳门','Macau')")
                    c.execute("UPDATE node_registry SET country='中国台湾' WHERE country IN ('台湾','Taiwan')")
                    c.execute("UPDATE node_registry SET country='美国' WHERE country IN ('United States','USA')")
                    c.execute("UPDATE node_registry SET country='新加坡' WHERE country IN ('Singapore')")
                    c.execute("UPDATE node_registry SET country='韩国' WHERE country IN ('South Korea','Korea')")
                    c.execute("UPDATE node_registry SET country='泰国' WHERE country IN ('Thailand')")
                    c.execute("UPDATE node_registry SET country='未知' WHERE country='' OR country IS NULL")
                except sqlite3.OperationalError:
                    pass

                c.execute("INSERT OR REPLACE INTO site_counter (key, value, updated_at) VALUES ('sync_registry_backfill_v1', 1, datetime('now', 'localtime'))")

            # ── IP 地理位置缓存表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS geo_cache (
                ip TEXT PRIMARY KEY,
                geo_data TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now', 'localtime')),
                expires_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_geo_expires ON geo_cache(expires_at)")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════
            # 知识闯关模块
            # ═══════════════════════════════════════════════

            # ── 闯关记录表（每轮一条） ──
            c.execute("""CREATE TABLE IF NOT EXISTS quest_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                total_questions INTEGER DEFAULT 15,
                answered_count INTEGER DEFAULT 0,
                correct_count INTEGER DEFAULT 0,
                score INTEGER DEFAULT 0,
                wrong_question_index INTEGER DEFAULT 0,
                lifelines_used TEXT DEFAULT '[]',
                current_question_index INTEGER DEFAULT 0,
                used_categories TEXT DEFAULT '[]',
                completed INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                completed_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qr_student ON quest_records(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qr_status ON quest_records(student_username, completed)")
            except sqlite3.OperationalError:
                pass

            # ── 闯关题目记录表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS quest_question_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quest_id INTEGER NOT NULL,
                sort_order INTEGER NOT NULL,
                category TEXT DEFAULT '',
                question_text TEXT NOT NULL,
                options TEXT NOT NULL,
                correct_answer TEXT NOT NULL,
                student_answer TEXT DEFAULT '',
                is_correct INTEGER DEFAULT -1,
                lifeline_used TEXT DEFAULT '',
                time_spent INTEGER DEFAULT 0,
                score INTEGER DEFAULT 0,
                explanation TEXT NOT NULL,
                svg_content TEXT DEFAULT '',
                has_svg INTEGER DEFAULT 0,
                media_files TEXT DEFAULT '',
                media_placeholders TEXT DEFAULT '',
                FOREIGN KEY (quest_id) REFERENCES quest_records(id)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqr_quest ON quest_question_records(quest_id)")
            except sqlite3.OperationalError:
                pass

            # 每题下发时刻（服务端计时真值）与本场解锁的徽章
            _ensure_column(c, "quest_question_records", "served_at", "REAL DEFAULT 0")
            _ensure_column(c, "quest_records", "unlocked_json", "TEXT DEFAULT ''")
            # M2/C1 三命制：答错/超时扣命，命尽终止；旧行默认 3
            _ensure_column(c, "quest_records", "lives_left", "INTEGER DEFAULT 3")

            # ── 闯关徽章计数表（可重复收集） ──
            c.execute("""CREATE TABLE IF NOT EXISTS quest_badge_counts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL UNIQUE,
                total_success_count INTEGER DEFAULT 0,
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qbc_student ON quest_badge_counts(student_username)")
            except sqlite3.OperationalError:
                pass

            # ── 闯关题库表（AI 出题持久化，可复用） ──
            c.execute("""CREATE TABLE IF NOT EXISTS quest_question_bank (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                question_text TEXT NOT NULL UNIQUE,
                options TEXT NOT NULL,
                correct_answer TEXT NOT NULL,
                explanation TEXT NOT NULL,
                used_count INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                svg_content TEXT DEFAULT '',
                has_svg INTEGER DEFAULT 0,
                media_files TEXT DEFAULT '',
                media_placeholders TEXT DEFAULT ''
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqb_category ON quest_question_bank(category)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqb_used ON quest_question_bank(used_count)")
            except sqlite3.OperationalError:
                pass

            # ── M2/C2 闯关域内错题集（百科，独立于课程 wrong_book，永不互写）──
            try:
                c.execute("""CREATE TABLE IF NOT EXISTS quest_wrong_book (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                bank_question_id INTEGER DEFAULT 0,
                question_key TEXT NOT NULL,
                category TEXT DEFAULT '',
                question_text TEXT DEFAULT '',
                options TEXT DEFAULT '{}',
                correct_answer TEXT DEFAULT '',
                explanation TEXT DEFAULT '',
                wrong_count INTEGER DEFAULT 1,
                last_wrong_at TEXT DEFAULT ''
                )""")
                c.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_qwb_student_key ON quest_wrong_book(student_username, question_key)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qwb_student_time ON quest_wrong_book(student_username, last_wrong_at)")
            except sqlite3.OperationalError:
                pass

            # ── quest_records 增加 use_bank 标记 ──
            try:
                c.execute("ALTER TABLE quest_records ADD COLUMN use_bank INTEGER DEFAULT 0")
            except sqlite3.OperationalError:
                pass

            # ── 闯关题目表媒体字段迁移（兼容旧表） ──
            for col in ['svg_content', 'has_svg', 'media_files', 'media_placeholders']:
                try:
                    if col == 'has_svg':
                        c.execute(f"ALTER TABLE quest_question_records ADD COLUMN {col} INTEGER DEFAULT 0")
                    else:
                        c.execute(f"ALTER TABLE quest_question_records ADD COLUMN {col} TEXT DEFAULT ''")
                except sqlite3.OperationalError:
                    pass
            for col in ['svg_content', 'has_svg', 'media_files', 'media_placeholders']:
                try:
                    if col == 'has_svg':
                        c.execute(f"ALTER TABLE quest_question_bank ADD COLUMN {col} INTEGER DEFAULT 0")
                    else:
                        c.execute(f"ALTER TABLE quest_question_bank ADD COLUMN {col} TEXT DEFAULT ''")
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # ── 闯关题目 (quest_id, sort_order) 幂等约束 ──
            # 后台补题/按需生成都依赖 INSERT OR IGNORE 去重，必须先有唯一索引；
            # 旧表可能已有历史重复行（并发补货竞态遗留），先清理再建索引。
            try:
                c.execute("""
                    DELETE FROM quest_question_records
                    WHERE id NOT IN (
                        SELECT CASE
                                 WHEN MAX(CASE WHEN is_correct >= 0 THEN id END) IS NOT NULL
                                 THEN MAX(CASE WHEN is_correct >= 0 THEN id END)
                                 ELSE MIN(id)
                               END
                        FROM quest_question_records
                        GROUP BY quest_id, sort_order
                    )
                """)
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_qqr_quest_sort
                             ON quest_question_records(quest_id, sort_order)""")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════
            # 知识抢答活动模块
            # ═══════════════════════════════════════════════

            # ── 抢答活动房间表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS quick_quiz_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_code TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                creator_username TEXT NOT NULL,
                status TEXT DEFAULT 'waiting',
                question_source TEXT DEFAULT 'bank',
                question_count INTEGER DEFAULT 10,
                time_limit INTEGER DEFAULT 15,
                scoring_mode TEXT DEFAULT 'speed',
                min_players INTEGER DEFAULT 2,
                max_players INTEGER DEFAULT 50,
                target_grade TEXT DEFAULT '',
                target_class TEXT DEFAULT '',
                use_ai_generate INTEGER DEFAULT 0,
                subject TEXT DEFAULT '',
                knowledge_points TEXT DEFAULT '',
                difficulty TEXT DEFAULT 'medium',
                created_at TEXT NOT NULL,
                started_at TEXT,
                ended_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqr_code ON quick_quiz_rooms(room_code)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqr_creator ON quick_quiz_rooms(creator_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqr_status ON quick_quiz_rooms(status)")
            except sqlite3.OperationalError:
                pass
            # 兼容旧表：添加 target_scope 和 target_users 列
            try:
                c.execute("ALTER TABLE quick_quiz_rooms ADD COLUMN target_scope TEXT DEFAULT 'teacher_classes'")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("ALTER TABLE quick_quiz_rooms ADD COLUMN target_users TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass

            # 公布停留秒数（答案公布到下一题的间隔；0=教师手动推进）
            _ensure_column(c, "quick_quiz_rooms", "reveal_hold_sec", "INTEGER DEFAULT 5")

            # ── 抢答活动参与者表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS quick_quiz_players (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                student_name TEXT DEFAULT '',
                grade TEXT DEFAULT '',
                class_name TEXT DEFAULT '',
                total_score REAL DEFAULT 0,
                correct_count INTEGER DEFAULT 0,
                wrong_count INTEGER DEFAULT 0,
                total_time REAL DEFAULT 0,
                streak INTEGER DEFAULT 0,
                max_streak INTEGER DEFAULT 0,
                joined_at TEXT NOT NULL,
                UNIQUE(room_id, student_username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqp_room ON quick_quiz_players(room_id)")
            except sqlite3.OperationalError:
                pass

            # ── 抢答活动题目表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS quick_quiz_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                sort_order INTEGER NOT NULL,
                question_text TEXT NOT NULL,
                options TEXT NOT NULL,
                correct_answer TEXT NOT NULL,
                explanation TEXT DEFAULT '',
                source TEXT DEFAULT 'bank',
                source_question_id INTEGER,
                svg_content TEXT DEFAULT '',
                has_svg INTEGER DEFAULT 0,
                media_files TEXT DEFAULT '',
                media_placeholders TEXT DEFAULT '',
                UNIQUE(room_id, sort_order)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqq_room ON quick_quiz_questions(room_id)")
            except sqlite3.OperationalError:
                pass

            # ── 媒体字段迁移（兼容旧表） ──
            for col in ['svg_content', 'has_svg', 'media_files', 'media_placeholders']:
                try:
                    if col == 'has_svg':
                        c.execute(f"ALTER TABLE quick_quiz_questions ADD COLUMN {col} INTEGER DEFAULT 0")
                    else:
                        c.execute(f"ALTER TABLE quick_quiz_questions ADD COLUMN {col} TEXT DEFAULT ''")
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # ── 抢答活动答题记录表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS quick_quiz_answers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                student_username TEXT NOT NULL,
                answer TEXT DEFAULT '',
                is_correct INTEGER DEFAULT -1,
                time_spent REAL DEFAULT 0,
                score REAL DEFAULT 0,
                answered_at TEXT,
                UNIQUE(question_id, student_username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqa_room ON quick_quiz_answers(room_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqa_question ON quick_quiz_answers(question_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqa_student ON quick_quiz_answers(student_username)")
            except sqlite3.OperationalError:
                pass

            # ── 抢答活动排行快照表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS quick_quiz_rankings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                round_number INTEGER NOT NULL,
                rankings TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_qqr_round ON quick_quiz_rankings(room_id, round_number)")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════
            # 错题本模块（v5.3）
            # ═══════════════════════════════════════════════

            # ── 错题记录表（精确追踪每道错题） ──
            c.execute("""CREATE TABLE IF NOT EXISTS wrong_book (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                question_id INTEGER NOT NULL,
                source TEXT NOT NULL DEFAULT 'exam',
                source_id INTEGER DEFAULT 0,
                knowledge_points TEXT DEFAULT '',
                question_type TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                wrong_answer TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                mastered_at TEXT
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_wb_student ON wrong_book(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_wb_question ON wrong_book(question_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_wb_kp ON wrong_book(knowledge_points)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_wb_status ON wrong_book(status)")
            except sqlite3.OperationalError:
                pass

            # ── 错题本治理(W9): 同人同题唯一 + 错误次数统计 ──
            # 旧版没有唯一约束, 同一题反复答错会堆多行, 且 mastered 与 pending 可并存
            for _ddl in (
                "ALTER TABLE wrong_book ADD COLUMN wrong_count INTEGER DEFAULT 1",
                "ALTER TABLE wrong_book ADD COLUMN last_wrong_at TEXT DEFAULT ''",
            ):
                try:
                    c.execute(_ddl)
                except sqlite3.OperationalError:
                    pass   # 列已存在
            try:
                c.execute(
                    """UPDATE wrong_book SET wrong_count = (
                           SELECT COUNT(*) FROM wrong_book w2
                           WHERE w2.student_username = wrong_book.student_username
                             AND w2.question_id = wrong_book.question_id)"""
                )
                c.execute(
                    """UPDATE wrong_book SET last_wrong_at = COALESCE(NULLIF(last_wrong_at, ''), created_at)"""
                )
                # 合并历史重复行: 每组仅保留最早一条(已带累计次数)
                c.execute(
                    """DELETE FROM wrong_book WHERE id NOT IN (
                           SELECT MIN(id) FROM wrong_book GROUP BY student_username, question_id)"""
                )
                c.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_wb_student_question "
                    "ON wrong_book(student_username, question_id)"
                )
            except sqlite3.OperationalError as _e:
                logger.warning(f"[db] wrong_book 唯一索引迁移未完成: {_e}")

            # ═══════════════════════════════════════════════
            # AI 学伴模块（v5.7）
            # ═══════════════════════════════════════════════

            # ── 学伴配置表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS ai_companion_config (
                username TEXT PRIMARY KEY,
                enabled INTEGER DEFAULT 1,
                personality TEXT DEFAULT 'encouraging',
                companion_name TEXT DEFAULT '小智',
                avatar_style TEXT DEFAULT 'default',
                wakeup_time TEXT DEFAULT '08:00',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")

            # ── 学伴记忆表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS ai_companion_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                memory_type TEXT NOT NULL,
                content TEXT NOT NULL,
                confidence REAL DEFAULT 0.5,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_acm_student ON ai_companion_memory(student_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_acm_type ON ai_companion_memory(student_username, memory_type)")
            except sqlite3.OperationalError:
                pass

            # ── 学伴推送记录表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS ai_companion_push_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                push_type TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                read_status INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_acpl_student ON ai_companion_push_log(student_username, read_status)")
            except sqlite3.OperationalError:
                pass
            # 分类型推送开关（JSON：{"morning":true,"reminder":true,"achievement":true}；空串=全开）
            _ensure_column(c, "ai_companion_config", "push_prefs", "TEXT DEFAULT ''")
            # 学伴早安推送幂等（docs/companion-assistant-review B6）：
            # 同一天同一学生只能有一条 morning。旧实现「先 COUNT 再 INSERT」，登录线程 +
            # 学生首页 check-morning 并发时会发出两条不同文案（实测 151 个「学生×日」重复）。
            # 先把历史重复收敛为每天最后一条，再落表达式唯一索引做并发兜底。
            try:
                c.execute(
                    "DELETE FROM ai_companion_push_log WHERE push_type='morning' AND id NOT IN ("
                    "  SELECT MAX(id) FROM ai_companion_push_log WHERE push_type='morning' "
                    "  GROUP BY student_username, substr(created_at, 1, 10))"
                )
                c.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_acpl_morning_day "
                    "ON ai_companion_push_log(student_username, substr(created_at, 1, 10)) "
                    "WHERE push_type='morning'"
                )
            except sqlite3.OperationalError:
                pass

            # ── 学伴目标（P2 · 学伴目标闭环）：学生自设、可随时放弃、不排名不惩罚 ──
            # metric: exam_rate（近 10 次得分率 ≥ target）/ wrong_pending（待巩固错题 ≤ target）
            #         / streak（连续学习天数 ≥ target）/ manual（学生自己点达成）
            c.execute("""CREATE TABLE IF NOT EXISTS ai_companion_goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL,
                title TEXT NOT NULL,
                metric TEXT NOT NULL,
                target_value REAL NOT NULL,
                due_date TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT DEFAULT ''
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_acg_student ON ai_companion_goals(student_username, status)")
            except sqlite3.OperationalError:
                pass

            # ── 教学助手（教师/管理员）模板 + 偏好（P2 · T5）──
            c.execute("""CREATE TABLE IF NOT EXISTS assistant_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_username TEXT NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                sort_order INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_at_owner ON assistant_templates(owner_username, sort_order)")
            except sqlite3.OperationalError:
                pass
            c.execute("""CREATE TABLE IF NOT EXISTS assistant_prefs (
                username TEXT PRIMARY KEY,
                prefs_json TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            )""")

            # ── 协作白板：房间表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS whiteboard_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_code TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                room_type TEXT NOT NULL DEFAULT 'classroom',
                mode TEXT NOT NULL DEFAULT 'demo',
                creator_username TEXT NOT NULL,
                course_kp_id INTEGER REFERENCES knowledge_points(id),
                grade TEXT DEFAULT '',
                class_name TEXT DEFAULT '',
                target_scope TEXT DEFAULT '',
                target_grade TEXT DEFAULT '',
                target_class TEXT DEFAULT '',
                target_users TEXT DEFAULT '',
                allow_student_draw INTEGER DEFAULT 0,
                max_pages INTEGER DEFAULT 20,
                auto_save_interval INTEGER DEFAULT 30,
                status TEXT DEFAULT 'active',
                student_count INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                ended_at TIMESTAMP
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_wbr_code ON whiteboard_rooms(room_code)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_wbr_creator ON whiteboard_rooms(creator_username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_wbr_kp ON whiteboard_rooms(course_kp_id)")
            except sqlite3.OperationalError:
                pass
            # 旧库补列: 白板与其它活动统一的目标范围(P2: 学生按范围可见)
            _ensure_column(c, "whiteboard_rooms", "target_scope", "TEXT DEFAULT ''")
            _ensure_column(c, "whiteboard_rooms", "target_grade", "TEXT DEFAULT ''")
            _ensure_column(c, "whiteboard_rooms", "target_class", "TEXT DEFAULT ''")
            _ensure_column(c, "whiteboard_rooms", "target_users", "TEXT DEFAULT ''")

            # ── 协作白板：页面表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS whiteboard_pages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL REFERENCES whiteboard_rooms(id) ON DELETE CASCADE,
                page_number INTEGER NOT NULL,
                title TEXT DEFAULT '',
                snapshot_data TEXT NOT NULL DEFAULT '{}',
                thumbnail TEXT DEFAULT '',
                is_current INTEGER DEFAULT 0,
                duration_seconds INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(room_id, page_number)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_wbp_room ON whiteboard_pages(room_id, page_number)")
            except sqlite3.OperationalError:
                pass

            # ── 协作白板：房间成员表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS whiteboard_room_members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL REFERENCES whiteboard_rooms(id) ON DELETE CASCADE,
                username TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'student',
                join_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                leave_time TIMESTAMP,
                self_snapshot TEXT,
                UNIQUE(room_id, username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_wbrm_room ON whiteboard_room_members(room_id)")
            except sqlite3.OperationalError:
                pass

            # ── 协作白板：操作日志表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS whiteboard_operations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL REFERENCES whiteboard_rooms(id) ON DELETE CASCADE,
                page_number INTEGER NOT NULL,
                username TEXT NOT NULL,
                op_type TEXT NOT NULL,
                op_data TEXT NOT NULL,
                seq_number INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_wbo_room ON whiteboard_operations(room_id, seq_number)")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════
            # 学生自我画像模块（v6.6）
            # ═══════════════════════════════════════════════

            # ── 学生画像主表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS student_portraits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                created_date TEXT NOT NULL,
                style TEXT NOT NULL DEFAULT 'random',
                image_path TEXT NOT NULL DEFAULT '',
                image_url TEXT DEFAULT '',
                ai_comment TEXT NOT NULL DEFAULT '',
                prompt TEXT DEFAULT '',
                generated_at TEXT DEFAULT '',
                view_count INTEGER DEFAULT 0,
                is_shared INTEGER DEFAULT 0,
                share_scope TEXT DEFAULT 'private',
                like_count INTEGER DEFAULT 0,
                UNIQUE(username, created_date)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_portrait_user ON student_portraits(username)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_portrait_shared ON student_portraits(is_shared, share_scope)")
            except sqlite3.OperationalError:
                pass

            # ── 画像点赞表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS portrait_likes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                portrait_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                created_at TEXT DEFAULT '',
                UNIQUE(portrait_id, username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_pl_portrait ON portrait_likes(portrait_id)")
            except sqlite3.OperationalError:
                pass
            # 兼容旧表：添加 status 列（软删除用）
            try:
                c.execute("ALTER TABLE student_portraits ADD COLUMN status TEXT DEFAULT 'active'")
            except sqlite3.OperationalError:
                pass
            # ── 周期化（我的画像）──
            # period_type/period_start/period_end：这张画像覆盖哪个周期（weekly/monthly）。
            # 旧数据留空，按 created_date 反推展示为"历史"。
            for col_def in [
                ("period_type", "TEXT DEFAULT ''"),
                ("period_start", "TEXT DEFAULT ''"),
                ("period_end", "TEXT DEFAULT ''"),
            ]:
                try:
                    c.execute(f"ALTER TABLE student_portraits ADD COLUMN {col_def[0]} {col_def[1]}")
                except sqlite3.OperationalError:
                    pass
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_portrait_period"
                          " ON student_portraits(username, period_start)")
            except sqlite3.OperationalError:
                pass

            # ── 当前头像用哪幅画像（2026-10-24）──
            # auto  = 跟随本期画像（默认，与画像头像位上线以来的行为一致）
            # fixed = 固定用 avatar_portrait_id 那幅 —— 往期画像也能当头像，换周期不换脸
            # none  = 不用画像，显示角色默认头像（管理员 ⚜️ / 其余 🎓）
            _ensure_column(c, "users", "avatar_mode", "TEXT DEFAULT 'auto'")
            _ensure_column(c, "users", "avatar_portrait_id", "INTEGER DEFAULT 0")

            # ── 画像生成健康度（P-5）：每次生成/重试配图落一条，供管理员看成功率与耗时 ──
            c.execute("""CREATE TABLE IF NOT EXISTS portrait_gen_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                created_at TEXT NOT NULL,
                period_start TEXT DEFAULT '',
                ok INTEGER DEFAULT 0,
                comment_ok INTEGER DEFAULT 0,
                image_ok INTEGER DEFAULT 0,
                seconds REAL DEFAULT 0,
                charged_points INTEGER DEFAULT 0,
                error TEXT DEFAULT ''
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_pgl_time ON portrait_gen_log(created_at)")
            except sqlite3.OperationalError:
                pass

            # ═══════════════════════════════════════════════
            # 每日精选 — 智能知识池（按需补充，不过期）
            # ═══════════════════════════════════════════════

            # 1. 精选内容知识池（全局共享，持续积累）
            c.execute("""CREATE TABLE IF NOT EXISTS discovery_pool (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                emoji TEXT DEFAULT '💡',
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                detail TEXT NOT NULL,
                source TEXT DEFAULT '',
                fun_level INTEGER DEFAULT 3,
                related_subject TEXT DEFAULT '',
                tags TEXT DEFAULT '[]',
                grade_level TEXT DEFAULT 'all',
                pool_status TEXT DEFAULT 'active',
                view_count INTEGER DEFAULT 0,
                favorite_count INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT DEFAULT '',
                updated_by TEXT DEFAULT '',
                UNIQUE(title, detail)
            )""")
            for idx in [
                "CREATE INDEX IF NOT EXISTS idx_dp_category ON discovery_pool(category)",
                "CREATE INDEX IF NOT EXISTS idx_dp_created ON discovery_pool(created_at)",
            ]:
                try: c.execute(idx)
                except sqlite3.OperationalError: pass
            for _ddl in (
                "ALTER TABLE discovery_pool ADD COLUMN updated_at TEXT DEFAULT ''",
                "ALTER TABLE discovery_pool ADD COLUMN updated_by TEXT DEFAULT ''",
            ):
                try:
                    c.execute(_ddl)
                except sqlite3.OperationalError:
                    pass

            # 2. 学生看过哪些卡片 + 何时看的（7天窗口排除用）
            c.execute("""CREATE TABLE IF NOT EXISTS discovery_viewed (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                pool_card_id INTEGER NOT NULL REFERENCES discovery_pool(id),
                viewed_at TEXT NOT NULL,
                UNIQUE(username, pool_card_id)
            )""")
            for idx in [
                "CREATE INDEX IF NOT EXISTS idx_dv_user ON discovery_viewed(username)",
                "CREATE INDEX IF NOT EXISTS idx_dv_user_date ON discovery_viewed(username, viewed_at)",
            ]:
                try: c.execute(idx)
                except sqlite3.OperationalError: pass

            # 3. 浏览记录（积分用，按天统计）
            c.execute("""CREATE TABLE IF NOT EXISTS discovery_view_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                pool_card_id INTEGER NOT NULL,
                points_awarded INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_dvl_user_date ON discovery_view_log(username, date(created_at))")
            except sqlite3.OperationalError:
                pass
            try:
                # DC3: 同一学生同一卡片每天只允许计一次分, 用唯一索引做幂等兜底
                c.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_dvl_user_card_date "
                    "ON discovery_view_log(username, pool_card_id, date(created_at))"
                )
            except sqlite3.OperationalError: pass

            # 4. 收藏表
            c.execute("""CREATE TABLE IF NOT EXISTS discovery_favorites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                pool_card_id INTEGER NOT NULL REFERENCES discovery_pool(id),
                created_at TEXT NOT NULL,
                UNIQUE(username, pool_card_id)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_df_user ON discovery_favorites(username)")
            except sqlite3.OperationalError: pass

            # 5. 每日统计（积分上限控制）
            c.execute("""CREATE TABLE IF NOT EXISTS discovery_daily_stats (
                username TEXT NOT NULL,
                date TEXT NOT NULL,
                view_count INTEGER DEFAULT 0,
                refresh_count INTEGER DEFAULT 0,
                points_earned INTEGER DEFAULT 0,
                PRIMARY KEY (username, date)
            )""")

            # 6. 刷新专属卡片（非池中卡片）
            c.execute("""CREATE TABLE IF NOT EXISTS discovery_refresh_cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                date TEXT NOT NULL,
                card_data TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_drc_user_date ON discovery_refresh_cards(username, date)")
            except sqlite3.OperationalError: pass

            # ═══════════════════════════════════════════════
            # 热点新闻 — 按需懒加载 + 时效窗口
            # ═══════════════════════════════════════════════

            # 1. 新闻文章表（72小时滚动窗口）
            c.execute("""CREATE TABLE IF NOT EXISTS news_articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE,
                source_name TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                ai_summary TEXT DEFAULT '',
                ai_one_liner TEXT DEFAULT '',
                full_text TEXT DEFAULT '',
                category TEXT DEFAULT '国内',
                image_url TEXT DEFAULT '',
                related_subjects TEXT DEFAULT '',
                tags TEXT DEFAULT '',
                published_at TEXT DEFAULT '',
                fetched_at TEXT NOT NULL,
                fetch_batch_id TEXT DEFAULT '',
                is_ai_summarized INTEGER DEFAULT 0,
                ai_view_count INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                hidden_at TEXT DEFAULT '',
                hidden_by TEXT DEFAULT '',
                admin_note TEXT DEFAULT '',
                updated_at TEXT DEFAULT ''
            )""")
            for idx in [
                "CREATE INDEX IF NOT EXISTS idx_news_category ON news_articles(category)",
                "CREATE INDEX IF NOT EXISTS idx_news_fetched ON news_articles(fetched_at)",
                "CREATE INDEX IF NOT EXISTS idx_news_published ON news_articles(published_at)",
            ]:
                try: c.execute(idx)
                except sqlite3.OperationalError: pass
            for _ddl in (
                "ALTER TABLE news_articles ADD COLUMN status TEXT DEFAULT 'active'",
                "ALTER TABLE news_articles ADD COLUMN hidden_at TEXT DEFAULT ''",
                "ALTER TABLE news_articles ADD COLUMN hidden_by TEXT DEFAULT ''",
                "ALTER TABLE news_articles ADD COLUMN admin_note TEXT DEFAULT ''",
                "ALTER TABLE news_articles ADD COLUMN updated_at TEXT DEFAULT ''",
            ):
                try:
                    c.execute(_ddl)
                except sqlite3.OperationalError:
                    pass
            try:
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_news_status ON news_articles(status, fetched_at)"
                )
            except sqlite3.OperationalError:
                pass

            # 2. 学生浏览记录
            c.execute("""CREATE TABLE IF NOT EXISTS news_view_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                news_id INTEGER NOT NULL REFERENCES news_articles(id),
                points_awarded INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(username, news_id)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_nvl_user ON news_view_log(username)")
            except sqlite3.OperationalError: pass

            # 3. 学生收藏
            c.execute("""CREATE TABLE IF NOT EXISTS news_favorites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                news_id INTEGER NOT NULL REFERENCES news_articles(id),
                created_at TEXT NOT NULL,
                UNIQUE(username, news_id)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_nf_user ON news_favorites(username)")
            except sqlite3.OperationalError: pass

            # 4. 学生每日新闻统计
            c.execute("""CREATE TABLE IF NOT EXISTS news_daily_stats (
                username TEXT NOT NULL,
                date TEXT NOT NULL,
                view_count INTEGER DEFAULT 0,
                points_earned INTEGER DEFAULT 0,
                PRIMARY KEY (username, date)
            )""")

            # 5. 抓取缓存元数据
            c.execute("""CREATE TABLE IF NOT EXISTS news_fetch_meta (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id TEXT NOT NULL UNIQUE,
                fetched_at TEXT NOT NULL,
                article_count INTEGER DEFAULT 0,
                status TEXT DEFAULT 'success',
                message TEXT DEFAULT ''
            )""")

            # 5b. NW9: 跨进程抓取锁（IIS httpPlatformHandler 与本地开发实例共用同一个库时，
            #     内存锁互不可见，实测出现过相隔 5 秒的两批并发抓取）
            c.execute("""CREATE TABLE IF NOT EXISTS news_fetch_lock (
                lock_key TEXT PRIMARY KEY,
                acquired_at TEXT NOT NULL
            )""")

            # 6. 每日简报缓存
            c.execute("""CREATE TABLE IF NOT EXISTS news_daily_briefing (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL UNIQUE,
                brief_content TEXT NOT NULL,
                news_ids TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""")

            # ═══════════════════════════════════════════════
            # 学子风采·荣誉展示墙（v7.0）
            # ═══════════════════════════════════════════════

            # ── 展示卡主表（每学生仅一张，重新生成时覆盖更新） ──
            c.execute("""CREATE TABLE IF NOT EXISTS student_showcase (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_username TEXT NOT NULL UNIQUE,
                generated_by TEXT NOT NULL,
                snapshot_data TEXT NOT NULL,
                theme_style TEXT DEFAULT 'auto',
                like_count INTEGER DEFAULT 0,
                view_count INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                sort_order INTEGER DEFAULT 0,
                batch_id TEXT NOT NULL,
                generated_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_showcase_active ON student_showcase(is_active, sort_order)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_showcase_batch ON student_showcase(batch_id)")
            except sqlite3.OperationalError:
                pass

            # AI 颁奖词（教师生成后复核保存；空串=未生成）
            try:
                c.execute("ALTER TABLE student_showcase ADD COLUMN ai_citation TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass

            # ── 展示卡点赞表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS showcase_likes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                showcase_id INTEGER NOT NULL REFERENCES student_showcase(id) ON DELETE CASCADE,
                username TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(showcase_id, username)
            )""")
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_showcase_likes ON showcase_likes(showcase_id)")
            except sqlite3.OperationalError:
                pass

            # ── 展示卡浏览去重表 ──
            c.execute("""CREATE TABLE IF NOT EXISTS showcase_view_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                showcase_id INTEGER NOT NULL REFERENCES student_showcase(id) ON DELETE CASCADE,
                username TEXT NOT NULL,
                viewed_at TEXT NOT NULL,
                UNIQUE(showcase_id, username)
            )""")

            # ── 活动重置审计日志（破坏性且不可撤销，必须留痕）──
            c.execute("""CREATE TABLE IF NOT EXISTS activity_reset_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operator_username TEXT NOT NULL,
                operator_role INTEGER DEFAULT 2,
                activity_type TEXT NOT NULL,
                activity_id TEXT NOT NULL,
                activity_title TEXT DEFAULT '',
                options_json TEXT DEFAULT '{}',
                deleted_json TEXT DEFAULT '[]',
                deleted_total INTEGER DEFAULT 0,
                points_revoked INTEGER DEFAULT 0,
                students_affected INTEGER DEFAULT 0,
                admin_override INTEGER DEFAULT 0,
                notified_students INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_arl_operator ON activity_reset_logs(operator_username, created_at)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_arl_activity ON activity_reset_logs(activity_type, activity_id)")

            # ── 通用系统状态表（一次性数据修复 / 后台任务的完成标记）──
            # ── 探索画布（师生个人无限画布；设计见 docs/explore-canvas/，接口见 personal_canvas_router.py）──
            c.execute("""CREATE TABLE IF NOT EXISTS pc_canvases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_username TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                preset_key TEXT NOT NULL DEFAULT 'blank',
                subject_tag TEXT NOT NULL DEFAULT '',
                cover_asset_id INTEGER,
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pcbc_owner ON pc_canvases(owner_username, archived)")
            c.execute("""CREATE TABLE IF NOT EXISTS pc_pages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canvas_id INTEGER NOT NULL REFERENCES pc_canvases(id) ON DELETE CASCADE,
                page_number INTEGER NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                snapshot_data TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(canvas_id, page_number)
            )""")
            # 乐观锁版本号：多端同时编辑时用 rev 做条件更新，防止后写覆盖前写
            _ensure_column(c, "pc_pages", "rev", "INTEGER NOT NULL DEFAULT 0")
            # 页面回收站：删页改成软删（archived=1），快照与时间线一起留着，30 天内可还原
            _ensure_column(c, "pc_pages", "archived", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(c, "pc_pages", "archived_at", "TEXT NOT NULL DEFAULT ''")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pcbp_canvas ON pc_pages(canvas_id, page_number)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pcbp_archived ON pc_pages(archived, archived_at)")
            c.execute("""CREATE TABLE IF NOT EXISTS pc_pages_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canvas_id INTEGER NOT NULL,
                page_number INTEGER NOT NULL,
                snapshot_json TEXT NOT NULL,
                saved_at TEXT NOT NULL
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pbch_page ON pc_pages_history(canvas_id, page_number, saved_at)")
            # 时间线每条存档带一份线框预览（backend/explore_preview.py），抽屉里能看出那一份长什么样
            _ensure_column(c, "pc_pages_history", "preview", "TEXT NOT NULL DEFAULT ''")
            # 页面纯文本索引：搜索只扫这张小表，不碰 MB 级快照（backend/explore_text_index.py）
            c.execute("""CREATE TABLE IF NOT EXISTS pc_page_text (
                canvas_id INTEGER NOT NULL,
                page_number INTEGER NOT NULL,
                text TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (canvas_id, page_number)
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS pc_assets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL UNIQUE,
                source TEXT NOT NULL DEFAULT 'upload_photo',
                owner_username TEXT NOT NULL DEFAULT '',
                canvas_id INTEGER,
                bytes INTEGER NOT NULL DEFAULT 0,
                mime TEXT NOT NULL DEFAULT '',
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                prompt_digest TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pbst_owner ON pc_assets(owner_username, status)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pbst_seen ON pc_assets(status, last_seen_at)")
            c.execute("""CREATE TABLE IF NOT EXISTS pc_ai_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_username TEXT NOT NULL DEFAULT '',
                canvas_id INTEGER,
                kind TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                prompt_digest TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'running',
                asset_id INTEGER,
                err_brief TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                finished_at TEXT NOT NULL DEFAULT ''
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pbtk_user ON pc_ai_tasks(owner_username, created_at)")
            # 关怀台账按 kind + 时间扫（personal_canvas_router.care_events）：表随每次 AI 调用增长，
            # 没这个索引会全表扫
            c.execute("CREATE INDEX IF NOT EXISTS idx_pbtk_kind ON pc_ai_tasks(kind, created_at)")
            c.execute("""CREATE TABLE IF NOT EXISTS pc_usage_daily (
                username TEXT NOT NULL,
                day TEXT NOT NULL,
                chat_n INTEGER NOT NULL DEFAULT 0,
                image_n INTEGER NOT NULL DEFAULT 0,
                tts_n INTEGER NOT NULL DEFAULT 0,
                asr_sec INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (username, day)
            )""")

            conn.commit()

            c.execute("""CREATE TABLE IF NOT EXISTS pc_archives (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_username TEXT NOT NULL,
                canvas_id INTEGER NOT NULL,
                canvas_title TEXT NOT NULL DEFAULT '',
                page_number INTEGER NOT NULL DEFAULT 1,
                title TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                image_src TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pbai_owner ON pc_archives(owner_username, created_at)")

            # ── M2 分享快照与模板库（接口见 personal_canvas_router；素材随引用扫描续命，设计书 §6.3）──
            c.execute("""CREATE TABLE IF NOT EXISTS pc_shares (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_username TEXT NOT NULL,
                canvas_id INTEGER NOT NULL,
                page_number INTEGER NOT NULL DEFAULT 1,
                title TEXT NOT NULL DEFAULT '',
                snapshot_json TEXT NOT NULL DEFAULT '',
                image_src TEXT NOT NULL DEFAULT '',
                view_count INTEGER NOT NULL DEFAULT 0,
                expires_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pcsh_owner ON pc_shares(owner_username, created_at)")
            c.execute("""CREATE TABLE IF NOT EXISTS pc_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                publisher_username TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                snapshot_json TEXT NOT NULL DEFAULT '',
                image_src TEXT NOT NULL DEFAULT '',
                use_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pctp_pub ON pc_templates(publisher_username, created_at)")

            # 学科显示顺序（课程中心拖动排序，仅管理员可写）。
            # 成员真相仍在 system_config.json 的 SUBJECTS，本表只回答「谁排在前面」：
            # 没拖过时表是空的，顺序与引入本功能前逐位一致，因此可安全灰度。
            c.execute("""CREATE TABLE IF NOT EXISTS subject_order (
                name TEXT PRIMARY KEY,
                sort_order INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )""")

            c.execute("""CREATE TABLE IF NOT EXISTS system_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )""")

            # ── 批量升年级运行留痕（V9.4）──
            # 升/降级是「一个学年的位移」，重复点击会再位移一个学年，且历史上无法回退。
            # 每次执行落成一条运行记录 + 逐生前后快照，用于：
            #   1) 审计：谁在什么时候按什么选项执行；
            #   2) 按次回滚：只回退这一次影响的学生，不误伤往届毕业生；
            #   3) 防重复：同一 school_year 已有 up 记录时前端红字确认。
            c.execute("""CREATE TABLE IF NOT EXISTS grade_promotion_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operator_username TEXT NOT NULL,
                direction TEXT NOT NULL DEFAULT 'up',      -- up|down
                school_year TEXT NOT NULL DEFAULT '',      -- 2025-2026
                graduation_year TEXT NOT NULL DEFAULT '',  -- 2026（本届）
                options_json TEXT DEFAULT '{}',
                summary_json TEXT DEFAULT '{}',
                students_affected INTEGER DEFAULT 0,
                archived_students INTEGER DEFAULT 0,
                restored_students INTEGER DEFAULT 0,
                classes_created INTEGER DEFAULT 0,
                teacher_json TEXT DEFAULT '[]',    -- 任教范围逐行变更底稿（回滚按此还原）
                legacy_json TEXT DEFAULT '[]',     -- 教师 legacy 文本年级变更底稿
                rolled_back_at TEXT,
                rolled_back_by TEXT,
                created_at TEXT NOT NULL
            )""")
            _ensure_column(c, "grade_promotion_runs", "teacher_json", "TEXT DEFAULT '[]'")
            _ensure_column(c, "grade_promotion_runs", "legacy_json", "TEXT DEFAULT '[]'")
            c.execute("CREATE INDEX IF NOT EXISTS idx_gpr_year "
                      "ON grade_promotion_runs(school_year, direction, id)")
            c.execute("""CREATE TABLE IF NOT EXISTS grade_promotion_run_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL REFERENCES grade_promotion_runs(id) ON DELETE CASCADE,
                username TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'promote',      -- promote|archive|restore
                old_grade TEXT, old_grade_id INTEGER, old_class_id INTEGER,
                new_grade TEXT, new_grade_id INTEGER, new_class_id INTEGER,
                old_status TEXT, new_status TEXT,
                old_graduated_year TEXT, new_graduated_year TEXT
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_gpri_run ON grade_promotion_run_items(run_id)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_gpri_user ON grade_promotion_run_items(username)")

            conn.commit()
            logger.debug("数据库初始化完成")

            # ── 自动回填存量数据的 grade_id/class_id ──
            _backfill_grade_class_ids(c)

            # ── 班级 cohort（级）归属同步：幂等，只在真的改到数据时打日志 ──
            try:
                _n = _sync_class_cohorts(c)
                if _n:
                    conn.commit()
                    logger.info(f"[db-selfcheck] 班级 cohort（级）归属同步 {_n} 行")
            except Exception as e:
                logger.warning(f"[db-fix] 班级 cohort 同步未完成，下次启动会重试: {e}")

            # ── 一次性修复：文件作业上线后补正对话作业的发布标记 ──
            try:
                _backfill_hw_published(c)
                conn.commit()
            except Exception as e:
                conn.rollback()
                logger.warning(f"[db-fix] task_grades.published 回填未完成，下次启动会重试: {e}")

            # ── 一次性修复：抽人统一后迁移老权重、本轮名单与历史抽人记录 ──
            try:
                _bootstrap_pick_shared(c)
                conn.commit()
            except Exception as e:
                conn.rollback()
                logger.warning(f"[db-fix] 抽人统一补正未完成，下次启动会重试: {e}")

            # ── 清理主库里与试题库重名的空壳表（只删 0 行的表，失败不阻断启动）──
            try:
                _drop_legacy_question_shell_tables(c)
                conn.commit()
            except Exception as e:
                conn.rollback()
                logger.warning(f"[db-cleanup] 空壳表清理未完成，下次启动会重试: {e}")

            # 确保存在默认管理员账号
            _ensure_default_admin()
    except Exception as e:
        logger.error(f"数据库初始化失败: {e}")
        raise


_wal_ready_paths: set[str] = set()

# ── 连接复用（线程本地长连接） ──────────────────────────────────────────────
# 旧实现：每次 execute_* 都 sqlite3.connect + PRAGMA + close。实测新连接「第一次真正
# 访问文件」要 5–7 ms（Windows 上尤其明显），一个请求 3–8 次 DB 往返就是 20–50 ms，
# 而且这些时间全花在事件循环线程上（单进程单循环 → 全站排队）。
# 新实现：每个线程持有一条长连接（sqlite3 连接必须同线程使用，天然匹配线程本地），
# 复用时同一查询 ~0.01 ms。语义保持与旧版一致：
#   · 退出时若还有未提交事务 → rollback（旧版 close 就是回滚未提交数据）并 warn；
#   · 嵌套调用（with 块内再调 execute_*）仍开一次性新连接，避免「内层提交/回滚把
#     外层事务带走」这类语义变化；
#   · row_factory 用前保存、用后还原（execute_query_dict 会临时改成 sqlite3.Row）。
# 备份/替换 DB 文件前要释放连接时调 close_thread_connections()。
_db_tls = threading.local()


def _open_sqlite(path: str):
    """新开一条连接并做一次性 PRAGMA 设置（WAL 是库级持久设置，进程内只设一次）。"""
    conn = sqlite3.connect(path, timeout=30)
    if path not in _wal_ready_paths:
        conn.execute("PRAGMA journal_mode=WAL")
        _wal_ready_paths.add(path)
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _thread_db_state() -> dict:
    st = getattr(_db_tls, "state", None)
    if st is None:
        st = {"conn": None, "path": "", "depth": 0}
        _db_tls.state = st
    return st


def close_thread_connections() -> None:
    """关闭【本线程】持有的长连接（备份 / 升级替换 DB 文件前调用）。

    只影响调用它的那个线程；其它线程的连接随线程结束被回收（threading.local 清空 →
    连接对象引用计数归零 → sqlite 自动 close）。
    """
    st = getattr(_db_tls, "state", None)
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
    """获取数据库连接的上下文管理器（线程本地长连接复用）。

    使用方式:
        with get_connection() as conn:
            c = conn.cursor()
            c.execute(...)
    已启用 WAL 模式和 30 秒超时，支持并发读写。
    """
    path = str(DB_PATH)
    st = _thread_db_state()
    if st["depth"] > 0:
        # 嵌套调用：保持旧语义 —— 独立的一次性新连接、独立事务
        conn = _open_sqlite(path)
        try:
            yield conn
        except sqlite3.Error as e:
            logger.error(f"数据库操作失败: {e}")
            raise
        finally:
            conn.close()
        return

    if st["conn"] is not None and st["path"] != path:
        # DB_PATH 被换过（测试 / 迁移 monkeypatch）：丢掉旧连接，按新路径重建
        try:
            if st["conn"].in_transaction:
                st["conn"].rollback()
            st["conn"].close()
        except sqlite3.Error:
            pass
        st["conn"] = None
        st["path"] = ""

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
        logger.error(f"数据库操作失败: {e}")
        raise
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        st["depth"] = 0
        conn.row_factory = saved_factory
        if conn.in_transaction:
            # 旧版：连接 close → 未提交事务被回滚。这里显式回滚，避免脏事务带到下一次请求。
            conn.rollback()
            logger.warning("[db] get_connection 退出时仍有未提交事务，已回滚（调用方漏 commit？）")


def execute_query(sql: str, params: tuple[Any, ...] = ()):
    """执行查询并返回所有结果（返回元组列表）"""
    with get_connection() as conn:
        c = conn.cursor()
        c.execute(sql, params)
        return c.fetchall()


def execute_query_dict(sql: str, params: tuple[Any, ...] = ()):
    """执行查询并返回所有结果（返回字典列表，支持按列名访问）"""
    with get_connection() as conn:
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute(sql, params)
        rows = c.fetchall()
        return [dict(row) for row in rows]


def execute_query_one(sql: str, params: tuple[Any, ...] = ()):
    """执行查询并返回单条结果（字典格式），无结果时返回 None"""
    with get_connection() as conn:
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute(sql, params)
        row = c.fetchone()
        return dict(row) if row else None


def execute_insert_update(sql: str, params: tuple[Any, ...] = ()):
    """执行插入/更新操作并提交"""
    with get_connection() as conn:
        c = conn.cursor()
        c.execute(sql, params)
        conn.commit()
        return c.lastrowid


@contextmanager
def get_transaction():
    """
    获取数据库连接（批量事务用）
    退出时自动提交，异常时自动回滚
    适用于批量导入等需要多次操作统一提交的场景
    """
    conn = _open_sqlite(str(DB_PATH))
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def execute_batch(operations: list[tuple[str, tuple[Any, ...]]]):
    """
    批量执行多个写操作，共用同一个事务
    operations: [(sql1, params1), (sql2, params2), ...]
    """
    with get_connection() as conn:
        c = conn.cursor()
        for sql, params in operations:
            c.execute(sql, params)
        conn.commit()


# ── 自动回填 grade_id/class_id ──

# 课堂数据表: 以 grade / class_name 文本列定位, grade_id / class_id 为冗余 FK 列
_BACKFILL_TABLES = ('scores', 'rollcall_weights', 'rollcall_meta', 'rollcall_history')

# 存量脏数据清理规则版本: 判据收紧/放宽时 +1, 让所有环境带着新规则重扫一次
_PRUNE_RULE_VERSION = 1
# 删除前整行留底目录(不静默销毁数据)
_PRUNE_BACKUP_DIR = DATA_DIR / "db_backups"


def _state_get(c, key: str):
    """读 system_state 标记; 表缺失/异常时按"未标记"处理, 绝不因此中断启动"""
    try:
        row = c.execute("SELECT value FROM system_state WHERE key=?", (key,)).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def _state_set(c, key: str, value: str):
    try:
        c.execute(
            """INSERT INTO system_state (key, value, updated_at) VALUES (?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
            (key, value, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
    except Exception:
        pass


# ── 抽人统一后的一次性补正（启动自动、幂等、失败不阻断） ──

_PICK_MIG_KEY = "pick_shared_backfill"
_PICK_MIG_VER = "2026.10"


def _pick_identity_map(c) -> dict:
    """(姓名, 班级写法) → 学号。只收"全校唯一命中"的组合，同名多人一律留空。

    猜一个学号把抽人记录记到别人头上，比留空按姓名记账严重得多 —— 留空只是
    少了一条优化，记错人会把权重、积分、成长档案全带偏。
    """
    bucket: dict[tuple, set] = {}
    for uname, name, disp, raw in c.execute(
            """SELECT u.username, u.name, COALESCE(cl.display_name, u.class), u.class
               FROM users u LEFT JOIN classes cl ON u.class_id = cl.id
               WHERE u.role = 2 AND u.name IS NOT NULL AND u.name != ''"""
    ).fetchall():
        if not uname:
            continue
        variants = {v for v in (str(disp or "").strip(), str(raw or "").strip()) if v}
        # 班级在不同表里写过 "高一1班" / "1班" / "1"，把数字形态也一并建键
        for v in list(variants):
            digits = "".join(ch for ch in v if ch.isdigit())
            if digits:
                variants |= {digits, f"{digits}班"}
        for v in variants:
            if v:
                bucket.setdefault((str(name).strip(), v), set()).add(str(uname))
    return {k: next(iter(v)) for k, v in bucket.items() if len(v) == 1}


def _bootstrap_pick_shared(c) -> int:
    """把老的抽人权重、本轮名单与历史抽人记录迁进共用三张表，并补 student_username。

    为什么在启动做而不是留给运维脚本：scripts/ 在 .gitignore 里标注"不部署"，
    README 让别的部署机去跑一个拿不到的文件就是空话；新表本来就是启动建的。
    幂等靠 system_state 标记 + NOT EXISTS；整体失败只记一条 warning，
    最坏情况是历史台账为空，新抽的人照常记账，不影响上课。
    """
    if _state_get(c, _PICK_MIG_KEY) == _PICK_MIG_VER:
        return 0

    import json as _json
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ids = _pick_identity_map(c)

    def uname_of(name, cls):
        return ids.get((str(name or "").strip(), str(cls or "").strip()), "")

    def key_of(name, cls):
        u = uname_of(name, cls)
        return u or ("NAME:" + str(name or "").strip())

    # 1) 权重：rollcall_weights（按教师、按姓名）→ pick_state（按班级、按学号）
    #    同班多个教师各存一份时取最小值 —— 那是"最近被抽过"的最强信号
    merged: dict[tuple, list] = {}
    for grade, cls, sname, weight in c.execute(
            "SELECT grade, class_name, student_name, weight FROM rollcall_weights").fetchall():
        key = key_of(sname, cls)
        slot = merged.setdefault((grade, cls, key), [str(sname or ""), float(weight if weight is not None else 10)])
        slot[1] = min(slot[1], float(weight if weight is not None else 10))
    for (grade, cls, key), (sname, w) in merged.items():
        c.execute(
            "INSERT INTO pick_state (grade, class_name, student_key, student_username, student_name,"
            " weight, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(grade, class_name, student_key) DO NOTHING",
            (grade, cls, key, "" if key.startswith("NAME:") else key, sname, w, now),
        )

    # 2) 本轮名单：rollcall_meta.picked_in_round（姓名）→ pick_round（学号键，第 1 轮）
    for teacher, grade, cls, last_time, raw in c.execute(
            "SELECT teacher_username, grade, class_name, last_time, picked_in_round FROM rollcall_meta"
    ).fetchall():
        try:
            picked_names = _json.loads(raw or "[]")
        except (ValueError, TypeError):
            picked_names = []
        keys = [key_of(n, cls) for n in picked_names if str(n or "").strip()]
        if c.execute("SELECT 1 FROM pick_round WHERE grade=? AND class_name=?", (grade, cls)).fetchone():
            continue
        c.execute(
            "INSERT INTO pick_round (grade, class_name, round_no, picked, last_time, updated_at)"
            " VALUES (?, ?, 1, ?, ?, ?)",
            (grade, cls, _json.dumps(keys, ensure_ascii=False), last_time, now),
        )

    # 3) 三张记录表：补学号 + 回填统一台账（按 ref_table+ref_id 幂等）
    sources = (
        ("rollcall_history", "rollcall", "result", "points", "created_at", "teacher_username"),
        ("class_drill_records", "class_drill", "result", "points", "created_at", "teacher_username"),
        ("class_ladder_runs", "class_ladder",
         "CASE WHEN t.status='playing' THEN 'pending' ELSE t.status END", "points_awarded",
         "created_at", "teacher_username"),
    )
    for table, activity, res_col, pts_col, time_col, teacher_col in sources:
        try:
            cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        except Exception:
            continue
        if not cols:
            continue
        has_uname = "student_username" in cols
        sel_uname = f"IFNULL(t.{teacher_col},'')" if table != "class_ladder_runs" else "IFNULL(s.teacher_username,'')"
        join = "LEFT JOIN class_ladder_sessions s ON s.id = t.session_id" if table == "class_ladder_runs" else ""
        grade_src = "t.grade" if table != "class_ladder_runs" else "s.grade"
        cls_src = "t.class_name" if table != "class_ladder_runs" else "s.class_name"
        uname_src = f"IFNULL(t.student_username,'')" if has_uname else "''"
        rows = c.execute(
            f"SELECT t.id, {grade_src}, {cls_src}, t.student_name, {uname_src},"
            f" COALESCE({res_col},''), COALESCE(t.{pts_col},0), COALESCE(t.{time_col},''), {sel_uname}"
            f" FROM {table} t {join} ORDER BY t.id", ()).fetchall()
        for rid, grade, cls, sname, had_uname, result, points, created, teacher in rows:
            uname = had_uname or uname_of(sname, cls)
            if has_uname and not had_uname and uname:
                c.execute(f"UPDATE {table} SET student_username=? WHERE id=?", (uname, rid))
            if c.execute("SELECT 1 FROM pick_ledger WHERE ref_table=? AND ref_id=?",
                         (table, int(rid))).fetchone():
                continue
            c.execute(
                "INSERT INTO pick_ledger (activity, teacher_username, grade, class_name, student_key,"
                " student_username, student_name, round_no, result, points, ref_table, ref_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)",
                (activity, teacher or "", grade or "", cls or "",
                 uname or ("NAME:" + str(sname or "").strip()), uname, str(sname or ""),
                 str(result or "pending") or "pending", int(points or 0), table, int(rid),
                 created or now),
            )

    _state_set(c, _PICK_MIG_KEY, _PICK_MIG_VER)
    done = c.execute("SELECT COUNT(*) FROM pick_ledger").fetchone()[0]
    logger.info(f"[db-fix] 抽人统一补正完成：权重 {len(merged)} 条、台账累计 {done} 条")
    return len(merged)



def _backfill_hw_published(c):
    """一次性修复：对话作业的批改结果必须对学生可见。

    「发布」这道闸门只属于文件作业。published 是后加的列，存量行的值取决于
    加列那一刻代码里的默认值 —— 曾以 DEFAULT 0 建过库的环境里，5 行对话作业成绩
    会被当成"未发布"，学生会突然看不到自己早就批完的分。这里按作业形态一次性补正，
    读取口径也同步改成不依赖物理默认值（见 tasks_router.get_task_grades）。
    """
    key = "hw_published_backfill_v1"
    if _state_get(c, key):
        return
    try:
        cur = c.execute(
            """UPDATE task_grades SET published = 1
               WHERE COALESCE(published, 1) = 0
                 AND task_id IN (SELECT id FROM tasks
                                 WHERE COALESCE(submit_mode, 'conversation') = 'conversation')""")
        n = int(cur.rowcount or 0)
        _state_set(c, key, str(n))
        if n:
            logger.info(f"[数据修复] 对话作业批改结果补标为已发布: {n} 行")
    except Exception as e:
        logger.warning(f"[数据修复] task_grades.published 回填失败（不影响启动）: {e}")


def _prune_unlocatable_rows(c):
    """一次性清理"回填后仍无法唯一定位到班级"的存量行(年级与班级名互相矛盾的脏数据)。

    这类行按 class_id 过滤的统计永远为 0, 留着只会让每次启动都重复告警, 因此直接删除:
    - 删前整行导出 JSON 到 db_backups/, 需要时可人工回插;
    - 只在规则版本变化后执行一次(system_state 打标记), 之后启动不再删。
      否则将来"班级尚未建档的新导入数据"会被静默销毁, 那种行保持 class_id NULL 即可。
    """
    key = f"classid_prune_v{_PRUNE_RULE_VERSION}"
    if _state_get(c, key) is not None:
        return

    deleted: dict[str, int] = {}
    dumped: dict[str, list[dict]] = {}
    for table in _BACKFILL_TABLES:
        try:
            reader = c.connection.cursor()
            reader.row_factory = sqlite3.Row
            rows = [dict(r) for r in reader.execute(
                f"SELECT * FROM {table} WHERE class_id IS NULL"
            ).fetchall()]
        except sqlite3.Error:
            continue
        if not rows:
            continue
        deleted[table] = len(rows)
        dumped[table] = rows
        c.execute(f"DELETE FROM {table} WHERE class_id IS NULL")

    if not deleted:
        _state_set(c, key, "clean")
        return

    backup = ""
    try:
        _PRUNE_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        path = _PRUNE_BACKUP_DIR / ("classid_prune_v%d_%s.json" % (
            _PRUNE_RULE_VERSION, datetime.now().strftime("%Y%m%d-%H%M%S")))
        path.write_text(json.dumps(
            {"reason": "回填后仍无法唯一定位到班级(class_id IS NULL)", "tables": dumped},
            ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        backup = str(path)
    except Exception as e:
        logger.warning(f"[db-selfcheck] 清理脏数据写留底失败(已删除, 无备份): {e}")

    _state_set(c, key, json.dumps({"deleted": deleted, "backup": backup}, ensure_ascii=False))
    detail = ", ".join(f"{t} {n} 行" for t, n in deleted.items())
    logger.warning(
        f"[db-selfcheck] 已清理无法唯一定位到班级的存量行: {detail}"
        + (f"; 整行留底 {backup}" if backup else "")
    )


# ── 历史遗留：主库中与试题库重名的空壳表 ──
# 考试 / 题库 / 同步练习相关表早已迁到 questions.db（见 backend/question_db.py），
# 但早期版本在 smartkb.db 里建的同名表还留在库中，且恒为 0 行。
# 它们的危害不是占地方，而是"静默骗人"：任何误用主库连接的查询都不报错，
# 只是永远返回空/0（实测曾让每周画像显示"累计考试 0 场"、学科称号答题数偏低）。
# 删掉之后，这类查错库会当场抛 no such table，而不是悄悄给出一个看似合理的假数据。
# 安全阀：只有"表存在且 0 行"才删；某套部署若尚未完成迁移（表里还有数据）则原样保留并告警。
LEGACY_QUESTION_SHELL_TABLES = (
    "exam_questions",             # 子表在前，先删引用者再删被引用者
    "exam_attempts",
    "exams",
    "practice_session_questions",
    "practice_attempts",
    "practice_sessions",
    "question_bank",
)


def _drop_legacy_question_shell_tables(c) -> list[str]:
    """删除主库里与试题库重名的空壳表，返回实际删除的表名列表。"""
    dropped: list[str] = []
    for table in LEGACY_QUESTION_SHELL_TABLES:
        exists = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not exists:
            continue
        # 表名取自上面的模块级白名单常量，不含外部输入
        row_count = c.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        if row_count:
            logger.warning(
                f"[db-cleanup] 主库 {table} 仍有 {row_count} 行数据，判定为未完成迁移，保留不删"
            )
            continue
        c.execute(f'DROP TABLE "{table}"')
        dropped.append(table)
    if dropped:
        logger.info(
            "[db-cleanup] 已删除主库中与试题库重名的空壳表（真实数据在 questions.db）: "
            + "、".join(dropped)
        )
    return dropped



def _cohort_class_no(name: str) -> str:
    """从班级名取稳定班号：有数字用数字，没有就用去掉「班」的名字。"""
    import re as _re
    raw = str(name or "").strip()
    nums = _re.findall(r"\d+", raw)
    if nums:
        return nums[0]
    return raw[:-1] if raw.endswith("班") else raw


def _sync_class_cohorts(c) -> int:
    """按「位置」重算每个班级槽位属于哪一届，幂等。

    归属公式：entry_year = 数据学年 - 该年级在学段内的序号（9/1 起新学期、新的一届）。
      数据停在 2025–2026 时：高一3班=2025级、高二3班=2024级、高三3班=2023级
      执行升年级（数据学年 → 2026–2027）后：高一3班=2026级（9/1 新生）、
        高二3班=2025级（刚升上来那批）、高三3班=2024级
    因为是位置的纯函数，启动、升年级、回滚都只调它，不需要在执行前后另存快照。
    """
    from backend.school_year import read_data_school_year

    # 锚点取「数据学年」，且优先用调用方事务里的值：升年级刚把它 +1，
    # 用另开的连接读会拿到旧值，级标签就会整批算错一年
    anchor = read_data_school_year(c)
    if anchor is None:
        from backend.school_year import cohort_anchor_year
        anchor = cohort_anchor_year()
    grades = c.execute(
        "SELECT id, stage, sort_order FROM grades WHERE is_active=1 ORDER BY stage, sort_order"
    ).fetchall()
    idx: dict[int, tuple[str, int]] = {}
    seen: dict[str, int] = {}
    for gid, stage, _so in grades:
        idx[int(gid)] = (stage, seen.get(stage, 0))
        seen[stage] = seen.get(stage, 0) + 1

    rows = c.execute(
        "SELECT c2.id, c2.grade_id, c2.name, c2.display_name, c2.cohort_id "
        "FROM classes c2").fetchall()
    changed = 0
    for cid, gid, cname, _disp, cur_cohort in rows:
        meta = idx.get(int(gid)) if gid else None
        if meta is None:
            continue
        stage, order = meta
        entry_year = anchor - order
        class_no = _cohort_class_no(cname)
        if not class_no:
            continue
        label = f"{entry_year}级{class_no}班" if class_no.isdigit() else f"{entry_year}级{class_no}"
        got = c.execute("SELECT id FROM class_cohorts WHERE stage=? AND entry_year=? AND class_no=?",
                        (stage, entry_year, class_no)).fetchone()
        if got:
            cohort_id = int(got[0])
        else:
            ins = c.execute(
                "INSERT INTO class_cohorts (stage, entry_year, class_no, label, created_at) "
                "VALUES (?, ?, ?, ?, datetime('now','localtime'))",
                (stage, entry_year, class_no, label))
            cohort_id = int(ins.lastrowid)
        if cur_cohort != cohort_id:
            c.execute("UPDATE classes SET cohort_id=? WHERE id=?", (cohort_id, cid))
            changed += 1
    return changed


def _backfill_grade_class_ids(c):
    """回填存量数据的 grade_id/class_id（幂等，仅在缺失时执行）

    日志策略: 合并成一条, 且只在真的改到数据时提示; 无变更走 DEBUG, 不再每次启动刷屏。
    """
    try:
        changes: list[str] = []

        # 1. 学生 users（role=2 才有年级/班级；教师的 grade 是 "高一|高二" 多年级串，
        #    按设计不落 grade_id/class_id，一起扫只会每轮空转并重复打日志）
        if c.execute("SELECT COUNT(*) FROM users WHERE role=2 AND grade_id IS NULL "
                     "AND grade IS NOT NULL AND grade!=''").fetchone()[0]:
            c.execute("UPDATE users SET grade_id=(SELECT id FROM grades WHERE name=users.grade) "
                      "WHERE role=2 AND grade_id IS NULL AND grade IS NOT NULL AND grade!='' "
                      "  AND EXISTS(SELECT 1 FROM grades g2 WHERE g2.name=users.grade)")
            _n = c.rowcount
            if _n:
                changes.append(f"users 回填 grade_id {_n} 行")
        if c.execute("SELECT COUNT(*) FROM users WHERE role=2 AND class_id IS NULL "
                     "AND class IS NOT NULL AND class!=''").fetchone()[0]:
            c.execute("UPDATE users SET class_id=(SELECT c2.id FROM classes c2 JOIN grades g ON c2.grade_id=g.id "
                      "WHERE g.name=users.grade AND (c2.name=users.class||'班' OR c2.name=users.class)) "
                      "WHERE role=2 AND class_id IS NULL AND class IS NOT NULL AND class!='' "
                      "  AND EXISTS(SELECT 1 FROM classes c3 JOIN grades g3 ON c3.grade_id=g3.id "
                      "              WHERE g3.name=users.grade AND (c3.name=users.class||'班' OR c3.name=users.class))")
            _n = c.rowcount
            if _n:
                changes.append(f"users 回填 class_id {_n} 行")

        # 2. scores / rollcall 系列表
        for table in _BACKFILL_TABLES:
            if c.execute(f"SELECT COUNT(*) FROM {table} WHERE grade_id IS NULL").fetchone()[0]:
                # EXISTS 前置条件: 年级名在 grades 表里查不到的行不要反复"更新成 NULL"。
                # 少了这个条件, UPDATE 每次都命中同一批行(值仍是 NULL), 启动日志就会天天误报"已回填"。
                c.execute(f"""UPDATE {table} SET grade_id=(SELECT id FROM grades WHERE name={table}.grade)
                              WHERE grade_id IS NULL
                                AND EXISTS(SELECT 1 FROM grades g2 WHERE g2.name = {table}.grade)""")
                _n = c.rowcount          # 必须在下一次 execute 之前取, SELECT 会把 rowcount 重置为 -1
                if _n:
                    changes.append(f"{table} 回填 grade_id {_n} 行")
            # R8: 旧迁移只回填了 grade_id, class_id 永远是 NULL, 任何按 class_id 过滤的
            # 统计都会恒为 0。这里做一次幂等回填(仅填 NULL)。class_name 在不同表里有
            # "高一1班"/"1班"/"1" 三种写法, 按精确形态逐一匹配; 匹配不上就保持 NULL,
            # 不做模糊猜测以免张冠李戴。
            if c.execute(f"SELECT COUNT(*) FROM {table} WHERE class_id IS NULL").fetchone()[0]:
                c.execute(f"""
                    UPDATE {table} SET class_id = (
                        SELECT cl.id FROM classes cl
                        JOIN grades g ON cl.grade_id = g.id
                        WHERE g.name = {table}.grade
                          AND (cl.display_name = {table}.class_name
                               OR cl.name = {table}.class_name
                               OR cl.display_name = {table}.grade || {table}.class_name
                               OR cl.display_name = {table}.grade || {table}.class_name || '班')
                        ORDER BY cl.id LIMIT 1
                    )
                    WHERE class_id IS NULL
                      AND class_name IS NOT NULL AND class_name != ''
                      AND grade IS NOT NULL AND grade != ''
                      AND EXISTS(SELECT 1 FROM classes cl2 JOIN grades g2 ON cl2.grade_id = g2.id
                                 WHERE g2.name = {table}.grade
                                   AND (cl2.display_name = {table}.class_name
                                        OR cl2.name = {table}.class_name
                                        OR cl2.display_name = {table}.grade || {table}.class_name
                                        OR cl2.display_name = {table}.grade || {table}.class_name || '班')
                      )
                """)
                _n = c.rowcount          # 同上: 先存下再跑后续 SELECT
                if _n:
                    _left = c.execute(f"SELECT COUNT(*) FROM {table} WHERE class_id IS NULL").fetchone()[0]
                    changes.append(f"{table} 回填 class_id {_n} 行(仍有 {_left} 行定位不到)")

        # 3. 剩余的"定位不到班级"存量脏数据: 一次性清理(带留底), 之后启动静默
        _prune_unlocatable_rows(c)

        conn = c.connection
        conn.commit()

        if changes:
            logger.info("[db-selfcheck] " + "; ".join(changes))
        else:
            logger.debug("[db-selfcheck] grade_id/class_id 无需回填")
    except Exception as e:
        logger.warning(f"自动回填 grade_id/class_id 失败: {e}")


# ── 默认管理员账号 ──

def _ensure_default_admin():
    """确保存在默认管理员账号（首次运行时创建）"""
    from backend.auth import hash_password  # 延迟导入，避免循环依赖

    rows = execute_query("SELECT COUNT(*) FROM users WHERE role=0")
    if not rows or rows[0][0] == 0:
        hashed = hash_password("root")
        execute_insert_update(
            "INSERT OR IGNORE INTO users (username, password, name, role) VALUES (?, ?, ?, ?)",
            ("root", hashed, "系统管理员", 0),
        )
        logger.info("已创建默认管理员账号: root / root")
