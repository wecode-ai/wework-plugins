$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$scriptDirectory = $PSScriptRoot
. ([System.IO.Path]::Combine($scriptDirectory, 'invoke-dws.ps1'))
$dwsExitCode = -1
Invoke-NativeCommand `
    -Command { & ([System.IO.Path]::Combine($scriptDirectory, 'run-dws.ps1')) plugin-health } `
    -ExitCode ([ref]$dwsExitCode)
exit $dwsExitCode
