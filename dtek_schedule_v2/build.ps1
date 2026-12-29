# Сборка DTEK.exe в папку res (или другую: -OutDir).
# Запуск:  powershell -ExecutionPolicy Bypass -File build.ps1
# Нужны: Python 3.14 в PATH и соседняя папка ..\dtek_parser (с browser\ — встроенным Chromium).
# В OutDir обновляются DTEK.exe и _internal\; browser\, settings.json и README.txt не трогаются.
param([string]$OutDir = "$PSScriptRoot\res")
$ErrorActionPreference = 'Stop'

$root = $PSScriptRoot
$parser = Resolve-Path "$root\..\dtek_parser"
$venv = "$root\.buildenv"
$work = "$root\build"

if (-not (Test-Path "$venv\Scripts\python.exe")) { python -m venv $venv }
# playwright — та же версия, что в dtek_parser: под неё скачан Chromium в browser\
& "$venv\Scripts\python" -m pip install -q pyinstaller playwright==1.65.2 pystray pillow `
    winrt-runtime winrt-Windows.UI.Notifications winrt-Windows.Data.Xml.Dom
if ($LASTEXITCODE) { throw "pip install failed" }

& "$venv\Scripts\pyinstaller" --noconfirm --clean --windowed --onedir --name DTEK `
    --icon "$root\dtek.ico" --version-file "$root\version_info.txt" `
    --paths $parser --hidden-import dtek_parser --hidden-import dtek_parser.lookup --hidden-import dtek_parser.address `
    --hidden-import cek `
    --collect-all winrt `
    --workpath $work --distpath "$work\dist" --specpath $work "$root\dtek_gui.pyw"
if ($LASTEXITCODE) { throw "pyinstaller failed" }

New-Item -ItemType Directory -Force $OutDir | Out-Null
if (Test-Path "$OutDir\_internal") { Remove-Item -Recurse -Force "$OutDir\_internal" }  # без старых библиотек
Copy-Item -Recurse -Force "$work\dist\DTEK\*" $OutDir
if (-not (Test-Path "$OutDir\browser")) {
    New-Item -ItemType Directory -Force "$OutDir\browser" | Out-Null
    Copy-Item -Recurse (Get-ChildItem "$parser\browser" -Directory -Filter "chromium_headless_shell-*").FullName "$OutDir\browser"
}
Write-Host "Готово: $OutDir\DTEK.exe"
