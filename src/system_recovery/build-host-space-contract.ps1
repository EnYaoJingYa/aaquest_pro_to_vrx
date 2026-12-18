#Requires -Version 7.0
<#
Build the production bridge with a direct callback and reference-epoch fixture.
No Android SDK execution, ROM inputs, network or device commands.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$SdkRoot
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$sdk = (Resolve-Path -LiteralPath $SdkRoot).Path
$msvc = Join-Path $sdk 'msvc2022\VC\Tools\MSVC\14.44.35207'
$kit = Join-Path $sdk 'WindowsKits\10'
$compiler = Join-Path $sdk 'msvc2022\VC\Tools\Llvm\x64\bin\clang++.exe'
$linker = Join-Path $msvc 'bin\Hostx64\x64\link.exe'
$include = Join-Path $kit 'Include\10.0.22621.0'
$library = Join-Path $kit 'Lib\10.0.22621.0'
$includeDirs = @((Join-Path $msvc 'include'), (Join-Path $include 'ucrt'),
    (Join-Path $include 'shared'), (Join-Path $include 'um'))
$libraryDirs = @((Join-Path $msvc 'lib\x64'), (Join-Path $library 'ucrt\x64'),
    (Join-Path $library 'um\x64'))
foreach ($required in @($compiler, $linker)) {
    if (!(Test-Path -LiteralPath $required -PathType Leaf)) { throw "Missing host tool: $required" }
}
foreach ($required in ($includeDirs + $libraryDirs)) {
    if (!(Test-Path -LiteralPath $required -PathType Container)) { throw "Missing host tool path: $required" }
}

$production = Join-Path $repo 'src/system'
$units = @{
    vrx_space_bridge = Join-Path $production 'vrx_space_bridge.cpp'
    vrx_qvr_head = Join-Path $production 'vrx_qvr_head.cpp'
    test_space_contract = Join-Path $PSScriptRoot 'test_space_contract.cpp'
}
foreach ($unit in ($units.Keys | Sort-Object)) {
    $source = Get-Item -LiteralPath $units[$unit] -Force
    if ($source.PSIsContainer -or ($source.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unexpected host source path: $unit"
    }
}
$out = Join-Path $repo 'out'
$hostOut = Join-Path $out 'system_recovery'
foreach ($folder in @($repo, (Join-Path $repo 'src'), $PSScriptRoot, $production, (Join-Path $production 'include'), $out, $hostOut)) {
    if (!(Test-Path -LiteralPath $folder)) { New-Item -ItemType Directory -Path $folder | Out-Null }
    $item = Get-Item -LiteralPath $folder -Force
    if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unexpected host source/output directory: $folder"
    }
}
$run = Join-Path $hostOut ('host-contract-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $run | Out-Null

$environment = @{}
foreach ($name in @('TMP', 'TEMP', 'INCLUDE', 'LIB', 'LIBPATH', 'CL', '_CL_', 'LINK', '_LINK_',
    'CPATH', 'CPLUS_INCLUDE_PATH', 'C_INCLUDE_PATH', 'LIBRARY_PATH', 'CCC_OVERRIDE_OPTIONS')) {
    $environment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    [Environment]::SetEnvironmentVariable($name, $null, 'Process')
}
$env:TMP = $run
$env:TEMP = $run
Push-Location -LiteralPath $run
try {
    $banner = @(& $compiler --no-default-config --version)
    if ($LASTEXITCODE -ne 0 -or $banner[0] -notmatch 'clang version 19\.1\.5\b') {
        throw "Unexpected host compiler: $($banner[0])"
    }
    $includes = @('-I', (Join-Path $production 'include'), '-I', $production)
    foreach ($path in $includeDirs) { $includes += @('-isystem', $path) }
    $objects = @()
    foreach ($unit in ($units.Keys | Sort-Object)) {
        $source = $units[$unit]
        $object = Join-Path $run ($unit + '.obj')
        & $compiler --no-default-config '--target=x86_64-pc-windows-msvc' '-fms-compatibility-version=19.44' '-std=c++20' -Wall -Wextra -Werror -O2 -UNDEBUG -D_CRT_USE_BUILTIN_OFFSETOF -nostdinc++ -c @includes $source -o $object
        if ($LASTEXITCODE -ne 0) { throw "Host compilation failed: $unit ($LASTEXITCODE)" }
        $objects += $object
    }
    $exe = Join-Path $run 'test_space_contract.exe'
    $libs = @($libraryDirs | ForEach-Object { "/LIBPATH:$_" })
    & $linker /NOLOGO /INCREMENTAL:NO /BREPRO "/OUT:$exe" @libs @objects libcmt.lib libvcruntime.lib libucrt.lib kernel32.lib
    if ($LASTEXITCODE -ne 0) { throw "Host link failed ($LASTEXITCODE)" }
    & $exe
    if ($LASTEXITCODE -ne 0) { throw "Synthetic stage callback / reference epoch check failed ($LASTEXITCODE)" }
    $hash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Output "PASS synthetic stage callback / reference epoch check: exit=0, SHA256=$hash"
    Write-Output "Output: $exe"
} finally {
    Pop-Location
    foreach ($name in $environment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $environment[$name], 'Process')
    }
}
