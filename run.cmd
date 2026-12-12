@echo off
setlocal DisableDelayedExpansion
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
if defined MILIASTRA_PYTHON goto explicit
python -E -B -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto python
py -3 -E -B -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto launcher
goto missing
:explicit
"%MILIASTRA_PYTHON%" -E -B -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto missing
"%MILIASTRA_PYTHON%" -E -B -X utf8 "%~dp0assets\run.py" %*
exit /b %errorlevel%
:python
python -E -B -X utf8 "%~dp0assets\run.py" %*
exit /b %errorlevel%
:launcher
py -3 -E -B -X utf8 "%~dp0assets\run.py" %*
exit /b %errorlevel%
:missing
echo Python 3.10+ is required. Install Python with python or py available, 1>&2
echo or set MILIASTRA_PYTHON to the full path of your python.exe. 1>&2
exit /b 2
