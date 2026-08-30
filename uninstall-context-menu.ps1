$ErrorActionPreference = 'Stop'

$keys = @(
    '*\shell\PawPasteCopy',
    'Directory\shell\PawPasteCopy',
    'Directory\shell\PawPastePasteHere',
    'Directory\Background\shell\PawPastePasteHere',
    'DesktopBackground\Shell\PawPastePasteHere'
)

$classesRoot = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey(
    'Software\Classes', $true
)
foreach ($key in $keys) {
    $classesRoot.DeleteSubKeyTree($key, $false)
}
$classesRoot.Dispose()

Write-Host 'PawPaste context menus removed for the current user.'
