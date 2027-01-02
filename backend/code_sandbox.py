# -*- coding: utf-8 -*-
"""代码运行沙箱 · OS 级隔离后端（方案 B，2027-01-02）。

为什么要有这个模块
------------------
`code_runner` 里的 Python AST 黑名单只是「防误伤」（给初学者友好报错），**不是安全边界** ——
2026-12-25 的披露（Kashish Kanojia）证明 `asyncio.create_subprocess_exec` / `pathlib` / `_io.open`
都能绕过去，任何已登录账号（含学生）可在宿主机执行任意命令、读任意文件。

所以真正执行学生代码必须过 OS 强制隔离；**探测不到可用后端就不跑**（上层 503，fail-closed），
不再有任何管理员开关（`CODE_RUNNER_ENABLED` 已随本方案删除）。

后端（自动探测；环境变量 `SMARTKBS_SANDBOX=auto|appcontainer|bwrap|none` 仅作排查用）：
- Windows: AppContainer —— 独立 AC SID、0 capability（无网络，含 loopback）；文件只认 AC SID 的
  ACL 授权（只授解释器目录 RX + 本轮 tmpdir 完全控制）；Job Object 限内存 / 进程数 / 超时连根杀。
- Linux:   bubblewrap —— 新的 user/mount/net/pid ns，只读 bind 解释器，只 bind 本轮 tmpdir 到 /work，
  `--unshare-all` 无网络；rlimit 在父进程 preexec 设。
- 都没有 → ready=False（上层 503「代码运行沙箱未就绪」）。

对外接口
--------
    SandboxContext(tmpdir, timeout, python_exe, mem_mb, max_procs)
    backend_status(python_exe) -> {"backend": "appcontainer"|"bwrap"|"none", "ready": bool, "detail": str}
    run_sandboxed(inner_cmd, ctx, input_bytes, timeout, limit_bytes) -> dict（与旧 _run_process_sync 同形）
    SandboxUnavailable（异常）
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

AC_NAME = "SmartKBS.CodeRunner"
DEFAULT_MEM_MB = 512
DEFAULT_MAX_PROCS = 4


class SandboxUnavailable(RuntimeError):
    """OS 级隔离不可用（没探测到后端 / 解释器授权失败 / 启动沙箱失败）→ 上层应 503，不得回退裸跑。"""


@dataclass
class SandboxContext:
    tmpdir: str
    timeout: float = 10.0
    python_exe: str | None = None
    mem_mb: int = DEFAULT_MEM_MB
    max_procs: int = DEFAULT_MAX_PROCS


def _mode() -> str:
    return (os.environ.get("SMARTKBS_SANDBOX") or "auto").strip().lower()


# ═════════════════════════════ 公共：有界读 / 写 ═════════════════════════════

def _read_stream_capped(stream, limit_bytes: int):
    chunks = []
    size = 0
    truncated = False
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            if size < limit_bytes:
                take = chunk[: limit_bytes - size]
                chunks.append(take)
                size += len(take)
                if len(take) < len(chunk):
                    truncated = True
            else:
                truncated = True
    except Exception:
        pass
    return b"".join(chunks), truncated


def _read_fd_capped(fd: int, limit_bytes: int):
    chunks = []
    size = 0
    truncated = False
    while True:
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            break
        if not chunk:
            break
        if size < limit_bytes:
            take = chunk[: limit_bytes - size]
            chunks.append(take)
            size += len(take)
            if len(take) < len(chunk):
                truncated = True
        else:
            truncated = True
    try:
        os.close(fd)
    except OSError:
        pass
    return b"".join(chunks), truncated


def _write_fd_all(fd: int, data: bytes) -> None:
    try:
        if data:
            view = memoryview(data)
            while len(view):
                n = os.write(fd, view)
                view = view[n:]
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _feed_stdin_sync(proc, data: bytes) -> None:
    try:
        if data:
            proc.stdin.write(data)
        proc.stdin.close()
    except Exception:
        pass


# ═══════════════════════════ Windows AppContainer ═══════════════════════════

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes as wt

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _userenv = ctypes.WinDLL("userenv", use_last_error=True)
    _advapi = ctypes.WinDLL("advapi32", use_last_error=True)

    class SECURITY_CAPABILITIES(ctypes.Structure):
        _fields_ = [("AppContainerSid", ctypes.c_void_p),
                    ("Capabilities", ctypes.c_void_p),
                    ("CapabilityCount", wt.DWORD),
                    ("Reserved", wt.DWORD)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR),
                    ("lpTitle", wt.LPWSTR), ("dwX", wt.DWORD), ("dwY", wt.DWORD), ("dwXSize", wt.DWORD),
                    ("dwYSize", wt.DWORD), ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD),
                    ("dwFillAttribute", wt.DWORD), ("dwFlags", wt.DWORD), ("wShowWindow", wt.WORD),
                    ("cbReserved2", wt.WORD), ("lpReserved2", ctypes.c_void_p), ("hStdInput", wt.HANDLE),
                    ("hStdOutput", wt.HANDLE), ("hStdError", wt.HANDLE)]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE),
                    ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wt.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wt.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wt.DWORD),
                    ("SchedulingClass", wt.DWORD)]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [("ReadOperationCount", ctypes.c_ulonglong), ("WriteOperationCount", ctypes.c_ulonglong),
                    ("OtherOperationCount", ctypes.c_ulonglong), ("ReadTransferCount", ctypes.c_ulonglong),
                    ("WriteTransferCount", ctypes.c_ulonglong), ("OtherTransferCount", ctypes.c_ulonglong)]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    _userenv.CreateAppContainerProfile.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p,
                                                    wt.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    _userenv.CreateAppContainerProfile.restype = ctypes.c_long
    _userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    _userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
    _advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
    _advapi.ConvertSidToStringSidW.restype = wt.BOOL

    _k32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wt.DWORD, wt.DWORD,
                                                        ctypes.POINTER(ctypes.c_size_t)]
    _k32.InitializeProcThreadAttributeList.restype = wt.BOOL
    _k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    _k32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                                ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    _k32.UpdateProcThreadAttribute.restype = wt.BOOL
    _k32.CreateProcessW.argtypes = [wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL,
                                     wt.DWORD, ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p,
                                     ctypes.POINTER(PROCESS_INFORMATION)]
    _k32.CreateProcessW.restype = wt.BOOL
    _k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    _k32.WaitForSingleObject.restype = wt.DWORD
    _k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    _k32.GetExitCodeProcess.restype = wt.BOOL
    _k32.CloseHandle.argtypes = [wt.HANDLE]
    _k32.SetHandleInformation.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD]
    _k32.SetHandleInformation.restype = wt.BOOL
    _k32.ResumeThread.argtypes = [wt.HANDLE]
    _k32.ResumeThread.restype = wt.DWORD
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
    _k32.CreateJobObjectW.restype = wt.HANDLE
    _k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
    _k32.SetInformationJobObject.restype = wt.BOOL
    _k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    _k32.AssignProcessToJobObject.restype = wt.BOOL
    _k32.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
    _k32.TerminateJobObject.restype = wt.BOOL

    _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
    _EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    _CREATE_UNICODE_ENVIRONMENT = 0x00000400
    _CREATE_NO_WINDOW = 0x08000000
    _CREATE_SUSPENDED = 0x00000004
    _STARTF_USESTDHANDLES = 0x00000100
    _WAIT_TIMEOUT = 0x102
    _JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x0008
    _JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x0100
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9

    _AC_SID = None

    def _hx(v):
        return "%08X" % (v & 0xFFFFFFFF)

    def _ac_sid():
        """取（或建）AppContainer profile 的 SID： (c_void_p, SID 字符串)。"""
        global _AC_SID
        if _AC_SID is not None:
            return _AC_SID
        sid = ctypes.c_void_p()
        hr = _userenv.CreateAppContainerProfile(AC_NAME, AC_NAME, "SmartKBS code runner sandbox",
                                                 None, 0, ctypes.byref(sid)) & 0xFFFFFFFF
        if hr == 0x800700B7:  # ERROR_ALREADY_EXISTS
            hr = _userenv.DeriveAppContainerSidFromAppContainerName(AC_NAME, ctypes.byref(sid)) & 0xFFFFFFFF
        if hr != 0:
            raise SandboxUnavailable("CreateAppContainerProfile 失败 hr=0x%s" % _hx(hr))
        pstr = wt.LPWSTR()
        if not _advapi.ConvertSidToStringSidW(sid, ctypes.byref(pstr)):
            raise SandboxUnavailable("ConvertSidToStringSidW 失败")
        _AC_SID = (sid, pstr.value)
        return _AC_SID

    def _icacls_grant(path: str, sid_str: str, perm: str, recursive: bool = False) -> bool:
        args = ["icacls", path, "/grant", "*%s:%s" % (sid_str, perm), "/Q"]
        if recursive:
            args += ["/T", "/C"]
        try:
            r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=120)
            return r.returncode == 0
        except Exception:
            return False

    def _system_readable_to_appcontainer(path: str) -> bool:
        """Program Files / Windows 下的目录默认已给 ALL APPLICATION PACKAGES RX（AppContainer 可读），不用再授。

        对这些目录跑 `icacls /T` 既慢又全是 Access Denied（2027-01-02 实测：递归
        `Program Files\Python311` 跑了一分钟多还没完）→ 直接跳过。
        """
        p = os.path.abspath(path).lower()
        for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     os.environ.get("SystemRoot", r"C:\Windows")):
            if root and p.startswith(root.lower().rstrip("\\") + "\\"):
                return True
        return False

    def _ensure_interpreter_acl(python_exe: str, sid_str: str) -> None:
        """尽量把解释器目录授权给 AC SID（失败不抛，后面有真探针兜底）。

        - 解释器所在目录：递归 RX（venv 的 Scripts / 桌面版 python-embed，都是小目录；系统目录跳过）
        - venv（父目录有 pyvenv.cfg）：父目录 RX（要能读 pyvenv.cfg + 列目录）+ pyvenv.cfg R
        - 标准安装（Program Files\Python311 等）：Windows 默认给 ALL APPLICATION PACKAGES RX，不必授
        """
        exe = os.path.abspath(python_exe)
        d = os.path.dirname(exe)
        if not _system_readable_to_appcontainer(d):
            _icacls_grant(d, sid_str, "(OI)(CI)RX", recursive=True)
        parent = os.path.dirname(d)
        cfg = os.path.join(parent, "pyvenv.cfg")
        if os.path.isfile(cfg):
            if not _system_readable_to_appcontainer(parent):
                _icacls_grant(parent, sid_str, "RX")
            _icacls_grant(cfg, sid_str, "R")
            try:
                for line in open(cfg, encoding="utf-8", errors="replace"):
                    if line.strip().lower().startswith("home"):
                        home = line.split("=", 1)[1].strip()
                        if home and os.path.isdir(home) and not _system_readable_to_appcontainer(home):
                            _icacls_grant(home, sid_str, "(OI)(CI)RX", recursive=True)
                        break
            except OSError:
                pass

    def _inheritable_fd_handle(fd: int) -> int:
        """fd → OS handle 并置 HANDLE_FLAG_INHERIT。

        注意：实测 Python 的 os.set_handle_inheritable() 对 os.pipe() 的 fd 不生效
        （GetHandleInformation 仍为 0）→ 必须直接 SetHandleInformation。
        """
        h = msvcrt.get_osfhandle(fd)
        if not _k32.SetHandleInformation(h, 1, 1):
            raise SandboxUnavailable("SetHandleInformation 失败: %s" % ctypes.get_last_error())
        return h

    def _run_appcontainer(cmd, ctx, input_bytes, timeout, limit_bytes):
        sid, sid_str = _ac_sid()
        if not _icacls_grant(ctx.tmpdir, sid_str, "(OI)(CI)F"):
            raise SandboxUnavailable("无法把临时目录授权给 AppContainer: %s" % ctx.tmpdir)

        r_out, w_out = os.pipe()
        r_err, w_err = os.pipe()
        r_in, w_in = os.pipe()
        try:
            h_out = _inheritable_fd_handle(w_out)
            h_err = _inheritable_fd_handle(w_err)
            h_in = _inheritable_fd_handle(r_in)
        except Exception:
            for fd in (r_out, w_out, r_err, w_err, r_in, w_in):
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise

        caps = SECURITY_CAPABILITIES(AppContainerSid=sid, Capabilities=None, CapabilityCount=0, Reserved=0)
        size = ctypes.c_size_t(0)
        _k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not _k32.InitializeProcThreadAttributeList(buf, 1, 0, ctypes.byref(size)):
            raise SandboxUnavailable("InitializeProcThreadAttributeList 失败")
        if not _k32.UpdateProcThreadAttribute(
                buf, 0, _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(caps), ctypes.sizeof(caps), None, None):
            raise SandboxUnavailable("UpdateProcThreadAttribute 失败")

        si = STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        si.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
        si.StartupInfo.hStdInput = h_in
        si.StartupInfo.hStdOutput = h_out
        si.StartupInfo.hStdError = h_err
        si.lpAttributeList = ctypes.cast(buf, ctypes.c_void_p).value

        exe = cmd[0]
        cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd))
        env_items = {
            "TEMP": ctx.tmpdir, "TMP": ctx.tmpdir, "HOME": ctx.tmpdir,
            "USERPROFILE": ctx.tmpdir, "LOCALAPPDATA": ctx.tmpdir, "APPDATA": ctx.tmpdir,
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
            "WINDIR": os.environ.get("WINDIR", r"C:\Windows"),
            "PATH": os.path.dirname(exe) + r";C:\Windows\System32",
            "PYTHONIOENCODING": "utf-8",
        }
        env_text = "\0".join("%s=%s" % (k, v) for k, v in sorted(env_items.items(), key=lambda kv: kv[0].upper())) + "\0\0"
        env_buf = ctypes.create_unicode_buffer(env_text)

        flags = (_EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT
                 | _CREATE_NO_WINDOW | _CREATE_SUSPENDED)
        pi = PROCESS_INFORMATION()
        ok = _k32.CreateProcessW(exe, cmdline, None, None, True, flags,
                                 ctypes.cast(env_buf, ctypes.c_void_p), ctx.tmpdir,
                                 ctypes.byref(si), ctypes.byref(pi))
        err = ctypes.get_last_error()
        # 子进程那一端的管道端在父进程里关掉
        for fd in (w_out, w_err, r_in):
            try:
                os.close(fd)
            except OSError:
                pass
        if not ok:
            for fd in (r_out, r_err, w_in):
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise SandboxUnavailable("CreateProcessW(AppContainer) 失败: %s %s" % (err, ctypes.FormatError(err)))

        job = None
        try:
            job = _k32.CreateJobObjectW(None, None)
            if job:
                info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
                info.BasicLimitInformation.LimitFlags = (
                    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | _JOB_OBJECT_LIMIT_PROCESS_MEMORY
                    | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS)
                info.ProcessMemoryLimit = max(64, int(ctx.mem_mb)) * 1024 * 1024
                info.BasicLimitInformation.ActiveProcessLimit = max(1, int(ctx.max_procs))
                _k32.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                                              ctypes.byref(info), ctypes.sizeof(info))
                _k32.AssignProcessToJobObject(job, pi.hProcess)
            _k32.ResumeThread(pi.hThread)

            out_holder = {"data": b"", "trunc": False}
            err_holder = {"data": b"", "trunc": False}

            def _rd_out():
                out_holder["data"], out_holder["trunc"] = _read_fd_capped(r_out, limit_bytes)

            def _rd_err():
                err_holder["data"], err_holder["trunc"] = _read_fd_capped(r_err, limit_bytes)

            t_out = threading.Thread(target=_rd_out, daemon=True)
            t_err = threading.Thread(target=_rd_err, daemon=True)
            t_in = threading.Thread(target=_write_fd_all, args=(w_in, input_bytes), daemon=True)
            t_out.start(); t_err.start(); t_in.start()

            start = time.time()
            timed_out = False
            wr = _k32.WaitForSingleObject(pi.hProcess, max(100, int(timeout * 1000)))
            if wr == _WAIT_TIMEOUT:
                timed_out = True
                if job:
                    _k32.TerminateJobObject(job, 1)
                _k32.WaitForSingleObject(pi.hProcess, 3000)
            elapsed = round(time.time() - start, 3)

            code = wt.DWORD()
            _k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
            for th in (t_out, t_err, t_in):
                th.join(timeout=2)

            return {
                "stdout_bytes": out_holder["data"],
                "stderr_bytes": err_holder["data"],
                "stdout_truncated": bool(out_holder["trunc"]),
                "stderr_truncated": bool(err_holder["trunc"]),
                "exit_code": -1 if timed_out else code.value,
                "execution_time": timeout if timed_out else elapsed,
                "timed_out": timed_out,
            }
        finally:
            _k32.CloseHandle(pi.hProcess)
            _k32.CloseHandle(pi.hThread)
            if job:
                _k32.CloseHandle(job)

    _AC_STATUS: dict[str, tuple[float, dict]] = {}

    def _ac_status(python_exe: str | None) -> dict:
        """AppContainer 后端状态（含真探针：AC 里跑 `python -I -S -c print(1)`）。成功缓存永久，失败缓存 15 秒。"""
        key = os.path.abspath(python_exe) if python_exe else ""
        now = time.monotonic()
        hit = _AC_STATUS.get(key)
        if hit:
            ts, st = hit
            if st["ready"] or now - ts < 15.0:
                return st
        st = {"backend": "appcontainer", "ready": False, "detail": ""}
        try:
            if not python_exe or not os.path.isfile(python_exe):
                st["detail"] = "没有可用的 Python 解释器"
            else:
                sid, sid_str = _ac_sid()
                _ensure_interpreter_acl(python_exe, sid_str)
                probe_dir = _make_probe_dir()
                try:
                    ctx = SandboxContext(tmpdir=probe_dir, timeout=10.0, python_exe=python_exe)
                    r = _run_appcontainer([python_exe, "-I", "-S", "-c", "print(1)"], ctx, b"", 10.0, 4096)
                finally:
                    shutil.rmtree(probe_dir, ignore_errors=True)
                out = (r.get("stdout_bytes") or b"").strip()
                if r.get("exit_code") == 0 and out == b"1":
                    st["ready"] = True
                else:
                    err_txt = (r.get("stderr_bytes") or b"").decode("utf-8", "replace")[:200]
                    st["detail"] = "AppContainer 探针失败（exit=%s）%s" % (r.get("exit_code"), err_txt)
        except Exception as e:  # noqa: BLE001
            st["detail"] = "AppContainer 初始化失败: %s" % e
        _AC_STATUS[key] = (now, st)
        return st

    def _make_probe_dir() -> str:
        import tempfile
        return tempfile.mkdtemp(prefix="smartkbs_sbprobe_")


# ═════════════════════════════ Linux bubblewrap ═════════════════════════════

def _bwrap_candidates() -> list[str]:
    out = []
    for name in ("bwrap",):
        p = shutil.which(name)
        if p:
            out.append(p)
    return out


def _bwrap_argv(inner_cmd: list[str], ctx: SandboxContext) -> list[str]:
    """把内层命令包进 bubblewrap（纯函数，便于单测）。

    - 新的 user/mount/net/pid/ipc/uts ns（`--unshare-all` 含 net → 连不到 127.0.0.1:8086）
    - 只读 bind 系统目录 + 解释器前缀；**不 bind** 数据目录 / 仓库 / /home / /root
    - 只有本轮 tmpdir 可写：bind 到 /work，并把内层 cmd 里出现的 tmpdir 路径改写成 /work/...
    - `--die-with-parent`、`--clearenv` + 最小环境
    """
    tmpdir = os.path.abspath(ctx.tmpdir)

    def _remap(arg: str) -> str:
        try:
            if arg == tmpdir or arg.startswith(tmpdir + os.sep):
                return "/work" + arg[len(tmpdir):].replace(os.sep, "/")
        except Exception:
            pass
        return arg

    inner = [_remap(str(a)) for a in inner_cmd]

    argv = ["bwrap", "--die-with-parent", "--new-session", "--unshare-all", "--clearenv"]
    for p in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/usr/local"):
        if os.path.exists(p):
            argv += ["--ro-bind", p, p]
    for f in ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/localtime", "/etc/alternatives"):
        if os.path.exists(f):
            argv += ["--ro-bind", f, f]
    # 解释器前缀若不在 /usr 下（venv / 自定义安装），同样只读 bind 进来
    py = os.path.realpath(ctx.python_exe) if ctx.python_exe else ""
    if py and not py.startswith(("/usr/", "/bin/", "/lib")):
        d1 = os.path.dirname(py)
        d2 = os.path.dirname(d1)
        for d in (d2, d1):
            if d and os.path.exists(d) and os.path.isdir(d):
                argv += ["--ro-bind", d, d]
    argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    argv += ["--bind", tmpdir, "/work", "--chdir", "/work"]
    argv += ["--setenv", "HOME", "/work", "--setenv", "TMPDIR", "/tmp",
             "--setenv", "PYTHONIOENCODING", "utf-8", "--setenv", "PATH", "/usr/bin:/bin"]
    argv += ["--"] + inner
    return argv


def _run_popen(argv: list[str], input_bytes: bytes, timeout: float, limit_bytes: int) -> dict:
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out_holder = {"data": b"", "trunc": False}
    err_holder = {"data": b"", "trunc": False}

    def _rd_out():
        out_holder["data"], out_holder["trunc"] = _read_stream_capped(proc.stdout, limit_bytes)

    def _rd_err():
        err_holder["data"], err_holder["trunc"] = _read_stream_capped(proc.stderr, limit_bytes)

    t_out = threading.Thread(target=_rd_out, daemon=True)
    t_err = threading.Thread(target=_rd_err, daemon=True)
    t_in = threading.Thread(target=_feed_stdin_sync, args=(proc, input_bytes), daemon=True)
    t_out.start(); t_err.start(); t_in.start()

    start = time.time()
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
    elapsed = round(time.time() - start, 3)
    for th in (t_out, t_err, t_in):
        th.join(timeout=2)
    return {
        "stdout_bytes": out_holder["data"],
        "stderr_bytes": err_holder["data"],
        "stdout_truncated": bool(out_holder["trunc"]),
        "stderr_truncated": bool(err_holder["trunc"]),
        "exit_code": -1 if timed_out else proc.returncode,
        "execution_time": timeout if timed_out else elapsed,
        "timed_out": timed_out,
    }


_BWRAP_STATUS: dict[str, dict] = {}


def _bwrap_status() -> dict:
    if "s" in _BWRAP_STATUS:
        return _BWRAP_STATUS["s"]
    st = {"backend": "bwrap", "ready": False, "detail": ""}
    bwrap = shutil.which("bwrap")
    if not bwrap:
        st["detail"] = "未安装 bubblewrap（bwrap）；Debian/Ubuntu: apt install bubblewrap"
    else:
        try:
            r = subprocess.run([bwrap, "--ro-bind", "/", "/", "true"], capture_output=True, timeout=10)
            if r.returncode == 0:
                st["ready"] = True
            else:
                st["detail"] = ("bubblewrap 探针失败（非特权 user namespace 不可用？）: "
                                + (r.stderr or b"")[:200].decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001
            st["detail"] = "bubblewrap 探针异常: %s" % e
    _BWRAP_STATUS["s"] = st
    return st


# ═════════════════════════════ 对外接口 ═════════════════════════════

def backend_status(python_exe: str | None = None) -> dict:
    """OS 隔离后端状态：{"backend": "appcontainer"|"bwrap"|"none", "ready": bool, "detail": str}。

    上层（code_router）据此 503；**没有开关** —— 探测到就放行，探测不到就不跑。
    """
    mode = _mode()
    if mode == "none":
        return {"backend": "none", "ready": False, "detail": "SMARTKBS_SANDBOX=none（人工排查禁用）"}
    if os.name == "nt":
        if mode in ("auto", "appcontainer"):
            return _ac_status(python_exe)
        return {"backend": "none", "ready": False, "detail": "SMARTKBS_SANDBOX=%s（Windows 只支持 appcontainer）" % mode}
    # POSIX
    if mode in ("auto", "bwrap"):
        if python_exe and not shutil.which(python_exe) and not os.path.isfile(python_exe):
            return {"backend": "bwrap", "ready": False, "detail": "没有可用的 Python 解释器"}
        return _bwrap_status()
    return {"backend": "none", "ready": False, "detail": "SMARTKBS_SANDBOX=%s（Linux 只支持 bwrap）" % mode}


def reset_cache() -> None:
    """清掉探测缓存（测试 / 管理员现场改了 ACL 后重试用）。"""
    if os.name == "nt":
        _AC_STATUS.clear()
    _BWRAP_STATUS.clear()


def run_sandboxed(inner_cmd: list[str], ctx: SandboxContext, input_bytes: bytes,
                  timeout: float, limit_bytes: int) -> dict:
    """在 OS 沙箱里跑 inner_cmd（cwd = ctx.tmpdir）→ 与旧 code_runner._run_process_sync 同形 dict。

    沙箱不可用 → raise SandboxUnavailable（调用方不得回退裸跑）。
    """
    st = backend_status(ctx.python_exe)
    if not st.get("ready"):
        raise SandboxUnavailable(st.get("detail") or "OS 级隔离不可用")
    backend = st.get("backend")
    if backend == "appcontainer" and os.name == "nt":
        return _run_appcontainer(inner_cmd, ctx, input_bytes, timeout, limit_bytes)
    if backend == "bwrap":
        argv = _bwrap_argv(inner_cmd, ctx)
        return _run_popen(argv, input_bytes, timeout, limit_bytes)
    raise SandboxUnavailable("未知沙箱后端: %s" % backend)
