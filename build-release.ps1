param([string]$Version = '0.1.0')

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$releaseRoot = Join-Path $projectRoot 'release'
$packageName = "PawPaste-v$Version-Windows-x64"
$packageRoot = Join-Path $releaseRoot $packageName
$buildVenv = Join-Path $projectRoot '.build-venv'
$buildPython = Join-Path $buildVenv 'Scripts\python.exe'
$installBatName = -join (@(0x5B89,0x88C5,0x5E76,0x542F,0x52A8,0x642C,0x8FD0,0x55B5) | ForEach-Object { [char]$_ }) + '.bat'
$uninstallBatName = -join (@(0x5378,0x8F7D,0x53F3,0x952E,0x83DC,0x5355) | ForEach-Object { [char]$_ }) + '.bat'

function Invoke-Checked {
    param([scriptblock]$Command)
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "命令执行失败，退出代码：$LASTEXITCODE"
    }
}

Push-Location $projectRoot
try {
    if (-not (Test-Path -LiteralPath $buildPython)) {
        Invoke-Checked { python -m venv $buildVenv }
    }
    Invoke-Checked { & $buildPython -m pip install --disable-pip-version-check -r requirements-build.txt }
    $pythonBase = (& $buildPython -c 'import sys; print(sys.base_prefix)').Trim()
    $env:PATH = (Join-Path $pythonBase 'Library\bin') + ';' + (Join-Path $pythonBase 'DLLs') + ';' + $env:PATH
    Invoke-Checked {
        & $buildPython -m PyInstaller --noconfirm --clean --windowed --name PawPaste `
            --hidden-import win32timezone `
            --add-data 'assets/banana_cat/front;assets/banana_cat/front' `
            --add-data 'assets/banana_cat/idle;assets/banana_cat/idle' `
            --add-data 'assets/banana_cat/crying;assets/banana_cat/crying' `
            --add-data 'assets/banana_cat/kiss;assets/banana_cat/kiss' `
            --add-data 'assets/banana_cat/vomit;assets/banana_cat/vomit' `
            --add-data 'assets/banana_cat/audio;assets/banana_cat/audio' `
            --add-data 'tools/get-selected-item-anchor.ps1;tools' `
            pawpaste.py
    }

    if (Test-Path -LiteralPath $packageRoot) {
        Remove-Item -LiteralPath $packageRoot -Recurse -Force
    }
    New-Item -ItemType Directory -Path $packageRoot -Force | Out-Null
    Copy-Item -Path (Join-Path $projectRoot 'dist\PawPaste\*') -Destination $packageRoot -Recurse
    Copy-Item -LiteralPath (Join-Path $projectRoot 'install-context-menu.ps1') -Destination $packageRoot
    Copy-Item -LiteralPath (Join-Path $projectRoot 'uninstall-context-menu.ps1') -Destination $packageRoot
    Copy-Item -LiteralPath (Join-Path $projectRoot $installBatName) -Destination $packageRoot
    Copy-Item -LiteralPath (Join-Path $projectRoot $uninstallBatName) -Destination $packageRoot
    Copy-Item -LiteralPath (Join-Path $projectRoot 'README.md') -Destination $packageRoot

    $zipPath = Join-Path $releaseRoot "$packageName.zip"
    if (Test-Path -LiteralPath $zipPath) {
        Remove-Item -LiteralPath $zipPath -Force
    }
    Compress-Archive -LiteralPath $packageRoot -DestinationPath $zipPath -CompressionLevel Optimal
    Write-Host "Release ready: $zipPath"
} finally {
    Pop-Location
}
