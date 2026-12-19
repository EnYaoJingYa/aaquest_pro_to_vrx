# PowerShell 7 on NTFS. Archive intact VRX partitions and stock Quest Pro resources separately.
# Default verification requires the local private copy alone. No device operations.
[CmdletBinding()]
param([switch] $ImportStock)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$workspace = (Get-Item -LiteralPath $project).Parent.Parent.Parent.FullName
$stockId = 'GeekFlashTool_Readback_20261116195558772'
$source = Join-Path $workspace "vrx_device_firmware_backup\$stockId"
$private = Join-Path $project 'inputs\private'
$target = Join-Path $private 'vrx_1154'
$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$system = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$expected = @{ 'keystore.img' = 524288; 'vm-keystore.img' = 131072 }
$manifest = Join-Path $target 'inventory.json'

function Test-ArchiveObject {
    param([string]$Path, [bool]$Folder, [bool]$Protected)
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -ne $Folder -or ($item.Attributes -band 0x441400) -or $item.LinkType) {
        throw "Unexpected link, placeholder or object type at $Path"
    }
    if (!$Protected) { return }
    $acl = Get-Acl -LiteralPath $Path
    if ($acl.GetOwner([System.Security.Principal.SecurityIdentifier]) -ne $owner) {
        throw "Unexpected owner at $Path"
    }
    if ($Path -eq $private -and !$acl.AreAccessRulesProtected) { throw 'Private root inherits access' }
    $rules = $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    foreach ($rule in $rules) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference -notin @($owner, $system)) {
            throw "Unexpected access to $Path"
        }
    }
}

Test-ArchiveObject $project $true $false
Test-ArchiveObject (Join-Path $project 'inputs') $true $false
if ($ImportStock) {
    Test-ArchiveObject (Join-Path $workspace 'vrx_device_firmware_backup') $true $false
    Test-ArchiveObject $source $true $false
    if (!(Test-Path -LiteralPath $private)) {
        $acl = [System.Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true,$false)
        $acl.SetOwner($owner)
        foreach ($sid in @($owner,$system)) {
            $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
                $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        }
        [System.IO.FileSystemAclExtensions]::Create([System.IO.DirectoryInfo]::new($private), $acl)
    }
}
Test-ArchiveObject $private $true $true
if ($ImportStock -and !(Test-Path -LiteralPath $target)) {
    [void][System.IO.Directory]::CreateDirectory($target)
}
Test-ArchiveObject $target $true $true
$pins = [ordered]@{}
foreach ($name in ($expected.Keys | Sort-Object)) {
    $file = Join-Path $target $name
    if ($ImportStock) {
        $original = Join-Path $source $name
        Test-ArchiveObject $original $false $false
        if ((Get-Item -LiteralPath $original).Length -ne $expected[$name]) { throw "Bad source size for $name" }
        $before = (Get-FileHash -LiteralPath $original -Algorithm SHA256).Hash
        if (!(Test-Path -LiteralPath $file)) { [System.IO.File]::Copy($original, $file, $false) }
    }
    Test-ArchiveObject $file $false $true
    if ((Get-Item -LiteralPath $file).Length -ne $expected[$name]) { throw "Bad size for $name" }
    $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
    if ($ImportStock -and ($hash -ne $before -or (Get-FileHash -LiteralPath $original -Algorithm SHA256).Hash -ne $before)) {
        throw "Source changed or copy mismatch for $name"
    }
    $pins[$name] = $hash
}
if ($ImportStock -and !(Test-Path -LiteralPath $manifest)) {
    $record = [ordered]@{source=$stockId; sha256=$pins} | ConvertTo-Json
    $stream = [System.IO.File]::Open($manifest, 'CreateNew', 'Write', 'None')
    try { $stream.Write([Text.Encoding]::UTF8.GetBytes($record)) } finally { $stream.Dispose() }
}
Test-ArchiveObject $manifest $false $true
$record = Get-Content -LiteralPath $manifest -Raw | ConvertFrom-Json -AsHashtable
if ($record.source -ne $stockId -or $record.sha256.Count -ne $expected.Count) { throw 'Wrong private inventory' }
foreach ($name in $expected.Keys) {
    if ($record.sha256[$name] -ne $pins[$name]) { throw "Private checksum mismatch for $name" }
}
Write-Output 'Verified 2 private partitions, 655360 bytes. Local ACL checked. No keys decoded.'

# Stock application resources are a separate category. No PFX import, password
# handling or key operations. The original APK is the only source during recovery.
$apk = Join-Path $project 'reference\local\quest_pro_v74\filesystem\system_ext\priv-app\CompanionServer\CompanionServer.apk'
$apkPin = '19225a4b61fa697f551011ef73af741e9fc3b331ef3b4a59b3d189b2a3925542'
$resources = @{ 'keystore.p12' = 2544; 'keystore_hollywood.p12' = 2486 }
$destination = $private
foreach ($part in @('quest_pro_v74', 'CompanionServer', 'res', 'raw')) {
    $destination = Join-Path $destination $part
    if ($ImportStock -and !(Test-Path -LiteralPath $destination)) {
        [void][System.IO.Directory]::CreateDirectory($destination)
    }
    Test-ArchiveObject $destination $true $true
}
$resourceIndex = Join-Path $destination 'inventory.json'
$resourcePins = [ordered]@{}
if ($ImportStock) {
    Test-ArchiveObject $apk $false $false
    if ((Get-FileHash -LiteralPath $apk -Algorithm SHA256).Hash -ne $apkPin) { throw 'Wrong stock APK' }
    $archive = [System.IO.Compression.ZipFile]::OpenRead($apk)
    try {
        foreach ($name in ($resources.Keys | Sort-Object)) {
            $entry = $archive.GetEntry("res/raw/$name")
            if (!$entry -or $entry.Length -ne $resources[$name]) { throw 'Unexpected application resource' }
            $file = Join-Path $destination $name
            $reader = $entry.Open()
            try { $resourcePins[$name] = (Get-FileHash -InputStream $reader -Algorithm SHA256).Hash }
            finally { $reader.Dispose() }
            if (!(Test-Path -LiteralPath $file)) {
                [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $file, $false)
            }
            Test-ArchiveObject $file $false $true
            if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $resourcePins[$name]) {
                throw 'Resource copy mismatch'
            }
        }
    } finally { $archive.Dispose() }
    if ((Get-FileHash -LiteralPath $apk -Algorithm SHA256).Hash -ne $apkPin) { throw 'APK changed' }
    if (!(Test-Path -LiteralPath $resourceIndex)) {
        $record = [ordered]@{source='CompanionServer.apk'; apk_sha256=$apkPin; sha256=$resourcePins} | ConvertTo-Json
        $stream = [System.IO.File]::Open($resourceIndex, 'CreateNew', 'Write', 'None')
        try { $stream.Write([Text.Encoding]::UTF8.GetBytes($record)) } finally { $stream.Dispose() }
    }
}
Test-ArchiveObject $resourceIndex $false $true
$record = Get-Content -LiteralPath $resourceIndex -Raw | ConvertFrom-Json -AsHashtable
if ($record.apk_sha256 -ne $apkPin -or $record.sha256.Count -ne $resources.Count) {
    throw 'Wrong private APK resource inventory'
}
foreach ($name in $resources.Keys) {
    $file = Join-Path $destination $name
    Test-ArchiveObject $file $false $true
    if ((Get-Item -LiteralPath $file).Length -ne $resources[$name] -or
        (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $record.sha256[$name]) {
        throw 'Unexpected private resource checksum or length'
    }
}
Write-Output 'Verified 2 private stock APK resources, 5030 bytes. Local ACL checked. No keys decoded.'
