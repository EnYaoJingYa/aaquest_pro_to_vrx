# Local build driver. Only the explicit Quest ART backend uses USB ADB.
[CmdletBinding()]
param(
    [Parameter(Position=0)]
    [ValidateSet('list','scripts','plan','check','build','test','verify')]
    [string]$Action = 'list',
    [ValidateNotNullOrEmpty()]
    [string[]]$Target,
    [ValidatePattern('^[a-z0-9_-]+\.img$')]
    [string]$Image,
    [switch]$IncludeStock,
    [ValidateSet('windows','quest')]
    [string]$ArtBackend = 'windows',
    [string]$Search,
    [switch]$Json,
    [string]$RunName,
    [string]$SecondRunName,
    [switch]$Full
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot 'toolchain\local\python310\python.exe'
$sdk = Join-Path $PSScriptRoot 'toolchain\local\android-sdk'
$images = @('product-b','vendor-b','odm-b','system-b','system-ext-b')
$envNames = @('LIBUNICORN_PATH','VRX_ANDROID_SDK','TEMP','TMP','PYTHONHOME','PYTHONPATH','PYTHONDONTWRITEBYTECODE')
$saved = @{}
foreach ($key in $envNames) { $saved[$key] = [Environment]::GetEnvironmentVariable($key,'Process') }

function Invoke-VrxLocalPython {
    param([string[]]$Arguments)
    & $python -I -B @Arguments
    if ($LASTEXITCODE -ne 0) { throw "脚本 $($Arguments[0]) 退出码 $LASTEXITCODE" }
}

function Show-VrxIndex {
    param([string[]]$Arguments)
    $lines = & $python -I -B @Arguments
    if ($LASTEXITCODE -ne 0) { throw ($lines -join ' ') }
    $rows = @($lines | ConvertFrom-Json)
    if ($Search) {
        $rows = @($rows | Where-Object {
            ($_.PSObject.Properties.Value -join ' ').Contains($Search, [StringComparison]::OrdinalIgnoreCase)
        })
    }
    if (!$rows.Count) { throw "未找到匹配项 $Search" }
    if ($Json) {
        ConvertTo-Json -InputObject $rows -Depth 5
        return
    }
    foreach ($row in $rows) {
        if ($Action -eq 'scripts') {
            '{0}  {1}' -f $row.script, $row.usage
        } else {
            $deps = if ($row.depends_on.Count) { '  依赖 ' + ($row.depends_on -join ', ') } else { '' }
            '{0,-27} {1}{2}' -f $row.lane, $row.description, $deps
        }
    }
}

Push-Location -LiteralPath $PSScriptRoot
try {
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw '缺少项目 Python，请查阅 docs/LOCAL_PYTHON.md' }
    if ($PSScriptRoot -match '[^\x20-\x7E]') { throw '工程路径须为 ASCII' }
    if ($Full -and $Action -ne 'check') { throw '-Full 仅用于 check' }
    if ($Search -and $Action -notin 'list','scripts') { throw '-Search 仅用于 list 或 scripts' }
    if ($Json -and $Action -notin 'list','scripts','plan') { throw '-Json 仅用于 list、scripts 或 plan' }
    if ($RunName -and $Action -notin 'build','verify') { throw '-RunName 仅用于 build 或 verify' }
    if ($SecondRunName -and $Action -ne 'verify') { throw '-SecondRunName 仅用于 verify' }
    if ($Target -and $Action -notin 'plan','build','verify') { throw '-Target 仅用于 plan、build 或 verify' }
    if ($Image -and ($Target -or $Action -ne 'build')) { throw '-Image 只能单独用于 build' }
    if ($IncludeStock) {
        if ($Action -notin 'build','plan' -or $Image -or ($Target -and ($Target.Count -ne 1 -or $Target[0] -ne 'firmware'))) {
            throw '-IncludeStock 仅适用于完整固件的 build 或 plan'
        }
        $Target = @('firmware-stock')
    }
    if ($Image -ceq 'super.img') {
        $Target = @('super-b')
        $Image = $null
    }
    if (!$Target) {
        if ($Action -in 'plan','build') { $Target = @('firmware') } else { $Target = $images }
    }
    if ($Action -eq 'build' -and !$RunName) {
        $RunName = 'run-' + [guid]::NewGuid().ToString('N').Substring(0, 10)
        Write-Host "运行名 $RunName"
    }
    foreach ($name in $Target) {
        if ($name -cnotmatch '^[a-z0-9][a-z0-9-]*$') { throw "无效目标 $name" }
        if ($Action -eq 'verify' -and $name -cnotin $images) { throw "verify 仅支持整图目标 $images" }
    }
    if (($Target | Sort-Object -Unique | Measure-Object).Count -ne $Target.Count) { throw '目标不能重复' }
    foreach ($tag in @($RunName,$SecondRunName)) {
        if ($tag -and $tag -cnotmatch '^[a-z0-9][a-z0-9-]{0,20}$') { throw "无效运行名 $tag" }
    }
    if ($Action -eq 'build' -and ($Target -contains 'camera-backend' -or $Target -contains 'camera-service')) {
        throw '独立私有头文件需要直接调用 build_sources.py 并指定 --private-camera-root。常规构建请用 camera-from-persist。'
    }
    $env:LIBUNICORN_PATH = $null
    $env:PYTHONHOME = $null
    $env:PYTHONPATH = $null
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:VRX_ANDROID_SDK = $sdk
    if ($Action -in 'check','test','build') {
        $env:TEMP = [IO.Directory]::CreateDirectory((Join-Path $PSScriptRoot 'out\temp')).FullName
        $env:TMP = $env:TEMP
    }
    switch ($Action) {
        'list' { Show-VrxIndex @('tools/build_sources.py','--list') }
        'scripts' { Show-VrxIndex @('tools/build_sources.py','--scripts') }
        'plan' { Show-VrxIndex (@('tools/build_sources.py','--plan','--lanes') + $Target) }
        'check' {
            Invoke-VrxLocalPython @('tools/stage_python_runtime.py','--verify')
            Invoke-VrxLocalPython @('tools/stage_android_sdk.py')
            Invoke-VrxLocalPython @('tools/index_reference.py','--no-html')
            if ($Full) {
                Invoke-VrxLocalPython @('tools/verify_factory_inputs.py')
                Invoke-VrxLocalPython @('tools/stage_manual_reference.py')
                Invoke-VrxLocalPython @('tools/index_reference.py','--no-html','--check-files')
                & (Join-Path $PSScriptRoot 'tools\archive_device_keystores.ps1')
            }
        }
        'test' {
            foreach ($folder in @('tests','tests/stock_partitions','tests/offline_components',
                    'tests/system_ext_b_staging_validator','src/system_recovery/imu_library',
                    'src/system_ext/pose_gateway','src/system_recovery/camera_catalog',
                    'recipes/images/system_ext_b','recipes/images/odm_apex','recipes/images/odm_b')) {
                Invoke-VrxLocalPython @('-m','unittest','discover','-s',$folder)
            }
        }
        'build' {
            if ($Image) {
                if ($Image -cmatch '^(system|system_ext|product|vendor|odm)(?:_[ab])?\.img$') {
                    $lane = $Matches[1].Replace('_','-') + '-b'
                    Invoke-VrxLocalPython @('tools/build_sources.py','--lanes',$lane,'--sdk-root',$sdk,'--run-name',$RunName,'--art-backend',$ArtBackend)
                }
                Invoke-VrxLocalPython @('tools/build_firmware.py','--image',$Image,'--run-name',$RunName)
                return
            }
            if (!$RunName) { throw '请用 -RunName 提供未用过的运行名' }
            Invoke-VrxLocalPython (@('tools/build_sources.py','--lanes') + $Target + @('--sdk-root',$sdk,'--run-name',$RunName,'--art-backend',$ArtBackend))
        }
        'verify' {
            if (!$RunName -or $RunName -eq $SecondRunName) { throw '请指定运行名，第二轮可选且必须不同' }
            foreach ($name in $Target) {
                $partition = $name.Replace('-', '_')
                $folder = if ($partition -eq 'product_b') {'product'} else {$partition}
                $validation = @('tools/verify_b_image_pair.py','--development',$partition,"out/$folder/source-$RunName")
                if ($SecondRunName) { $validation += "out/$folder/source-$SecondRunName" }
                Invoke-VrxLocalPython $validation
            }
        }
    }
} finally {
    foreach ($key in $envNames) { [Environment]::SetEnvironmentVariable($key,$saved[$key],'Process') }
    Pop-Location
}
