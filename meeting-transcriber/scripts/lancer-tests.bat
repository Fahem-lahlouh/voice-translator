@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Transcripteur de reunions - tests
cd /d "%~dp0\.."

if not exist "engine\.venv\Scripts\python.exe" (
    echo ERREUR : lancez d'abord scripts\installer.bat
    pause
    exit /b 1
)
set "VENV_PY=%CD%\engine\.venv\Scripts\python.exe"

echo [1/2] Tests unitaires du moteur...
pushd engine
"%VENV_PY%" -m unittest discover -s tests -t .
set "RC1=%ERRORLEVEL%"
popd
echo.

echo [2/2] Autotest sur ce PC : reunion enregistree de 89 s ^(5 voix, vocabulaire technique^)
echo       Mesure la vitesse reelle de votre PC et la qualite obtenue.
pushd engine
"%VENV_PY%" -m mt_engine selftest ..\test\audio\reunion_me.flac ..\test\audio\reunion_others.flac --realtime --glossary ..\test\audio\glossaire.txt --me-name Said
set "RC2=%ERRORLEVEL%"
popd
echo.
echo Lecture du resultat : "retard_median_s" = delai entre la fin d'une phrase et son
echo affichage ^(cible : moins de 2 s^) ; "calcul_s" doit rester inferieur a "duree_audio_s".
echo.
pause
if not "%RC1%"=="0" exit /b 1
exit /b %RC2%
