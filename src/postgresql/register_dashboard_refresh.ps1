# 검수현황 집계의 현재 사용자 로그인 중 15분 주기 실행
param(
    [Parameter(Mandatory = $true)]
    [string]$PythonPath
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$pythonDirectory = Split-Path -Parent (Resolve-Path -LiteralPath $PythonPath).Path
# pythonw는 콘솔 창 없이 같은 Python 환경에서 실행
$pythonExecutable = (Resolve-Path -LiteralPath (Join-Path $pythonDirectory 'pythonw.exe')).Path
$taskName = 'NER_ReviewDashboard_Refresh_15min'
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    throw "같은 이름의 작업이 이미 존재합니다: $taskName"
}

$action = New-ScheduledTaskAction -Execute $pythonExecutable `
    -Argument '-X utf8 -m src.postgresql.insert.ner_review_dashboard_snapshot --refresh' `
    -WorkingDirectory $projectRoot
$legacyName = 'NER_ReviewDashboard_Refresh_5min'
$legacy = Get-ScheduledTask -TaskName $legacyName -ErrorAction SilentlyContinue
if ($legacy -and ($legacy.Actions.Count -ne 1 `
    -or $legacy.Actions[0].Arguments -ne $action.Arguments `
    -or $legacy.Actions[0].WorkingDirectory -ne $projectRoot)) {
    throw '기존 5분 작업의 내용이 예상과 달라 변경하지 않았습니다.'
}
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(15) `
    -RepetitionInterval (New-TimeSpan -Minutes 15)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 4) -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -Priority 7
$principal = New-ScheduledTaskPrincipal `
    -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal `
    -Description '검수현황 원천 조회·정합성 검증 후 스냅샷 저장. 현재 사용자 로그인 중 15분마다 실행.' |
    Select-Object TaskName, State
if ($legacy) {
    Disable-ScheduledTask -TaskName $legacyName | Out-Null
    if ((Get-ScheduledTask -TaskName $legacyName).State -ne 'Running') {
        Unregister-ScheduledTask -TaskName $legacyName -Confirm:$false
    }
}
