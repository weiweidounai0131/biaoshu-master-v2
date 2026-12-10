"""Local process registry, lock management, native file pickers, and browser helpers."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
from datetime import datetime
import platform
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from bid_confirm_ui.constants import *  # noqa: F401,F403


def page_presence_status(data_dir: Path) -> dict[str, Any]:
    path = data_dir / PAGE_PRESENCE
    try:
        presence = read_json(path) if path.exists() else {}
    except (OSError, ValueError, json.JSONDecodeError):
        presence = {}
    seen_age = _timestamp_age(presence.get("last_seen_at"))
    opened_age = _timestamp_age(presence.get("last_open_attempt_at"))
    return {
        "page_open": seen_age is not None and seen_age <= PAGE_HEARTBEAT_STALE_SECONDS,
        "last_seen_at": presence.get("last_seen_at"),
        "last_seen_age_seconds": seen_age,
        "page": presence.get("page"),
        "last_open_attempt_at": presence.get("last_open_attempt_at"),
        "last_open_attempt_age_seconds": opened_age,
    }


def record_page_presence(data_dir: Path, page: Any, instance_id: Any) -> dict[str, Any]:
    if page not in {"stage1", "stage2", "stage3", "stage4"}:
        raise ValueError("确认台页面标识无效")
    if not isinstance(instance_id, str) or not 8 <= len(instance_id) <= 100:
        raise ValueError("确认台页面实例标识无效")
    path = data_dir / PAGE_PRESENCE
    try:
        state = read_json(path) if path.exists() else {}
    except (OSError, ValueError, json.JSONDecodeError):
        state = {}
    state.update({"page": page, "instance_id": instance_id, "last_seen_at": utc_now()})
    atomic_write_json(path, state)
    return page_presence_status(data_dir)


def _choose_tkinter_folder() -> list[str]:
    """Open a portable folder picker when the platform has Tk available."""
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        selected = filedialog.askdirectory(title="选择交付物保存文件夹", parent=root)
    finally:
        root.destroy()
    return normalized_paths([selected]) if selected else []


def _choose_windows_folder() -> list[str]:
    """Use the Windows native FolderBrowserDialog before falling back to Tk.

    Some Windows Python distributions do not ship Tcl/Tk, and the previous
    implementation treated that as the only picker.  Windows PowerShell is
    part of the OS and can show the native folder dialog without requiring a
    Python GUI package.
    """
    executable = next(
        (candidate for name in ("powershell.exe", "pwsh.exe", "powershell", "pwsh")
         if (candidate := shutil.which(name))),
        None,
    )
    if not executable:
        raise RuntimeError("未找到 PowerShell 文件夹选择器")
    script = r"""
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = $utf8
[Console]::OutputEncoding = $utf8
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.Application]::EnableVisualStyles()
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = '选择交付物保存文件夹'
$dialog.ShowNewFolderButton = $false
try {
    if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine($dialog.SelectedPath)
    }
} finally {
    $dialog.Dispose()
}
"""
    result = subprocess.run(
        [
            executable,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "PowerShell 文件夹选择器执行失败"
        raise RuntimeError(detail)
    return normalized_paths(result.stdout.splitlines())


def choose_local_paths(kind: str) -> list[str]:
    if kind == "desktop":
        desktop = Path.home() / "Desktop"
        if not desktop.is_dir():
            raise ValueError("当前设备未找到桌面文件夹，请选择其他保存位置")
        return [str(desktop.resolve())]
    if platform.system() == "Windows":
        if kind not in {"folder", "output-folder"}:
            raise ValueError("当前设备请粘贴本机绝对路径添加资料")
        try:
            return _choose_windows_folder()
        except Exception:
            try:
                return _choose_tkinter_folder()
            except Exception as tkinter_error:
                raise ValueError("无法打开本机文件夹选择器，请直接粘贴绝对路径") from tkinter_error
    if sys.platform != "darwin":
        if kind not in {"folder", "output-folder"}:
            raise ValueError("当前设备请粘贴本机绝对路径添加资料")
        try:
            return _choose_tkinter_folder()
        except Exception as exc:
            raise ValueError("无法打开本机文件夹选择器，请直接粘贴绝对路径") from exc
    if kind == "files":
        script = '''
set chosenItems to choose file with prompt "选择要交给AI读取的标书资料" with multiple selections allowed
set outputPaths to {}
repeat with anItem in chosenItems
    set end of outputPaths to POSIX path of anItem
end repeat
set AppleScript's text item delimiters to linefeed
return outputPaths as text
'''
    elif kind in {"folder", "output-folder"}:
        script = '''
set chosenItem to choose folder with prompt "选择交付物保存文件夹"
return POSIX path of chosenItem
'''
    else:
        raise ValueError("kind must be files or folder")
    result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        if "User canceled" in result.stderr or "-128" in result.stderr:
            return []
        raise ValueError(result.stderr.strip() or "unable to open local path picker")
    return normalized_paths(result.stdout.splitlines())


def stop_delivery_service(project_dir: Path) -> dict[str, Any]:
    """Stop only the delivery-review service registered for this project.

    Upstream stage edits must invalidate the old Stage-4 production round
    immediately.  Request a graceful local shutdown first, then use the
    existing platform-specific process terminator if the detached service does
    not exit promptly.  A malformed or stale lock is treated as no live
    service; the active delivery directory can still be archived safely.
    """
    source = project_dir / DELIVERY_DIR_NAME
    lock_path = source / "lock.json"
    if not lock_path.exists():
        return {"stopped": False, "reason": "not-running"}
    try:
        lock = read_json(lock_path)
        pid = int(lock.get("pid", 0))
        port = int(lock.get("port", 0))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {"stopped": False, "reason": "invalid-lock"}
    alive_fn = process_alive
    for mod_name in ("server", "bid_confirm_ui.server"):
        mod = sys.modules.get(mod_name)
        cand = getattr(mod, "process_alive", None) if mod is not None else None
        if cand is not None and cand is not process_alive:
            alive_fn = cand
            break
    if pid <= 0 or pid == os.getpid() or not alive_fn(pid):
        return {"stopped": False, "reason": "stale-lock", "pid": pid}

    shutdown_requested = False
    if 1 <= port <= 65535:
        request = urllib.request.Request(
            f"http://{HOST}:{port}/api/shutdown",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                response.read()
            shutdown_requested = True
        except (OSError, urllib.error.URLError):
            pass

    for _ in range(30):
        if not alive_fn(pid):
            return {"stopped": True, "pid": pid, "shutdown_requested": shutdown_requested}
        time.sleep(0.1)
    terminated = _terminate_process(pid)
    if not terminated and not alive_fn(pid):
        return {"stopped": True, "pid": pid, "shutdown_requested": shutdown_requested}
    if not terminated or alive_fn(pid):
        raise OSError(f"无法停止当前项目的生产与审校服务（PID {pid}），已停止归档以避免旧任务继续写入")
    return {"stopped": True, "pid": pid, "shutdown_requested": shutdown_requested, "forced": True}


def process_alive(pid: int) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if platform.system() == "Windows":
        # os.kill(pid, 0) raises WinError 87 on Windows even for a live PID.
        # Query the process handle instead of treating that platform-specific
        # error as proof that the agent wait has died.
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            kernel32.GetExitCodeProcess.restype = ctypes.c_int
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
            if not handle:
                return False
            code = ctypes.c_uint32(0)
            ok = bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code)))
            kernel32.CloseHandle(handle)
            return ok and code.value == STILL_ACTIVE
        except (AttributeError, OSError, ValueError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ProcessLookupError):
        return False


def _read_process_registry(project_dir: Path) -> list[dict[str, Any]]:
    path = project_dir / PROCESS_REGISTRY
    if not path.exists():
        return []
    try:
        data = read_json(path)
        records = data.get("processes", [])
        return records if isinstance(records, list) else []
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return []


def _write_process_registry(project_dir: Path, records: list[dict[str, Any]]) -> None:
    atomic_write_json(project_dir / PROCESS_REGISTRY, {"schema_version": 1, "processes": records})


def _terminate_process(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid() or not process_alive(pid):
        return False
    try:
        if platform.system() == "Windows":
            result = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10, check=False)
            return result.returncode == 0 or not process_alive(pid)
        os.kill(pid, signal.SIGTERM)
        for _ in range(20):
            if not process_alive(pid):
                return True
            time.sleep(0.1)
        os.kill(pid, signal.SIGKILL)
        return not process_alive(pid)
    except (OSError, subprocess.SubprocessError):
        return False


def cleanup_stale_processes(project_dir: Path, max_age_seconds: int = PROCESS_MAX_AGE_SECONDS) -> list[int]:
    """Terminate only server PIDs previously registered for this project."""
    now = datetime.now().astimezone()
    kept: list[dict[str, Any]] = []
    killed: list[int] = []
    for record in _read_process_registry(project_dir):
        try:
            pid = int(record.get("pid", 0))
            started = datetime.fromisoformat(str(record.get("started_at", "")))
            age = (now - started).total_seconds()
        except (TypeError, ValueError):
            continue
        if not process_alive(pid):
            continue
        if age >= max_age_seconds and _terminate_process(pid):
            killed.append(pid)
            continue
        kept.append(record)
    _write_process_registry(project_dir, kept)
    return killed


def register_process(project_dir: Path, pid: int) -> None:
    cleanup_stale_processes(project_dir)
    records = []
    for record in _read_process_registry(project_dir):
        try:
            if int(record.get("pid", 0)) != pid:
                records.append(record)
        except (TypeError, ValueError):
            continue
    records.append({"pid": pid, "project": str(project_dir), "started_at": utc_now()})
    _write_process_registry(project_dir, records)


def unregister_process(project_dir: Path, pid: int) -> None:
    records = []
    for record in _read_process_registry(project_dir):
        try:
            if int(record.get("pid", 0)) != pid:
                records.append(record)
        except (TypeError, ValueError):
            continue
    _write_process_registry(project_dir, records)


def load_lock(project_dir: Path) -> dict[str, Any] | None:
    lock_path = project_dir / LOCK_NAME
    if not lock_path.exists():
        return None
    try:
        lock = read_json(lock_path)
        pid = int(lock.get("pid", 0))
    except (ValueError, TypeError, json.JSONDecodeError, OSError):
        lock_path.unlink(missing_ok=True)
        return None
    age = _timestamp_age(lock.get("started_at"))
    if age is None:
        try:
            age = max(0, int(time.time() - lock_path.stat().st_mtime))
        except OSError:
            age = None
    if age is not None and age >= PROCESS_MAX_AGE_SECONDS:
        _terminate_process(pid)
        unregister_process(project_dir, pid)
        lock_path.unlink(missing_ok=True)
        return None
    if not process_alive(pid):
        unregister_process(project_dir, pid)
        lock_path.unlink(missing_ok=True)
        return None
    return lock


def find_port(start: int) -> int:
    for port in range(start, start + 100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((HOST, port))
            except OSError:
                continue
            return port
    raise RuntimeError("No free local port found")


def health(port: int, timeout: float = 1.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/health", timeout=timeout) as response:
            return json.load(response)
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        return None


def open_local_browser(url: str) -> tuple[bool, str]:
    """Open the local confirmation page through the native desktop mechanism."""
    system = platform.system()
    try:
        if system == "Windows":
            os.startfile(url)  # type: ignore[attr-defined]
            return True, "windows-startfile"
        if system == "Darwin":
            result = subprocess.run(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
            if result.returncode == 0:
                return True, "macos-open"
            return False, f"macos-open-exit-{result.returncode}"
    except (OSError, subprocess.SubprocessError) as exc:
        native_error = str(exc)
    else:
        native_error = ""
    try:
        opened = bool(webbrowser.open(url, new=0, autoraise=True))
        return opened, "webbrowser" if opened else "webbrowser-returned-false"
    except OSError as exc:
        detail = native_error or str(exc)
        return False, f"browser-error:{detail}"


def mark_page_open_attempt(data_dir: Path, url: str, opened: bool, method: str) -> None:
    path = data_dir / PAGE_PRESENCE
    try:
        state = read_json(path) if path.exists() else {}
    except (OSError, ValueError, json.JSONDecodeError):
        state = {}
    state.update({"last_open_attempt_at": utc_now(), "last_open_url": url, "last_opened": opened, "last_open_method": method})
    atomic_write_json(path, state)


def ensure_confirmation_page(project_dir: Path, stage: str) -> dict[str, Any]:
    """Best-effort restore of a stale local confirmation page before waiting.

    A live heartbeat is the only cross-platform proof available to a local
    server. The cooldown avoids opening repeated tabs while Chrome restores or
    throttles a background page.
    """
    data_dir = project_dir / DATA_DIR_NAME
    status = page_presence_status(data_dir)
    if status["page_open"]:
        return {"action": "already_open", **status}
    attempt_age = status["last_open_attempt_age_seconds"]
    if attempt_age is not None and attempt_age < PAGE_REOPEN_COOLDOWN_SECONDS:
        return {"action": "cooldown", **status}
    lock = load_lock(project_dir)
    if not lock:
        return {"action": "service_unavailable", **status}
    port = int(lock["port"])
    healthy = health(port)
    if not healthy or healthy.get("service") != "biaoshu-master-confirm-ui":
        return {"action": "service_unavailable", **status}
    url = f"http://{HOST}:{port}/"
    opened, method = open_local_browser(url)
    mark_page_open_attempt(data_dir, url, opened, method)
    log_callback_event(data_dir, "confirmation_page_restore_attempt", stage, f"opened={opened}; method={method}")
    print(f"{url} [page_restore={'opened' if opened else 'failed'} method={method} page_heartbeat=pending]", flush=True)
    return {"action": "opened" if opened else "open_failed", **page_presence_status(data_dir)}

__all__ = [
    "SCRIPTS_ROOT",
    "page_presence_status",
    "record_page_presence",
    "_choose_tkinter_folder",
    "_choose_windows_folder",
    "choose_local_paths",
    "stop_delivery_service",
    "process_alive",
    "_read_process_registry",
    "_write_process_registry",
    "_terminate_process",
    "cleanup_stale_processes",
    "register_process",
    "unregister_process",
    "load_lock",
    "find_port",
    "health",
    "open_local_browser",
    "mark_page_open_attempt",
    "ensure_confirmation_page",
]
