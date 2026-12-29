# Local build driver. Only the explicit Quest ART backend uses USB ADB.
[CmdletBinding()]
param(
    [Parameter(Position=0)]
    [ValidateSet('list','scripts','plan','check','build','test','verify','import-assets')]
    [string]$Action = 'list',
    [ValidateNotNullOrEmpty()]
    [string[]]$Target,
    [ValidatePattern('^[a-z0-9_-]+\.img$')]
    [string]$Image,
    [switch]$IncludeStock,
    [ValidateSet('windows','quest')]
    [string]$ArtBackend = 'windows',
    [ValidateSet('open-dev','secure')]
    [string]$AdbMode = 'open-dev',
    [ValidateRange(0, 64)]
    [int]$Jobs = 0,
    [string]$Search,
    [switch]$Json,
    [string]$RunName,
    [string]$SecondRunName,
    [switch]$Full,
    [string]$Archive,
    [switch]$Force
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

function Get-VrxFileSha256 {
    param([Parameter(Mandatory)][string]$Path)
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
    try {
        $hash = [System.Security.Cryptography.IncrementalHash]::CreateHash(
            [System.Security.Cryptography.HashAlgorithmName]::SHA256)
        try {
            $buffer = [byte[]]::new(8MB)
            [int64]$done = 0
            $lastReport = [DateTime]::MinValue
            while (($read = $stream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $hash.AppendData($buffer, 0, $read)
                $done += $read
                $now = [DateTime]::UtcNow
                if (($now - $lastReport).TotalSeconds -ge 2) {
                    $percent = if ($stream.Length -gt 0) { [Math]::Min(100, [int](100 * $done / $stream.Length)) } else { 100 }
                    Write-Progress -Activity '校验资源包' `
                        -Status ("{0:N2} / {1:N2} GiB" -f ($done / 1GB), ($stream.Length / 1GB)) `
                        -PercentComplete $percent
                    $lastReport = $now
                }
            }
            $digest = $hash.GetHashAndReset()
        } finally {
            $hash.Dispose()
        }
    } finally {
        $stream.Dispose()
    }
    Write-Progress -Activity '校验资源包' -Completed
    return ([System.BitConverter]::ToString($digest)).Replace('-', '').ToLowerInvariant()
}

function Import-VrxDeveloperAssets {
    param([string]$RequestedArchive, [bool]$Overwrite)
    $manifestPath = Join-Path $PSScriptRoot 'manifests\developer-assets.json'
    if (!(Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw '缺少 manifests/developer-assets.json，无法核对资源包身份'
    }
    $manifest = Get-Content -Raw -LiteralPath $manifestPath | ConvertFrom-Json
    if ($manifest.schema -ne 1 -or !$manifest.archive -or !$manifest.sha256 -or [int64]$manifest.bytes -le 0) {
        throw 'manifests/developer-assets.json 格式无效'
    }
    $candidates = @()
    if ($RequestedArchive) {
        if ([System.IO.Path]::IsPathRooted($RequestedArchive)) {
            $candidates += $RequestedArchive
        } else {
            $candidates += Join-Path $PSScriptRoot $RequestedArchive
        }
    } else {
        if ($env:VRX_DEV_ASSET_ARCHIVE) { $candidates += $env:VRX_DEV_ASSET_ARCHIVE }
        $candidates += Join-Path $PSScriptRoot $manifest.archive
        $candidates += Join-Path (Split-Path -Parent $PSScriptRoot) $manifest.archive
    }
    $archivePath = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    if (!$archivePath) {
        throw "未找到资源包 $($manifest.archive)。请从百度网盘下载后用 -Archive 指定路径。"
    }
    $archivePath = [System.IO.Path]::GetFullPath($archivePath)
    $item = Get-Item -LiteralPath $archivePath
    if ($item.Length -ne [int64]$manifest.bytes) {
        throw "资源包大小不匹配：$($item.Length) != $($manifest.bytes)"
    }
    Write-Host '正在校验资源包 SHA-256...'
    $actualHash = Get-VrxFileSha256 $archivePath
    if ($actualHash -ne ([string]$manifest.sha256).ToLowerInvariant()) {
        throw "资源包 SHA-256 不匹配：$actualHash"
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [System.IO.Compression.ZipFile]::OpenRead($archivePath)
    try {
        $root = [System.IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
        $seen = 0
        $written = 0
        $skipped = 0
        foreach ($entry in $zip.Entries) {
            $relative = $entry.FullName.Replace('\', '/')
            if (!$relative -or $relative.EndsWith('/')) { continue }
            if ($relative.StartsWith('/') -or $relative.Contains(':') -or $relative -match '(^|/)\.\.(/|$)') {
                throw "资源包包含不安全路径：$relative"
            }
            if (!($relative.StartsWith('inputs/', [StringComparison]::Ordinal) -or
                  $relative.StartsWith('toolchain/local/', [StringComparison]::Ordinal) -or
                  $relative.StartsWith('reference/local/', [StringComparison]::Ordinal))) {
                throw "资源包包含未允许的路径：$relative"
            }
            $nativeRelative = $relative.Replace('/', [System.IO.Path]::DirectorySeparatorChar)
            $destination = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot $nativeRelative))
            if (!$destination.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) {
                throw "资源包目标越界：$relative"
            }
            $seen++
            if (Test-Path -LiteralPath $destination -PathType Leaf) {
                if (!$Overwrite) {
                    $skipped++
                    continue
                }
                [System.IO.File]::Delete($destination)
            } elseif (Test-Path -LiteralPath $destination) {
                throw "目标不是普通文件：$relative"
            }
            $parent = [System.IO.Path]::GetDirectoryName($destination)
            if ($parent) { [System.IO.Directory]::CreateDirectory($parent) | Out-Null }
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $destination, $true)
            $written++
            if (($written % 250) -eq 0 -or $entry.Length -gt 64MB) {
                Write-Progress -Activity '导入开发资源' -Status $relative -PercentComplete -1
            }
        }
        Write-Progress -Activity '导入开发资源' -Completed
        foreach ($required in @($manifest.required_paths)) {
            $path = Join-Path $PSScriptRoot ([string]$required).Replace('/', [System.IO.Path]::DirectorySeparatorChar)
            if (!(Test-Path -LiteralPath $path -PathType Leaf)) {
                throw "导入后仍缺少必需文件：$required"
            }
        }
        Write-Host "资源包校验通过：写入 $written 个文件，跳过已有 $skipped 个文件，共检查 $seen 项。"
        if ($skipped -gt 0) {
            Write-Host '如需覆盖已有资源，请加 -Force。'
        }
    } finally {
        $zip.Dispose()
    }
}

Push-Location -LiteralPath $PSScriptRoot
try {
    if ($PSScriptRoot -match '[^\x20-\x7E]') { throw '工程路径须为 ASCII' }
    if ($Action -ne 'import-assets' -and ($Archive -or $Force)) {
        throw '-Archive 和 -Force 仅用于 import-assets'
    }
    if ($Action -eq 'import-assets') {
        if ($Full -or $Search -or $Json -or $RunName -or $SecondRunName -or $Target -or $Image -or $IncludeStock -or $Jobs -ne 0 -or $ArtBackend -ne 'windows' -or $AdbMode -ne 'open-dev') {
            throw 'import-assets 只接受 -Archive 和 -Force'
        }
        Import-VrxDeveloperAssets $Archive ([bool]$Force)
        return
    }
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw '缺少项目 Python，请查阅 docs/LOCAL_PYTHON.md' }
    if ($Full -and $Action -ne 'check') { throw '-Full 仅用于 check' }
    if ($Search -and $Action -notin 'list','scripts') { throw '-Search 仅用于 list 或 scripts' }
    if ($Json -and $Action -notin 'list','scripts','plan') { throw '-Json 仅用于 list、scripts 或 plan' }
    if ($RunName -and $Action -notin 'build','verify') { throw '-RunName 仅用于 build 或 verify' }
    if ($SecondRunName -and $Action -ne 'verify') { throw '-SecondRunName 仅用于 verify' }
    if ($Target -and $Action -notin 'plan','build','verify') { throw '-Target 仅用于 plan、build 或 verify' }
    if ($Jobs -and $Action -ne 'build') { throw '-Jobs 仅用于 build' }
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
            if ($Full) {
                Invoke-VrxLocalPython @('tools/verify_factory_inputs.py')
                Invoke-VrxLocalPython @('tools/stage_manual_reference.py')
                Invoke-VrxLocalPython @('tools/index_reference.py','--no-html')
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
                Invoke-VrxLocalPython @('tools/build_sources.py','--image',$Image,'--sdk-root',$sdk,'--run-name',$RunName,'--art-backend',$ArtBackend,'--adb-mode',$AdbMode,'--jobs',$Jobs)
                return
            }
            if (!$RunName) { throw '请用 -RunName 提供未用过的运行名' }
            Invoke-VrxLocalPython (@('tools/build_sources.py','--lanes') + $Target + @('--sdk-root',$sdk,'--run-name',$RunName,'--art-backend',$ArtBackend,'--adb-mode',$AdbMode,'--jobs',$Jobs))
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
