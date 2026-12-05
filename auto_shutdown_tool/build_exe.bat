@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem ============================================================
rem  AutoShutdownTool 一键打包脚本
rem  用法：双击运行，或在命令行执行 build_exe.bat
rem        自动运行（不暂停）：build_exe.bat --no-pause
rem  产物：dist\AutoShutdownTool\AutoShutdownTool.exe
rem        release\AutoShutdownTool-<时间戳>.zip
rem ============================================================

set "APP_NAME=AutoShutdownTool"
set "SPEC=%APP_NAME%.spec"
set "PY=venv\Scripts\python.exe"
set "NO_PAUSE=0"
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"

echo ============================================================
echo   %APP_NAME% - 一键打包
echo ============================================================
echo.

rem ---------- [1/6] Python 与虚拟环境 ----------
echo [1/6] 检查 Python 与虚拟环境 ...
if exist "%PY%" (
    echo       使用已有虚拟环境：venv
) else (
    echo       未找到 venv，正在创建 ...
    python -c "import sys" >nul 2>nul
    if errorlevel 1 (
        py -3 -m venv venv
    ) else (
        python -m venv venv
    )
    if not exist "%PY%" (
        echo   [错误] 创建虚拟环境失败，请先安装 Python 3.9+ 并加入 PATH。
        goto fail
    )
)

rem ---------- [2/6] 依赖 ----------
echo [2/6] 安装/校验依赖 ...
"%PY%" -m pip install --upgrade pip --quiet --disable-pip-version-check
"%PY%" -m pip install -r requirements.txt --quiet --disable-pip-version-check
if errorlevel 1 (
    echo       默认源失败，改用清华镜像重试 ...
    "%PY%" -m pip install -r requirements.txt --quiet --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple
    if errorlevel 1 (
        echo   [错误] 依赖安装失败，请检查网络或 requirements.txt。
        goto fail
    )
)

rem ---------- [3/6] 图标 ----------
echo [3/6] 检查图标资源 ...
if not exist "assets\shutdown_clock.ico" (
    echo       图标缺失，调用 make_icon.py 生成 ...
    "%PY%" make_icon.py
    if errorlevel 1 (
        echo   [错误] 图标生成失败。
        goto fail
    )
) else (
    echo       已有 assets\shutdown_clock.ico
)

rem ---------- [4/6] 清理旧产物 ----------
echo [4/6] 清理 build\ 与 dist\ ...
if exist build rd /s /q build
if exist dist rd /s /q dist

rem ---------- [5/6] PyInstaller ----------
echo [5/6] 调用 PyInstaller 打包（约 1-2 分钟）...
if not exist "%SPEC%" (
    echo   [错误] 找不到 %SPEC%，无法打包。
    goto fail
)
"%PY%" -m PyInstaller --noconfirm --clean "%SPEC%"
if errorlevel 1 (
    echo   [错误] PyInstaller 打包失败，请查看上方日志。
    goto fail
)

set "EXE=dist\%APP_NAME%\%APP_NAME%.exe"
if not exist "%EXE%" (
    echo   [错误] 打包结束但未找到 %EXE%。
    goto fail
)

rem ---------- [6/6] 发布压缩包 ----------
echo [6/6] 生成发布压缩包 ...
set "STAMP="
for /f "usebackq delims=" %%i in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmm"`) do set "STAMP=%%i"
if not defined STAMP set "STAMP=latest"
if not exist release mkdir release
set "ZIP=release\%APP_NAME%-%STAMP%.zip"
powershell -NoProfile -Command "Compress-Archive -Path 'dist\%APP_NAME%' -DestinationPath '%ZIP%' -Force" >nul 2>nul
if errorlevel 1 (
    echo       [提示] 压缩包生成失败，已跳过；exe 本身不受影响。
    set "ZIP="
)

echo.
echo ============================================================
echo   打包完成
echo ------------------------------------------------------------
for %%A in ("%EXE%") do echo   exe 路径 ：%%~fA
for %%A in ("%EXE%") do echo   exe 大小 ：%%~zA 字节
if defined ZIP echo   发布包 : %CD%\%ZIP%
echo ------------------------------------------------------------
echo   提示：整个 %APP_NAME% 文件夹要一起分发，单独拷 exe 会缺资源。
echo ============================================================
if "%NO_PAUSE%"=="0" pause
exit /b 0

:fail
echo.
echo [失败] 打包中止，请查看上面的错误信息。
if "%NO_PAUSE%"=="0" pause
exit /b 1
