$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $out = 'dist\PixelStream'
    if (Test-Path -LiteralPath $out) {
        $root = (Get-Location).Path
        foreach ($part in @('dist', $out, '.local', '.local\stream')) {
            $folder = Get-Item -LiteralPath $part
            if (!$folder.PSIsContainer -or $folder.FullName -ne (Join-Path $root $part) -or
                ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Unexpected directory' }
        }
        $old = Join-Path $root ('.local\stream\PixelStream-backup-' + (Get-Date -Format yyyyMMdd-HHmmss))
        if (Test-Path -LiteralPath $old) { throw 'Backup already exists' }
        Move-Item -LiteralPath (Join-Path $root $out) -Destination $old
    }
    $env:PYINSTALLER_CONFIG_DIR = (Resolve-Path '.local').Path + '\pyinstaller'
    python -m PyInstaller --onedir --windowed --noupx --log-level WARN --name PixelStream --paths tools --paths .local/streamdeps --paths . --specpath .local/stream --workpath .local/stream/build --distpath dist stream/desktop.py
    if ($LASTEXITCODE) {throw 'Failed to build server'}
    Get-FileHash -LiteralPath 'dist/PixelStream/PixelStream.exe'
} finally {
    Pop-Location
}
