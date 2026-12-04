param(
    [string]$Text = 'Please email Alex at alex at example dot com. Ask Alex to review the budget proposal by Friday at three P M. Request a short confirmation once the review is done.'
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$taskUploadDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'uploads'
New-Item -ItemType Directory -Path $taskUploadDir -Force | Out-Null
$taskSamplePath = Join-Path $taskUploadDir 'demo-voice.wav'
$taskSynth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $taskSynth.SelectVoice('Microsoft Zira Desktop')
    $taskSynth.SetOutputToWaveFile($taskSamplePath)
    $taskSynth.Speak($Text)
} finally {
    $taskSynth.Dispose()
}
Write-Output "Sample audio created: $taskSamplePath"
