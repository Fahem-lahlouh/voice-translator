# Installation

## Prérequis

* Windows 10/11, macOS ou Linux ; processeur 4 cœurs, 8 Go de mémoire
  (16 Go conseillés pour l'analyse locale à venir) ; ~2 Go d'espace disque.
* Google Chrome (ou Edge, Brave… basés sur Chromium) récent.
* Python 3.11 à 3.13, 64 bits.

## 1. Moteur local

### Windows

1. Installez Python 3.13 depuis https://www.python.org/downloads/windows/ en
   cochant **« Add python.exe to PATH »**.
2. Lancez `scripts\installer.bat`. Il crée `engine\.venv`, installe les
   bibliothèques (versions figées, `engine\requirements.txt`) puis télécharge
   les modèles du profil choisi depuis huggingface.co, avec vérification
   SHA-256 :

   | Profil | Direct | Affinage | Téléchargement | Pour |
   |---|---|---|---|---|
   | **equilibre** (défaut) | Parakeet v3 | Whisper small + glossaire | ~1,2 Go | 4 cœurs et plus |
   | leger | Parakeet v3 | — | ~0,7 Go | PC modeste |
   | qualite | Parakeet v3 | Whisper large-v3-turbo | ~2,3 Go | 8 cœurs et plus ou GPU |

3. Lancez `scripts\demarrer-moteur.bat` avant vos réunions et laissez la
   fenêtre ouverte. Le moteur écoute uniquement sur `127.0.0.1:47900`.
4. Facultatif : `scripts\lancer-tests.bat` vérifie l'installation et mesure la
   vitesse réelle de votre PC sur une réunion enregistrée.

### macOS / Linux

```bash
cd engine
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m mt_engine install --profile equilibre
.venv/bin/python -m mt_engine serve
```

### Réglages du moteur (facultatif)

Fichier `engine/config.json` (créé par l'installateur) :

```json
{
  "profile": "equilibre",
  "port": 47900,
  "auth_token": "",
  "refine_model": "",
  "cpu_threads": 0,
  "speaker_threshold": 0.40,
  "speaker_final_threshold": 0.45
}
```

* `auth_token` : jeton partagé à reporter dans les réglages de l'extension
  (protège contre un autre logiciel du PC qui voudrait parler au moteur).
* `refine_model` : `"none"` pour désactiver l'affinage, ou un autre modèle.
* Données : `%LOCALAPPDATA%\TranscripteurReunions` (Windows),
  `~/.local/share/transcripteur-reunions` (Linux) ; option `--data-dir`.

## 2. Extension Chrome

1. Ouvrez `chrome://extensions`, activez **Mode développeur**.
2. « Charger l'extension non empaquetée » → dossier `extension`.
3. Épinglez l'icône (puzzle → épingle).
4. Ouvrez les **Réglages** de l'extension :
   * votre prénom (affiché « Prénom (moi) ») ;
   * cliquez **« Autoriser le micro »** une fois (Chrome ne peut pas poser la
     question depuis la partie invisible de l'extension) ;
   * votre **glossaire** : un terme par ligne, éventuellement suivi de ses
     déformations fréquentes (`Kubernetes | cube air nettes`). Une clé de
     ticket en majuscules (`ABC`) fait écrire « ABC-4512 » ;
   * le message d'information des participants.
5. « Tester la connexion » doit afficher « moteur joignable ».

## 3. Utilisation

1. Rejoignez la réunion **dans Chrome** (pas l'application de bureau).
2. Sur cet onglet : clic sur l'icône de l'extension, ou **Ctrl+Maj+U**. Le
   panneau latéral s'ouvre.
3. « Démarrer » : confirmez que les participants sont informés (le message
   peut être copié dans le chat de la réunion). La pastille **REC** apparaît.
4. Le texte s'affiche en direct ; il est affiné quelques secondes après
   (bref surlignage jaune). Cliquez sur un nom pour le renommer.
5. « Pause » libère le micro ; « Arrêter » termine : la passe de fin de
   réunion corrige l'attribution des voix.
6. « Historique » : recherche, corrections, exports, suppression.

Conseils : un **casque** évite l'écho et améliore nettement la qualité ;
gardez l'onglet de la réunion ouvert (le fermer arrête la transcription).

## Dépannage

| Message | Solution |
|---|---|
| « moteur local : non démarré » | Lancez `scripts\demarrer-moteur.bat` |
| « Chrome n'a pas autorisé la capture de cet onglet » | Affichez l'onglet de la réunion, cliquez sur l'icône (ou Ctrl+Maj+U), puis « Démarrer » |
| « Micro non autorisé » | Réglages → « Autoriser le micro », ou décochez « Mon micro » |
| « Le PC prend du retard » | Profil `leger`, ou fermez des applications lourdes |
| Des phrases des autres apparaissent sous mon nom | Écho des haut-parleurs dans le micro : utilisez un casque |
