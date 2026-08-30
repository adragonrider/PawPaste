$ErrorActionPreference = 'Stop'

$appExe = Join-Path $PSScriptRoot 'PawPaste.exe'
$appScript = Join-Path $PSScriptRoot 'pawpaste.py'
if (Test-Path -LiteralPath $appExe) {
    $launcher = $appExe
    $launcherPrefix = ''
} elseif (Test-Path -LiteralPath $appScript) {
    $launcher = (Get-Command pythonw.exe -ErrorAction Stop).Source
    $launcherPrefix = '"{0}" ' -f $appScript
} else {
    throw '找不到 PawPaste.exe，请重新下载并完整解压安装包。'
}
$menuIcon = "$env:SystemRoot\System32\shell32.dll,134"
$classesRoot = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Software\Classes')

function ConvertFrom-CodePoints {
    param([int[]]$Codes)
    return -join ($Codes | ForEach-Object { [char]$_ })
}

$cat = ConvertFrom-CodePoints @(0x642C, 0x8FD0, 0x55B5)
$colon = [char]0xFF1A
$takeFile = ConvertFrom-CodePoints @(0x62FF, 0x8D77, 0x8FD9, 0x4E2A, 0x6587, 0x4EF6)
$takeFolder = ConvertFrom-CodePoints @(0x62FF, 0x8D77, 0x8FD9, 0x4E2A, 0x6587, 0x4EF6, 0x5939)
$putFolder = ConvertFrom-CodePoints @(0x653E, 0x8FDB, 0x8FD9, 0x4E2A, 0x6587, 0x4EF6, 0x5939)
$putHere = ConvertFrom-CodePoints @(0x653E, 0x5230, 0x8FD9, 0x91CC)
$putDesktop = ConvertFrom-CodePoints @(0x653E, 0x5230, 0x684C, 0x9762)

function Set-PawPasteVerb {
    param(
        [Parameter(Mandatory=$true)][string]$RelativeKey,
        [Parameter(Mandatory=$true)][string]$Title,
        [Parameter(Mandatory=$true)][string]$Argument,
        [Parameter(Mandatory=$true)][string]$ShellValue
    )

    $verbKey = $classesRoot.CreateSubKey($RelativeKey)
    $commandKey = $verbKey.CreateSubKey('command')
    $verbKey.SetValue('', $Title)
    $verbKey.SetValue('Icon', $menuIcon)
    $verbKey.SetValue('Position', 'Top')
    $command = '"{0}" {1}{2} "{3}"' -f $launcher, $launcherPrefix, $Argument, $ShellValue
    $commandKey.SetValue('', $command)
    $commandKey.Dispose()
    $verbKey.Dispose()
}

Set-PawPasteVerb -RelativeKey '*\shell\PawPasteCopy' `
    -Title ($cat + $colon + $takeFile) -Argument '--shell-copy' -ShellValue '%1'
Set-PawPasteVerb -RelativeKey 'Directory\shell\PawPasteCopy' `
    -Title ($cat + $colon + $takeFolder) -Argument '--shell-copy' -ShellValue '%1'
Set-PawPasteVerb -RelativeKey 'Directory\shell\PawPastePasteHere' `
    -Title ($cat + $colon + $putFolder) -Argument '--shell-paste' -ShellValue '%1'
Set-PawPasteVerb -RelativeKey 'Directory\Background\shell\PawPastePasteHere' `
    -Title ($cat + $colon + $putHere) -Argument '--shell-paste' -ShellValue '%V'
Set-PawPasteVerb -RelativeKey 'DesktopBackground\Shell\PawPastePasteHere' `
    -Title ($cat + $colon + $putDesktop) -Argument '--shell-paste' -ShellValue '%V'

$classesRoot.Dispose()
if (Test-Path -LiteralPath $appExe) {
    Start-Process -FilePath $launcher -WindowStyle Hidden
} else {
    Start-Process -FilePath $launcher -ArgumentList @($appScript) -WindowStyle Hidden
}
Write-Host '搬运喵已安装并启动。现在可以在文件上点击右键使用。'
