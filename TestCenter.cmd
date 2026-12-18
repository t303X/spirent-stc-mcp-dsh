@echo off
setlocal
chcp 65001 >nul
if exist "%~dp0runtime\python\python.exe" goto bundled
set "launcher=py -3"
where py.exe >nul 2>nul || set "launcher=python"
%launcher% -c "import sys; sys.exit(sys.version_info < (3, 10) or sys.maxsize < 2**32)" >nul 2>nul
if errorlevel 1 (
    echo Please install Python 3.10+ x64 with the Python launcher or add it to PATH.
    set "rc=1"
    goto done
)
%launcher% -X utf8 "%~dp0scripts\setup_dsh.py" %*
goto result
:bundled
"%~dp0runtime\python\python.exe" -I -X utf8 "%~dp0scripts\setup_dsh.py" %*
:result
set "rc=%errorlevel%"
:done
if "%~1"=="" pause
exit /b %rc%
