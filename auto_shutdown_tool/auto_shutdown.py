import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

APP_NAME = "AutoShutdownTool"
APP_DISPLAY_NAME = "定时关机助手"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CONFIG_DIR = Path(os.getenv("APPDATA", str(Path.home()))) / APP_NAME
CONFIG_FILE = CONFIG_DIR / "config.json"
HIBERNATE_GRACE_SECONDS = 60
RESUME_GAP_SECONDS = 10
MISSED_SCHEDULE_GRACE_SECONDS = 120

ACTION_LABELS = {
    "shutdown": "关机",
    "hibernate": "休眠",
}
ACTION_VALUES = {label: key for key, label in ACTION_LABELS.items()}

DEFAULT_CONFIG = {
    "enabled": True,
    "shutdown_time": "23:30",
    "action": "shutdown",
    "autostart": False,
    "minimize_to_tray": True,
}


def resource_path(relative_path: str) -> Path:
    base_path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base_path / relative_path


def load_config() -> dict:
    if not CONFIG_FILE.exists():
        return DEFAULT_CONFIG.copy()

    try:
        with CONFIG_FILE.open("r", encoding="utf-8") as f:
            loaded = json.load(f)
    except (OSError, json.JSONDecodeError):
        return DEFAULT_CONFIG.copy()

    config = DEFAULT_CONFIG.copy()
    config.update({k: loaded[k] for k in config.keys() & loaded.keys()})
    if not valid_time(config["shutdown_time"]):
        config["shutdown_time"] = DEFAULT_CONFIG["shutdown_time"]
    if config["action"] not in ACTION_LABELS:
        config["action"] = DEFAULT_CONFIG["action"]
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


class AutoShutdownApp:
    def __init__(self, minimized: bool = False) -> None:
        self.root = tk.Tk()
        self.root.title(APP_DISPLAY_NAME)
        self.root.geometry("450x340")
        self.root.minsize(430, 320)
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

        self.enabled_var = tk.BooleanVar(value=self.config["enabled"])
        self.autostart_var = tk.BooleanVar(value=self.config["autostart"])
        self.tray_var = tk.BooleanVar(value=self.config["minimize_to_tray"])
        self.action_var = tk.StringVar(value=action_label(self.config["action"]))
        hour, minute = self.config["shutdown_time"].split(":")
        self.hour_var = tk.StringVar(value=hour)
        self.minute_var = tk.StringVar(value=minute)
        self.status_var = tk.StringVar()
        self.detail_var = tk.StringVar()

        self.build_ui()
        self.update_status()
        self.root.after(1000, self.tick)

        if minimized:
            self.root.after(300, self.hide_to_tray)

    def build_ui(self) -> None:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")

        frame = ttk.Frame(self.root, padding=18)
        frame.pack(fill=tk.BOTH, expand=True)

        title = ttk.Label(frame, text=APP_DISPLAY_NAME, font=("Microsoft YaHei UI", 15, "bold"))
        title.pack(anchor=tk.W)

        subtitle = ttk.Label(frame, text="每天到点自动执行 Windows 关机或休眠，可随时取消本次计划。")
        subtitle.pack(anchor=tk.W, pady=(4, 16))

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
            anchor=tk.W, pady=2
        )
        ttk.Checkbutton(frame, text="开机自动启动", variable=self.autostart_var).pack(
            anchor=tk.W, pady=2
        )
        ttk.Checkbutton(frame, text="关闭窗口时隐藏到托盘", variable=self.tray_var).pack(
            anchor=tk.W, pady=2
        )

        buttons = ttk.Frame(frame)
        buttons.pack(fill=tk.X, pady=(16, 10))
        ttk.Button(buttons, text="保存设置", command=self.save_from_ui).pack(side=tk.LEFT)
        ttk.Button(buttons, text="隐藏到托盘", command=self.hide_to_tray).pack(
            side=tk.LEFT, padx=8
        )
        ttk.Button(buttons, text="取消本次计划", command=self.cancel_current_action).pack(
            side=tk.LEFT
        )

        status = ttk.Label(
            frame,
            textvariable=self.status_var,
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        status.pack(anchor=tk.W, pady=(4, 2))
        ttk.Label(frame, textvariable=self.detail_var, foreground="#555555").pack(
            anchor=tk.W
        )

    def compute_next_action_time(self) -> dt.datetime | None:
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

    def tick(self) -> None:
        now = dt.datetime.now()
        resumed_from_sleep = (now - self.last_tick_at).total_seconds() > RESUME_GAP_SECONDS

        if self.next_action_at and not self.action_started:
            if now >= self.next_action_at:
                if self.should_skip_missed_action(now, resumed_from_sleep):
                    self.skip_missed_action()
                else:
                    self.trigger_current_action()
            else:
                self.update_status()

        self.last_tick_at = now
        self.root.after(1000, self.tick)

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

    def trigger_current_action(self) -> None:
        self.action_started = True
        action = self.config["action"]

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
            messagebox.showerror(
                "休眠失败",
                f"{message}\n\n如果系统未启用休眠，请用管理员权限运行：powercfg /hibernate on",
            )
            self.roll_to_next_day()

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

    def cancel_pending_hibernate(self) -> bool:
        if self.pending_hibernate_after_id is None:
            return False

        self.root.after_cancel(self.pending_hibernate_after_id)
        self.pending_hibernate_after_id = None
        return True

    def cancel_current_action(self) -> None:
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
        if self.tray_icon:
            self.tray_icon.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description=APP_DISPLAY_NAME)
    parser.add_argument("--minimized", action="store_true", help="启动后直接隐藏到托盘")
    args = parser.parse_args()

    app = AutoShutdownApp(minimized=args.minimized)
    app.run()


if __name__ == "__main__":
    main()
