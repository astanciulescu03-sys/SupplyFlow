@echo off
rem Rulează o comandă flask din folderul proiectului, pentru Windows Task Scheduler.
rem Exemplu: run_task.cmd send-digest
cd /d "%~dp0.."
if not exist instance mkdir instance
echo [%date% %time%] %* >> instance\tasks.log
".venv\Scripts\python.exe" -X utf8 -m flask --app app %* >> instance\tasks.log 2>&1
