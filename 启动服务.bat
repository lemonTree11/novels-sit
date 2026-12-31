@echo off
setlocal
cd /d "%~dp0"

set "PORT=8010"

if not exist ".venv\Scripts\python.exe" goto :novenv

echo ============================================================
echo  mini读书 本地服务
echo  访问地址： http://127.0.0.1:%PORT%/
echo  后台入口： http://127.0.0.1:%PORT%/admin/login
echo  停止服务： 关掉本窗口，或按 Ctrl+C
echo ============================================================
echo.
echo 正在启动，看到 Uvicorn running on 就说明好了（约 5-10 秒）
echo.

start "" /min cmd /c "timeout /t 6 >nul & start http://127.0.0.1:%PORT%/"

".venv\Scripts\python.exe" -m uvicorn main:app --host 127.0.0.1 --port %PORT%

echo.
echo 服务已退出。如果是启动失败，往上翻看报错信息。
goto :end

:novenv
echo [错误] 找不到 .venv\Scripts\python.exe
echo        先在项目根目录执行： python -m venv .venv
echo        再执行： .venv\Scripts\pip.exe install -r requirements.txt

:end
echo.
pause
