# Inspect the PowerShell grammar without evaluating the incoming command.
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = [Console]::InputEncoding
$tokens = $null
$errors = $null
$script = [System.Management.Automation.Language.Parser]::ParseInput([Console]::In.ReadToEnd(), [ref]$tokens, [ref]$errors)
if ($errors.Count -or $script.ParamBlock -or $script.BeginBlock -or $script.ProcessBlock -or
    $script.CleanBlock -or $script.DynamicParamBlock -or $script.UsingStatements.Count -or
    $script.EndBlock.Traps.Count) { exit 10 }

# File edits use apply_patch. Stateful or dynamic PowerShell needs a reviewed
# entry point so the hook can assess literal commands in the actual workdir.
$commands = [System.Collections.Generic.List[object]]::new()
foreach ($statement in $script.EndBlock.Statements) {
    if ($statement -isnot [System.Management.Automation.Language.PipelineAst] -or $statement.Background) { exit 11 }
    $filterSeen = $false
    foreach ($element in $statement.PipelineElements) {
        if ($element.Redirections.Count) { exit 12 }
        # Only standalone diagnostics. Never substitute variables into a path or command.
        if ($element -is [System.Management.Automation.Language.CommandExpressionAst] -and
            $statement.PipelineElements.Count -eq 1 -and
            $element.Extent.Text -in @('$PSVersionTable', '$PSVersionTable.PSVersion', '$PWD.Path', '$env:PATH', '$PSHOME')) {
            # Keep the stage visible to the standalone publication check.
            $commands.Add(@($element.Extent.Text))
            continue
        }
        if ($element -isnot [System.Management.Automation.Language.CommandAst] -or
            $element.InvocationOperator -notin @('Unknown', 'Ampersand')) { exit 13 }
        $name = $element.GetCommandName()
        if (!$name) { exit 13 }
        $leaf = [System.IO.Path]::GetFileNameWithoutExtension($name).ToLowerInvariant()
        # Only literal Bash invocations reach the adapter's exact command list.
        if ($leaf -eq 'bash' -and ($name -cnotin @('bash', 'bash.exe') -or
            $statement.PipelineElements.Count -ne 1 -or $script.EndBlock.Statements.Count -ne 1)) { exit 14 }
        $native = @('bash', 'git', 'gh', 'dotnet', 'docker', 'py', 'python', 'python3', 'uv', 'codex', 'rg', 'node', 'npm')
        $read = @('get-location', 'get-content', 'get-childitem', 'get-command', 'get-item', 'test-path', 'select-string')
        $filters = @('Select-Object', 'Sort-Object', 'Measure-Object', 'Where-Object',
                     'Format-Table', 'Format-List', 'Out-String', 'ConvertTo-Json')
        $filterStage = $name -in $filters -and $element -ne $statement.PipelineElements[0]
        if ($filterSeen -and !$filterStage) { exit 17 }
        $filterSeen = $filterStage
        if ($leaf -notin $native -and $leaf -notin $read -and !$filterStage) { exit 14 }
        $words = [System.Collections.Generic.List[string]]::new()
        $words.Add($name)
        foreach ($arg in $element.CommandElements | Select-Object -Skip 1) {
            if ($arg -is [System.Management.Automation.Language.ArrayLiteralAst] -and
                ($filterStage -or $name -eq 'Get-Command')) {
                foreach ($item in $arg.Elements) {
                    if ($item -isnot [System.Management.Automation.Language.StringConstantExpressionAst]) { exit 15 }
                    $words.Add($item.Value)
                }
            } elseif ($arg -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
                $words.Add($arg.Value)
            } elseif ($arg -is [System.Management.Automation.Language.CommandParameterAst] -and !$arg.Argument) {
                $words.Add($arg.Extent.Text)
            } elseif ($arg -is [System.Management.Automation.Language.ConstantExpressionAst]) {
                $words.Add($arg.Extent.Text)
            } else {
                exit 15
            }
        }
        if ($leaf -in $read -and ($words | Where-Object { $_ -match '^[^:]+:' -and $_ -notmatch '^[A-Za-z]:[\\/]' })) { exit 16 }
        $commands.Add($words.ToArray())
    }
}
ConvertTo-Json -InputObject $commands.ToArray() -Compress -Depth 3
