@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem ============================================================
rem  mini读书 一键启动（本地开发用）
rem  用法：双击本文件
rem  访问：http://127.0.0.1:8010/
rem  停止：关掉这个黑窗口就行（或按 Ctrl+C）
rem  说明：端口 8010，8000 留给 casehub，不要改
rem ============================================================

set PORT=8010

if not exist ".venv\Scripts\python.exe" (
    echo [错误] 找不到虚拟环境 .venv\Scripts\python.exe
    echo        先在项目根目录执行：python -m venv .venv
    pause
    exit /b 1
)

echo 正在启动 mini读书 ... 浏览器稍后打开 http://127.0.0.1:%PORT%/
echo 首次启动约 5-10 秒，看到 "Uvicorn running on" 就说明好了
echo 关掉这个窗口 = 停止服务
echo ------------------------------------------------------------

rem 服务起来后自动用默认浏览器打开首页
start "" cmd /c "timeout /t 4 >nul & start http://127.0.0.1:%PORT%/"

".venv\Scripts\python.exe" main.py

rem 走到这里说明服务已退出（Ctrl+C 或异常），留个窗口让人看清报错
echo.
echo 服务已停止。按任意键关闭窗口。
pause >nul
