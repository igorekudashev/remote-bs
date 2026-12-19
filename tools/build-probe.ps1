param([switch]$MarkerOnly, [switch]$MotionOnly)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    New-Item -ItemType Directory -Force .local/include, .local/bin | Out-Null
    $header = '.local/include/nvEncodeAPI.h'
    if (!(Test-Path $header)) {
        Invoke-WebRequest 'https://raw.githubusercontent.com/FFmpeg/nv-codec-headers/n13.0.19.0/include/ffnvcodec/nvEncodeAPI.h' -OutFile $header
    }
    if ((Get-FileHash $header).Hash -ne '4fe4094541ef0f8a13249d97a8692dc5f835a6e9dd42eeadb3e2f7321d54dc7e') {
        throw 'NVENC header hash mismatch'
    }
    $vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
    $vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (!$vs) { throw 'MSVC x64 build tools not found' }
    $vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
    if ($MotionOnly) {
        & cmd.exe /d /c "call `"$vcvars`" && cl.exe /nologo /EHsc /std:c++20 /permissive- /bigobj /W4 /O2 /MT /I.local\include tools\motion_probe.cpp /Fo.local\bin\motion_probe.obj /Fe.local\bin\motion_probe.exe d3d11.lib d3dcompiler.lib dxgi.lib windowsapp.lib dwmapi.lib user32.lib"
        if ($LASTEXITCODE) { throw "Motion test build failed ($LASTEXITCODE)" }
        & .\.local\bin\motion_probe.exe
        if ($LASTEXITCODE) { throw "Motion test failed ($LASTEXITCODE)" }
        return
    }
    if ($MarkerOnly) {
        & cmd.exe /d /c "call `"$vcvars`" && cl.exe /nologo /EHsc /std:c++20 /permissive- /bigobj /W4 /O2 /MT /LD /I.local\include stream\native\window_probe.cpp /Fo.local\bin\window_probe.obj /Fe.local\bin\window_probe.dll d3d11.lib d3dcompiler.lib dxgi.lib windowsapp.lib dwmapi.lib user32.lib /link /IMPLIB:.local\bin\window_probe.lib"
        if ($LASTEXITCODE) { throw "Marker DLL build failed ($LASTEXITCODE)" }
        return
    }
    & cmd.exe /d /c "call `"$vcvars`" && cl.exe /nologo /EHsc /std:c++17 /W4 /O2 /MT /I.local\include tools\nvprobe.cpp /Fo.local\bin\nvprobe.obj /Fe.local\bin\nvprobe.exe d3d11.lib d3dcompiler.lib dxgi.lib"
    if ($LASTEXITCODE) { throw "Build failed ($LASTEXITCODE)" }
    & cmd.exe /d /c "call `"$vcvars`" && cl.exe /nologo /EHsc /std:c++20 /permissive- /bigobj /W4 /O2 /MT /LD /I.local\include stream\native\stream.cpp /Fo.local\bin\stream.obj /Fe.local\bin\stream.dll d3d11.lib d3dcompiler.lib dxgi.lib windowsapp.lib dwmapi.lib user32.lib /link /IMPLIB:.local\bin\stream.lib"
    if ($LASTEXITCODE) { throw "Stream build failed ($LASTEXITCODE)" }
} finally {
    Pop-Location
}
