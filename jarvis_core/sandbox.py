"""Sandbox Python com isolamento real no SO: Windows Job Objects, Linux rlimit e Docker opcional."""

from __future__ import annotations

import ast
import ctypes
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

DEFAULT_MEMORY_MB = 256
DEFAULT_CPU_SECONDS = 12
DEFAULT_WALL_SECONDS = 15
DEFAULT_MAX_PROCS = 8
DEFAULT_MAX_FILE_MB = 16

_DOCKER_CHECK_CACHE: dict[str, Any] = {"checked_at": 0.0, "available": False, "image": "", "detail": ""}

_INPROCESS_GUARD_CODE = r"""
import builtins
import io
import os
import socket
import sys
import runpy

_ROOT = os.path.realpath(os.environ.get("JARVIS_SANDBOX_DIR", os.getcwd()))
_REAL_OPEN = builtins.open
_REAL_IO_OPEN = io.open
_ALLOW_RUNTIME_PREFIXES = (
    os.path.realpath(sys.prefix),
    os.path.realpath(sys.base_prefix),
    os.path.realpath(os.path.dirname(sys.executable)),
)

# 1) Bloqueio real de rede no nível de socket (camada extra ao SO)
class _NetworkDisabledError(PermissionError):
    pass

def _blocked_net(*args, **kwargs):
    raise _NetworkDisabledError("Acesso à rede bloqueado no sandbox do Jarvis.")

class _BlockedSocket:
    def __init__(self, *args, **kwargs):
        raise _NetworkDisabledError("Acesso à rede bloqueado no sandbox do Jarvis.")

socket.socket = _BlockedSocket
socket.create_connection = _blocked_net
socket.getaddrinfo = _blocked_net

# 2) Bloqueio de escrita fora do diretório isolado
def _is_inside(path_val, base):
    try:
        rp = os.path.realpath(str(path_val))
        return os.path.commonpath([rp, base]) == base
    except Exception:
        return False

def _assert_path(file, mode="r"):
    if isinstance(file, int):
        return
    if not isinstance(file, (str, bytes, os.PathLike)):
        return
    p_str = os.fsdecode(file)
    if _is_inside(p_str, _ROOT):
        return
    write_mode = any(ch in str(mode or "r") for ch in ("w", "a", "x", "+"))
    if not write_mode:
        for pref in _ALLOW_RUNTIME_PREFIXES:
            if _is_inside(p_str, pref):
                return
        if os.name == "posix" and p_str in ("/dev/null", "/dev/urandom"):
            return
    raise PermissionError(f"Acesso bloqueado fora do sandbox: {p_str}")

def _safe_open(file, mode="r", *args, **kwargs):
    _assert_path(file, mode)
    return _REAL_OPEN(file, mode, *args, **kwargs)

def _safe_io_open(file, mode="r", *args, **kwargs):
    _assert_path(file, mode)
    return _REAL_IO_OPEN(file, mode, *args, **kwargs)

builtins.open = _safe_open
io.open = _safe_io_open

# 3) Bloqueio de subprocessos externos arbitrários
import subprocess as _sp
def _blocked_proc(*args, **kwargs):
    raise PermissionError("Execução de subprocessos externos bloqueada no sandbox do Jarvis.")
_sp.Popen = _blocked_proc
_sp.run = _blocked_proc
_sp.call = _blocked_proc
os.system = _blocked_proc

# 4) Limite POSIX rlimit aplicado no próprio processo filho (quando Linux/Unix)
if os.name == "posix":
    try:
        import resource
        mem_mb = max(64, int(os.environ.get("JARVIS_SANDBOX_MEM_MB", "256")))
        cpu_s = max(2, int(os.environ.get("JARVIS_SANDBOX_CPU_S", "12")))
        fsize_mb = max(2, int(os.environ.get("JARVIS_SANDBOX_FSIZE_MB", "16")))
        mem_bytes = mem_mb * 1024 * 1024
        try:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s + 1))
        except Exception:
            pass
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
        except Exception:
            pass
        try:
            resource.setrlimit(resource.RLIMIT_FSIZE, (fsize_mb * 1024 * 1024, fsize_mb * 1024 * 1024))
        except Exception:
            pass
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        except Exception:
            pass
        try:
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except Exception:
            pass
    except Exception:
        pass

_target = os.path.realpath(sys.argv[1])
sys.argv = [_target, "--jarvis-sandbox-test"]
sys.path.insert(0, os.path.dirname(_target))
runpy.run_path(_target, run_name="__main__")
"""


def sanitize_filename(name: str) -> str:
    base = Path(str(name or "script.py")).name
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "_", base).strip("._") or "script.py"
    if not clean.lower().endswith(".py"):
        clean += ".py"
    return clean


def detect_docker_sandbox(force: bool = False) -> dict[str, Any]:
    """Detecta se o Docker está instalado, rodando e com imagem Python pronta."""
    now = time.monotonic()
    if not force and (now - float(_DOCKER_CHECK_CACHE["checked_at"])) < 120.0:
        return dict(_DOCKER_CHECK_CACHE)

    docker_bin = shutil.which("docker")
    result = {"checked_at": now, "available": False, "image": "", "detail": "Docker não encontrado."}
    if docker_bin:
        try:
            info = subprocess.run(
                [docker_bin, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=4,
            )
            if info.returncode == 0 and info.stdout.strip():
                imgs = subprocess.run(
                    [docker_bin, "images", "--format", "{{.Repository}}:{{.Tag}}"],
                    capture_output=True,
                    text=True,
                    timeout=4,
                )
                chosen = ""
                for line in (imgs.stdout or "").splitlines():
                    low = line.strip().lower()
                    if low.startswith("python:") or "/python:" in low:
                        chosen = line.strip()
                        break
                if chosen:
                    result = {
                        "checked_at": now,
                        "available": True,
                        "image": chosen,
                        "detail": f"Docker {info.stdout.strip()} ativo com imagem {chosen}.",
                    }
                else:
                    result = {
                        "checked_at": now,
                        "available": False,
                        "image": "",
                        "detail": f"Docker {info.stdout.strip()} ativo, mas sem imagem python:* local (usando isolamento nativo do SO).",
                    }
            else:
                result["detail"] = "Docker instalado, mas daemon não está em execução."
        except Exception as exc:
            result["detail"] = f"Docker indisponível ({exc})."

    _DOCKER_CHECK_CACHE.update(result)
    return dict(result)


def get_sandbox_capabilities() -> dict[str, Any]:
    docker_info = detect_docker_sandbox()
    if docker_info.get("available"):
        primary = "docker"
    elif sys.platform == "win32":
        primary = "windows_job_object"
    elif os.name == "posix":
        primary = "linux_rlimit"
    else:
        primary = "subprocess_guard"
    return {
        "primaryBackend": primary,
        "platform": sys.platform,
        "docker": docker_info,
        "supportsJobObjects": sys.platform == "win32",
        "supportsRlimit": os.name == "posix",
        "defaultLimits": {
            "memoryMb": DEFAULT_MEMORY_MB,
            "cpuSeconds": DEFAULT_CPU_SECONDS,
            "wallSeconds": DEFAULT_WALL_SECONDS,
            "maxProcesses": DEFAULT_MAX_PROCS,
            "network": "blocked",
        },
    }


def _create_windows_job_object(memory_mb: int, cpu_seconds: int, max_procs: int) -> tuple[Optional[int], str]:
    """Cria Windows Job Object via ctypes com limites reais de RAM, CPU, processos e Kill-on-Close."""
    if sys.platform != "win32":
        return None, "not_win32"
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        CreateJobObjectW = kernel32.CreateJobObjectW
        CreateJobObjectW.restype = ctypes.c_void_p
        SetInformationJobObject = kernel32.SetInformationJobObject
        SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        SetInformationJobObject.restype = ctypes.c_int

        job = CreateJobObjectW(None, None)
        if not job:
            return None, "CreateJobObjectW_failed"

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
        JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
        JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
        JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        JobObjectExtendedLimitInformation = 9

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | JOB_OBJECT_LIMIT_JOB_TIME
            | JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | JOB_OBJECT_LIMIT_JOB_MEMORY
            | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        # 100-nanosecond intervals
        info.BasicLimitInformation.PerJobUserTimeLimit = int(max(2, cpu_seconds)) * 10_000_000
        info.BasicLimitInformation.ActiveProcessLimit = max(1, int(max_procs))
        mem_bytes = max(64, int(memory_mb)) * 1024 * 1024
        info.ProcessMemoryLimit = mem_bytes
        info.JobMemoryLimit = mem_bytes

        ok = SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(job)
            return None, "SetInformationJobObject_failed"
        return int(job), "windows_job_object"
    except Exception as exc:
        return None, f"job_object_error:{exc}"


def _build_clean_env(run_dir: Path, memory_mb: int, cpu_seconds: int, max_file_mb: int) -> dict[str, str]:
    clean_env: dict[str, str] = {}
    for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "NUMBER_OF_PROCESSORS"):
        if key in os.environ:
            clean_env[key] = os.environ[key]
    clean_env["TEMP"] = str(run_dir)
    clean_env["TMP"] = str(run_dir)
    clean_env["TMPDIR"] = str(run_dir)
    clean_env["HOME"] = str(run_dir)
    clean_env["USERPROFILE"] = str(run_dir)
    clean_env["JARVIS_SANDBOX_DIR"] = str(run_dir)
    clean_env["JARVIS_SANDBOX_MEM_MB"] = str(memory_mb)
    clean_env["JARVIS_SANDBOX_CPU_S"] = str(cpu_seconds)
    clean_env["JARVIS_SANDBOX_FSIZE_MB"] = str(max_file_mb)
    clean_env["PYTHONIOENCODING"] = "utf-8"
    clean_env["PYTHONDONTWRITEBYTECODE"] = "1"
    clean_env["SDL_VIDEODRIVER"] = "dummy"
    clean_env["MPLBACKEND"] = "Agg"
    return clean_env


def _run_in_docker(
    run_dir: Path,
    safe_name: str,
    image: str,
    memory_mb: int,
    wall_seconds: int,
    max_procs: int,
) -> dict[str, Any]:
    cmd = [
        "docker",
        "run",
        "--rm",
        "--network=none",
        f"--memory={max(64, memory_mb)}m",
        "--memory-swap",
        f"{max(64, memory_mb)}m",
        "--cpus=0.5",
        f"--pids-limit={max(8, max_procs * 2)}",
        "--read-only",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m",
        "-v",
        f"{str(run_dir)}:/sandbox:ro",
        "-w",
        "/sandbox",
        image,
        "python3",
        "-E",
        "-B",
        f"/sandbox/{safe_name}",
        "--jarvis-sandbox-test",
    ]
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(3, wall_seconds),
    )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "").strip()[:4000],
        "stderr": (proc.stderr or "").strip()[:4000],
        "timed_out": False,
        "backend": "docker",
    }


def run_isolated_python(
    code: str,
    filename: str = "script.py",
    timeout_s: int = DEFAULT_WALL_SECONDS,
    sandbox_root: Optional[Path] = None,
    memory_mb: int = DEFAULT_MEMORY_MB,
    cpu_seconds: int = DEFAULT_CPU_SECONDS,
    max_procs: int = DEFAULT_MAX_PROCS,
    prefer_docker: bool = True,
) -> dict[str, Any]:
    """Executa código Python com isolamento real do SO (Docker > Job Objects / rlimit) e rede bloqueada."""
    safe_name = sanitize_filename(filename)

    try:
        ast.parse(code, filename=safe_name)
    except SyntaxError as exc:
        return {
            "ok": False,
            "returncode": 1,
            "stdout": "",
            "stderr": f"SyntaxError linha {exc.lineno}: {exc.msg}",
            "timed_out": False,
            "filename": safe_name,
            "run_dir": "",
            "script_path": "",
            "backend": "syntax_check",
            "limits": {"memoryMb": memory_mb, "cpuSeconds": cpu_seconds, "network": "blocked"},
        }

    base_dir = Path(sandbox_root) if sandbox_root else (Path(tempfile.gettempdir()) / "JarvisCodeSandbox")
    base_dir.mkdir(parents=True, exist_ok=True)
    run_dir = base_dir / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
    run_dir.mkdir(parents=True, exist_ok=True)

    script_path = run_dir / safe_name
    guard_path = run_dir / "_jarvis_sandbox_guard.py"
    script_path.write_text(code, encoding="utf-8")
    guard_path.write_text(_INPROCESS_GUARD_CODE, encoding="utf-8")

    limits_info = {
        "memoryMb": memory_mb,
        "cpuSeconds": cpu_seconds,
        "wallSeconds": timeout_s,
        "maxProcesses": max_procs,
        "network": "blocked",
    }

    # 1) Docker opcional quando ativo e com imagem Python local
    if prefer_docker:
        dk = detect_docker_sandbox()
        if dk.get("available") and dk.get("image"):
            try:
                res = _run_in_docker(run_dir, safe_name, str(dk["image"]), memory_mb, timeout_s, max_procs)
                res.update({
                    "filename": safe_name,
                    "run_dir": str(run_dir),
                    "script_path": str(script_path),
                    "limits": limits_info,
                })
                return res
            except subprocess.TimeoutExpired:
                return {
                    "ok": False,
                    "returncode": -1,
                    "stdout": "",
                    "stderr": f"TimeoutExpired no container Docker ({timeout_s}s).",
                    "timed_out": True,
                    "filename": safe_name,
                    "run_dir": str(run_dir),
                    "script_path": str(script_path),
                    "backend": "docker",
                    "limits": limits_info,
                }
            except Exception:
                pass

    # 2) Isolamento nativo do SO: Windows Job Objects ou Linux rlimit + rede/FS guard
    clean_env = _build_clean_env(run_dir, memory_mb, cpu_seconds, DEFAULT_MAX_FILE_MB)
    creationflags = 0x08000000 if sys.platform == "win32" else 0
    backend = "linux_rlimit" if os.name == "posix" else "subprocess_guard"
    job_handle: Optional[int] = None

    popen_kwargs: dict[str, Any] = {
        "cwd": str(run_dir),
        "env": clean_env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = creationflags
    elif os.name == "posix":
        popen_kwargs["start_new_session"] = True

    proc: Optional[subprocess.Popen[str]] = None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-E", "-B", str(guard_path), str(script_path)],
            **popen_kwargs,
        )
        if sys.platform == "win32":
            job_handle, job_status = _create_windows_job_object(memory_mb, cpu_seconds, max_procs)
            if job_handle is not None:
                try:
                    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                    AssignProcessToJobObject = kernel32.AssignProcessToJobObject
                    AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                    AssignProcessToJobObject.restype = ctypes.c_int
                    if AssignProcessToJobObject(ctypes.c_void_p(job_handle), ctypes.c_void_p(int(proc._handle))):  # type: ignore[attr-defined]
                        backend = "windows_job_object"
                except Exception:
                    pass
            else:
                backend = f"subprocess_guard({job_status})"

        stdout, stderr = proc.communicate(timeout=max(3, int(timeout_s)))
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": (stdout or "").strip()[:4000],
            "stderr": (stderr or "").strip()[:4000],
            "timed_out": False,
            "filename": safe_name,
            "run_dir": str(run_dir),
            "script_path": str(script_path),
            "backend": backend,
            "limits": limits_info,
        }
    except subprocess.TimeoutExpired:
        if proc is not None:
            try:
                if sys.platform == "win32" and job_handle is not None:
                    ctypes.WinDLL("kernel32", use_last_error=True).TerminateJobObject(ctypes.c_void_p(job_handle), 1)
                elif os.name == "posix":
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                else:
                    proc.kill()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                out_p, err_p = proc.communicate(timeout=2)
            except Exception:
                out_p, err_p = "", ""
        else:
            out_p, err_p = "", ""
        return {
            "ok": False,
            "returncode": -1,
            "stdout": (out_p or "").strip()[:4000],
            "stderr": ((err_p or "").strip() + f"\nTimeoutExpired: execução passou de {timeout_s}s.").strip()[:4000],
            "timed_out": True,
            "filename": safe_name,
            "run_dir": str(run_dir),
            "script_path": str(script_path),
            "backend": backend,
            "limits": limits_info,
        }
    except Exception as exc:
        return {
            "ok": False,
            "returncode": -1,
            "stdout": "",
            "stderr": f"Erro ao executar no sandbox: {exc}",
            "timed_out": False,
            "filename": safe_name,
            "run_dir": str(run_dir),
            "script_path": str(script_path),
            "backend": backend,
            "limits": limits_info,
        }
    finally:
        if sys.platform == "win32" and job_handle is not None:
            try:
                ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(ctypes.c_void_p(job_handle))
            except Exception:
                pass
