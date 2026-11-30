@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================
echo   抖音直播复盘系统 · Windows 一键自动分析引擎
echo ========================================================
echo.

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [错误] 未检测到 Python，请先前往 https://www.python.org/downloads/ 安装 Python 3.10+
    echo        安装时请务必勾选底部的 "Add Python to PATH"！
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [首次运行] 正在创建独立运行环境 .venv ...
    python -m venv .venv
    echo [首次运行] 正在从清华镜像源安装跨平台依赖（约 1~2 分钟，仅需一次）...
    .venv\Scripts\python.exe -m pip install -U pip -i https://pypi.tuna.tsinghua.edu.cn/simple
    .venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    if %errorlevel% neq 0 (
        echo [错误] 依赖安装失败，请检查网络后重试。
        pause
        exit /b 1
    )
)

echo.
if "%~1"=="" (
    echo 正在扫描 input 文件夹中的新直播视频...
    .venv\Scripts\python.exe analyze_session.py
) else (
    echo 正在分析拖入的视频：%~1
    .venv\Scripts\python.exe analyze_session.py "%~1"
)

echo.
echo ========================================================
echo   全部处理结束！
echo   1. 压缩后的网页视频在 output_videos 文件夹，请拖进网站 upload.html (videos/)
echo   2. 打开 GitHub Desktop 点击 Commit -^> Push，30 秒刷新全员网站
echo ========================================================
pause
