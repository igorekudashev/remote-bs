#requires -Version 5.1
# One-time cleanup of obsolete local experiments. Preview by default.
[CmdletBinding()]
param([switch]$Apply)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$project = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
if ($project -ne 'C:\dev\bs') { throw 'Unexpected project location.' }
$base = Join-Path $project '.local'
$prefix = $base + '\'
# SHA-256 prefixes of sorted relative file names, lengths and UTC write times.
$groups = [ordered]@{
    'Old Android Studio test devices and their data' = @{
        'android/avd/LocalProbe_digitalis17_37.0.avd' = '2cce119cce7e280cfded0112'
        'android/avd/LocalProbe_digitalis17_37.0.ini' = '08411c683ea957d334343d82'
        'android/avd/LocalProbe_digitalis17_37.0_e599cf9c6c.avd' = '667a596d615a8534bfe85988'
        'android/avd/LocalProbe_digitalis17_37.0_e599cf9c6c.ini' = 'a581284fb05a13f6b2045f26'
        'android/avd/LocalProbe_digitalis_36.1.avd' = 'a4fd1c4f6383cf2bd4a7630e'
        'android/avd/LocalProbe_digitalis_36.1.ini' = '74a78f60f9425379350cef85'
        'android/avd/LocalProbe_digitalis_37.0.avd' = '4b91f9586e2d6f3db970117d'
        'android/avd/LocalProbe_digitalis_37.0.ini' = 'e60c18c2a75e4c823f7692e6'
        'android/avd/LocalProbe_google_apis_33.avd' = '5ec35bbdd4a610a081f7bad8'
        'android/avd/LocalProbe_google_apis_33.ini' = 'e57f56b81c6a062ee4b4c504'
        'android/avd/LocalProbe_google_apis_34.avd' = '1321d56f076922b2537c4290'
        'android/avd/LocalProbe_google_apis_34.ini' = '736915a6c5d4973aa95677fa'
        'android/avd/LocalProbe_google_apis_34_arm64.avd' = '6a6344207278ef41cfbde256'
        'android/avd/LocalProbe_google_apis_34_arm64.ini' = '89b192b8c2bafc00a4a1cbd5'
        'android/avd/LocalProbe_google_apis_34_arm64_virt.avd' = '03ed5361a0dfba39b2264f6c'
        'android/avd/LocalProbe_google_apis_34_arm64_virt.ini' = '5302924f24d5da96f21a81f5'
        'android/avd/LocalProbe_google_apis_36.avd' = '48c330a046ef315f44bb0a76'
        'android/avd/LocalProbe_google_apis_36.ini' = 'c7bd25a94bc501a280874bf8'
        'android/avd/LocalProbe_google_apis_playstore_32.avd' = 'd1da061499f4b149a1367402'
        'android/avd/LocalProbe_google_apis_playstore_32.ini' = '7f495098bd439c07ef747ebd'
        'android/avd/LocalProbe_google_apis_playstore_34.avd' = '26faf33cd603b9f62791bba8'
        'android/avd/LocalProbe_google_apis_playstore_34.ini' = '2dff37a941b7432a057cf071'
        'android/avd/LocalProbe_google_apis_playstore_37.0.avd' = '4af8fdee4ce047fa49db7483'
        'android/avd/LocalProbe_google_apis_playstore_37.0.ini' = 'e6fc005cec4301cfa6fb0b84'
        'android/avd/LocalProbe_google_apis_ps16k_36.avd' = '2352982a4efcc02c43217878'
        'android/avd/LocalProbe_google_apis_ps16k_36.ini' = '72084115c1b92b21e50a424e'
        'android/avd/LocalProbe_teto17_37.0_8583e29b63.avd' = '10daf5b4aed9df778f75e3fd'
        'android/avd/LocalProbe_teto17_37.0_8583e29b63.ini' = '3343e7d2fe997988d6e49651'
        'android/avd/LocalProbe_teto17first_37.0_9388ba8673.avd' = '395fc19c8e5e62510231a864'
        'android/avd/LocalProbe_teto17first_37.0_9388ba8673.ini' = 'e58083ac86b7de0858989534'
    }
    'Android Studio system images' = @{
        'sdk/system-images/android-32/default/arm64-v8a' = '30e82341a580d8674e896e89'
        'sdk/system-images/android-32/google_apis_playstore/x86_64' = '5111cb6430a51b0c6d6327a4'
        'sdk/system-images/android-33/google_apis/x86_64' = '3d42af0dfcbd4773ee28abcb'
        'sdk/system-images/android-34/google_apis/arm64-v8a' = 'a100977b1ccbfbc38737b47f'
        'sdk/system-images/android-34/google_apis/x86_64' = '7035682c1ffa128e3e2a7871'
        'sdk/system-images/android-34/google_apis_playstore/x86_64' = '84475425b572a8111d533178'
        'sdk/system-images/android-36/google_apis/x86_64' = '94eb61b7dcfac63ece724c01'
        'sdk/system-images/android-36/google_apis_ps16k/x86_64' = '8f22c7b2231de5141cb92627'
        'sdk/system-images/android-37.0/default/x86_64' = 'ad4f40d551e7d8a0d45c4005'
        'sdk/system-images/android-37.0/google_apis_playstore/x86_64' = '223f054428d1803e139fc58e'
    }
    'SDK image downloads' = @{
        'downloads/sys-img/android/x86_64-37.0_r06.zip' = '66a8999745bfcec637343964'
        'downloads/sys-img/google_apis/x86_64-33_r17.zip' = 'ea51da1683894d19f55c0b56'
        'downloads/sys-img/google_apis/x86_64-ps16k-36_r07.zip' = '35c8eeb0e3b30454d094a507'
        'downloads/sys-img/google_apis_playstore/x86_64-32_r04-windows.zip' = 'f2f5318db7745a802ef72b8e'
    }
    'Old AOSP test images' = @{
        'teto/parts' = '7624b499ef59896ba4004e1d'
        'teto/image' = '7db396d03f4f4475532d5f3b'
        'teto/work/system.img' = '9959611fdeb646ad5726e584'
        'teto/work/vbmeta.img' = 'a94a13599f265be77fe5873d'
        'teto-first/parts' = '01ed93bc67d8d0c6146fe647'
        'teto-first/image' = 'b7f6c2350aa7dee46f8416ed'
        'teto-first/work/system.img' = '4f07ca31bf84480a6b536b42'
        'teto-first/work/vbmeta.img' = 'c9da3ece0ea2d4f84e07384b'
        'digitalis/parts' = '66dcff88ae4df27d96d6ca3e'
        'digitalis/image' = 'ce803ed4b7266c7ff17d091d'
        'digitalis/work/system.img' = 'd931ab07ef92209ced53ad82'
        'digitalis/work/vbmeta.img' = 'b1d14342279a39b56689605f'
    }
    'Other experimental installers and images' = @{
        'kemu/image' = '71d3dc6be29b571ce1e3916b'
        'kemu/Kemu-1.0.0.archive' = '994ee2ee04888d89042b42f7'
        'bliss/bliss15.iso' = '69629032fa45f97a9427c8fa'
        'bliss/v16/bliss16.iso' = 'e2bf1a6f098586516db228ba'
        'lineage-pc/lineage-pc.iso' = 'd9a07c6c7865e6f228746cb7'
    }
    'PyInstaller temporary build' = @{
        'stream/build/PixelStream' = '854f2c1b4f0718aee24d1bbe'
    }
}

function Get-CheckedItem([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if ($full -ne $base -and !$full.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Outside project storage $Path"
    }
    $item = Get-Item -LiteralPath $full -Force
    if ($item.FullName -ne $full -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unexpected path or link $Path"
    }
    return $item
}

function Get-CheckedTree([string]$Path) {
    $item = Get-CheckedItem $Path
    if ($item.PSIsContainer) {
        foreach ($child in (Get-ChildItem -LiteralPath $item.FullName -Force)) {
            Get-CheckedTree $child.FullName
        }
    }
    $item
}

function Get-ReviewedFiles([string]$Relative, [string]$Expected) {
    $path = $base
    foreach ($part in $Relative.Split('/')) {
        if ($part -notmatch '^[a-zA-Z0-9._-]+$' -or $part -in '.', '..') { throw 'Invalid component' }
        $path = Join-Path $path $part
        if (!(Test-Path -LiteralPath $path)) { return }
        $null = Get-CheckedItem $path
    }
    $tree = @(Get-CheckedTree $path)
    [string[]]$rows = foreach ($item in $tree) {
        if (!$item.PSIsContainer) {
            $name = $item.FullName.Substring($prefix.Length).Replace('\','/')
            if ($item.Extension -in '.pem','.key','.jks','.pk8','.p12') { throw "Protected file $name" }
            $name + '|' + $item.Length + '|' + $item.LastWriteTimeUtc.ToFileTimeUtc()
        } elseif ($item.FullName -ne $path) {
            $item.FullName.Substring($prefix.Length).Replace('\','/') + '/'
        }
    }
    if (!$rows) { return }
    [Array]::Sort($rows, [StringComparer]::Ordinal)
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $digest = $hash.ComputeHash([Text.Encoding]::UTF8.GetBytes(($rows -join [char]10)))
        $actual = [BitConverter]::ToString($digest).Replace('-','').Substring(0,24)
    } finally { $hash.Dispose() }
    if ($actual -ne $Expected) {
        Write-Warning "Skipped changed target $Relative"
        return
    }
    $tree
}

function Assert-EmulatorsStopped {
    $running = @(Get-Process | Where-Object { $_.ProcessName -like 'qemu-system*' -or $_.ProcessName -in 'PixelStream','emulator' })
    if ($running.Count) { throw 'Close Pixel Stream and all emulators before cleaning up.' }
}

$null = Get-CheckedItem $base
foreach ($required in 'virtio-x64/fast-v1/play/vdb.qcow2','virtio-x64/lineage-teto.img','bliss/qemu/qemu-system-x86_64.exe','stream/settings.json') {
    if (!(Test-Path -LiteralPath (Join-Path $base $required) -PathType Leaf)) { throw "Missing WHPX file $required" }
}
$plan = [ordered]@{}
foreach ($group in $groups.Keys) {
    $count = 0
    [long]$bytes = 0
    foreach ($relative in ($groups[$group].Keys | Sort-Object)) {
        $expected = $groups[$group][$relative]
        $tree = @(Get-ReviewedFiles $relative $expected)
        if (!$tree.Count) { continue }
        $plan[$relative] = $expected
        Write-Verbose $relative
        foreach ($entry in $tree) {
            if (!$entry.PSIsContainer) { $count++; $bytes += $entry.Length }
        }
    }
    '{0,6:N2} GiB  {1,4} files  {2}' -f ($bytes/1GB),$count,$group
}
if (!$plan.Count) { Write-Output 'Nothing to clean.'; return }
Write-Output 'Sizes are logical. Sparse images may occupy less space.'
if (!$Apply) { Write-Output 'Preview only. Use -Apply to request deletion.'; return }
Assert-EmulatorsStopped
Write-Output 'This permanently deletes the listed files, including all data in old LocalProbe test devices.'
Write-Output 'Old Android Studio tests will require reinstalling their images. WHPX profiles and pairing are kept.'
if ((Read-Host 'Type DELETE to proceed, or press Enter to cancel') -cne 'DELETE') {
    Write-Output 'Cancelled.'
    return
}
Assert-EmulatorsStopped
$null = Get-CheckedItem $base
$removed = 0
foreach ($relative in $plan.Keys) {
    $tree = @(Get-ReviewedFiles $relative $plan[$relative])
    foreach ($entry in $tree) {
        $current = Get-CheckedItem $entry.FullName
        if ($current.PSIsContainer -ne $entry.PSIsContainer) { throw 'Changed file type.' }
        if ($entry.PSIsContainer) {
            # Never recursively remove a directory. Unexpected new children stop deletion.
            [IO.Directory]::Delete($current.FullName, $false)
        } else {
            if ($current.Length -ne $entry.Length -or $current.LastWriteTimeUtc -ne $entry.LastWriteTimeUtc) {
                throw "Changed file $($entry.FullName)"
            }
            Remove-Item -LiteralPath $current.FullName -Force
            $removed++
        }
    }
}
Write-Output "Removed $removed files."
