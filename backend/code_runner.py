"""
代码沙箱执行引擎

在 **OS 级沙箱**（backend/code_sandbox.py）里运行 Python 代码，支持输入/输出捕获和超时控制。

2027-01-02：代码练习只支持 Python —— JavaScript 运行整体下线
（原来只有装了 Node 的机器才会冒出来，且那条路同样靠正则黑名单、可被 require('child_'+'process') 绕过）。

安全模型（2027-01-02 方案 B 起）：
- **真正的边界是 OS 强制隔离**：Windows AppContainer（0 capability 无网络 + AC SID ACL 文件授权 + Job 限额）
  / Linux bubblewrap（userns + net/mount ns 无网络 + 只 bind 解释器与本轮 tmpdir）；
  `code_sandbox.backend_status()` 探测不到后端 → 上层 503、绝不回退裸跑。没有任何开关。
- AST 静态分析（`_safety_check_python`）保留，但只是「防误伤 + 给初学者友好报错」，**不是安全边界**。
- 资源限制：超时（沙箱内由 Job/超时 kill 兜底）+ 有界输出 + 全局并发闸（_JUDGE_SEM）。

设计要点（2026-11 重构）：
1. **不阻塞事件循环**：跑代码走 asyncio.to_thread，一个学生跑代码不会卡住全班请求。
2. **有上限的读取**：stdout/stderr 边读边截断（code_sandbox 里），死循环打印也不会把服务端内存吃满。
3. **UTF-8 全链路**：显式指定编码，中文输出不再乱码。
4. **逐用例超时**：调用方按题目的 time_limit 传入，不再一律 10 秒。
5. **全局并发闸**：所有运行共享一个信号量，防止几十个学生同时运行把机器打满。
"""
import ast
import asyncio
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

from backend.logger import logger

# ── 安全常量 ──

# 危险模块黑名单（禁止导入）
BLOCKED_MODULES: set[str] = {
    'os', 'subprocess', 'shutil', 'sys', 'socket', 'requests',
    'http', 'flask', 'django', 'multiprocessing', 'threading',
    'ctypes', 'signal', 'fcntl', 'tty', 'pty', 'code', 'codeop',
    'importlib', 'pkgutil', 'pdb', 'traceback', 'inspect',
    'pickle', 'shelve', 'marshal', 'base64', 'hashlib',
    'crypt', 'cffi', 'numpy.distutils', 'distutils',
    'urllib', 'xml', 'configparser',
}

# 危险内置函数（禁止直接调用）
# 注意：input 是合法的标准输入函数，子进程已配置 stdin 传入，不应拦截
BLOCKED_FUNCTIONS: set[str] = {
    'eval', 'exec', 'compile', '__import__', 'open',
    'breakpoint', 'globals', 'locals', 'vars',
    'memoryview', 'bytearray', 'callable',
    # 反射逃逸常用入口：本课程里的入门题不需要它们
    'getattr', 'setattr', 'delattr',
}

# 通过 obj.__xxx__ 拿运行时对象的常见逃逸路径
BLOCKED_ATTRS: set[str] = {
    '__class__', '__bases__', '__base__', '__subclasses__', '__mro__',
    '__globals__', '__builtins__', '__dict__', '__code__', '__closure__',
    '__loader__', '__spec__', '__getattribute__', '__reduce__',
    '__reduce_ex__', '__import__',
}

# 这些名字本身就可直达 builtins
BLOCKED_NAMES: set[str] = {'__builtins__', '__loader__', '__spec__', 'builtins'}

# 限制常量
MAX_CODE_LENGTH: int = 50000       # 最大代码长度（字符）
MAX_OUTPUT_CHARS: int = 10000      # 「运行一下」最多回显的字符数
GRADE_OUTPUT_CHARS: int = 200000   # 判题时允许的输出上限（超过按错误处理）
MAX_INPUT_CHARS: int = 20000       # 标准输入上限
MAX_EXECUTION_TIME: int = 10       # 默认单用例超时（秒）
MAX_ALLOWED_TIME: int = 60         # 单用例允许的最大超时（秒）

# 全局判题并发闸：一次最多同时跑多少个用户进程
try:
    _JUDGE_LIMIT = max(1, min(16, int(os.environ.get("CODE_JUDGE_CONCURRENCY", "4"))))
except ValueError:
    _JUDGE_LIMIT = 4
_JUDGE_SEM = asyncio.Semaphore(_JUDGE_LIMIT)

IS_FROZEN_APP: bool = bool(getattr(sys, "frozen", False))


def _resolve_python_exe() -> str | None:
    """跑学生代码用的 Python 解释器；没有就返回 None（走不可用降级）。

    - 源码部署（未冻结）：就是当前解释器 sys.executable；
    - 桌面版（PyInstaller 冻结）：sys.executable 是后端 exe 自己，**不能**当解释器 —— 拿它跑脚本
      只会再拉起一个后端实例（2026-12-23 打包冒烟：stdout 是后端启动日志、子进程还去抢同一端口）。
      改用安装包内置的 embeddable 解释器：desktop/main.js 通过 SMARTKB_PYTHON_EXE 指到
      resources\\python-embed\\python.exe（随包分发、只带标准库、-I 隔离模式运行）。
      没内置或文件缺失 → None（不可用降级），不假装能跑。
    """
    if not IS_FROZEN_APP:
        return sys.executable or None
    cand = (os.environ.get("SMARTKB_PYTHON_EXE") or "").strip()
    if cand and os.path.isfile(cand):
        return cand
    return None


PYTHON_EXE: str | None = _resolve_python_exe()
PYTHON_AVAILABLE: bool = PYTHON_EXE is not None


# ── AST 静态安全检查 ──

def _safety_check_python(source_code: str) -> tuple[bool, str, str]:
    """对 Python 代码进行静态安全检查

    Returns:
        (is_safe, error_message, error_kind)
        error_kind: '' | 'compile'（语法错误） | 'security'（被拦截）
    """
    if len(source_code) > MAX_CODE_LENGTH:
        return False, f"代码超过最大长度限制（{MAX_CODE_LENGTH} 字符）", "compile"

    try:
        tree = ast.parse(source_code)
    except SyntaxError as e:
        # 语法错误要单独归类：前端显示「编译错误 + 行号」比「运行时错误」有用得多
        line = f"（第 {e.lineno} 行）" if getattr(e, "lineno", None) else ""
        return False, f"语法错误{line}: {e.msg}", "compile"

    for node in ast.walk(tree):
        # ── 拦截 import os / import sys 等 ──
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_module = alias.name.split('.')[0]
                if top_module in BLOCKED_MODULES:
                    return False, f"禁止导入危险模块: {alias.name}", "security"

        # ── 拦截 from os import path / from os.path import * 等 ──
        if isinstance(node, ast.ImportFrom):
            if node.module:
                top_module = node.module.split('.')[0]
                if top_module in BLOCKED_MODULES:
                    return False, f"禁止导入危险模块: {node.module}", "security"
            # ── 拦截星号导入（from xxx import *）──
            if node.names and any(alias.name == '*' for alias in node.names):
                return False, "禁止使用星号导入（import *）", "security"

        # ── 拦截 eval() / exec() / __import__() 等直接调用 ──
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_FUNCTIONS:
                return False, f"禁止使用危险函数: {node.func.id}", "security"
            # 拦截 obj.eval() / obj.exec() 形式
            if isinstance(node.func, ast.Attribute):
                if node.func.attr in ('eval', 'exec', '__import__'):
                    return False, f"禁止使用危险方法: {node.func.attr}", "security"

        # ── 拦截直接拿内置/加载器对象 ──
        if isinstance(node, ast.Name) and node.id in BLOCKED_NAMES:
            return False, f"禁止访问内部对象: {node.id}", "security"

        # ── 拦截 __class__ / __globals__ 这类反射链 ──
        if isinstance(node, ast.Attribute) and node.attr in BLOCKED_ATTRS:
            return False, f"禁止访问内部属性: {node.attr}", "security"

    return True, "", ""


def get_supported_languages() -> list[dict[str, Any]]:
    """获取当前环境支持的语言列表。

    2027-01-02 起代码练习只支持 Python：JavaScript 运行已整体下线（原来只有装了 Node 的机器
    才会冒出来，且那条路同样靠正则黑名单、可被绕过）。桌面版没有独立 Python 解释器时，
    Python 标为不可用。
    """
    return [{"value": "python", "label": "Python", "available": PYTHON_AVAILABLE}]


def _clamp_timeout(timeout: Optional[float]) -> float:
    try:
        value = float(timeout) if timeout is not None else float(MAX_EXECUTION_TIME)
    except (TypeError, ValueError):
        value = float(MAX_EXECUTION_TIME)
    return max(0.5, min(float(MAX_ALLOWED_TIME), value))


async def _execute(
    cmd_prefix: list[str],
    source_code: str,
    filename: str,
    input_data: str,
    timeout: Optional[float],
    max_output_chars: int,
    language: str,
) -> dict[str, Any]:
    limit = _clamp_timeout(timeout)
    limit_bytes = max(1024, max_output_chars * 4)
    tmpdir_obj = tempfile.TemporaryDirectory(prefix=f"smkbs_{language}_")
    tmpdir = tmpdir_obj.name
    acquired = False
    try:
        script_path = Path(tmpdir) / filename
        script_path.write_text(source_code, encoding="utf-8")
        cmd = [*cmd_prefix, str(script_path)]

        try:
            await asyncio.wait_for(_JUDGE_SEM.acquire(), timeout=30)
            acquired = True
        except asyncio.TimeoutError:
            return {
                "stdout": "", "stderr": "", "exit_code": -2, "execution_time": 0,
                "error": "判题机繁忙，请稍后再试", "error_kind": "busy",
                "stdout_truncated": False, "stderr_truncated": False,
            }

        from backend import code_sandbox

        ctx = code_sandbox.SandboxContext(tmpdir=tmpdir, timeout=limit, python_exe=PYTHON_EXE)
        try:
            raw = await asyncio.to_thread(
                code_sandbox.run_sandboxed,
                cmd,
                ctx,
                (input_data or "").encode("utf-8", errors="replace"),
                limit,
                limit_bytes,
            )
        except code_sandbox.SandboxUnavailable as e:
            # OS 级隔离没就绪 / 起沙箱失败 → 绝不回退裸跑
            return {
                "stdout": "", "stderr": "", "exit_code": 1, "execution_time": 0,
                "error": f"代码运行沙箱未就绪：{e}", "error_kind": "security",
                "stdout_truncated": False, "stderr_truncated": False,
            }
        except FileNotFoundError:
            return {
                "stdout": "", "stderr": "", "exit_code": 1, "execution_time": 0,
                "error": f"未找到运行环境（{cmd_prefix[0]}）", "error_kind": "runtime",
                "stdout_truncated": False, "stderr_truncated": False,
            }

        stdout_full = raw["stdout_bytes"].decode("utf-8", errors="replace")
        stderr_full = raw["stderr_bytes"].decode("utf-8", errors="replace")
        stdout = stdout_full[:max_output_chars]
        # 去掉临时目录前缀，学生看到的是 script.py 而不是服务端绝对路径
        stderr = stderr_full.replace(tmpdir + os.sep, "").replace(tmpdir, "")[:max_output_chars]
        stdout_truncated = raw["stdout_truncated"] or len(stdout_full) > max_output_chars
        stderr_truncated = raw["stderr_truncated"] or len(stderr_full) > max_output_chars

        if raw["timed_out"]:
            return {
                "stdout": stdout, "stderr": stderr, "exit_code": -1,
                "execution_time": limit,
                "error": f"⏱ 执行超时（超过 {limit:g} 秒），请检查是否有死循环",
                "error_kind": "timeout",
                "stdout_truncated": stdout_truncated, "stderr_truncated": stderr_truncated,
            }

        exit_code = raw["exit_code"]
        # 非 0 退出且没有更具体的错误类型：按运行时错误处理，
        # 否则 Traceback 会被当成「答案不对」，学生看不到异常原因。
        if exit_code not in (0, None):
            message = stderr.strip() or f"程序异常退出（exit_code={exit_code}）"
            return {
                "stdout": stdout,
                "stderr": stderr,
                "exit_code": exit_code,
                "execution_time": raw["execution_time"],
                "error": message[:2000],
                "error_kind": "runtime",
                "stdout_truncated": stdout_truncated,
                "stderr_truncated": stderr_truncated,
            }

        return {
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": exit_code,
            "execution_time": raw["execution_time"],
            "error": "",
            "error_kind": "",
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
        }
    except Exception as e:
        logger.error(f"{language} 子进程执行异常: {e}")
        return {
            "stdout": "", "stderr": str(e), "exit_code": 1, "execution_time": 0,
            "error": f"执行异常: {str(e)}", "error_kind": "runtime",
            "stdout_truncated": False, "stderr_truncated": False,
        }
    finally:
        if acquired:
            _JUDGE_SEM.release()
        try:
            tmpdir_obj.cleanup()
        except Exception:
            pass


# ── Python 代码执行 ──

async def run_python(
    source_code: str,
    input_data: str = "",
    timeout: Optional[float] = None,
    max_output_chars: int = MAX_OUTPUT_CHARS,
) -> dict[str, Any]:
    """执行 Python 代码。

    Args:
        source_code: Python 源代码
        input_data: 标准输入
        timeout: 单用例超时（秒）；None 用默认 10 秒
        max_output_chars: 回显/返回的最大字符数

    Returns:
        {"stdout", "stderr", "exit_code", "execution_time", "error", "error_kind", ...}
    """
    if not PYTHON_AVAILABLE:
        msg = "当前环境没有可用的 Python 解释器（桌面版未内置或文件缺失），暂不支持运行 Python 代码；请重新安装桌面版，或改用源码部署版本"
        return {
            "stdout": "", "stderr": msg, "exit_code": 1, "execution_time": 0,
            "error": msg, "error_kind": "runtime",
            "stdout_truncated": False, "stderr_truncated": False,
        }
    ok, msg, kind = _safety_check_python(source_code)
    if not ok:
        logger.warning(f"Python 安全检查未通过: {msg[:80]}")
        return {
            "stdout": "", "stderr": msg, "exit_code": 1, "execution_time": 0,
            "error": msg, "error_kind": kind,
            "stdout_truncated": False, "stderr_truncated": False,
        }
    if len(input_data or "") > MAX_INPUT_CHARS:
        return {
            "stdout": "", "stderr": "", "exit_code": 1, "execution_time": 0,
            "error": f"输入超过上限（{MAX_INPUT_CHARS} 字符）", "error_kind": "runtime",
            "stdout_truncated": False, "stderr_truncated": False,
        }

    # -I 隔离模式（忽略 PYTHONPATH / 用户 site）+ 显式 UTF-8 + 无缓冲：桌面版内置解释器只认自带标准库，
    # 源码部署用 venv 解释器时同样成立（venv 的 site-packages 仍在，学生代码行为不变）。
    return await _execute(
        [PYTHON_EXE or "python", "-I", "-X", "utf8", "-u"],
        source_code, "script.py", input_data, timeout, max_output_chars, "python",
    )


# ── 当前 Python 解释器 ──
sys_executable = sys.executable or "python"
