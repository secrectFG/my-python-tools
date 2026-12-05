"""定时关机助手：每天定时关机/休眠 + 长时间空闲自动休眠（可跳过全屏游戏与虚拟机）。"""

import argparse
import ctypes
import datetime as dt
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.parse
import urllib.request
from ctypes import wintypes
from pathlib import Path
from tkinter import messagebox, ttk

APP_NAME = "AutoShutdownTool"
APP_DISPLAY_NAME = "定时关机助手"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
SINGLE_INSTANCE_MUTEX = r"Local\AutoShutdownTool.SingleInstance"
ERROR_ALREADY_EXISTS = 183
SW_SHOW = 5
CONFIG_DIR = Path(os.getenv("APPDATA", str(Path.home()))) / APP_NAME
CONFIG_FILE = CONFIG_DIR / "config.json"
LOG_FILE = CONFIG_DIR / "app.log"
HIBERNATE_GRACE_SECONDS = 60
RESUME_GAP_SECONDS = 10
MISSED_SCHEDULE_GRACE_SECONDS = 120

# 空闲休眠相关
IDLE_RESET_SECONDS = 5.0          # 键鼠空闲小于该值视为“人在用”
RESUME_IDLE_GAP_SECONDS = 60      # 两次 tick 间隔超过该值视为刚从睡眠/休眠唤醒
BLOCK_CHECK_INTERVAL = 3.0        # 全屏/进程检查缓存时间，避免每秒抓进程快照
DEFAULT_BLOCK_PROCESSES = "vmware-vmx.exe, vmware.exe, vmplayer.exe"

ACTION_LABELS = {
    "shutdown": "关机",
    "hibernate": "休眠",
}
ACTION_VALUES = {label: key for key, label in ACTION_LABELS.items()}

NOTIFY_PROVIDERS = {
    "feishu": "飞书群机器人",
    "wecom": "企业微信群机器人",
    "dingtalk": "钉钉群机器人",
    "serverchan": "Server酱（微信）",
    "pushplus": "PushPlus（微信）",
    "custom": "自定义 Webhook（JSON）",
}
NOTIFY_LABELS = {label: key for key, label in NOTIFY_PROVIDERS.items()}

NOTIFY_HINTS = {
    "feishu": "飞书群 → 设置 → 群机器人 → 添加“自定义机器人”，粘 Webhook 地址",
    "wecom": "企业微信群 → 群机器人 → 添加机器人，粘 Webhook 地址",
    "dingtalk": "钉钉群 → 群设置 → 智能群助手 → 自定义机器人，粘 Webhook 地址",
    "serverchan": "sct.ftqq.com 绑定微信后，粘 SendKey（形如 SCT123xxx）",
    "pushplus": "pushplus.plus 微信扫码登录后，粘 token",
    "custom": "任意接收 JSON POST 的地址，请求体为 {\"title\":..., \"text\":...}",
}

DEFAULT_CONFIG = {
    "enabled": True,
    "shutdown_time": "23:30",
    "action": "shutdown",
    "autostart": False,
    "minimize_to_tray": True,
    "idle_enabled": True,
    "idle_minutes": 30,
    "idle_countdown_minutes": 5,
    "idle_block_fullscreen": True,
    "idle_block_processes": DEFAULT_BLOCK_PROCESSES,
    "notify_enabled": False,
    "notify_provider": "feishu",
    "notify_target": "",
}


# ---------------------------------------------------------------- 基础工具


def resource_path(relative_path: str) -> Path:
    base_path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base_path / relative_path


def log(message: str) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1_000_000:
            LOG_FILE.unlink()
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
    except OSError:
        pass


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


def _as_int(value, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(high, max(low, number))


def load_config() -> dict:
    if not CONFIG_FILE.exists():
        return DEFAULT_CONFIG.copy()

    try:
        with CONFIG_FILE.open("r", encoding="utf-8") as f:
            loaded = json.load(f)
    except (OSError, json.JSONDecodeError):
        return DEFAULT_CONFIG.copy()

    config = DEFAULT_CONFIG.copy()
    if isinstance(loaded, dict):
        config.update({k: loaded[k] for k in config.keys() & loaded.keys()})

    if not valid_time(str(config["shutdown_time"])):
        config["shutdown_time"] = DEFAULT_CONFIG["shutdown_time"]
    if config["action"] not in ACTION_LABELS:
        config["action"] = DEFAULT_CONFIG["action"]

    for key in ("enabled", "autostart", "minimize_to_tray", "idle_enabled",
                "idle_block_fullscreen", "notify_enabled"):
        config[key] = _as_bool(config[key], DEFAULT_CONFIG[key])

    config["idle_minutes"] = _as_int(config["idle_minutes"], 30, 1, 600)
    config["idle_countdown_minutes"] = _as_int(
        config["idle_countdown_minutes"], 5, 1, 60
    )
    if config["notify_provider"] not in NOTIFY_PROVIDERS:
        config["notify_provider"] = DEFAULT_CONFIG["notify_provider"]
    config["notify_target"] = str(config["notify_target"] or "")
    if not isinstance(config["idle_block_processes"], str):
        config["idle_block_processes"] = DEFAULT_BLOCK_PROCESSES
    return config


def save_config(config: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with CONFIG_FILE.open("w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def valid_time(value: str) -> bool:
    try:
        dt.datetime.strptime(value, "%H:%M")
        return True
    except ValueError:
        return False


def action_label(action: str) -> str:
    return ACTION_LABELS.get(action, ACTION_LABELS["shutdown"])


def get_launch_command() -> str:
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        return f'"{exe}" --minimized'

    script = Path(__file__).resolve()
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else Path(sys.executable)
    return f'"{launcher}" "{script}" --minimized'


def set_autostart(enabled: bool) -> None:
    try:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, get_launch_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
    except OSError as exc:
        raise RuntimeError(f"设置开机自启动失败：{exc}") from exc


def is_autostart_enabled() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def run_shutdown() -> None:
    subprocess.Popen(
        [
            "shutdown.exe",
            "/s",
            "/t",
            "60",
            "/c",
            "定时关机助手将在 60 秒后关闭电脑。如需取消，请打开助手点击“取消本次计划”。",
        ],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def run_hibernate() -> subprocess.CompletedProcess:
    return subprocess.run(
        ["shutdown.exe", "/h"],
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )


def abort_shutdown() -> subprocess.CompletedProcess:
    return subprocess.run(
        ["shutdown.exe", "/a"],
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )


# ------------------------------------------------------- Windows 空闲/占用检测

try:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
except OSError:  # 非 Windows 平台仅用于导入测试
    user32 = kernel32 = shell32 = None


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


QUNS_BUSY = 2
QUNS_RUNNING_D3D_FULL_SCREEN = 3
QUNS_PRESENTATION_MODE = 4
TH32CS_SNAPPROCESS = 0x00000002
MONITOR_DEFAULTTONEAREST = 2
GWL_STYLE = -16
WS_CAPTION = 0x00C00000
DESKTOP_CLASSES = {"progman", "workerw", "shell_traywnd", "tasklistwnd"}


if kernel32 is not None:
    try:
        kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.Process32FirstW.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)
        ]
        kernel32.Process32NextW.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)
        ]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR
        ]
        user32.FindWindowW.restype = wintypes.HWND
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
    except AttributeError:
        pass


# ---------------------------------------------------------------- 单实例运行

_instance_mutex = None


def acquire_single_instance() -> bool:
    """用命名互斥体保证同一时间只有一个实例。首次启动返回 True。

    互斥体句柄保存在模块级变量里，进程退出时由系统自动释放，
    因此程序崩溃也不会残留“锁”，不会导致下次无法启动。
    """
    global _instance_mutex

    if kernel32 is None:  # 非 Windows 平台不做限制
        return True

    try:
        handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
        last_error = ctypes.get_last_error()
    except (AttributeError, OSError):
        return True

    if not handle:  # 创建失败时不阻塞启动
        return True

    if last_error == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False

    _instance_mutex = handle
    return True


def activate_existing_instance() -> bool:
    """把已在运行的实例窗口调到前台；若它藏在托盘里则先显示出来。"""
    if user32 is None:
        return False

    try:
        hwnd = user32.FindWindowW(None, APP_DISPLAY_NAME)
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, SW_SHOW)
        user32.SetForegroundWindow(hwnd)
        return True
    except (AttributeError, OSError):
        return False


def get_idle_seconds() -> float:
    """返回最近的键盘/鼠标空闲秒数。"""
    if user32 is None or kernel32 is None:
        return 0.0

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    tick = kernel32.GetTickCount64()
    elapsed = (tick - info.dwTime) & 0xFFFFFFFF
    return max(0.0, elapsed / 1000.0)


def shell_notification_state() -> int:
    if shell32 is None:
        return 0
    state = ctypes.c_int(0)
    try:
        shell32.SHQueryUserNotificationState(ctypes.byref(state))
    except AttributeError:
        return 0
    return state.value


def foreground_is_fullscreen() -> bool:
    """前台窗口是否铺满其所在显示器且无标题栏（排除桌面/任务栏）。"""
    if user32 is None:
        return False

    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    if user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
        return False
    if user32.GetWindowTextLengthW(hwnd) == 0:
        return False

    class_name = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, class_name, 256)
    if class_name.value.lower() in DESKTOP_CLASSES:
        return False

    rect = RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False

    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return False
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return False

    mon = info.rcMonitor
    if rect.right - rect.left <= 0 or rect.bottom - rect.top <= 0:
        return False
    if mon.right - mon.left <= 0 or mon.bottom - mon.top <= 0:
        return False

    covers_monitor = (
        rect.left <= mon.left + 2
        and rect.top <= mon.top + 2
        and rect.right >= mon.right - 2
        and rect.bottom >= mon.bottom - 2
    )
    if not covers_monitor:
        return False

    style = user32.GetWindowLongW(hwnd, GWL_STYLE)
    return not (style & WS_CAPTION)


def detect_fullscreen_reason() -> str:
    """返回占用全屏的原因，None 表示前台不是全屏独占场景。"""
    state = shell_notification_state()
    if state == QUNS_RUNNING_D3D_FULL_SCREEN:
        return "有全屏独占（Direct3D）程序在运行，疑似游戏"
    if state in (QUNS_BUSY, QUNS_PRESENTATION_MODE):
        return "有全屏应用或演示模式在运行"
    if foreground_is_fullscreen():
        return "前台窗口是全屏程序"
    return None


def running_process_names() -> set:
    """当前运行进程的小写文件名集合。"""
    if kernel32 is None:
        return set()

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return set()

    names = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                names.add(entry.szExeFile.lower())
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)
    return names


def parse_block_processes(raw: str) -> list:
    names = []
    for part in re.split(r"[,，;；\s]+", raw or ""):
        part = part.strip().lower()
        if not part:
            continue
        if not part.endswith(".exe"):
            part += ".exe"
        names.append(part)
    return names


def detect_block_reason(block_fullscreen: bool, blocked_processes: list) -> str:
    """返回需要跳过休眠的原因，None 表示可以休眠。"""
    if blocked_processes:
        running = running_process_names()
        hits = [name for name in blocked_processes if name in running]
        if hits:
            return f"检测到进程 {', '.join(sorted(hits))} 正在运行"
    if block_fullscreen:
        return detect_fullscreen_reason()
    return None


# ------------------------------------------------------------------ 手机通知


def _http_post(url: str, data: bytes, headers: dict) -> tuple:
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    context = ssl.create_default_context()
    with urllib.request.urlopen(request, timeout=10, context=context) as response:
        return response.status, response.read().decode("utf-8", "replace")


def _loads(text: str):
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def send_notification(provider: str, target: str, title: str, body: str) -> tuple:
    """向手机推送一条消息，返回 (是否成功, 说明)。零第三方依赖。"""
    target = (target or "").strip()
    if not target:
        return False, "未填写通知地址或密钥"

    text = f"{title}\n{body}"
    json_headers = {"Content-Type": "application/json; charset=utf-8"}
    form_headers = {
        "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"
    }

    try:
        if provider == "feishu":
            payload = {"msg_type": "text", "content": {"text": text}}
            status, resp = _http_post(
                target, json.dumps(payload, ensure_ascii=False).encode("utf-8"), json_headers
            )
            data = _loads(resp) or {}
            code = data.get("code", data.get("StatusCode", 0))
            ok = status == 200 and code in (0, "0")
            return ok, f"HTTP {status} {str(data.get('msg', resp))[:120]}"

        if provider in ("wecom", "dingtalk"):
            payload = {"msgtype": "text", "text": {"content": text}}
            status, resp = _http_post(
                target, json.dumps(payload, ensure_ascii=False).encode("utf-8"), json_headers
            )
            data = _loads(resp) or {}
            ok = status == 200 and data.get("errcode", 0) in (0, "0")
            return ok, f"HTTP {status} {str(data.get('errmsg', resp))[:120]}"

        if provider == "custom":
            payload = {"title": title, "text": text}
            status, resp = _http_post(
                target, json.dumps(payload, ensure_ascii=False).encode("utf-8"), json_headers
            )
            return status == 200, f"HTTP {status} {resp[:120]}"

        if provider == "serverchan":
            url = f"https://sctapi.ftqq.com/{target}.send"
            data = urllib.parse.urlencode({"title": title, "desp": body}).encode("utf-8")
            status, resp = _http_post(url, data, form_headers)
            payload = _loads(resp) or {}
            ok = status == 200 and payload.get("code", 0) in (0, "0")
            return ok, f"HTTP {status} {str(payload.get('message', resp))[:120]}"

        if provider == "pushplus":
            url = "https://www.pushplus.plus/send"
            payload = {
                "token": target,
                "title": title,
                "content": body,
                "template": "txt",
            }
            status, resp = _http_post(
                url, json.dumps(payload, ensure_ascii=False).encode("utf-8"), json_headers
            )
            data = _loads(resp) or {}
            ok = status == 200 and data.get("code") in (200, "200", 0, "0")
            return ok, f"HTTP {status} {str(data.get('msg', resp))[:120]}"

        return False, f"未知的通知渠道：{provider}"
    except Exception as exc:  # 网络异常不应影响休眠逻辑
        return False, f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------- 主界面


class AutoShutdownApp:
    def __init__(self, minimized: bool = False) -> None:
        self.root = tk.Tk()
        self.root.title(APP_DISPLAY_NAME)
        self.root.geometry("500x580")
        self.root.minsize(480, 560)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.config = load_config()
        self.config["autostart"] = is_autostart_enabled()
        save_config(self.config)

        self.tray_icon = None
        self.tray_available = False
        self.next_action_at = self.compute_next_action_time()
        self.action_started = False
        self.pending_hibernate_after_id = None
        self.last_tick_at = dt.datetime.now()

        # 空闲休眠状态
        self.idle_seconds = 0.0
        self.idle_armed = True
        self.countdown_active = False
        self.countdown_deadline = None
        self.countdown_window = None
        self.hibernate_pending = False
        self.countdown_text_var = tk.StringVar(value="05:00")
        self.countdown_hint_var = tk.StringVar(value="")
        self.countdown_bar = None
        self.idle_block_reason = None
        self.last_idle_note = None
        self._block_checked_at = 0.0
        self._block_cache = None

        self.enabled_var = tk.BooleanVar(value=self.config["enabled"])
        self.autostart_var = tk.BooleanVar(value=self.config["autostart"])
        self.tray_var = tk.BooleanVar(value=self.config["minimize_to_tray"])
        self.action_var = tk.StringVar(value=action_label(self.config["action"]))
        hour, minute = self.config["shutdown_time"].split(":")
        self.hour_var = tk.StringVar(value=hour)
        self.minute_var = tk.StringVar(value=minute)

        self.idle_enabled_var = tk.BooleanVar(value=self.config["idle_enabled"])
        self.idle_minutes_var = tk.StringVar(value=str(self.config["idle_minutes"]))
        self.idle_countdown_var = tk.StringVar(
            value=str(self.config["idle_countdown_minutes"])
        )
        self.block_fullscreen_var = tk.BooleanVar(
            value=self.config["idle_block_fullscreen"]
        )
        self.block_processes_var = tk.StringVar(
            value=self.config["idle_block_processes"]
        )
        self.notify_enabled_var = tk.BooleanVar(value=self.config["notify_enabled"])
        self.notify_provider_var = tk.StringVar(
            value=NOTIFY_PROVIDERS.get(
                self.config["notify_provider"], NOTIFY_PROVIDERS["feishu"]
            )
        )
        self.notify_target_var = tk.StringVar(value=self.config["notify_target"])
        self.notify_hint_var = tk.StringVar(
            value=NOTIFY_HINTS.get(self.config["notify_provider"], "")
        )

        self.status_var = tk.StringVar()
        self.detail_var = tk.StringVar()
        self.idle_state_var = tk.StringVar()
        self.idle_reason_var = tk.StringVar()

        self.build_ui()
        self.update_status()
        self.update_idle_status()
        self.root.after(1000, self.tick)
        log("程序启动")

        if minimized:
            self.root.after(300, self.hide_to_tray)

    # ------------------------------------------------------------------ 界面

    def build_ui(self) -> None:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")

        outer = ttk.Frame(self.root, padding=14)
        outer.pack(fill=tk.BOTH, expand=True)

        title = ttk.Label(
            outer, text=APP_DISPLAY_NAME, font=("Microsoft YaHei UI", 15, "bold")
        )
        title.pack(anchor=tk.W)

        notebook = ttk.Notebook(outer)
        notebook.pack(fill=tk.BOTH, expand=True, pady=(10, 8))
        self.notebook = notebook

        schedule_tab = ttk.Frame(notebook, padding=14)
        idle_tab = ttk.Frame(notebook, padding=14)
        notebook.add(schedule_tab, text="  定时任务  ")
        notebook.add(idle_tab, text="  空闲休眠  ")

        self.build_schedule_tab(schedule_tab)
        self.build_idle_tab(idle_tab)

        status = ttk.Label(
            outer,
            textvariable=self.status_var,
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        status.pack(anchor=tk.W, pady=(2, 2))
        ttk.Label(outer, textvariable=self.detail_var, foreground="#555555").pack(
            anchor=tk.W
        )

        # 按实际内容需求自适应窗口尺寸，避免底部状态被裁切
        self.root.update_idletasks()
        width = max(520, self.root.winfo_reqwidth() + 8)
        height = max(620, self.root.winfo_reqheight() + 8)
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(480, 560)

    def build_schedule_tab(self, frame) -> None:
        subtitle = ttk.Label(
            frame, text="每天到点自动执行 Windows 关机或休眠，可随时取消本次计划。"
        )
        subtitle.pack(anchor=tk.W, pady=(0, 14))

        time_row = ttk.Frame(frame)
        time_row.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(time_row, text="每天执行时间").pack(side=tk.LEFT)
        ttk.Spinbox(
            time_row,
            from_=0,
            to=23,
            width=4,
            textvariable=self.hour_var,
            format="%02.0f",
            wrap=True,
        ).pack(side=tk.LEFT, padx=(16, 4))
        ttk.Label(time_row, text=":").pack(side=tk.LEFT)
        ttk.Spinbox(
            time_row,
            from_=0,
            to=59,
            width=4,
            textvariable=self.minute_var,
            format="%02.0f",
            wrap=True,
        ).pack(side=tk.LEFT, padx=(4, 0))

        action_row = ttk.Frame(frame)
        action_row.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(action_row, text="执行动作").pack(side=tk.LEFT)
        ttk.Combobox(
            action_row,
            values=list(ACTION_VALUES.keys()),
            width=8,
            state="readonly",
            textvariable=self.action_var,
        ).pack(side=tk.LEFT, padx=(28, 0))

        ttk.Checkbutton(frame, text="启用每天自动执行", variable=self.enabled_var).pack(
            anchor=tk.W, pady=3
        )
        ttk.Checkbutton(frame, text="开机自动启动", variable=self.autostart_var).pack(
            anchor=tk.W, pady=3
        )
        ttk.Checkbutton(frame, text="关闭窗口时隐藏到托盘", variable=self.tray_var).pack(
            anchor=tk.W, pady=3
        )

        buttons = ttk.Frame(frame)
        buttons.pack(fill=tk.X, pady=(16, 0))
        ttk.Button(buttons, text="保存设置", command=self.save_from_ui).pack(side=tk.LEFT)
        ttk.Button(buttons, text="隐藏到托盘", command=self.hide_to_tray).pack(
            side=tk.LEFT, padx=8
        )
        ttk.Button(buttons, text="取消本次计划", command=self.cancel_current_action).pack(
            side=tk.LEFT
        )

    def build_idle_tab(self, frame) -> None:
        ttk.Label(
            frame,
            text="长时间没有键鼠操作时自动休眠，休眠前先弹出倒计时提示。",
            wraplength=420,
        ).pack(anchor=tk.W, pady=(0, 12))

        idle_row = ttk.Frame(frame)
        idle_row.pack(fill=tk.X)
        ttk.Checkbutton(
            idle_row, text="启用空闲检测：", variable=self.idle_enabled_var
        ).pack(side=tk.LEFT)
        ttk.Spinbox(
            idle_row,
            from_=1,
            to=600,
            width=5,
            textvariable=self.idle_minutes_var,
        ).pack(side=tk.LEFT, padx=(2, 4))
        ttk.Label(idle_row, text="分钟无操作后休眠").pack(side=tk.LEFT)

        countdown_row = ttk.Frame(frame)
        countdown_row.pack(fill=tk.X, pady=(8, 10))
        ttk.Label(countdown_row, text="休眠前提示倒计时：").pack(side=tk.LEFT)
        ttk.Spinbox(
            countdown_row,
            from_=1,
            to=60,
            width=5,
            textvariable=self.idle_countdown_var,
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Label(countdown_row, text="分钟").pack(side=tk.LEFT)

        ttk.Separator(frame, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        ttk.Label(frame, text="不休眠的情况（优先级最高）").pack(anchor=tk.W)
        ttk.Checkbutton(
            frame,
            text="检测到全屏程序（游戏 / 全屏视频 / 演示）时不休眠",
            variable=self.block_fullscreen_var,
        ).pack(anchor=tk.W, pady=(4, 6))

        proc_row = ttk.Frame(frame)
        proc_row.pack(fill=tk.X)
        ttk.Label(proc_row, text="跳过这些进程：").pack(side=tk.LEFT)
        ttk.Entry(proc_row, textvariable=self.block_processes_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0)
        )
        ttk.Label(
            frame,
            text="逗号分隔，默认包含 VMware（vmware-vmx.exe 等），可自行增加播放器、渲染程序。",
            foreground="#555555",
            wraplength=420,
        ).pack(anchor=tk.W, pady=(3, 0))

        ttk.Separator(frame, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=10)

        ttk.Checkbutton(
            frame, text="休眠前后往手机发通知", variable=self.notify_enabled_var
        ).pack(anchor=tk.W)

        notify_row = ttk.Frame(frame)
        notify_row.pack(fill=tk.X, pady=(6, 4))
        ttk.Label(notify_row, text="渠道").pack(side=tk.LEFT)
        provider_box = ttk.Combobox(
            notify_row,
            values=list(NOTIFY_LABELS.keys()),
            width=16,
            state="readonly",
            textvariable=self.notify_provider_var,
        )
        provider_box.pack(side=tk.LEFT, padx=(6, 0))
        provider_box.bind("<<ComboboxSelected>>", self.on_provider_changed)

        target_row = ttk.Frame(frame)
        target_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(target_row, text="地址").pack(side=tk.LEFT)
        ttk.Entry(target_row, textvariable=self.notify_target_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6)
        )
        ttk.Button(
            target_row, text="发送测试", width=8, command=self.test_notification
        ).pack(side=tk.LEFT)

        ttk.Label(
            frame,
            textvariable=self.notify_hint_var,
            foreground="#555555",
            wraplength=420,
        ).pack(anchor=tk.W, pady=(0, 4))

        ttk.Button(frame, text="保存空闲设置", command=self.save_idle_from_ui).pack(
            anchor=tk.W, pady=(10, 8)
        )

        ttk.Separator(frame, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 8))
        ttk.Label(
            frame,
            textvariable=self.idle_state_var,
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            frame, textvariable=self.idle_reason_var, foreground="#B45309"
        ).pack(anchor=tk.W)

    def on_provider_changed(self, _event=None) -> None:
        key = NOTIFY_LABELS.get(self.notify_provider_var.get(), "feishu")
        self.notify_hint_var.set(NOTIFY_HINTS.get(key, ""))

    # -------------------------------------------------------------- 定时任务

    def compute_next_action_time(self):
        if not self.config["enabled"]:
            return None

        hour, minute = map(int, self.config["shutdown_time"].split(":"))
        now = dt.datetime.now()
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= now:
            target += dt.timedelta(days=1)
        return target

    def save_from_ui(self) -> None:
        try:
            hour = int(self.hour_var.get())
            minute = int(self.minute_var.get())
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError
        except ValueError:
            messagebox.showerror("时间无效", "请输入 00:00 到 23:59 之间的时间。")
            return

        self.config.update(
            {
                "enabled": self.enabled_var.get(),
                "shutdown_time": f"{hour:02d}:{minute:02d}",
                "action": ACTION_VALUES.get(self.action_var.get(), "shutdown"),
                "autostart": self.autostart_var.get(),
                "minimize_to_tray": self.tray_var.get(),
            }
        )

        try:
            set_autostart(self.config["autostart"])
        except RuntimeError as exc:
            messagebox.showerror("保存失败", str(exc))
            self.config["autostart"] = is_autostart_enabled()
            self.autostart_var.set(self.config["autostart"])
            return

        save_config(self.config)
        self.cancel_pending_hibernate()
        self.next_action_at = self.compute_next_action_time()
        self.action_started = False
        self.update_status("设置已保存。")
        log("定时设置已保存")

    def save_idle_from_ui(self) -> None:
        try:
            idle_minutes = int(self.idle_minutes_var.get())
            countdown_minutes = int(self.idle_countdown_var.get())
        except ValueError:
            messagebox.showerror("参数无效", "空闲分钟数和倒计时分钟数必须填整数。")
            return

        if not (1 <= idle_minutes <= 600 and 1 <= countdown_minutes <= 60):
            messagebox.showerror(
                "参数无效", "空闲分钟数请填 1-600，倒计时请填 1-60。"
            )
            return

        provider = NOTIFY_LABELS.get(self.notify_provider_var.get(), "feishu")
        self.config.update(
            {
                "idle_enabled": self.idle_enabled_var.get(),
                "idle_minutes": idle_minutes,
                "idle_countdown_minutes": countdown_minutes,
                "idle_block_fullscreen": self.block_fullscreen_var.get(),
                "idle_block_processes": self.block_processes_var.get(),
                "notify_enabled": self.notify_enabled_var.get(),
                "notify_provider": provider,
                "notify_target": self.notify_target_var.get().strip(),
            }
        )

        if not self.config["idle_enabled"]:
            self.cancel_idle_countdown()
        self.idle_minutes_var.set(str(idle_minutes))
        self.idle_countdown_var.set(str(countdown_minutes))

        save_config(self.config)
        self.update_idle_status()
        self.update_status("空闲休眠设置已保存。")
        log(
            f"空闲设置已保存：{idle_minutes} 分钟无操作休眠，"
            f"倒计时 {countdown_minutes} 分钟，通知={self.config['notify_provider']}"
        )

    def tick(self) -> None:
        now = dt.datetime.now()
        gap = (now - self.last_tick_at).total_seconds()
        resumed_from_sleep = gap > RESUME_GAP_SECONDS

        self.handle_schedule_tick(now, resumed_from_sleep)
        self.handle_idle_tick(now, gap)

        self.last_tick_at = now
        self.root.after(1000, self.tick)

    def handle_schedule_tick(self, now: dt.datetime, resumed_from_sleep: bool) -> None:
        if self.next_action_at and not self.action_started:
            if now >= self.next_action_at:
                if self.should_skip_missed_action(now, resumed_from_sleep):
                    self.skip_missed_action()
                else:
                    self.trigger_current_action()
            else:
                self.update_status()

    def should_skip_missed_action(self, now: dt.datetime, resumed_from_sleep: bool) -> bool:
        if not self.next_action_at:
            return False
        late_seconds = (now - self.next_action_at).total_seconds()
        return resumed_from_sleep or late_seconds > MISSED_SCHEDULE_GRACE_SECONDS

    def skip_missed_action(self) -> None:
        missed_action = action_label(self.config["action"])
        self.action_started = False
        self.pending_hibernate_after_id = None
        self.next_action_at = self.compute_next_action_time()
        self.update_status(f"已跳过睡眠期间错过的{missed_action}计划。")
        log(f"跳过错过的{missed_action}计划")

    def trigger_current_action(self) -> None:
        self.action_started = True
        action = self.config["action"]

        if self.countdown_active:
            self.cancel_idle_countdown("定时任务已触发，空闲休眠倒计时已取消。")

        if action == "hibernate":
            self.update_status(f"已触发休眠，{HIBERNATE_GRACE_SECONDS} 秒后执行。")
            self.pending_hibernate_after_id = self.root.after(
                HIBERNATE_GRACE_SECONDS * 1000, self.execute_hibernate
            )
            self.root.after((HIBERNATE_GRACE_SECONDS + 10) * 1000, self.roll_to_next_day)
            return

        self.update_status("已触发关机，60 秒后执行。")
        run_shutdown()
        self.root.after(70_000, self.roll_to_next_day)

    def execute_hibernate(self) -> None:
        self.pending_hibernate_after_id = None
        result = run_hibernate()
        if result.returncode != 0:
            message = result.stderr.strip() or result.stdout.strip() or "Windows 拒绝执行休眠。"
            log(f"定时休眠失败：{message}")
            messagebox.showerror(
                "休眠失败",
                f"{message}\n\n如果系统未启用休眠，请用管理员权限运行：powercfg /hibernate on",
            )
            self.roll_to_next_day()
        else:
            log("定时休眠已执行")

    def roll_to_next_day(self) -> None:
        self.action_started = False
        self.pending_hibernate_after_id = None
        self.next_action_at = self.compute_next_action_time()
        self.update_status()

    def update_status(self, prefix: str = "") -> None:
        current_action = action_label(self.config["action"])

        if not self.config["enabled"]:
            self.status_var.set(prefix or "自动执行未启用。")
            self.detail_var.set("勾选“启用每天自动执行”并保存后开始计时。")
            return

        if not self.next_action_at:
            self.next_action_at = self.compute_next_action_time()

        now = dt.datetime.now()
        delta = self.next_action_at - now if self.next_action_at else dt.timedelta()
        seconds = max(0, int(delta.total_seconds()))
        hours, rem = divmod(seconds, 3600)
        minutes, secs = divmod(rem, 60)

        self.status_var.set(
            prefix or f"下次{current_action}：{self.next_action_at:%Y-%m-%d %H:%M}"
        )
        self.detail_var.set(f"剩余时间：{hours:02d}:{minutes:02d}:{secs:02d}")

    # -------------------------------------------------------------- 空闲休眠

    def handle_idle_tick(self, now: dt.datetime, gap: float) -> None:
        if not self.config["idle_enabled"]:
            self.idle_seconds = 0.0
            self.idle_block_reason = None
            if self.countdown_active:
                self.cancel_idle_countdown("空闲休眠已关闭，倒计时取消。")
            self.update_idle_status()
            return

        idle = get_idle_seconds()
        self.idle_seconds = idle

        # 刚从睡眠/休眠唤醒：本轮的长时间空闲不算数，等下一次输入重新计时
        if gap > RESUME_IDLE_GAP_SECONDS:
            self.idle_armed = False
            log(f"检测到从睡眠/休眠唤醒（间隔 {int(gap)} 秒）")

        user_active = idle < IDLE_RESET_SECONDS
        if user_active:
            if self.countdown_active:
                self.cancel_idle_countdown("检测到键鼠操作，本次休眠倒计时已取消。")
                log("倒计时期间用户恢复操作，取消休眠")
            self.idle_armed = True
            self.last_idle_note = None

        block_reason = self.refresh_block_reason(idle)
        self.idle_block_reason = block_reason

        if self.countdown_active:
            if block_reason:
                self.cancel_idle_countdown(f"{block_reason}，本次休眠倒计时已取消。")
                log(f"倒计时期间出现占用，取消休眠：{block_reason}")
            else:
                remaining = int(
                    round((self.countdown_deadline - now).total_seconds())
                )
                if remaining <= 0:
                    self.execute_idle_hibernate()
                else:
                    self.update_countdown_window(remaining)
            self.update_idle_status()
            return

        if self.action_started:
            self.update_idle_status()
            return

        threshold = self.config["idle_minutes"] * 60
        if self.idle_armed and idle >= threshold:
            if block_reason:
                # 即使本次不休眠，也把“已经空闲”这件事告诉手机
                self.send_idle_note("blocked", block_reason)
                self.update_idle_status()
                return
            self.start_idle_countdown()
        self.update_idle_status()

    def send_idle_note(self, kind: str, block_reason: str = "") -> None:
        """空闲到阈值时推送手机通知；每轮空闲同一种通知只发一次。"""
        if self.last_idle_note == kind:
            return
        self.last_idle_note = kind

        head = (
            f"主机：{self.host_name()}\n"
            f"时间：{dt.datetime.now():%Y-%m-%d %H:%M}\n"
            f"空闲：已连续 {self.config['idle_minutes']} 分钟无键盘鼠标操作\n"
        )
        if kind == "blocked":
            self.notify_async(
                "电脑已空闲，但暂不休眠",
                head
                + f"原因：{block_reason}\n"
                + "处理：等占用结束后再执行休眠，期间不会再重复提醒",
            )
        else:
            minutes = self.config["idle_countdown_minutes"]
            self.notify_async(
                "电脑即将自动休眠",
                head + f"计划：{minutes} 分钟后自动休眠（期间有操作会自动取消）",
            )

    def refresh_block_reason(self, idle: float):
        now = time.monotonic()
        if idle < 60 and not self.countdown_active:
            self._block_cache = None
            self._block_checked_at = now
            return None
        if now - self._block_checked_at < BLOCK_CHECK_INTERVAL:
            return self._block_cache

        self._block_checked_at = now
        self._block_cache = detect_block_reason(
            self.config["idle_block_fullscreen"],
            parse_block_processes(self.config["idle_block_processes"]),
        )
        return self._block_cache

    def start_idle_countdown(self) -> None:
        minutes = self.config["idle_countdown_minutes"]
        self.countdown_active = True
        self.idle_armed = False
        self.countdown_deadline = dt.datetime.now() + dt.timedelta(minutes=minutes)
        self.show_countdown_window()
        self.update_countdown_window(minutes * 60)
        self.update_status(f"已连续 {self.config['idle_minutes']} 分钟无操作，倒计时开始。")
        log(f"空闲 {self.config['idle_minutes']} 分钟，开始 {minutes} 分钟休眠倒计时")
        self.send_idle_note("countdown")

    def show_countdown_window(self) -> None:
        if self.countdown_window is not None:
            return

        window = tk.Toplevel(self.root)
        window.title("即将自动休眠")
        window.resizable(False, False)
        window.attributes("-topmost", True)
        window.protocol("WM_DELETE_WINDOW", lambda: self.cancel_idle_countdown(
            "已手动关闭倒计时提示，本次休眠取消。"
        ))

        frame = ttk.Frame(window, padding=20)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            frame,
            text=f"检测到已 {self.config['idle_minutes']} 分钟无操作",
            font=("Microsoft YaHei UI", 11),
        ).pack(anchor=tk.W)
        ttk.Label(
            frame,
            textvariable=self.countdown_text_var,
            font=("Microsoft YaHei UI", 34, "bold"),
            foreground="#B45309",
        ).pack(anchor=tk.W, pady=(6, 2))

        self.countdown_bar = ttk.Progressbar(frame, mode="determinate", maximum=100)
        self.countdown_bar.pack(fill=tk.X, pady=(4, 8))

        ttk.Label(
            frame,
            textvariable=self.countdown_hint_var,
            foreground="#555555",
            wraplength=350,
        ).pack(anchor=tk.W)

        buttons = ttk.Frame(frame)
        buttons.pack(fill=tk.X, pady=(14, 0))
        ttk.Button(buttons, text="取消本次休眠", command=lambda: self.cancel_idle_countdown(
            "已取消本次空闲休眠。"
        )).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="立即休眠", command=self.execute_idle_hibernate).pack(
            side=tk.RIGHT, padx=(0, 8)
        )

        window.update_idletasks()
        width, height = 400, 230
        x = (window.winfo_screenwidth() - width) // 2
        y = (window.winfo_screenheight() - height) // 3
        window.geometry(f"{width}x{height}+{x}+{y}")
        window.lift()
        window.focus_force()

        self.countdown_window = window

    def update_countdown_window(self, remaining_seconds: int) -> None:
        total = max(1, self.config["idle_countdown_minutes"] * 60)
        minutes, seconds = divmod(max(0, remaining_seconds), 60)
        self.countdown_text_var.set(f"{minutes:02d}:{seconds:02d}")
        self.countdown_hint_var.set(
            f"{minutes} 分 {seconds} 秒后自动休眠。点击“取消本次休眠”，"
            "或直接动一下鼠标键盘即可取消。"
        )
        if self.countdown_bar is not None:
            self.countdown_bar["value"] = min(100, remaining_seconds * 100 / total)

    def destroy_countdown_window(self) -> None:
        if self.countdown_window is None:
            return
        try:
            self.countdown_window.destroy()
        except tk.TclError:
            pass
        self.countdown_window = None
        self.countdown_bar = None

    def cancel_idle_countdown(self, message: str = "") -> None:
        self.countdown_active = False
        self.countdown_deadline = None
        # 保持“已武装”，这样占用结束后（比如游戏退出）还能重新计时
        # 用户真去点了按钮/动了键鼠时，idle 会归零，不会马上又弹出来
        self.idle_armed = True
        self.destroy_countdown_window()
        if message:
            self.update_status(message)
        self.update_idle_status()

    def execute_idle_hibernate(self) -> None:
        if self.hibernate_pending:
            return
        self.hibernate_pending = True
        self.countdown_active = False
        self.countdown_deadline = None
        self.idle_armed = False
        self.destroy_countdown_window()

        # 先发通知再休眠：休眠后网络立即中断，消息可能发不出去
        self.notify_async(
            "电脑正在执行休眠",
            f"主机：{self.host_name()}\n"
            f"时间：{dt.datetime.now():%Y-%m-%d %H:%M}\n"
            f"原因：已连续 {self.config['idle_minutes']} 分钟无人操作",
        )
        self.update_status("长时间无人操作，正在执行休眠…")
        self.root.after(1500, self.do_idle_hibernate)

    def do_idle_hibernate(self) -> None:
        result = run_hibernate()
        self.hibernate_pending = False
        if result.returncode != 0:
            message = result.stderr.strip() or result.stdout.strip() or "Windows 拒绝执行休眠。"
            log(f"空闲休眠失败：{message}")
            messagebox.showerror(
                "休眠失败",
                f"{message}\n\n如果系统未启用休眠，请用管理员权限运行：powercfg /hibernate on",
            )
            self.update_status("空闲休眠执行失败。")
        else:
            log("已因长时间空闲执行休眠")
            self.update_status("已因长时间空闲执行休眠。")
        self.update_idle_status()

    def update_idle_status(self) -> None:
        if not self.config["idle_enabled"]:
            self.idle_state_var.set("空闲自动休眠：未启用")
            self.idle_reason_var.set("")
            return

        idle = int(self.idle_seconds)
        minutes, seconds = divmod(idle, 60)
        if self.countdown_active and self.countdown_deadline:
            remain = max(
                0, int((self.countdown_deadline - dt.datetime.now()).total_seconds())
            )
            self.idle_state_var.set(
                f"当前空闲 {minutes:02d}:{seconds:02d} · 休眠倒计时 "
                f"{remain // 60:02d}:{remain % 60:02d}"
            )
        else:
            self.idle_state_var.set(
                f"当前空闲 {minutes:02d}:{seconds:02d} · "
                f"阈值 {self.config['idle_minutes']} 分钟无操作"
            )

        self.idle_reason_var.set(
            f"已暂停休眠：{self.idle_block_reason}" if self.idle_block_reason else ""
        )

    # ---------------------------------------------------------------- 通知

    def host_name(self) -> str:
        return os.environ.get("COMPUTERNAME") or "本机"

    def notify_async(self, title: str, body: str) -> None:
        if not self.config["notify_enabled"]:
            return
        target = (self.config["notify_target"] or "").strip()
        if not target:
            log("通知已开启但未填写地址，跳过发送")
            return

        provider = self.config["notify_provider"]

        def worker() -> None:
            ok, detail = send_notification(provider, target, title, body)
            log(f"通知（{provider}）{'成功' if ok else '失败'}：{detail}")
            try:
                self.root.after(0, lambda: self.on_notify_result(ok, detail))
            except (RuntimeError, tk.TclError):
                pass

        threading.Thread(target=worker, daemon=True).start()

    def on_notify_result(self, ok: bool, detail: str) -> None:
        try:
            if self.root.winfo_exists():
                self.detail_var.set(
                    f"手机通知{'已发送' if ok else '发送失败'}：{detail}"
                )
        except tk.TclError:
            pass

    def test_notification(self) -> None:
        provider = NOTIFY_LABELS.get(self.notify_provider_var.get(), "feishu")
        target = self.notify_target_var.get().strip()
        if not target:
            messagebox.showinfo(
                "缺少地址", "请先填写 Webhook 地址或密钥，再点“发送测试”。"
            )
            return

        def worker() -> None:
            ok, detail = send_notification(
                provider,
                target,
                "定时关机助手测试消息",
                f"主机：{self.host_name()}\n时间：{dt.datetime.now():%Y-%m-%d %H:%M}\n"
                "如果你在手机上看到这条消息，说明通知配置成功。",
            )
            log(f"测试通知（{provider}）{'成功' if ok else '失败'}：{detail}")
            try:
                self.root.after(0, lambda: self.after_test_notification(ok, detail))
            except (RuntimeError, tk.TclError):
                pass

        threading.Thread(target=worker, daemon=True).start()

    def after_test_notification(self, ok: bool, detail: str) -> None:
        try:
            if not self.root.winfo_exists():
                return
            if ok:
                messagebox.showinfo("测试成功", f"消息已发送，请查看手机。\n\n{detail}")
            else:
                messagebox.showerror("测试失败", f"发送失败：\n\n{detail}")
        except tk.TclError:
            pass

    # ---------------------------------------------------------------- 托盘等

    def cancel_pending_hibernate(self) -> bool:
        if self.pending_hibernate_after_id is None:
            return False
        self.root.after_cancel(self.pending_hibernate_after_id)
        self.pending_hibernate_after_id = None
        return True

    def cancel_current_action(self) -> None:
        if self.countdown_active:
            self.cancel_idle_countdown("已取消本次空闲休眠倒计时。")
            return

        if self.cancel_pending_hibernate():
            self.roll_to_next_day()
            self.update_status("已取消本次休眠计划。")
            return

        result = abort_shutdown()
        if result.returncode == 0:
            self.update_status("已取消 Windows 本次关机计划。")
        else:
            messagebox.showinfo("没有可取消的计划", "当前没有正在等待执行的关机或休眠计划。")

    def hide_to_tray(self) -> None:
        if not self.ensure_tray_icon():
            messagebox.showwarning(
                "托盘不可用",
                "未安装 pystray / Pillow，无法隐藏到托盘。请先运行：pip install -r requirements.txt",
            )
            return

        self.root.withdraw()
        if not self.tray_icon.visible:
            threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def ensure_tray_icon(self) -> bool:
        if self.tray_available:
            return True

        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            return False

        image = self.load_tray_image(Image, ImageDraw)
        menu = pystray.Menu(
            pystray.MenuItem("显示窗口", lambda: self.root.after(0, self.show_window)),
            pystray.MenuItem("取消本次计划", lambda: self.root.after(0, self.cancel_current_action)),
            pystray.MenuItem("退出", lambda: self.root.after(0, self.quit_app)),
        )
        self.tray_icon = pystray.Icon(APP_NAME, image, APP_DISPLAY_NAME, menu)
        self.tray_available = True
        return True

    def load_tray_image(self, Image, ImageDraw):
        ico_path = resource_path("assets/shutdown_clock.ico")
        if ico_path.exists():
            return Image.open(ico_path)

        image = Image.new("RGBA", (64, 64), (17, 103, 177, 255))
        draw = ImageDraw.Draw(image)
        draw.ellipse((10, 10, 54, 54), fill=(255, 255, 255, 255))
        draw.line((32, 32, 32, 18), fill=(17, 103, 177, 255), width=5)
        draw.line((32, 32, 44, 38), fill=(17, 103, 177, 255), width=5)
        draw.ellipse((29, 29, 35, 35), fill=(17, 103, 177, 255))
        return image

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def on_close(self) -> None:
        if self.tray_var.get():
            self.hide_to_tray()
        else:
            self.quit_app()

    def quit_app(self) -> None:
        self.destroy_countdown_window()
        if self.tray_icon:
            self.tray_icon.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description=APP_DISPLAY_NAME)
    parser.add_argument("--minimized", action="store_true", help="启动后直接隐藏到托盘")
    args = parser.parse_args()

    if not acquire_single_instance():
        log("检测到已有实例在运行，本次启动直接退出。")
        if not activate_existing_instance() and not args.minimized:
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo(APP_DISPLAY_NAME, f"{APP_DISPLAY_NAME}已在运行。")
            root.destroy()
        return

    app = AutoShutdownApp(minimized=args.minimized)
    app.run()


if __name__ == "__main__":
    main()
