# Project-local offline driver. No ADB, fastboot, download or deployment commands.
[CmdletBinding()]
param(
    [Parameter(Position=0)]
    [ValidateSet('list','check','build','test','verify')]
    [string]$Action = 'list',
    [string]$RunName,
    [string]$SecondRunName,
    [switch]$Full
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot 'toolchain\local\python310\python.exe'
$sdk = Join-Path $PSScriptRoot 'toolchain\local\android-sdk'
$names = @('product','vendor-b','odm-b','system-b','system-ext-b')
$envNames = @('LIBUNICORN_PATH','VRX_ANDROID_SDK','TEMP','TMP','PYTHONHOME','PYTHONPATH','PYTHONDONTWRITEBYTECODE')
$saved = @{}
foreach ($key in $envNames) { $saved[$key] = [Environment]::GetEnvironmentVariable($key,'Process') }

function Invoke-VrxLocalPython {
    param([string[]]$Arguments)
    & $python -I -B @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Offline step failed with exit code $LASTEXITCODE ($($Arguments[0]))" }
}

Push-Location -LiteralPath $PSScriptRoot
try {
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Local Python missing. See docs/LOCAL_PYTHON.md.' }
    if ($PSScriptRoot -match '[^\x20-\x7E]') { throw 'Use an ASCII project path.' }
    if ($Full -and $Action -ne 'check') { throw 'Use -Full only with check.' }
    $env:LIBUNICORN_PATH = $null
    $env:PYTHONHOME = $null
    $env:PYTHONPATH = $null
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:VRX_ANDROID_SDK = $sdk
    $env:TEMP = [IO.Directory]::CreateDirectory((Join-Path $PSScriptRoot 'out\temp')).FullName
    $env:TMP = $env:TEMP
    switch ($Action) {
        'list' { Invoke-VrxLocalPython @('tools/build_sources.py','--list') }
        'check' {
            Invoke-VrxLocalPython @('tools/stage_python_runtime.py','--verify')
            Invoke-VrxLocalPython @('tools/stage_android_sdk.py')
            Invoke-VrxLocalPython @('tools/index_reference.py','--no-html')
            if ($Full) {
                Invoke-VrxLocalPython @('tools/factory_inputs.py')
                Invoke-VrxLocalPython @('tools/stage_manual_reference.py')
                Invoke-VrxLocalPython @('tools/index_reference.py','--no-html','--check-files')
                & (Join-Path $PSScriptRoot 'tools\archive_device_keystores.ps1')
            }
        }
        'test' {
            foreach ($folder in @('tests','tests/v365_ab_reference','tests/v365_driver')) {
                Invoke-VrxLocalPython @('-m','unittest','discover','-s',$folder)
            }
        }
        'build' {
            if (!$RunName) { throw 'Supply -RunName with a fresh build name.' }
            Invoke-VrxLocalPython (@('tools/build_sources.py','--lanes') + $names + @('--sdk-root',$sdk,'--run-name',$RunName))
        }
        'verify' {
            if (!$RunName -or !$SecondRunName -or $RunName -eq $SecondRunName) { throw 'Two different build names required.' }
            foreach ($tag in @($RunName,$SecondRunName)) {
                if ($tag -cnotmatch '^[a-z0-9][a-z0-9_-]*$') { throw 'Invalid run name.' }
            }
            foreach ($folder in @('product','vendor_b','odm_b','system_b','system_ext_b')) {
                $partition = if ($folder -eq 'product') {'product_b'} else {$folder}
                Invoke-VrxLocalPython @('tools/verify_b_image_pair.py',$partition,"out/$folder/source-$RunName","out/$folder/source-$SecondRunName")
            }
        }
    }
} finally {
    foreach ($key in $envNames) { [Environment]::SetEnvironmentVariable($key,$saved[$key],'Process') }
    Pop-Location
}
