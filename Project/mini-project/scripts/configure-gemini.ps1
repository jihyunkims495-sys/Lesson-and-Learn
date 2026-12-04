$ErrorActionPreference = 'Stop'
$taskProject = Split-Path -Parent $PSScriptRoot
$taskTarget = Join-Path $taskProject '.env.local'
git -C $taskProject check-ignore --quiet -- .env.local
if ($LASTEXITCODE -ne 0) { throw 'The credential target must be ignored by Git.' }
if ((Test-Path -LiteralPath $taskTarget) -and ((Get-Item -LiteralPath $taskTarget -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'Refusing a symbolic-link credential target.'
}
$taskSecret = Read-Host 'Paste your Gemini API key (input is hidden)' -AsSecureString
$taskPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($taskSecret)
try {
    $taskValue = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($taskPointer)
    if ([string]::IsNullOrWhiteSpace($taskValue) -or $taskValue.Length -lt 20 -or $taskValue -match '\s') {
        throw 'The key is empty or has an invalid format. Nothing was saved.'
    }
    $taskContent = if (Test-Path -LiteralPath $taskTarget) { [IO.File]::ReadAllText($taskTarget) } else { '' }
    if ($taskContent -match '(?m)^GEMINI_API_KEY=') {
        $taskContent = [regex]::Replace($taskContent, '(?m)^GEMINI_API_KEY=.*$', [System.Text.RegularExpressions.MatchEvaluator]{ param($match) 'GEMINI_API_KEY=' + $taskValue })
    } else {
        $taskContent = $taskContent.TrimEnd() + "`nGEMINI_API_KEY=$taskValue`n"
    }
    [IO.File]::WriteAllText($taskTarget, $taskContent, [Text.UTF8Encoding]::new($false))
    Write-Output 'GEMINI_API_KEY saved securely. Restart the app to use it.'
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($taskPointer)
    $taskValue = $null
    $taskContent = $null
    $taskSecret.Dispose()
}
