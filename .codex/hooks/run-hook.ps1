$ErrorActionPreference = 'Stop'
try {
    # Probe outside the event stream. Read stdin once, after finding Python.
    $candidates = @(
        @{ Name = 'py.exe'; Arguments = @('-3') }
        @{ Name = 'python.exe'; Arguments = @() }
        @{ Name = 'python3.exe'; Arguments = @() }
        @{ Name = 'uv.exe'; Arguments = @('run', '--offline', '--no-python-downloads', '--no-project', '--python', '>=3.12', 'python') }
    )
    foreach ($candidate in $candidates) {
        $launcher = Get-Command $candidate.Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (!$launcher) { continue }
        $pythonArgs = $candidate.Arguments
        & $launcher.Source @pythonArgs -I -B -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>$null
        if ($LASTEXITCODE -ne 0) { continue }
        $utf8 = New-Object System.Text.UTF8Encoding($false)
        [Console]::InputEncoding = $utf8
        [Console]::OutputEncoding = $utf8
        $OutputEncoding = $utf8
        $eventData = [Console]::In.ReadToEnd()
        $adapterArgs = @('--trusted-hook')
        if ($args[0] -eq 'PreToolUse') { $adapterArgs += '--pre-tool-use' }
        $eventData | & $launcher.Source @pythonArgs -I -B -X utf8 (Join-Path $PSScriptRoot 'adapter.py') @adapterArgs
        if ($LASTEXITCODE -eq 0) { exit 0 }
        exit 2
    }
    [Console]::Error.WriteLine('Simulator hook blocked. Provide Python 3.12+ via py, python, or an installed uv interpreter.')
} catch {
    [Console]::Error.WriteLine('Simulator hook blocked. Check native Python, PowerShell script policy, and checkout permissions.')
}
exit 2
