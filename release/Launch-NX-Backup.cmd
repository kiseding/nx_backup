@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "NXROOT=%~1"
if not defined NXROOT set "NXROOT=%UGII_BASE_DIR%"
if not defined NXROOT goto missing_nx
if not exist "%~dp0startup\NxPartBackup.dll" (
  echo The plug-in DLL is missing from the startup folder.
  exit /b 2
)
set "NXEXE=%NXROOT%\NXBIN\ugraf.exe"
if not exist "%NXEXE%" set "NXEXE=%NXROOT%\UGII\ugraf.exe"
if not exist "%NXEXE%" goto missing_nx
for %%I in ("%~dp0.") do set "PLUGINROOT=%%~fI"
if defined UGII_USER_DIR if /i not "%UGII_USER_DIR%"=="%PLUGINROOT%" (
  echo UGII_USER_DIR is already configured for another customization.
  echo Use the NX custom directories configuration to add this plug-in alongside it.
  exit /b 2
)
set "UGII_BASE_DIR=%NXROOT%"
set "UGII_USER_DIR=%PLUGINROOT%"
if "%~2"=="" (
  "%NXEXE%" -nx
) else (
  "%NXEXE%" -nx -retrieve:"%~2"
)
endlocal
exit /b %errorlevel%

:missing_nx
echo Cannot locate NX. Usage: Launch-NX-Backup.cmd "NX installation folder" ["test part path"]
exit /b 2
