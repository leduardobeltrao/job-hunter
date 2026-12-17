@echo off
setlocal

set "CHROME="
if exist "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe" (
    set "CHROME=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
) else if exist "C:\Program Files\Google\Chrome\Application\chrome.exe" (
    set "CHROME=C:\Program Files\Google\Chrome\Application\chrome.exe"
) else if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" (
    set "CHROME=C:\Users\%USERNAME%\AppData\Local\Google\Chrome\Application\chrome.exe"
)

if "%CHROME%"=="" (
    echo [ERRO] Google Chrome nao encontrado.
    pause
    exit /b 1
)

set "PROFILE_DIR=D:\Projetos IA\job-hunter\data\chrome_cdp_profile"
if not exist "%PROFILE_DIR%" mkdir "%PROFILE_DIR%"

echo Abrindo Chrome real com CDP na porta 9222...
echo Perfil persistente: %PROFILE_DIR%
echo (Voce pode logar 1 vez no LinkedIn, Gupy e InHire nessa janela e manter aberta.)
start "" "%CHROME%" --remote-debugging-port=9222 --user-data-dir="%PROFILE_DIR%" --no-first-run --no-default-browser-check
