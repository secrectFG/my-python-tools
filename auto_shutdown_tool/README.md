# 定时关机助手

一个 Windows 小工具：**每天到点自动关机/休眠**，以及**长时间无人操作自动休眠**（带 5 分钟倒计时提示，可跳过全屏游戏与虚拟机），支持手机通知、开机自启动、隐藏到托盘，可用 PyInstaller 打包为无控制台 exe。

## 运行源码

```powershell
cd E:\python脚本\auto_shutdown_tool
.\venv\Scripts\python.exe auto_shutdown.py
```

如果还没有安装依赖：

```powershell
cd E:\python脚本\auto_shutdown_tool
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 打包 exe

双击或运行：

```powershell
cd E:\python脚本\auto_shutdown_tool
.\build_exe.bat
```

脚本会自动完成：检查/创建 venv → 安装依赖（失败自动切清华镜像）→ 缺图标时用 `make_icon.py` 生成 → 清理旧的 `build`/`dist` → 按 `AutoShutdownTool.spec` 打包 → 在 `release\` 生成带时间戳的 zip。

命令行静默打包（不暂停）：`build_exe.bat --no-pause`

打包产物在：

```text
E:\python脚本\auto_shutdown_tool\dist\AutoShutdownTool\AutoShutdownTool.exe
E:\python脚本\auto_shutdown_tool\release\AutoShutdownTool-<时间戳>.zip
```

注意：整个 `dist\AutoShutdownTool` 文件夹要一起分发，只拷 exe 会缺 `_internal` 里的依赖和图标。

## 单实例运行

程序用命名互斥体（`Local\AutoShutdownTool.SingleInstance`）做单实例限制：已有实例在运行时，新启动的进程会立刻退出，并把已运行实例的窗口调到前台（若它藏在托盘里会自动显示出来），不会出现两个进程同时计时、重复触发关机的情况。

- 互斥体由系统随进程释放，程序崩溃或结束后可正常再次启动，无需手动清理。
- 开机自启动与手动双击互不影响，后者只会唤出前一个实例。

## 功能一：定时任务

- 设置每天执行时间，例如 `23:30`，在“执行动作”里选择 `关机` 或 `休眠`。
- 勾选“启用每天自动执行”后保存。
- 勾选“开机自动启动”后，会写入当前用户的注册表启动项（`HKCU\...\Run\AutoShutdownTool`）。
- 点击“隐藏到托盘”或关闭窗口时，程序可收进系统托盘。
- 选择 `关机`：执行 `shutdown.exe /s /t 60`，留 60 秒取消时间。
- 选择 `休眠`：先等 60 秒，再执行 `shutdown.exe /h`，这 60 秒内可取消。
- 若电脑在计划时间前被休眠、计划时间后才唤醒，会跳过这次错过的计划，不会醒来后立刻补执行。

## 功能二：闲置自动休眠

在“空闲休眠”标签页里配置，默认 **30 分钟无键鼠操作 → 弹出 5 分钟倒计时 → 自动休眠**。

- **空闲判定**：调用 Win32 `GetLastInputInfo`，取的是真实的全系统键鼠空闲时间，不依赖本程序有没有焦点。
- **倒计时提示**：弹出置顶窗口显示剩余时间与进度条，可点“取消本次休眠”；**倒计时期间动一下鼠标/键盘会自动取消**，并重新累计 30 分钟。
- **跳过条件（优先级高于空闲判定）**：
  - 前台有全屏程序在运行：通过 `SHQueryUserNotificationState` 判断全屏独占 Direct3D（游戏）、全屏应用与演示模式，再用前台窗口矩形 + 是否带标题栏做二次判定，覆盖无边框全屏游戏。
  - 进程白名单命中：默认 `vmware-vmx.exe, vmware.exe, vmplayer.exe`（VMware 开着就不休眠）。可在界面的“跳过这些进程”里用逗号追加，例如 `obs64.exe, idea64.exe`。
  - 一旦命中，倒计时会被自动取消并在界面底部提示原因。
- **唤醒保护**：从休眠/睡眠苏醒后不会立刻再次触发，需要重新累计空闲时间。
- **执行动作**：固定执行 `shutdown.exe /h`（休眠）。

> 若系统未启用休眠，请用管理员权限运行：`powercfg /hibernate on`

## 功能三：手机通知（可选）

勾选“休眠前后往手机发通知”，选渠道、填地址，点“发送测试”验证。渠道均为**无第三方依赖的 HTTP 调用**，随时可换：

| 渠道 | 需要填什么 | 说明 |
| --- | --- | --- |
| 飞书群机器人 | Webhook 地址 | 飞书群 → 设置 → 群机器人 → 添加“自定义机器人” → 复制 Webhook。手机装飞书即可收到 |
| 企业微信群机器人 | Webhook 地址 | 企业微信群 → 群机器人 → 添加机器人 |
| 钉钉群机器人 | Webhook 地址 | 钉钉群 → 群设置 → 智能群助手 → 自定义机器人（安全设置建议用“自定义关键词”，关键词填“电脑”） |
| Server酱 | SendKey | sct.ftqq.com 微信扫码，消息推到微信服务号 |
| PushPlus | token | pushplus.plus 微信扫码，消息推到微信 |
| 自定义 Webhook | 任意 URL | 收到 `{"title": "...", "text": "..."}` 的 JSON POST |

发送时机（**只要空闲到阈值就一定发，不管会不会休眠**）：

| 时机 | 消息内容 |
| --- | --- |
| 空闲达到阈值、且可以休眠 | “电脑即将自动休眠”，附倒计时分钟数 |
| 空闲达到阈值、但有全屏游戏 / VMware 占用 | “电脑已空闲，但暂不休眠”，附具体占用原因 |
| 真正执行休眠前 | “电脑正在执行休眠”（先发消息再休眠，避免休眠断网导致发送失败） |

- 每一轮空闲里，同一种消息只发一次，不会每分钟刷屏；用户回来操作后状态重置，下次空闲重新发。
- 占用消失（例如游戏退出）后会自动开始倒计时，并补发一条“即将自动休眠”。
- 发送结果会写进界面底部状态和日志（失败也会记录原因）。

## 日志

```text
%APPDATA%\AutoShutdownTool\app.log
```

记录启动、倒计时开始/取消原因、休眠执行结果、通知发送结果，排查“为什么没休眠 / 没收到消息”时看这里。超过 1MB 会自动清空重建。

配置文件保存在：

```text
%APPDATA%\AutoShutdownTool\config.json
```

新增字段：`idle_enabled`、`idle_minutes`、`idle_countdown_minutes`、`idle_block_fullscreen`、`idle_block_processes`、`notify_enabled`、`notify_provider`、`notify_target`。旧配置文件会自动补齐默认值。
