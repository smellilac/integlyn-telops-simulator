@echo off
setlocal
set "NoDefaultCurrentDirectoryInExePath=1"
set "hook_pwsh="
for %%I in (pwsh.exe) do set "hook_pwsh=%%~$PATH:I"
if not defined hook_pwsh (
    >&2 echo Simulator hook blocked. PowerShell 7 is unavailable on PATH.
    goto failed
)
"%hook_pwsh%" -NoLogo -NoProfile -NonInteractive -File "%~dp0run-hook.ps1" "%~1"
if errorlevel 1 goto failed
exit /b 0

:failed
if not "%~1"=="PreToolUse" exit /b 2
echo {"decision":"block","reason":"Simulator hook failed to start or finish. Check PowerShell 7, script policy and Python 3.12+."}
exit /b 0
