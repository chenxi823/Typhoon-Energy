@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "RT=.runtime\1710e6e1925f"
if exist "%RT%\.ready" if exist "%RT%\python.exe" goto launch

echo Checking the portable runtime. First launch may take a minute...
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $sha=[Security.Cryptography.SHA256]::Create(); foreach ($line in [IO.File]::ReadAllLines('SHA256SUMS')) { $hash,$file = $line -split '  ',2; if ($file -notmatch '^[\w.-]+\.(whl|zip)$') { throw 'Invalid filename' }; $stream=[IO.File]::OpenRead('packages\' + $file); try { $actual=[BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-','') } finally { $stream.Dispose() }; if ($hash -ne $actual) { throw ('Checksum mismatch: ' + $file) } }"
if errorlevel 1 goto failed
if not exist "%RT%\Lib\site-packages" mkdir "%RT%\Lib\site-packages"
if errorlevel 1 goto failed
for /f "usebackq tokens=2" %%F in ("SHA256SUMS") do (
    echo Extracting %%F
    if /i "%%F"=="python.zip" (
        "%SystemRoot%\System32\tar.exe" -xf "packages\%%F" -C "%RT%"
    ) else (
        "%SystemRoot%\System32\tar.exe" -xf "packages\%%F" -C "%RT%\Lib\site-packages"
    )
    if errorlevel 1 goto failed
)
echo ok>"%RT%\.ready"

:launch
if "%~1"=="" (
    echo Opening tc-ocean Studio at http://127.0.0.1:8765/ - please keep this window open.
    "%RT%\python.exe" -I -B -X utf8 -m tc_ocean ui
) else (
    "%RT%\python.exe" -I -B -X utf8 -m tc_ocean %*
)
set "result=%errorlevel%"
if not "%result%"=="0" if "%~1"=="" pause
popd
exit /b %result%

:failed
echo Setup failed. Extract the complete ZIP to a short writable path and try again.
if "%~1"=="" pause
popd
exit /b 1
