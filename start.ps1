[CmdletBinding(PositionalBinding=$false)]
param([string] $PythonExe, [string[]] $AppArgs = @())

$ErrorActionPreference = 'Stop'
if (-not $PythonExe) {
    $bundledPython = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
    $systemPython = Get-Command python.exe -ErrorAction SilentlyContinue | Where-Object Source -NotLike '*\WindowsApps\*'
    if ($systemPython) { $PythonExe = $systemPython.Source }
    elseif (Test-Path -LiteralPath $bundledPython) { $PythonExe = $bundledPython }
    else { throw 'Python 3.10+ is required. Set -PythonExe to the path of an installed interpreter.' }
}

& $PythonExe (Join-Path $PSScriptRoot 'app.py') @AppArgs
exit $LASTEXITCODE
