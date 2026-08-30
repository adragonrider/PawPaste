$ErrorActionPreference = 'Stop'

$keys = @(
    '*\shell\PawPasteCopy',
    'Directory\shell\PawPasteCopy',
    'Directory\shell\PawPastePasteHere',
    'Directory\Background\shell\PawPastePasteHere',
    'DesktopBackground\Shell\PawPastePasteHere'
)

$classesRoot = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Software\Classes')
foreach ($key in $keys) {
    $item = $classesRoot.OpenSubKey($key)
    if ($null -eq $item) {
        throw "Missing context menu key: $key"
    }
    $command = $item.OpenSubKey('command')
    [pscustomobject]@{
        Key = $key
        Title = $item.GetValue('')
        Command = $command.GetValue('')
    }
    $command.Dispose()
    $item.Dispose()
}
$classesRoot.Dispose()
