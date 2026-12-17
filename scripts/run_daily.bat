@echo off
cd /d "D:\Projetos IA\job-hunter"
if not exist "data" mkdir "data"

REM 1. Roda o Lusga primeiro (~20s) para garantir o Telegram dele mesmo se a busca principal demorar
"D:\Projetos IA\job-hunter\.venv\Scripts\python.exe" -u -m src.lusga_hunter > "data\lusga_daily.log" 2>&1

REM 2. Roda a coleta principal completa com log sem buffer (-u)
"D:\Projetos IA\job-hunter\.venv\Scripts\python.exe" -u -m src.main --no-open > "data\last_run.log" 2>&1

REM 3. Garante o portal aberto no Chrome pessoal (Default)
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue) { Start-Process 'chrome.exe' -ArgumentList '--profile-directory=\"Default\"', 'http://127.0.0.1:8765' } else { Start-Process -FilePath 'D:\Projetos IA\job-hunter\.venv\Scripts\pythonw.exe' -ArgumentList '-m', 'src.server' -WorkingDirectory 'D:\Projetos IA\job-hunter' }"
