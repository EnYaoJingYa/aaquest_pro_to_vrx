#Requires -Version 7.0
<#
Compile the space bridge for Android ARM64 API 32. This builds a library only.
It never inserts the library into an image or runs a device command.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$SdkRoot
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$outBase = Join-Path $repo 'out'
$out = Join-Path $outBase 'system'
foreach ($folder in @($outBase, $out)) {
    if (!(Test-Path -LiteralPath $folder)) {
        New-Item -ItemType Directory -Path $folder | Out-Null
    }
    $resolved = Get-Item -LiteralPath $folder -Force
    if (!$resolved.PSIsContainer -or ($resolved.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unexpected output directory: $folder"
    }
}
$run = Join-Path $out ('android-arm64-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $run | Out-Null

$sdk = (Resolve-Path -LiteralPath $SdkRoot).Path
$ndk = Join-Path $sdk 'ndk\27.3.13750724'
$llvm = Join-Path $ndk 'toolchains\llvm\prebuilt\windows-x86_64\bin'
$compiler = Join-Path $llvm 'clang++.exe'
$readelf = Join-Path $llvm 'llvm-readelf.exe'
if (!(Test-Path -LiteralPath $compiler -PathType Leaf) -or !(Test-Path -LiteralPath $readelf -PathType Leaf)) {
    throw 'Missing pinned Android NDK compiler or ELF reader'
}
$oldEnvironment = @{}
foreach ($name in @('TMP', 'TEMP', 'CPATH', 'CPLUS_INCLUDE_PATH', 'C_INCLUDE_PATH', 'LIBRARY_PATH', 'CCC_OVERRIDE_OPTIONS')) {
    $oldEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    [Environment]::SetEnvironmentVariable($name, $null, 'Process')
}
$env:TMP = $run
$env:TEMP = $run
try {
    $compilerBanner = @(& $compiler --version)
    if ($LASTEXITCODE -ne 0 -or $compilerBanner[0] -notmatch 'clang version 18\.0\.4\b') {
        throw "Unexpected Android compiler: $($compilerBanner[0])"
    }
    Write-Output $compilerBanner[0]
    $include = Join-Path $PSScriptRoot 'include'
    $library = Join-Path $run 'libvrx_space_bridge.so'
    $units = @((Join-Path $PSScriptRoot 'vrx_space_bridge.cpp'), (Join-Path $PSScriptRoot 'vrx_qvr_head.cpp'))
    $config = @('--target=aarch64-linux-android32', '-std=c++20', '-O2', '-fPIC', '-Wall', '-Wextra', '-Werror',
        '-shared', '-static-libstdc++', '-Wl,--no-undefined', '-Wl,-soname,libvrx_space_bridge.so')
    & $compiler @config -I $include @units -o $library
    if ($LASTEXITCODE -ne 0) { throw "Android bridge build failed ($LASTEXITCODE)" }
    $header = & $readelf -h $library | Out-String
    if ($LASTEXITCODE -ne 0 -or $header -notmatch 'Machine:\s+AArch64' -or $header -notmatch 'Type:\s+DYN' -or $header -notmatch 'Class:\s+ELF64') {
        throw 'Build output is not an AArch64 ELF64 shared library'
    }
    $dynamic = @(& $readelf -d $library)
    if ($LASTEXITCODE -ne 0 -or !($dynamic -match 'SONAME.*\[libvrx_space_bridge\.so\]')) { throw 'Incorrect bridge SONAME' }
    $dynamic | Where-Object { $_ -match 'NEEDED|SONAME' } | Write-Output
    $hash = (Get-FileHash -LiteralPath $library -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Output "PASS Android ARM64 link and ELF checks: SHA256=$hash"
    Write-Output "Output: $library"
} finally {
    foreach ($name in $oldEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $oldEnvironment[$name], 'Process')
    }
}
