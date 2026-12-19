#Requires -Version 7.0
<#
Compile the local space bridge and run its host-only fixture suite.
No firmware, device access, services, or network are used.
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
$run = Join-Path $out ('host-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $run | Out-Null

$sdk = (Resolve-Path -LiteralPath $SdkRoot).Path
$llvm = Join-Path $sdk 'msvc2022\VC\Tools\Llvm\x64\bin'
$msvc = Join-Path $sdk 'msvc2022\VC\Tools\MSVC\14.44.35207'
$kit = Join-Path $sdk 'WindowsKits\10'
$kitVersion = '10.0.22621.0'
$compiler = Join-Path $llvm 'clang++.exe'
$linker = Join-Path $msvc 'bin\Hostx64\x64\link.exe'
$kitInclude = Join-Path $kit "Include\$kitVersion"
$kitLib = Join-Path $kit "Lib\$kitVersion"
$stdInclude = @((Join-Path $msvc 'include'), (Join-Path $kitInclude 'ucrt'),
    (Join-Path $kitInclude 'shared'), (Join-Path $kitInclude 'um'))
$stdLib = @((Join-Path $msvc 'lib\x64'), (Join-Path $kitLib 'ucrt\x64'), (Join-Path $kitLib 'um\x64'))
foreach ($required in @($compiler, $linker) + $stdInclude + $stdLib) {
    if (!(Test-Path -LiteralPath $required)) { throw "Missing pinned host toolchain input: $required" }
}
$oldEnvironment = @{}
foreach ($name in @('TMP', 'TEMP', 'INCLUDE', 'LIB', 'LIBPATH', 'CL', '_CL_', 'LINK', '_LINK_', 'CPATH', 'CPLUS_INCLUDE_PATH', 'C_INCLUDE_PATH')) {
    $oldEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    [Environment]::SetEnvironmentVariable($name, $null, 'Process')
}
$env:TMP = $run
$env:TEMP = $run
try {
    $compilerBanner = @(& $compiler --version)
    $compilerId = $compilerBanner[0]
    if ($LASTEXITCODE -ne 0 -or $compilerId -notmatch 'clang version 19\.1\.5\b') {
        throw "Unexpected compiler: $compilerId"
    }
    Write-Output $compilerId
    $includes = @('-I', (Join-Path $PSScriptRoot 'include'))
    foreach ($include in $stdInclude) { $includes += @('-isystem', $include) }
    $objects = @()
    foreach ($name in @('vrx_space_bridge', 'vrx_qvr_head', 'test_vrx_space_bridge')) {
        $source = Join-Path $PSScriptRoot ($name + '.cpp')
        $object = Join-Path $run ($name + '.obj')
        & $compiler '--target=x86_64-pc-windows-msvc' '-fms-compatibility-version=19.44' '-std=c++20' -Wall -Wextra -Werror -O2 -UNDEBUG -D_CRT_USE_BUILTIN_OFFSETOF -nostdinc++ -c @includes $source -o $object
        if ($LASTEXITCODE -ne 0) { throw "Compilation failed: $name ($LASTEXITCODE)" }
        $objects += $object
    }
    $executable = Join-Path $run 'test_vrx_space_bridge.exe'
    $libs = @($stdLib | ForEach-Object { "/LIBPATH:$_" })
    & $linker /NOLOGO /INCREMENTAL:NO /BREPRO "/OUT:$executable" @libs @objects libcmt.lib libvcruntime.lib libucrt.lib kernel32.lib
    if ($LASTEXITCODE -ne 0) { throw "Host link failed ($LASTEXITCODE)" }
    & $executable
    if ($LASTEXITCODE -ne 0) { throw "Space bridge assertions failed ($LASTEXITCODE)" }
    $hash = (Get-FileHash -LiteralPath $executable -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Output "PASS host fixture: exit=0, SHA256=$hash"
    Write-Output "Output: $executable"
} finally {
    foreach ($name in $oldEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $oldEnvironment[$name], 'Process')
    }
}
