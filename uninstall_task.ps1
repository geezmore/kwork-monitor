$taskName = "KworkMonitor"
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "Задача '$taskName' удалена (если существовала)."
Write-Host "Если монитор ещё работает, завершите процесс pythonw.exe в Диспетчере задач."
