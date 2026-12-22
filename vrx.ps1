[CmdletBinding()]
param(
    [ValidateSet('inspect','build','native','verify-inputs','assembly','policy')]
    [string]$Action = 'inspect',
    [ValidateSet('product_b','system_b','system_ext_b','vendor_b','odm_b')]
    [string[]]$Image
)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot 'toolchain\local\python310\python.exe'
if ($Image -and $Action -ne 'build') { throw '-Image requires build' }
if ($Action -eq 'verify-inputs') {
    & $python -I -B (Join-Path $PSScriptRoot 'tools\verify_factory_inputs.py')
} else {
    & $python -I -B (Join-Path $PSScriptRoot 'tools\firmware.py') $Action @Image
}
exit $LASTEXITCODE
