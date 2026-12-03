param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$DwsArguments
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$scriptDirectory = $PSScriptRoot
. ([System.IO.Path]::Combine($scriptDirectory, 'invoke-dws.ps1'))
$dwsExitCode = -1
Invoke-NativeCommand `
    -Command {
        & ([System.IO.Path]::Combine($scriptDirectory, 'run-python.ps1')) `
            -ScriptPath ([System.IO.Path]::Combine($scriptDirectory, 'dws.py')) @DwsArguments
    } `
    -ExitCode ([ref]$dwsExitCode)
exit $dwsExitCode
