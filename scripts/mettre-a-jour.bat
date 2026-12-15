@echo off
rem Mise a jour automatique : telecharge la derniere version et relance le serveur.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0mettre-a-jour.ps1"
pause
