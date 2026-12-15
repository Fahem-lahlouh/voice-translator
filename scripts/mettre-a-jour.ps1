# Mise a jour automatique du doublage vocal local (Windows, PowerShell 5+).
#
# 1. retrouve l'installation (le dossier qui contient server\.venv) ;
# 2. arrete le serveur local s'il tourne ;
# 3. telecharge la derniere version et copie les fichiers par-dessus
#    (modeles et environnement Python conserves) ;
# 4. relance le serveur.
#
# Utilisation, dans l'invite de commandes :
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\mettre-a-jour.ps1
# Messages sans accents : la console Windows les affiche mal selon la page de codes.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Branch = 'claude/chrome-audio-translation-extension-u3khrn'
$ZipUrl = "https://github.com/Fahem-lahlouh/voice-translator/archive/refs/heads/$Branch.zip"
$Inner = 'voice-translator-' + ($Branch -replace '/', '-')

function Say($text) { Write-Host $text }
$OnWindows = $env:OS -eq 'Windows_NT'
function P([string[]]$parts) { return [IO.Path]::Combine($parts) }

function Test-Project($dir) {
    return (Test-Path (P $dir, 'scripts', 'demarrer-serveur.bat')) -and (Test-Path (P $dir, 'extension', 'manifest.json'))
}

# ------------------------------------------------ 1. trouver l'installation
Say ''
Say '=== Mise a jour du doublage vocal local ==='
Say ''
Say 'Recherche de votre installation...'
$candidates = New-Object System.Collections.Generic.List[string]
if ($PSScriptRoot) { $candidates.Add((Split-Path $PSScriptRoot -Parent)) }
foreach ($d in @('C:\doublage', (P $HOME, 'doublage'), (P $HOME, 'Downloads', 'doublage'), (P $HOME, 'Documents', 'doublage'), (P $HOME, 'Desktop', 'doublage'))) {
    $candidates.Add($d)
}
# Dossiers a la racine de C: (ex. C:\doublage), sans parcourir tout le disque.
if ($OnWindows) { Get-ChildItem -Path 'C:\' -Directory -ErrorAction SilentlyContinue | ForEach-Object { $candidates.Add($_.FullName) } }
foreach ($root in @((P $HOME, 'Downloads'), (P $HOME, 'Documents'), (P $HOME, 'Desktop'))) {
    if (-not (Test-Path $root)) { continue }
    try {
        Get-ChildItem -Path $root -Filter 'demarrer-serveur.bat' -Recurse -Depth 4 -ErrorAction SilentlyContinue |
            ForEach-Object { $candidates.Add((Split-Path (Split-Path $_.FullName -Parent) -Parent)) }
    } catch { }
}
$projects = $candidates | Select-Object -Unique | Where-Object { Test-Project $_ }
# Priorite a une installation complete (environnement Python present).
$installed = @($projects | Where-Object { Test-Path (P $_, 'server', '.venv', 'Scripts', 'python.exe') })
if ($installed.Count -gt 0) {
    $target = $installed[0]
} elseif (@($projects).Count -gt 0) {
    $target = @($projects)[0]
} else {
    $target = if ($OnWindows) { 'C:\doublage' } else { P $HOME, 'doublage' }
    Say 'Aucune installation trouvee : le projet sera installe dans C:\doublage.'
}
Say "Installation : $target"
if ($installed.Count -gt 1) {
    Say "Note : d'autres installations existent, elles ne sont pas modifiees :"
    $installed | Select-Object -Skip 1 | ForEach-Object { Say "  $_" }
}

# ------------------------------------------------ 2. arreter le serveur
$servers = @()
if ($OnWindows) { $servers = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -match 'vt_server' }) }
if ($servers.Count -gt 0) {
    Say 'Arret du serveur local en cours...'
    foreach ($p in $servers) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
}

# ------------------------------------------------ 3. telecharger et copier
$work = Join-Path ([IO.Path]::GetTempPath()) ('doublage-maj-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $work -Force | Out-Null
$zip = Join-Path $work 'doublage.zip'
Say 'Telechargement de la derniere version...'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Invoke-WebRequest -Uri $ZipUrl -OutFile $zip -UseBasicParsing
Say 'Decompression...'
Expand-Archive -Path $zip -DestinationPath $work -Force
$src = Join-Path $work $Inner
if (-not (Test-Project $src)) { throw "Archive inattendue : $src introuvable." }
Say 'Copie des fichiers...'
New-Item -ItemType Directory -Path $target -Force | Out-Null
if ($OnWindows) {
    robocopy $src $target /E /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "La copie a echoue (code robocopy $LASTEXITCODE). Fermez les fenetres qui utilisent ce dossier puis relancez." }
} else {
    Copy-Item -Path (Join-Path $src '*') -Destination $target -Recurse -Force
}
Remove-Item -Path $work -Recurse -Force -ErrorAction SilentlyContinue

# ------------------------------------------------ 4. installer si besoin, relancer
$py = P $target, 'server', '.venv', 'Scripts', 'python.exe'
if ($OnWindows) {
    if (-not (Test-Path $py)) {
        Say 'Premiere installation : lancement de installer.bat (repondez aux questions).'
        & cmd /c "`"$(P $target, 'scripts', 'installer.bat')`""
    }
    Say 'Demarrage du serveur local (nouvelle fenetre)...'
    Start-Process -FilePath (P $target, 'scripts', 'demarrer-serveur.bat') -WorkingDirectory $target
}

Say ''
Say '=== Mise a jour terminee ==='
Say "Projet : $target"
Say ''
Say 'Derniere etape, dans Chrome :'
Say '  1. ouvrez  chrome://extensions'
Say '  2. cliquez sur la fleche de rechargement de "Doublage vocal local"'
Say "     (si l'extension n'y est pas : Charger l'extension non empaquetee,"
Say "      puis choisissez le dossier $(P $target, 'extension'))"
Say ''
