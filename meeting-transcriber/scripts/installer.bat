@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Transcripteur de reunions - installation du moteur local
cd /d "%~dp0\.."

echo ==========================================================
echo   Transcripteur de reunions (local)
echo   Installation du moteur local
echo ==========================================================
echo.
echo Cette installation va :
echo   1. creer un environnement Python isole dans engine\.venv
echo   2. installer les bibliotheques necessaires (environ 400 Mo)
echo   3. telecharger les modeles d'IA (voir ci-dessous)
echo.
echo Tout reste sur ce PC. Aucun abonnement, aucune cle d'API.
echo.

call :trouver_python
if errorlevel 1 goto :fin_erreur
echo [1/4] Python detecte : %PY_DESC%
echo.

echo [2/4] Creation de l'environnement Python (engine\.venv)...
if exist "engine\.venv\Scripts\python.exe" (
    echo       Environnement deja present : reutilise.
) else (
    %PY_CMD% -m venv "engine\.venv"
    if errorlevel 1 (
        echo ERREUR : impossible de creer l'environnement Python.
        goto :fin_erreur
    )
)
set "VENV_PY=%CD%\engine\.venv\Scripts\python.exe"
echo.

echo [3/4] Installation des bibliotheques...
"%VENV_PY%" -m pip install --upgrade pip --quiet
"%VENV_PY%" -m pip install -r "engine\requirements.txt"
if errorlevel 1 (
    echo.
    echo ERREUR : l'installation des bibliotheques a echoue.
    echo Causes frequentes : pas de connexion Internet, ou un proxy d'entreprise.
    goto :fin_erreur
)
echo.

echo [4/4] Choix du profil et telechargement des modeles
echo.
echo   1. equilibre  ^(recommande^) direct Parakeet + affinage Whisper small   ~1,2 Go
echo   2. leger      direct Parakeet seul ^(PC modeste^)                       ~0,7 Go
echo   3. qualite    direct Parakeet + affinage Whisper large-v3-turbo        ~2,3 Go
echo.
set "PROFIL=equilibre"
set /p CHOIX="Votre choix [1-3, Entree = 1] : "
if "%CHOIX%"=="2" set "PROFIL=leger"
if "%CHOIX%"=="3" set "PROFIL=qualite"
echo.
echo Profil retenu : %PROFIL%
echo Telechargement depuis huggingface.co ^(versions figees, verification SHA-256^)...
echo.

pushd engine
"%VENV_PY%" -m mt_engine install --profile %PROFIL%
set "RC=%ERRORLEVEL%"
popd
if not "%RC%"=="0" (
    echo.
    echo ERREUR : le telechargement des modeles a echoue.
    echo Relancez ce script : les fichiers deja recus sont conserves.
    goto :fin_erreur
)

> "engine\config.json" echo {
>> "engine\config.json" echo   "profile": "%PROFIL%"
>> "engine\config.json" echo }

echo.
echo ==========================================================
echo   Installation terminee.
echo.
echo   Etapes suivantes :
echo     1. lancez scripts\demarrer-moteur.bat ^(laissez la fenetre ouverte^)
echo     2. chargez l'extension dans Chrome : voir docs\installation.md
echo ==========================================================
echo.
pause
exit /b 0

:trouver_python
set "PY_CMD="
for %%V in (3.13 3.12 3.11) do (
    if not defined PY_CMD (
        py -%%V -c "import sys" >nul 2>&1 && set "PY_CMD=py -%%V" && set "PY_DESC=Python %%V (lanceur py)"
    )
)
if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if (3,11) <= sys.version_info < (3,14) else 1)" >nul 2>&1 ^
        && set "PY_CMD=python" && set "PY_DESC=python (dans le PATH)"
)
if not defined PY_CMD (
    echo.
    echo ERREUR : aucun Python 3.11 a 3.13 ^(64 bits^) n'a ete trouve.
    echo Installez Python 3.13 depuis https://www.python.org/downloads/windows/
    echo en cochant "Add python.exe to PATH", puis relancez ce script.
    exit /b 1
)
exit /b 0

:fin_erreur
echo.
pause
exit /b 1
