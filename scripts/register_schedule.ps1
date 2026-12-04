param(
    [string]$TaskName = "JobHunterDaily09h",
    [string]$RunAt = "09:00",
    [switch]$Unregister
)

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "[OK] Tarefa '$TaskName' removida do Agendador do Windows."
    exit 0
}

$BatPath = "D:\Projetos IA\job-hunter\scripts\run_daily.bat"
$WorkDir = "D:\Projetos IA\job-hunter"

$Action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$BatPath`"" -WorkingDirectory $WorkDir
$Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $RunAt
$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "Agente caçador de vagas diário às 09:00 para Luiz Eduardo Beltrão." `
    -Force | Out-Null

Write-Host "[OK] Tarefa '$TaskName' agendada de segunda a sexta às $RunAt apontando para $WorkDir (StartWhenAvailable ativo)."
