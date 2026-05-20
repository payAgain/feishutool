@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONPATH=%~dp0src;%PYTHONPATH%
python -m lark_doc_dl.gui_main
if %ERRORLEVEL% NEQ 0 (
  echo.
  echo Press any key to exit...
  pause >nul
)
