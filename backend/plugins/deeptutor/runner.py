"""研学伙伴 · DeepTutor CLI 子进程运行器

约定（实测）：
- 子进程必须注入 DEEPTUTOR_HOME / PYTHONUTF8，否则解析到错误运行时家目录秒失败
- 事件协议 NDJSON：stage_start/progress/result/done；result.metadata 携带
  sub_topics（大纲阶段）与 response/output_dir（成文阶段）
- deep_research 两段式：先出大纲（confirmed_outline=None 即返回预览），
  再带清洗过的 confirmed_outline（仅 title/overview，防 extra=forbid 秒拒）成文
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from typing import Callable

from backend.plugins.deeptutor import config as cfg

# 运行中的进程登记：run_id -> Popen（取消用）
_procs: dict[str, subprocess.Popen] = {}
_cancel_requested: set[str] = set()
_lock = threading.Lock()


class DtError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind      # missing_bin | timeout | failed | cancelled | parse
        self.message = message


def _env() -> dict:
    e = dict(os.environ)
    home = cfg.home()
    if home:
        e["DEEPTUTOR_HOME"] = home
    e["PYTHONUTF8"] = "1"
    e["PYTHONIOENCODING"] = "utf-8"
    return e


def _cwd() -> str:
    home = cfg.home()
    if home and os.path.isdir(home):
        return os.path.dirname(home) or home
    return os.path.dirname(os.path.dirname(os.path.dirname(cfg.binary()))) if cfg.binary() else os.getcwd()


def _run(args: list[str], timeout_s: float, on_stage: Callable[[str], None] | None,
         run_key: str | None = None) -> dict:
    """跑一次 CLI，返回最后一个 result 事件的 metadata（无 result 返回 {}）。"""
    binp = cfg.binary()
    if not binp:
        raise DtError("missing_bin", "未找到 deeptutor 可执行文件（系统配置 → 插件 → 引擎路径）")
    cmd = [binp, "run"] + args + ["--format", "json"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace",
                                cwd=_cwd(), env=_env())
    except OSError as e:
        raise DtError("missing_bin", f"无法启动 deeptutor：{e}")
    if run_key:
        with _lock:
            _procs[run_key] = proc

    result_meta: dict = {}
    fail_err: str = ""
    raw_tail: list[str] = []
    timed_out = {"v": False}

    def _on_timeout():
        timed_out["v"] = True
        _kill(proc, "timeout")

    timer = threading.Timer(timeout_s, _on_timeout)
    timer.daemon = True
    timer.start()
    cancelled = False
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if len(raw_tail) > 40:
                raw_tail.pop(0)
            raw_tail.append(line[:300])
            ty = d.get("type")
            if ty == "error":
                fail_err = fail_err or str((d.get("metadata") or {}).get("error_code") or "") or str(d.get("content") or "")[:200]
            if ty == "stage_start":
                if on_stage:
                    on_stage(str(d.get("stage") or ""))
            elif ty == "result":
                m = d.get("metadata") or {}
                if m:
                    result_meta = m
            elif ty == "done":
                st = (d.get("metadata") or {}).get("status")
                if st == "failed":
                    fail_err = str((d.get("metadata") or {}).get("error_code") or "failed")
                if st == "cancelled":
                    cancelled = True
    finally:
        timer.cancel()
        if run_key:
            with _lock:
                _procs.pop(run_key, None)
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    with _lock:
        was_cancel = run_key in _cancel_requested
    if cancelled or was_cancel:
        raise DtError("cancelled", "任务已取消")
    if timed_out["v"] or proc.returncode == -9 or (proc.poll() is not None and proc.poll() < 0):
        raise DtError("timeout", f"执行超时（>{int(timeout_s)}s），已终止")
    if not result_meta and fail_err:
        raise DtError("failed", f"DeepTutor 执行失败：{fail_err}")
    return result_meta


def _kill(proc: subprocess.Popen, why: str) -> None:
    try:
        proc.kill()
    except Exception:
        pass


def cancel(run_key: str) -> bool:
    """标记取消意图并杀掉当前进程；_run 与重试循环都会尊重该标记，不再复活。"""
    with _lock:
        _cancel_requested.add(run_key)
        p = _procs.get(run_key)
    if p:
        try:
            p.kill()
        except Exception:
            pass
    return True


def _is_cancelled(run_key: str) -> bool:
    with _lock:
        return run_key in _cancel_requested


def _clear_cancelled(run_key: str) -> None:
    with _lock:
        _cancel_requested.discard(run_key)


def _clean_outline(sub_topics: list) -> list[dict]:
    """只保留 title/overview——OutlineItem extra=forbid，多一个键就秒拒。"""
    out = []
    for s in sub_topics or []:
        if isinstance(s, dict) and str(s.get("title") or "").strip():
            out.append({"title": str(s["title"]).strip(),
                        "overview": str(s.get("overview") or "").strip()})
    return out


def deep_research(topic: str, depth: str, run_key: str,
                  on_stage: Callable[[str], None] | None = None) -> dict:
    """两段式无人值守研究：大纲(≤7min) → 成文(≤timeout)。返回 {report, outline_count}。"""
    timeout_s = cfg.timeout_min() * 60
    _clear_cancelled(run_key)
    outline: list[dict] = []
    for attempt in (1, 2):   # 大纲阶段偶发空返回（上游抖动），自动补一次（取消不重试）
        p1 = _run(["deep_research", topic, "--config", "mode=report",
                   "--config", f"depth={depth}"],
                  min(timeout_s, 600.0), on_stage, run_key)
        outline = _clean_outline(p1.get("sub_topics") or [])
        if outline:
            break
        if _is_cancelled(run_key):
            raise DtError("cancelled", "任务已取消")
        if attempt == 1 and on_stage:
            on_stage("retry_outline")
    if not outline:
        raise DtError("failed", "大纲阶段两次均未返回子题（引擎或模型服务异常），请到系统配置→插件 运行引擎自检")
    if on_stage:
        on_stage("writing")
    # 上游研究队列硬上限 2 个子题（1.7.4 实测：>2 直接 "Queue has reached maximum capacity"）
    outline = outline[:2]
    cfg_json = json.dumps({"mode": "report", "depth": depth, "confirmed_outline": outline},
                          ensure_ascii=False)
    report = ""
    last_err = None
    for attempt in (1, 2):   # 成文阶段偶发 internal_error（上游标注可重试），自动补一次
        try:
            p2 = _run(["deep_research", topic, "--config-json", cfg_json],
                      timeout_s, on_stage, run_key)
            report = str(p2.get("response") or "")
            if report.strip():
                break
            last_err = DtError("failed", "成文阶段未返回内容（output_dir 可能已产出文件）")
        except DtError as e:
            if e.kind in ("cancelled", "missing_bin", "timeout") or attempt == 2:
                raise
            last_err = e
            if on_stage:
                on_stage("retry_writing")
    if not report.strip():
        raise last_err or DtError("failed", "成文阶段失败")
    return {"report": report, "outline_count": len(outline),
            "output_dir": str(p2.get("output_dir") or "")}


def visualize(prompt: str, run_key: str,
              on_stage: Callable[[str], None] | None = None) -> dict:
    """概念可视化：返回 {content}（HTML 或 Markdown，按内容嗅探）。"""
    m = _run(["visualize", prompt], cfg.timeout_min() * 60, on_stage, run_key)
    content = str(m.get("response") or "")
    if not content.strip():
        raise DtError("failed", "visualize 未返回内容")
    return {"content": content, "output_dir": str(m.get("output_dir") or "")}


def doctor(timeout_s: float = 40.0) -> dict:
    """就绪自检：deeptutor doctor --format json（不发真实请求）。"""
    binp = cfg.binary()
    if not binp:
        raise DtError("missing_bin", "未找到 deeptutor 可执行文件")
    try:
        p = subprocess.run([binp, "doctor", "--format", "json"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=_cwd(), env=_env(), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        raise DtError("timeout", "doctor 超时")
    except OSError as e:
        raise DtError("missing_bin", f"无法启动 deeptutor：{e}")
    try:
        return json.loads(p.stdout)
    except Exception:
        raise DtError("parse", f"doctor 输出无法解析（exit={p.returncode}）：{p.stdout[:200]}")


def version(timeout_s: float = 20.0) -> str:
    binp = cfg.binary()
    if not binp:
        return ""
    try:
        p = subprocess.run([binp, "--help"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=_cwd(), env=_env(),
                           timeout=timeout_s)
        import re as _re
        m = _re.search(r"(\d+\.\d+\.\d+)", p.stdout or "")
        return m.group(1) if m else ""
    except Exception:
        return ""
