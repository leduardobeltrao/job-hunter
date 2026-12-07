param(
    [string]$TaskName = "JobHunterTracker18h",
    [string]$RunAt = "18:00",
    [switch]$Unregister
)

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "[OK] Tarefa '$TaskName' removida do Agendador do Windows."
    exit 0
}

$BatPath = "D:\Projetos IA\job-hunter\scripts\sync_tracker_18h.bat"
$WorkDir = "D:\Projetos IA\job-hunter"

$Action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$BatPath`"" -WorkingDirectory $WorkDir
$Trigger = New-ScheduledTaskTrigger -Daily -At $RunAt
$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "Sincroniza o funil de candidaturas e relatorio do Job Hunter todos os dias as 18:00." `
    -Force | Out-Null

Write-Host "[OK] Tarefa '$TaskName' agendada diariamente as $RunAt (StartWhenAvailable ativo)."
