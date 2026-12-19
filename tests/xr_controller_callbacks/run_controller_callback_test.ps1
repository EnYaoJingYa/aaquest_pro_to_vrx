#Requires -Version 7.0
<#
Build and run synthetic OpenXR input/haptics callbacks against the production C++ bridge.
Uses host tools only. No Android SDK execution, ROM data, network or device access.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$SdkRoot
)

$ErrorActionPreference = 'Stop'

# Locate the repository from the runner, not from the caller's working directory.
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$sdk = (Resolve-Path -LiteralPath $SdkRoot).Path
$production = Join-Path $repo 'src\system'
$openxr = Join-Path $production 'include'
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
$sources = @((Join-Path $production 'vrx_space_bridge.cpp'),
    (Join-Path $production 'vrx_qvr_head.cpp'),
    (Join-Path $PSScriptRoot 'test_xr_controller_callbacks.cpp'))
foreach ($path in (@($compiler, $linker) + $sources)) {
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing host input: $path" }
}
foreach ($path in (@($openxr) + $includeDirs + $libraryDirs)) {
    if (!(Test-Path -LiteralPath $path -PathType Container)) { throw "Missing host directory: $path" }
}

# Build in a new temporary directory. Never edit existing sources or firmware.
$run = Join-Path ([IO.Path]::GetTempPath()) ('vrx-xr-callback-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $run | Out-Null
$environment = @{}
foreach ($name in @('TMP', 'TEMP', 'INCLUDE', 'LIB', 'LIBPATH', 'CL', '_CL_', 'LINK',
    '_LINK_', 'CPATH', 'CPLUS_INCLUDE_PATH', 'C_INCLUDE_PATH', 'LIBRARY_PATH',
    'CCC_OVERRIDE_OPTIONS')) {
    $environment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
}
$env:TMP = $run
$env:TEMP = $run
Push-Location -LiteralPath $run
try {
    # Check the same known compiler/toolchain as the existing bridge host fixtures.
    $version = @(& $compiler --no-default-config --version)
    if ($LASTEXITCODE -ne 0 -or $version[0] -notmatch 'clang version 19\.1\.5\b') {
        throw "Unexpected host compiler: $($version[0])"
    }

    $includes = @('-I', $openxr, '-I', $production)
    foreach ($path in $includeDirs) { $includes += @('-isystem', $path) }
    $flags = @('--no-default-config', '--target=x86_64-pc-windows-msvc',
        '-fms-compatibility-version=19.44', '-std=c++20', '-Wall', '-Wextra',
        '-Werror', '-O2', '-UNDEBUG', '-D_CRT_USE_BUILTIN_OFFSETOF', '-nostdinc++')
    $objects = @()
    foreach ($source in $sources) {
        $object = Join-Path $run ([IO.Path]::GetFileNameWithoutExtension($source) + '.obj')
        & $compiler @flags -c @includes $source -o $object
        if ($LASTEXITCODE -ne 0) { throw "Host compilation failed: $source ($LASTEXITCODE)" }
        $objects += $object
    }

    $exe = Join-Path $run 'test_xr_controller_callbacks.exe'
    $linkPaths = @($libraryDirs | ForEach-Object { "/LIBPATH:$_" })
    $linkLibs = @('libcmt.lib', 'libvcruntime.lib', 'libucrt.lib', 'kernel32.lib')
    & $linker /NOLOGO /INCREMENTAL:NO /BREPRO "/OUT:$exe" @linkPaths @objects @linkLibs
    if ($LASTEXITCODE -ne 0) { throw "Host link failed ($LASTEXITCODE)" }
    & $exe
    if ($LASTEXITCODE -ne 0) { throw "Synthetic controller callback test failed ($LASTEXITCODE)" }
    $sha = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Output "PASS synthetic XR controller callbacks: exit=0, SHA256=$sha"
    Write-Output "Output: $exe"
} finally {
    Pop-Location
    foreach ($name in $environment.Keys) {
        if ($null -eq $environment[$name]) {
            Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
        } else {
            [Environment]::SetEnvironmentVariable($name, $environment[$name], 'Process')
        }
    }
}
