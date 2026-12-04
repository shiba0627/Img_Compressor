@echo off
rem Desktop launcher for Img_Compressor (requires uv on PATH)

rem ===== Set the absolute path of the project folder (the folder that contains main.py) =====
set "PROJECT_DIR=C:\path\to\Img_Compressor"
rem ==========================================================================================

cd /d "%PROJECT_DIR%" || (
    echo [ERROR] Project folder not found: %PROJECT_DIR%
    pause
    exit /b 1
)

where uv >nul 2>&1 || (
    echo [ERROR] uv is not installed or not on PATH.
    pause
    exit /b 1
)

uv run python main.py
if errorlevel 1 (
    echo.
    echo [ERROR] The application exited with an error.
    pause
)
