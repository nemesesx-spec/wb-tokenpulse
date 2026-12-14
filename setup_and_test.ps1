$ErrorActionPreference = "Stop"
$proj = $PSScriptRoot
Set-Location $proj

Write-Output "=== 1. Creating venv & installing deps via uv ==="
if (-not (Test-Path "$proj\.venv\Scripts\python.exe")) {
    uv venv "$proj\.venv"
}
uv pip install --python "$proj\.venv\Scripts\python.exe" -r "$proj\requirements.txt"

Write-Output "=== 2. Creating Desktop Shortcut ==="
$sh = New-Object -ComObject WScript.Shell
$lnkPath = "$([Environment]::GetFolderPath("Desktop"))\WB TokenPulse.lnk"
$sc = $sh.CreateShortcut($lnkPath)
$sc.TargetPath = "wscript.exe"
$sc.Arguments = "`"$proj\launch_tokenpulse_silent.vbs`""
$sc.WorkingDirectory = $proj
$sc.Description = "WB TokenPulse - Telemetria e Controle Ativo de Tokens"
$sc.IconLocation = "C:\Windows\System32\shell32.dll,238"
$sc.Save()
Write-Output "SHORTCUT_CREATED: $lnkPath"

Write-Output "=== 3. Running initial collector & DB smoke test ==="
& "$proj\.venv\Scripts\python.exe" -c "
from app.db import init_db, query_summary
from app.collectors.claude_collector import scan_claude_logs, scan_caveman_history
from app.collectors.codex_collector import scan_codex_logs
from app.collectors.antigravity_collector import scan_antigravity_and_chatwb
init_db()
c = scan_claude_logs()
x = scan_codex_logs()
a = scan_antigravity_and_chatwb()
cav = scan_caveman_history()
s = query_summary(days=0)
print('INGESTED:', {'claude': c, 'codex': x, 'antigravity_chatwb': a, 'caveman': cav})
print('TOTALS:', s['totals'])
print('APPS:', [(r['app'], r['calls'], r['total_tokens']) for r in s['by_app']])
"

