@echo off
setlocal
chcp 65001 >nul
title ASCII Piece

set "ROOT=%~dp0"
set "PYTHON=%ROOT%.venv\Scripts\python.exe"
set "SCRIPT=%ROOT%ascii_converter.py"

if not exist "%PYTHON%" (
    echo [Error] No se encontro el entorno virtual en "%PYTHON%".
    echo Ejecuta primero la instalacion de dependencias.
    pause
    exit /b 1
)

REM Si se arrastra un archivo o carpeta sobre este .bat, se ejecuta directamente
if not "%~1"=="" (
    if exist "%~1\*" (
        "%PYTHON%" "%SCRIPT%" --play "%~1" --loop
        exit /b %errorlevel%
    )
    set "EXT=%~x1"
    if /I "%EXT%"==".mp4" goto :run_video
    if /I "%EXT%"==".avi" goto :run_video
    if /I "%EXT%"==".mov" goto :run_video
    if /I "%EXT%"==".mkv" goto :run_video
    if /I "%EXT%"==".webm" goto :run_video

    "%PYTHON%" "%SCRIPT%" "%~1"
    exit /b %errorlevel%
)

REM Doble clic directo: abre el menu interactivo con selector de archivos
"%PYTHON%" "%SCRIPT%" --menu
exit /b %errorlevel%

:run_video
"%PYTHON%" "%SCRIPT%" "%~1" --play-after --loop
exit /b %errorlevel%
