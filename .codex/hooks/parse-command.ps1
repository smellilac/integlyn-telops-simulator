# Inspect the PowerShell grammar without evaluating the incoming command.
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = [Console]::InputEncoding
$tokens = $null
$errors = $null
$script = [System.Management.Automation.Language.Parser]::ParseInput([Console]::In.ReadToEnd(), [ref]$tokens, [ref]$errors)
if ($errors.Count -or $script.ParamBlock -or $script.BeginBlock -or $script.ProcessBlock -or $script.UsingStatements.Count) { exit 2 }

# File edits use apply_patch. Stateful or dynamic PowerShell needs a reviewed
# entry point so the hook can assess literal commands in the actual workdir.
$commands = [System.Collections.Generic.List[object]]::new()
foreach ($statement in $script.EndBlock.Statements) {
    if ($statement -isnot [System.Management.Automation.Language.PipelineAst]) { exit 2 }
    foreach ($element in $statement.PipelineElements) {
        if ($element -isnot [System.Management.Automation.Language.CommandAst] -or $element.Redirections.Count) { exit 2 }
        if ($element.InvocationOperator -notin @('Unknown', 'Ampersand')) { exit 2 }
        $name = $element.GetCommandName()
        if (!$name) { exit 2 }
        $leaf = [System.IO.Path]::GetFileNameWithoutExtension($name).ToLowerInvariant()
        $native = @('git', 'gh', 'dotnet', 'docker', 'py', 'python', 'python3', 'uv', 'codex', 'rg', 'node', 'npm')
        $read = @('get-location', 'get-content', 'get-childitem', 'get-command', 'get-item', 'test-path', 'select-string')
        if ($leaf -notin $native -and $leaf -notin $read) { exit 2 }
        $words = [System.Collections.Generic.List[string]]::new()
        $words.Add($name)
        foreach ($arg in $element.CommandElements | Select-Object -Skip 1) {
            if ($arg -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
                $words.Add($arg.Value)
            } elseif ($arg -is [System.Management.Automation.Language.CommandParameterAst] -and !$arg.Argument) {
                $words.Add($arg.Extent.Text)
            } elseif ($arg -is [System.Management.Automation.Language.ConstantExpressionAst]) {
                $words.Add($arg.Extent.Text)
            } else {
                exit 2
            }
        }
        if ($leaf -in $read -and ($words | Where-Object { $_ -match '^[^:]+:' -and $_ -notmatch '^[A-Za-z]:[\\/]' })) { exit 2 }
        $commands.Add($words.ToArray())
    }
}
ConvertTo-Json -InputObject $commands.ToArray() -Compress -Depth 3
