param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8002
)

$ErrorActionPreference = 'Stop'
$body = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'example.json')
$response = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/analyze" -Method Post `
    -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
$response | ConvertTo-Json -Depth 6
