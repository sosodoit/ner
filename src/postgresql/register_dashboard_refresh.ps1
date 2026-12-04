# 독립 예약 집계는 사용하지 않음. 기존 호출 인자는 호환 목적으로 유지.
param([string]$PythonPath)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'disable_dashboard_schedule.ps1')
Write-Output '자동 집계는 검수현황 화면이 열려 있을 때만 15분 간격으로 요청합니다.'
