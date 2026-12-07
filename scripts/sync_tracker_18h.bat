@echo off
cd /d "D:\Projetos IA\job-hunter"
"D:\Projetos IA\job-hunter\.venv\Scripts\python.exe" -m src.email_tracker --sync-only >> "D:\Projetos IA\job-hunter\data\tracker_18h.log" 2>&1
