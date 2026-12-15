$ErrorActionPreference = "Stop"

$projectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$scriptPath = Join-Path $projectDir "main.py"
$taskName = "KworkMonitor"

$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pythonw) {
    $python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
    if (-not $python) { throw "Python не найден в PATH. Установите Python и повторите." }
    $candidate = Join-Path (Split-Path $python) "pythonw.exe"
    if (Test-Path $candidate) { $pythonw = $candidate } else { $pythonw = $python }
}

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$scriptPath`"" -WorkingDirectory $projectDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Мониторинг новых проектов Kwork и отправка в Telegram" `
    -Force | Out-Null

Write-Host "Задача '$taskName' создана (запуск при входе в Windows)."
Write-Host "Запускаю сейчас..."
Start-ScheduledTask -TaskName $taskName
Write-Host "Готово. Лог: $(Join-Path $projectDir 'logs\monitor.log')"
