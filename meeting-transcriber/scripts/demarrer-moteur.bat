@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Transcripteur de reunions - moteur local (laisser ouvert)
cd /d "%~dp0\.."

if not exist "engine\.venv\Scripts\python.exe" (
    echo ERREUR : le moteur n'est pas installe. Lancez d'abord scripts\installer.bat
    echo.
    pause
    exit /b 1
)

echo Demarrage du moteur local de transcription (127.0.0.1:47900)...
echo Laissez cette fenetre ouverte pendant vos reunions.
echo Fermer cette fenetre ^(ou Ctrl+C^) arrete la transcription.
echo.

pushd engine
".venv\Scripts\python.exe" -m mt_engine serve %*
set "RC=%ERRORLEVEL%"
popd

if not "%RC%"=="0" (
    echo.
    echo Le moteur s'est arrete avec le code %RC%.
    echo.
    pause
)
exit /b %RC%
