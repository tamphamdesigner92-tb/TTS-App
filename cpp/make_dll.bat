@echo off
setlocal enabledelayedexpansion

echo ============================================================
echo   Vi-TTS SRT Parser - Build Script
echo ============================================================

cd /d "%~dp0"

where cmake >nul 2>&1
if errorlevel 1 (
    echo [ERROR] CMake not found. Please install CMake first!
    pause
    exit /b 1
)

if not exist "_cmake_build" mkdir "_cmake_build"

set GENERATOR=

:: where cl >nul 2>&1
:: if not errorlevel 1 (
::     echo [INFO] Found MSVC (cl.exe)
::     set GENERATOR=Visual Studio 17 2022
::     goto :found_generator
:: )

where g++ >nul 2>&1
if not errorlevel 1 (
    echo [INFO] Found MinGW-w64 (g++.exe)
    set GENERATOR=MinGW Makefiles
    goto :found_generator
)

:found_generator
echo [INFO] Using generator: %GENERATOR%

echo.
echo [STEP 1/2] Configure...
cd _cmake_build

if "%GENERATOR%"=="" (
    cmake .. -DCMAKE_BUILD_TYPE=Release
) else (
    cmake .. -G "%GENERATOR%" -DCMAKE_BUILD_TYPE=Release
)

if errorlevel 1 (
    echo [ERROR] Configure failed!
    cd ..
    pause
    exit /b 1
)

echo.
echo [STEP 2/2] Build...
cmake --build . --config Release

if errorlevel 1 (
    echo [ERROR] Build failed!
    cd ..
    pause
    exit /b 1
)

cd ..

echo.
if exist "build\srt_parser.dll" (
    echo [OK] Build Success!
    echo Output: %~dp0build\srt_parser.dll
) else (
    if exist "_cmake_build\srt_parser.dll" (
        if not exist "build" mkdir "build"
        copy "_cmake_build\srt_parser.dll" "build\srt_parser.dll" >nul
        echo [OK] Build Success! (copied from _cmake_build)
        echo Output: %~dp0build\srt_parser.dll
    ) else (
        echo [ERROR] srt_parser.dll not found after build!
        pause
        exit /b 1
    )
)

echo.
pause