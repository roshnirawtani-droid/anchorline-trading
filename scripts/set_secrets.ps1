# Asks for each secret (input hidden) and writes it into .env.
# Press Enter on a prompt to keep the current value.
# Run from the project folder:  powershell -ExecutionPolicy Bypass -File scripts\set_secrets.ps1

$envPath = Join-Path (Split-Path $PSScriptRoot -Parent) ".env"
if (-not (Test-Path $envPath)) { Copy-Item (Join-Path (Split-Path $PSScriptRoot -Parent) ".env.example") $envPath }
$lines = [System.Collections.Generic.List[string]](Get-Content $envPath -Encoding UTF8)

$visible = [ordered]@{
    "EMAIL_ADDRESS"  = "Email address the system sends from and reads (its own mailbox)"
    "SEC_USER_AGENT" = "SEC contact line, e.g. 'Anchorline Pilot <your email>'"
}

$prompts = [ordered]@{
    "DATABASE_URL"      = "Neon connection string (postgresql://...)"
    "GEMINI_API_KEY"    = "Gemini API key"
    "ALPACA_API_KEY"    = "Alpaca PAPER API key ID"
    "ALPACA_SECRET_KEY" = "Alpaca PAPER secret key"
    "EMAIL_PASSWORD"    = "Google App Password for the system mailbox (16 letters, no spaces)"
    "KARTHIK_PASSWORD"  = "Dashboard password for karthik"
    "ANAND_PASSWORD"    = "Dashboard password for anand"
    "FAMILY_PASSWORD"   = "Dashboard password for the family logins"
}

function Get-Current($key) {
    foreach ($l in $lines) { if ($l -match "^$key=(.*)$") { return $Matches[1] } }
    return ""
}

function Set-Value($key, $value) {
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match "^$key=") { $lines[$i] = "$key=$value"; return }
    }
    $lines.Add("$key=$value")
}

Write-Host ""
Write-Host "Paste each value and press Enter (Ctrl+V or right-click pastes). Input is hidden." -ForegroundColor Cyan
Write-Host "Press Enter with nothing typed to keep the current value." -ForegroundColor Cyan
Write-Host ""

foreach ($key in $visible.Keys) {
    $cur = Get-Current $key
    $v = Read-Host "$($visible[$key]) [now: $cur]"
    $v = $v.Trim()
    if ($v) { Set-Value $key $v; Write-Host "  saved $key" -ForegroundColor Green } else { Write-Host "  kept $key" }
}

foreach ($key in $prompts.Keys) {
    $cur = Get-Current $key
    $state = if ($cur -and $cur -notmatch '^sqlite') { "set" } else { "empty" }
    $secure = Read-Host -AsSecureString "$($prompts[$key]) [$state]"
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    $plain = $plain.Trim().Trim('"').Trim("'")
    if ($key -eq "EMAIL_PASSWORD") { $plain = $plain -replace '\s', '' }
    if ($key -eq "DATABASE_URL" -and $plain -match "^psql\s+'?(.+?)'?$") { $plain = $Matches[1] }
    if ($plain) { Set-Value $key $plain; Write-Host "  saved $key" -ForegroundColor Green }
    else { Write-Host "  kept $key" }
}

[IO.File]::WriteAllLines($envPath, $lines, (New-Object Text.UTF8Encoding $false))
Write-Host ""
Write-Host "Done. .env updated. Go back to Claude and say: test again" -ForegroundColor Cyan
