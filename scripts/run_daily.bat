@echo off
cd /d "D:\Projetos IA\job-hunter"
if not exist "data" mkdir "data"
"D:\Projetos IA\job-hunter\.venv\Scripts\python.exe" -m src.main > "data\last_run.log" 2>&1
