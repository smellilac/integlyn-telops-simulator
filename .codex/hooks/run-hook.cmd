@echo off
setlocal
set "NoDefaultCurrentDirectoryInExePath=1"
set "TELOPS_HOOK_SCRIPT=%~dp0run-hook.ps1"
set "TELOPS_HOOK_MODE=%~1"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command "$ErrorActionPreference = 'Stop'; $env:PATH = (($env:PATH -split ';') -match '^[A-Za-z]:[\\/]|^\\\\') -join ';'; $launcher = Get-Command pwsh.exe -CommandType Application | Select-Object -First 1; & $launcher.Source -NoLogo -NoProfile -NonInteractive -File $env:TELOPS_HOOK_SCRIPT $env:TELOPS_HOOK_MODE; exit $LASTEXITCODE"
if errorlevel 1 goto failed
exit /b 0

:failed
if not "%~1"=="PreToolUse" exit /b 2
echo {"decision":"block","reason":"Simulator hook failed to start or finish. Check PowerShell 7, script policy and Python 3.12+."}
exit /b 0
