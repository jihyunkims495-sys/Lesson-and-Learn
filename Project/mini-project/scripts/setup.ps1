$ErrorActionPreference = 'Stop'
$taskProject = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$taskTarget = Join-Path $taskProject '.env.local'

function Assert-SafeConfigurationTarget {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw 'Git is required to verify that credentials will stay untracked.'
    }
    $taskTracked = @(git -C $taskProject ls-files -- .env.local)
    if ($LASTEXITCODE -ne 0 -or $taskTracked.Count -ne 0) {
        throw 'The configuration target must not be tracked by Git.'
    }
    git -C $taskProject check-ignore --quiet -- .env.local
    if ($LASTEXITCODE -ne 0) {
        throw 'The configuration target must be ignored by Git.'
    }
    $taskInspect = $taskTarget
    while ($taskInspect) {
        $taskItem = Get-Item -LiteralPath $taskInspect -Force -ErrorAction SilentlyContinue
        if ($taskItem) {
            if ($taskItem.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Refusing a symbolic-link or reparse-point configuration path.'
            }
            if ($taskInspect -eq $taskTarget -and $taskItem.PSIsContainer) {
                throw 'The configuration target must be a regular file.'
            }
        }
        $taskInspect = Split-Path -Parent $taskInspect
    }
}

function Get-ConfigurationValue([string]$Content, [string]$Name) {
    $taskPattern = '(?m)^\s*(?:export\s+)?' + [regex]::Escape($Name) + '\s*=([^\r\n]*)'
    $taskMatches = [regex]::Matches($Content, $taskPattern)
    if ($taskMatches.Count -eq 0) { return '' }
    $taskValue = $taskMatches[$taskMatches.Count - 1].Groups[1].Value.Trim()
    if ($taskValue.Length -ge 2 -and (
        ($taskValue.StartsWith('"') -and $taskValue.EndsWith('"')) -or
        ($taskValue.StartsWith("'") -and $taskValue.EndsWith("'"))
    )) {
        return $taskValue.Substring(1, $taskValue.Length - 2)
    }
    return $taskValue
}

function Set-ConfigurationValue([string]$Content, [string]$Name, [string]$Value) {
    if ($Value -match '[\r\n\x00]') { throw 'Configuration values must be single-line text.' }
    $taskEncoded = if ($Value -match '^[A-Za-z0-9_./:@%?&=+,-]+$') {
        $Value
    } else {
        "'" + $Value.Replace('\', '\\').Replace("'", "\'") + "'"
    }
    $taskPattern = '(?m)^\s*(?:export\s+)?' + [regex]::Escape($Name) + '\s*=[^\r\n]*'
    $taskEntry = $Name + '=' + $taskEncoded
    if ([regex]::IsMatch($Content, $taskPattern)) {
        return [regex]::Replace($Content, $taskPattern,
            [Text.RegularExpressions.MatchEvaluator]{ param($match) $taskEntry })
    }
    return $Content.TrimEnd([char[]]"`r`n") + [Environment]::NewLine + $taskEntry + [Environment]::NewLine
}

function Read-MaskedApiKey([string]$Label) {
    $taskSecure = Read-Host "$Label API key (input is hidden)" -AsSecureString
    $taskPointer = [IntPtr]::Zero
    try {
        $taskPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($taskSecure)
        $taskPlain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($taskPointer).Trim()
        if ($taskPlain.Length -lt 20 -or $taskPlain -notmatch '^[A-Za-z0-9_-]+$') {
            throw 'The supplied key has an invalid format. Nothing was saved.'
        }
        return $taskPlain
    } finally {
        if ($taskPointer -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($taskPointer)
        }
        $taskPlain = $null
        $taskSecure.Dispose()
    }
}

Assert-SafeConfigurationTarget
$taskContent = ''
$taskPassword = $null
$taskDatabaseUrl = $null
try {
    if (Test-Path -LiteralPath $taskTarget -PathType Leaf) {
        $taskContent = [IO.File]::ReadAllText($taskTarget)
    }
    foreach ($taskKey in @('GEMINI_API_KEY', 'OPENAI_API_KEY')) {
        if ([string]::IsNullOrWhiteSpace((Get-ConfigurationValue $taskContent $taskKey))) {
            $taskLabel = if ($taskKey -eq 'GEMINI_API_KEY') { 'Gemini' } else { 'OpenAI' }
            $taskKeyValue = Read-MaskedApiKey $taskLabel
            $taskContent = Set-ConfigurationValue $taskContent $taskKey $taskKeyValue
            $taskKeyValue = $null
        } else {
            Write-Output "$taskKey is already configured; its value was preserved."
        }
    }

    $taskPassword = Get-ConfigurationValue $taskContent 'POSTGRES_PASSWORD'
    $taskDatabaseUrl = Get-ConfigurationValue $taskContent 'DATABASE_URL'
    if ([string]::IsNullOrWhiteSpace($taskPassword)) {
        if (-not [string]::IsNullOrWhiteSpace($taskDatabaseUrl)) {
            $taskUri = $null
            if (-not [Uri]::TryCreate($taskDatabaseUrl, [UriKind]::Absolute, [ref]$taskUri) -or
                $taskUri.Scheme -notin @('postgres', 'postgresql') -or
                $taskUri.Host -notin @('127.0.0.1', 'localhost') -or
                $taskUri.Port -ne 5545 -or $taskUri.AbsolutePath -ne '/voice_mail') {
                throw 'Existing database configuration is incomplete. Supply matching local database credentials before rerunning setup.'
            }
            $taskUserInfo = $taskUri.UserInfo -split ':', 2
            if ($taskUserInfo.Count -ne 2 -or $taskUserInfo[0] -ne 'voice_mail') {
                throw 'Existing database configuration is incomplete. No settings were changed.'
            }
            $taskPassword = [Uri]::UnescapeDataString($taskUserInfo[1])
            if ([string]::IsNullOrWhiteSpace($taskPassword)) {
                throw 'Existing database configuration has no password. No settings were changed.'
            }
        } else {
            $taskRandom = [Security.Cryptography.RandomNumberGenerator]::Create()
            try {
                $taskBytes = New-Object byte[] 32
                $taskRandom.GetBytes($taskBytes)
                $taskPassword = -join ($taskBytes | ForEach-Object { $_.ToString('x2') })
                [Array]::Clear($taskBytes, 0, $taskBytes.Length)
            } finally {
                $taskRandom.Dispose()
            }
        }
        $taskContent = Set-ConfigurationValue $taskContent 'POSTGRES_PASSWORD' $taskPassword
    }
    if ([string]::IsNullOrWhiteSpace($taskDatabaseUrl)) {
        $taskDatabaseUrl = 'postgresql://voice_mail:{0}@127.0.0.1:5545/voice_mail' -f [Uri]::EscapeDataString($taskPassword)
        $taskContent = Set-ConfigurationValue $taskContent 'DATABASE_URL' $taskDatabaseUrl
    }
    foreach ($taskDefault in @{
        GEMINI_AUDIO_MODEL = 'gemini-3.6-flash'
        OPENAI_TEXT_MODEL = 'gpt-4.1-mini'
    }.GetEnumerator()) {
        if ([string]::IsNullOrWhiteSpace((Get-ConfigurationValue $taskContent $taskDefault.Key))) {
            $taskContent = Set-ConfigurationValue $taskContent $taskDefault.Key $taskDefault.Value
        }
    }

    Assert-SafeConfigurationTarget
    [IO.File]::WriteAllText($taskTarget, $taskContent, [Text.UTF8Encoding]::new($false))
    Write-Output 'Setup complete. Keys and database credentials were saved without displaying their values.'
    Write-Output 'Next: powershell -ExecutionPolicy Bypass -File scripts/start.ps1'
} finally {
    $taskContent = $null
    $taskPassword = $null
    $taskDatabaseUrl = $null
    $taskUri = $null
    $taskUserInfo = $null
    $taskKeyValue = $null
}
