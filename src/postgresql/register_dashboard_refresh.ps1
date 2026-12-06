# 독립 예약 집계는 사용하지 않음. 기존 호출 인자는 호환 목적으로 유지.
param([string]$PythonPath)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'disable_dashboard_schedule.ps1')
Write-Output '검수현황 화면을 열거나 조작할 때 집계 기준이 15분 이상 지났으면 자동 집계를 요청합니다.'
