param(
    [Parameter(Mandatory=$true)][long]$WindowHandle,
    [Parameter(Mandatory=$true)][string]$ExpectedName
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

if ($WindowHandle -eq 0) {
    exit 2
}
$root = [System.Windows.Automation.AutomationElement]::FromHandle(
    [IntPtr]$WindowHandle
)
if ($null -eq $root) {
    exit 2
}

$condition = [System.Windows.Automation.PropertyCondition]::new(
    [System.Windows.Automation.SelectionItemPattern]::IsSelectedProperty,
    $true
)
$items = $root.FindAll(
    [System.Windows.Automation.TreeScope]::Descendants,
    $condition
)
if ($items.Count -eq 0) {
    exit 3
}

$expectedStem = [System.IO.Path]::GetFileNameWithoutExtension($ExpectedName)
$selected = $null
foreach ($item in $items) {
    $name = $item.Current.Name
    if ($name -eq $ExpectedName -or $name -eq $expectedStem) {
        $selected = $item
        break
    }
}
if ($null -eq $selected -and $items.Count -eq 1) {
    $selected = $items.Item(0)
}
if ($null -eq $selected) {
    exit 4
}

$rect = $selected.Current.BoundingRectangle
if ($rect.IsEmpty -or $selected.Current.IsOffscreen) {
    exit 5
}

$x = [Math]::Round($rect.Left + ($rect.Width / 2))
$y = [Math]::Round($rect.Bottom - 4)
Write-Output ("{0},{1}" -f $x, $y)
