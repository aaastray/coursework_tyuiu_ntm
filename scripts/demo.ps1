param([string]$Base = "http://127.0.0.1:8000")
$ErrorActionPreference = 'Stop'
$Root = "$Base/api/v1/ocr/jobs"
$Sample = Join-Path $PSScriptRoot '../examples/memo.png'
$raw = curl.exe --fail-with-body --silent --show-error -F "file=@$Sample" -F "version_id=doc-v17" -F "language=rus" $Root
if ($LASTEXITCODE -ne 0) { throw "UC-01: $raw" }
$job = $raw | ConvertFrom-Json
$job
Invoke-RestMethod "$Root/$($job.id)"
Invoke-RestMethod "$Root/$($job.id)/pages"
$body = '{"pages":[{"page_no":1,"text":"Проверенный текст"}]}'
$revision = Invoke-RestMethod "$Root/$($job.id)/revisions" -Method Post -ContentType 'application/json' -Body ([Text.Encoding]::UTF8.GetBytes($body))
$revision
Invoke-RestMethod "$Root/$($job.id)/revisions/$($revision.id)"
