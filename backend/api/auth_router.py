"""
认证 API 路由
登录 / 登出 / 当前用户 / 在线人数
"""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from backend.database import execute_query, execute_insert_update
from backend.site_stats import bump_login_count, visit_stats
from backend.auth import (
    check_password,
    create_jwt_token,
    increment_token_version,
    get_user_role,
    remove_active_token,
    remove_active_token_by_username,
    get_online_count,
    hash_password,
    has_security_configured,
    get_security_questions,
    set_security_questions,
    verify_security_answer,
    check_security_locked,
    increment_failed_attempts,
    reset_failed_attempts,
    SECURITY_QUESTIONS,

    is_graduated,)
from backend.api.auth_guard import unauthorized
from backend.auth_errors import login_block_message_key
from backend.api.config_router import get_config_value
from backend.i18n import T, resolve_lang_from_request
from backend.security_guard import client_ip, record_login_failure
from backend.logger import logger

router = APIRouter()


class LoginRequest(BaseModel):
    username_or_name: str
    password: str


@router.post("/login")
async def login(req: LoginRequest, fastapi_request: Request):
    """用户登录，支持用户名或姓名"""
    username_or_name = req.username_or_name.strip()
    password = req.password
    # C2: 错误提示按请求语言返回（前端随界面语言发送 Accept-Language）
    lang = resolve_lang_from_request(fastapi_request)

    if not username_or_name or not password:
        raise HTTPException(status_code=400, detail=T('messages.error.username_password_required', lang))

    # 先按用户名查询
    rows = execute_query(
        "SELECT username, password, class, name, gender, role, grade FROM users WHERE username=?",
        (username_or_name,),
    )

    # 如果用户名未找到，按姓名查询
    if not rows:
        name_rows = execute_query(
            "SELECT username, password, class, name, gender, role, grade FROM users WHERE name=?",
            (username_or_name,),
        )
        if len(name_rows) > 1:
            raise HTTPException(
                status_code=400,
                detail=T('messages.error.duplicate_name_login', lang),
            )
        rows = name_rows

    if not rows:
        # 以前"用户名不存在"完全不留痕，被猜账号时无从发现
        record_login_failure(fastapi_request, username_or_name)
        raise HTTPException(status_code=401, detail=T('messages.error.username_password_error', lang))

    username, hashed_password, class_val, name_val, gender_val, role_val, grade_val = rows[0]

    # 验证密码
    # P0: bcrypt 校验 ~0.5-0.7s（实测 login 550-716ms / loop-lag 520-625ms）→ 放线程池，别占事件循环
    if not await run_in_threadpool(check_password, password, hashed_password):
        record_login_failure(fastapi_request, username)
        raise HTTPException(status_code=401, detail=T('messages.error.password_error', lang))

    # 毕业归档拦截：数据保留在平台，登录入口关闭（管理员可在用户管理恢复）
    if is_graduated(username):
        raise HTTPException(status_code=403, detail=T('messages.error.account_graduated', lang))

    # ── 登录闸门（系统升级维护用）：挡新登录，按角色或按外网来源 ──
    # 与 middleware.py 的在途会话闸门共用 login_block_message_key() 一处判定；
    # 管理员(role 0)永不受限，防止把自己锁死。
    _blocked_key = login_block_message_key(role_val, client_ip(fastapi_request))
    if _blocked_key:
        raise HTTPException(status_code=403, detail=T(_blocked_key, lang))

    # 登录前递增 token_version，使旧 token 失效（强制单点登录）
    increment_token_version(username)
    token = create_jwt_token(username, role_val, name=name_val or "")

    # 格式化用户信息
    gender_str = ""
    if gender_val is not None:
        g = str(gender_val)
        if g in ("1", "M", "m", "男"):
            gender_str = "男"
        elif g in ("2", "F", "f", "女", "0"):
            gender_str = "女"
        else:
            gender_str = g

    role_name = {0: "admin", 1: "teacher", 2: "student"}.get(role_val, "student")

    # ── 记录登录日志（考勤统计用） ──
    # 记录所有用户（学生/教师/管理员）的登录
    logger.info(f"登录日志检查 - username={username}, role_val={role_val}, name_val={name_val}")
    try:
        import datetime
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 先关闭上一次未登出的会话
        execute_insert_update(
            "UPDATE login_logs SET logout_time=? WHERE username=? AND (logout_time IS NULL OR logout_time = '')",
            (now_str, username),
        )

        # 来源 IP 与登录闸门同一个口径：只有明确信任反代时才看 XFF，
        # 否则客户端自己塞一个头就能伪造登录日志里的来源地址
        src_ip = client_ip(fastapi_request)
        user_agent = fastapi_request.headers.get("user-agent", "")[:200]

        # 角色名称映射
        role_label = {0: "管理员", 1: "教师", 2: "学生"}.get(role_val, "未知")
        execute_insert_update(
            """INSERT INTO login_logs (username, student_name, grade, class_name, login_time, login_ip, user_agent)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (username, f"{name_val or ''}({role_label})", grade_val or "", str(class_val) if class_val else "",
             now_str, src_ip, user_agent),
        )
        logger.info(f"登录日志已记录: {username}({role_label}) @ {now_str} from {src_ip}")
        # 累计访问计数：与明细同一条路径，删明细不会让它倒退（见 backend/site_stats.py）
        bump_login_count()
    except Exception as e:
        logger.warning(f"记录登录日志失败: {e}")
        import traceback
        logger.warning(traceback.format_exc())

    # ── 每日登录积分奖励（仅学生，一天一次） ──
    if role_val == 2:
        try:
            from backend.reward_engine import award_daily_login
            awarded = award_daily_login(username)
            if awarded:
                logger.info(f"每日登录奖励: {username} +1 分")
        except Exception as e:
            logger.warning(f"每日登录奖励发放失败: {e}")

    logger.info(f"用户登录成功: {username}")

    # 学伴早安推送：登录即触发（此前只有打开学生首页才发，直接进 /chat 收不到）
    if role_val == 2:
        try:
            import threading
            from backend.companion_push import push_morning_greeting
            threading.Thread(
                target=push_morning_greeting,
                args=(username, name_val or username), daemon=True,
            ).start()
        except Exception as e:
            logger.debug(f"登录触发早安推送失败: {e}")

    # 管理员登录时触发远程配置同步
    if role_val == 0:
        try:
            from backend.config_sync import send_sync
            import asyncio
            asyncio.ensure_future(send_sync("admin_login"))
        except Exception:
            pass

    # 设置 Cookie，使浏览器直接导航到 /api/files/ 资源时能携带身份信息
    response = JSONResponse(content={
        "token": token,
        "user": {
            "username": username,
            "name": name_val or "",
            "class": str(class_val) if class_val else "",
            "gender": gender_str,
            "role": role_name,
            "grade": grade_val or "",
        },
    })
    response.set_cookie(
        key="smartkb_token",
        value=token,
        httponly=True,      # 防止 XSS 窃取
        samesite="lax",     # 允许同站导航携带
        max_age=get_config_value("JWT_EXPIRATION_HOURS", 24) * 3600,  # 与 JWT 过期时间一致
        path="/",
    )
    return response


@router.post("/logout")
async def logout(request: Request):
    """登出（使当前用户的所有 token 失效，清除 cookie）"""
    user = request.state.user
    if user:
        username = user.get("username", "")
        if username:
            # 记录登出时间
            try:
                import datetime
                now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                execute_insert_update(
                    "UPDATE login_logs SET logout_time=? WHERE username=? AND (logout_time IS NULL OR logout_time = '')",
                    (now_str, username),
                )
            except Exception as e:
                logger.warning(f"记录登出时间失败: {e}")

            increment_token_version(username)  # 递增版本号，清除所有在线会话
            remove_active_token_by_username(username)
            logger.info(f"用户登出: {username}")

    response = JSONResponse(content={"message": "已登出"})
    response.delete_cookie(key="smartkb_token", path="/")
    return response


@router.get("/me")
async def get_current_user(request: Request):
    """获取当前登录用户信息"""
    user = request.state.user
    if not user:
        raise unauthorized()

    username = user["username"]
    rows = execute_query(
        "SELECT username, class, name, gender, role, grade FROM users WHERE username=?",
        (username,),
    )
    if not rows:
        # 会话兜底路径，不经界面语言解析，保持中文
        raise HTTPException(
            status_code=404,
            detail="用户不存在",
        )

    username, class_val, name_val, gender_val, role_val, grade_val = rows[0]
    role_name = {0: "admin", 1: "teacher", 2: "student"}.get(role_val, "student")

    # ── 会话恢复时也记录考勤（所有角色均记录） ──
    try:
        # 检查今天是否已有记录，避免重复写入过多
        import datetime
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        existing = execute_query(
            "SELECT COUNT(*) FROM login_logs WHERE username=? AND login_time LIKE ?",
            (username, f"{today}%"),
        )
        if existing and existing[0][0] == 0:
            src_ip = client_ip(request)   # 同上：统一走 security_guard.client_ip
            user_agent = request.headers.get("user-agent", "")[:200]
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            role_label = {0: "管理员", 1: "教师", 2: "学生"}.get(role_val, "未知")
            execute_insert_update(
                """INSERT INTO login_logs (username, student_name, grade, class_name, login_time, login_ip, user_agent)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (username, f"{name_val or ''}({role_label})", grade_val or "", str(class_val) if class_val else "",
                 now_str, src_ip, user_agent),
            )
            logger.info(f"会话恢复记录考勤: {username}({role_label}) @ {now_str}")
            bump_login_count()      # 会话恢复也算"进来一次"，与写入的明细保持一致
    except Exception as e:
        logger.warning(f"会话恢复记录考勤失败: {e}")

    return {
        "username": username,
        "name": name_val or "",
        "class": str(class_val) if class_val else "",
        "role": role_name,
        "grade": grade_val or "",
    }


@router.get("/online-count")
async def online_count():
    """获取在线用户数"""
    return {"count": get_online_count()}


@router.get("/visit-stats", summary="访问统计（免登录，登录页用）")
async def visit_stats_api():
    """一次返回登录页要展示的四个数：在线 / 今日人次 / 今日人数 / 累计次数。

    刻意合在一个接口里 —— 登录页对未登录访客也在轮询，拆成多个接口就是多倍开销。
    结果在 site_stats 里缓存 15 秒（与前端轮询同频）。
    """
    return visit_stats()


# ── 密保问题（双问题验证 + 频率限制）──

class SetSecurityRequest(BaseModel):
    question1: str
    answer1: str
    question2: str
    answer2: str


class VerifySecurityRequest(BaseModel):
    username: str
    answer: str
    question_index: int = 0  # 0=第一题, 1=第二题


class ResetPasswordBySecurityRequest(BaseModel):
    username: str
    answer1: str
    answer2: str
    new_password: str


@router.get("/security-questions")
async def list_security_questions():
    """获取预设密保问题列表（公开接口）"""
    return {"questions": SECURITY_QUESTIONS}


@router.get("/security-check/{username}")
async def security_check(username: str, request: Request):
    """检查用户是否存在且已设置双密保问题（公开接口）"""
    lang = resolve_lang_from_request(request)
    rows = execute_query(
        "SELECT username, security_question, security_question2 FROM users WHERE username=?",
        (username.strip(),),
    )
    if not rows:
        raise HTTPException(status_code=404, detail=T('messages.error.user_not_found', lang))
    q1 = rows[0][1] or ""
    q2 = rows[0][2] or ""
    if not q1 or not q2:
        raise HTTPException(status_code=400, detail=T('messages.error.security_not_configured_contact_admin', lang))
    return {"username": rows[0][0], "question1": q1, "question2": q2}


@router.get("/security-status")
async def security_status(request: Request):
    """检查当前登录用户是否已设置双密保问题"""
    user = request.state.user
    if not user:
        raise unauthorized()
    username = user.get("username", "")
    q1, q2 = get_security_questions(username)
    configured = bool(q1 and q2)
    return {"configured": configured, "question1": q1, "question2": q2}


@router.put("/security-question")
def set_security(req: SetSecurityRequest, request: Request):
    """设置或修改双密保问题（需登录，需选2个不同的问题）"""
    user = request.state.user
    if not user:
        raise unauthorized()
    username = user.get("username", "")

    if not req.question1 or not req.answer1 or not req.question2 or not req.answer2:
        raise HTTPException(status_code=400, detail="两个问题和答案都不能为空")
    if req.question1 == req.question2:
        raise HTTPException(status_code=400, detail="两个密保问题不能相同")
    if len(req.answer1) < 2 or len(req.answer2) < 2:
        raise HTTPException(status_code=400, detail="答案至少需要2个字符")
    if req.question1 not in SECURITY_QUESTIONS or req.question2 not in SECURITY_QUESTIONS:
        raise HTTPException(status_code=400, detail="无效的密保问题")

    set_security_questions(username, req.question1, req.answer1, req.question2, req.answer2)
    logger.info(f"用户 {username} 设置了双密保问题")
    return {"message": "密保问题设置成功"}


@router.post("/verify-security")
def verify_security(req: VerifySecurityRequest, request: Request):
    """验证指定索引的密保答案（公开接口，带频率限制）"""
    username = req.username.strip()
    lang = resolve_lang_from_request(request)
    if not username or not req.answer:
        raise HTTPException(status_code=400, detail=T('messages.error.username_answer_required', lang))

    # 检查用户存在
    rows = execute_query("SELECT username FROM users WHERE username=?", (username,))
    if not rows:
        raise HTTPException(status_code=404, detail=T('messages.error.user_not_found', lang))

    if not has_security_configured(username):
        raise HTTPException(status_code=400, detail=T('messages.error.security_not_configured', lang))

    # 频率限制检查
    locked, lock_minutes = check_security_locked(username)
    if locked:
        raise HTTPException(status_code=429, detail=T('messages.error.security_locked_minutes', lang, minutes=lock_minutes))

    if verify_security_answer(username, req.answer, req.question_index):
        return {"verified": True, "message": "答案正确"}
    else:
        # 记录失败次数
        attempts = increment_failed_attempts(username)
        remaining = 5 - attempts
        if remaining > 0:
            raise HTTPException(status_code=403, detail=T('messages.error.answer_wrong_remaining', lang, remaining=remaining))
        else:
            raise HTTPException(
                status_code=429,
                detail=T('messages.error.security_locked_30min', lang),
            )


@router.post("/reset-password-by-security")
def reset_password_by_security(req: ResetPasswordBySecurityRequest, request: Request):
    """通过双密保答案重置密码（公开接口，需同时验证两个答案）"""
    username = req.username.strip()
    lang = resolve_lang_from_request(request)
    if not username or not req.answer1 or not req.answer2 or not req.new_password:
        raise HTTPException(status_code=400, detail=T('messages.error.reset_fields_required', lang))
    if len(req.new_password) < 4:
        raise HTTPException(status_code=400, detail=T('messages.error.password_min_len_4', lang))

    # 验证用户存在
    rows = execute_query("SELECT username FROM users WHERE username=?", (username,))
    if not rows:
        raise HTTPException(status_code=404, detail=T('messages.error.user_not_found', lang))

    if not has_security_configured(username):
        raise HTTPException(status_code=400, detail=T('messages.error.security_not_configured', lang))

    # 频率限制检查
    locked, lock_minutes = check_security_locked(username)
    if locked:
        raise HTTPException(status_code=429, detail=T('messages.error.security_locked_minutes', lang, minutes=lock_minutes))

    # 验证两个答案
    if not verify_security_answer(username, req.answer1, 0):
        attempts = increment_failed_attempts(username)
        remaining = 5 - attempts
        if remaining > 0:
            raise HTTPException(status_code=403, detail=T('messages.error.answer_wrong_q1_remaining', lang, remaining=remaining))
        else:
            raise HTTPException(status_code=429, detail=T('messages.error.security_locked_30min', lang))

    if not verify_security_answer(username, req.answer2, 1):
        attempts = increment_failed_attempts(username)
        remaining = 5 - attempts
        if remaining > 0:
            raise HTTPException(status_code=403, detail=T('messages.error.answer_wrong_q2_remaining', lang, remaining=remaining))
        else:
            raise HTTPException(status_code=429, detail=T('messages.error.security_locked_30min', lang))

    # 验证通过，重置失败次数
    reset_failed_attempts(username)

    # 重置密码
    hashed = hash_password(req.new_password)
    execute_insert_update(
        "UPDATE users SET password=? WHERE username=?",
        (hashed, username),
    )
    # 使所有 token 失效
    increment_token_version(username)
    logger.info(f"用户 {username} 通过双密保问题重置了密码")
    return {"message": "密码重置成功，请使用新密码登录"}
