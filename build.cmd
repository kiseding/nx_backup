@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "ARCH=%~1"
if not defined ARCH set "ARCH=x64"
set "MACHINE="
if /i "%ARCH%"=="x64" set "MACHINE=X64"
if /i "%ARCH%"=="x86" set "MACHINE=X86"
if not defined MACHINE goto usage
if not "%~2"=="" if /i not "%~2"=="sign" if /i not "%~2"=="test" goto usage
if not defined UGII_BASE_DIR (
  echo Set UGII_BASE_DIR to the target NX installation before building.
  exit /b 2
)
set "SDK=%UGII_BASE_DIR%\UGOPEN"
if not exist "%SDK%\uf.h" (
  echo Cannot find the target NX Open C SDK: "%SDK%"
  exit /b 2
)
if /i not "%VSCMD_ARG_TGT_ARCH%"=="%ARCH%" (
  set "VS_INSTALL="
  if exist "%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" for /f "usebackq delims=" %%V in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS_INSTALL=%%V"
  call :init_vc
  if errorlevel 1 exit /b 2
)
where cl.exe >nul 2>nul
if errorlevel 1 (
  echo Run this from an MSVC Native Tools Command Prompt for %ARCH%.
  exit /b 2
)
set "PROJECT=%~dp0"
set "OUT=%PROJECT%release\startup"
set "OBJ=%PROJECT%.build\%ARCH%"
if not exist "%OUT%\." mkdir "%OUT%"
if not exist "%OBJ%\." mkdir "%OBJ%"
if not exist "%OUT%\." exit /b 2
pushd "%OBJ%" || exit /b 2

set "CFLAGS=/nologo /EHsc /std:c++14 /utf-8 /W4 /O2 /MT /DUNICODE /D_UNICODE /D_WIN32_WINNT=0x0600 /DWINVER=0x0600"
rc.exe /nologo /i "%PROJECT%src" /fo backup_ui.res "%PROJECT%src\backup_ui.rc"
if errorlevel 1 goto failed
if /i "%~2"=="test" goto test
cl.exe %CFLAGS% /I"%SDK%" /c "%PROJECT%src\backup_core.cpp" "%PROJECT%src\nx_part_backup.cpp"
if errorlevel 1 goto failed
set "SIGNOBJ="
if /i "%~2"=="sign" if exist "%SDK%\NXSigningResource.cpp" (
  cl.exe %CFLAGS% /I"%SDK%" /c "%SDK%\NXSigningResource.cpp"
  if errorlevel 1 goto failed
  set "SIGNOBJ=NXSigningResource.obj"
)
link.exe /nologo /dll /MACHINE:%MACHINE% /out:NxPartBackup.dll backup_core.obj nx_part_backup.obj %SIGNOBJ% backup_ui.res "%SDK%\libufun.lib" "%SDK%\libugopenint.lib" user32.lib shell32.lib ole32.lib
if errorlevel 1 goto failed
if /i "%~2"=="sign" (
  if not defined SIGNOBJ (
    echo NXSigningResource.cpp is required for Siemens NX signing.
    goto failed
  )
  call :sign
  if errorlevel 1 goto failed
) else echo Unsigned build: NX may require an NX Open Author license to load it.
copy /y NxPartBackup.dll "%OUT%\NxPartBackup.dll" >nul
if errorlevel 1 goto failed
echo Building the installer...
rc.exe /nologo /i "%PROJECT%src" /fo installer_ui.res "%PROJECT%src\installer_ui.rc"
if errorlevel 1 goto failed
cl.exe %CFLAGS% /I"%SDK%" /c "%PROJECT%src\installer.cpp"
if errorlevel 1 goto failed
link.exe /nologo /subsystem:windows /MACHINE:%MACHINE% /out:NxPartBackupSetup.exe installer.obj installer_ui.res user32.lib shell32.lib advapi32.lib ole32.lib comctl32.lib version.lib gdi32.lib
if errorlevel 1 goto failed
copy /y NxPartBackupSetup.exe "%PROJECT%release\NxPartBackupSetup.exe" >nul
if errorlevel 1 goto failed
popd
endlocal
exit /b 0

:test
rem The notice delay is shortened in tests: the shipped value is 3000 ms, but a test suite that
rem sleeps three seconds per announced round adds up, and the behaviour under test is "no export
rem before the announced moment", not the length of that moment.
cl.exe %CFLAGS% /DWNT_STATIC_LINK /DNXPARTBACKUP_NOTICE_MS=400 /I"%SDK%" /c "%PROJECT%src\backup_core.cpp" "%PROJECT%tests\backup_test.cpp"
if errorlevel 1 goto failed
link.exe /nologo /subsystem:console /MACHINE:%MACHINE% /out:backup_test.exe backup_core.obj backup_test.obj backup_ui.res user32.lib shell32.lib ole32.lib
if errorlevel 1 goto failed
backup_test.exe "%PROJECT%.build\fixtures"
if errorlevel 1 goto failed
popd
endlocal
exit /b 0

:usage
echo Usage: build.cmd [x64^|x86] [sign^|test]
exit /b 2

:init_vc
if not defined VS_INSTALL (
  where cl.exe >nul 2>nul
  exit /b %errorlevel%
)
if not exist "%VS_INSTALL%\VC\Auxiliary\Build\vcvarsall.bat" exit /b 1
call "%VS_INSTALL%\VC\Auxiliary\Build\vcvarsall.bat" %ARCH%
exit /b %errorlevel%

:sign
set "SIGNER="
for %%S in ("%UGII_BASE_DIR%\NXBIN\signcpp.exe" "%UGII_BASE_DIR%\UGII\signcpp.exe" "%SDK%\signcpp.exe" "%SDK%\nxsign.exe" "%UGII_BASE_DIR%\UGII\nxsign.exe") do if not defined SIGNER if exist "%%~S" set "SIGNER=%%~S"
if not defined SIGNER (
  echo No Siemens signing tool was found.
  exit /b 1
)
set "PATH=%UGII_BASE_DIR%\NXBIN;%UGII_BASE_DIR%\UGII;%SDK%;%PATH%"
"%SIGNER%" "%CD%\NxPartBackup.dll"
exit /b %errorlevel%

:failed
popd
endlocal
exit /b 1
