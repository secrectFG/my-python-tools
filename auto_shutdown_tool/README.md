# 定时关机助手

一个 Windows 小工具：每天到指定时间自动关机或休眠，支持开机自启动、隐藏到托盘，以及 PyInstaller 打包为无控制台 exe。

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

打包产物在：

```text
E:\python脚本\auto_shutdown_tool\dist\AutoShutdownTool\AutoShutdownTool.exe
```

## 使用说明

- 设置每天执行时间，例如 `23:30`。
- 在“执行动作”里选择 `关机` 或 `休眠`。
- 勾选“启用每天自动执行”后保存。
- 勾选“开机自动启动”后，会写入当前用户的注册表启动项。
- 点击“隐藏到托盘”或关闭窗口时，可将程序收进系统托盘。
- 选择 `关机` 时，程序会执行 `shutdown.exe /s /t 60`，留出 60 秒取消时间。
- 选择 `休眠` 时，程序会先等待 60 秒，再执行 `shutdown.exe /h`，这 60 秒内可以取消。
- 如果电脑在计划时间前被手动休眠，并在计划时间后才唤醒，程序会跳过这次错过的计划，改为等待下一天，不会醒来后立刻补执行。
- 若系统未启用休眠，请用管理员权限运行：`powercfg /hibernate on`。

配置文件保存在：

```text
%APPDATA%\AutoShutdownTool\config.json
```
