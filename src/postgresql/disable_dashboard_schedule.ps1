# 현황 화면이 꺼져 있을 때 실행되는 기존 독립 예약 작업 비활성화
$ErrorActionPreference = 'Stop'
foreach ($taskName in @('NER_ReviewDashboard_Refresh_15min','NER_ReviewDashboard_Refresh_5min')) {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($task) {
        foreach ($action in $task.Actions) {
            if ($action.Arguments -notmatch 'src\.postgresql\.insert\.ner_review_dashboard_snapshot --refresh') {
                throw "예상과 다른 예약 작업이므로 변경하지 않습니다: $taskName"
            }
        }
        Disable-ScheduledTask -TaskName $taskName | Out-Null
        Write-Output "Disabled: $taskName"
    }
}
