# Tests et mesures

Trois niveaux de tests, tous exécutés pour cette version, plus une procédure
de validation sur vos vraies réunions (qui ne peut pas être automatisée :
elle demande vos comptes Teams / Meet / Zoom et de vrais participants).

Environnement de mesure : processeur Xeon 4 cœurs, sans GPU, Linux,
Python 3.13, Chromium 15x sous Xvfb.

## 1. Tests unitaires du moteur (19 tests)

```bash
cd engine
.venv/bin/python -m unittest discover -s tests -t .      # Windows : scripts\lancer-tests.bat
```

Couvrent : glossaire et références de tickets, filtres anti-invention,
détection de langue, détection d'écho, horloge (pauses), calcul des
caractéristiques audio, regroupement des voix en direct et passe de fin de
réunion, base de données (cycle de vie, suppression sécurisée vérifiée dans
le fichier, consentement obligatoire des empreintes, requêtes de recherche
malformées), session complète à deux canaux avec pause, **affinage** (le
texte est remplacé, sauf s'il a été corrigé à la main ; la recherche suit le
texte affiné), refus d'écouter ailleurs que sur 127.0.0.1.

Résultat : **19/19 OK** (également vérifié dans un environnement Python vierge
installé depuis `engine/requirements.txt`).

## 2. Autotest du moteur sur une réunion enregistrée

Rejoue deux pistes (micro, onglet) dans **exactement** la chaîne utilisée en
réunion, en temps réel :

```bash
cd engine
.venv/bin/python -m mt_engine selftest ../test/audio/reunion_me.flac ../test/audio/reunion_others.flac \
    --realtime --glossary ../test/audio/glossaire.txt --me-name Said --json-out sortie.json
python ../bench/eval_selftest.py ../test/audio/reunion.json sortie.json
```

Réunion de test (`test/audio/`) : 89 s, 18 interventions, 5 personnes (dont
« moi » sur la piste micro), français et anglais, 16 termes techniques
(Jenkins, Kubernetes, API Gateway, Talend, PostgreSQL, Kibana,
Elasticsearch, Terraform, OAuth, Jira, ABC-4512…). Voix de synthèse libres
(Piper), générées par `bench/make_meeting.py`.

| Mesure | Résultat |
|---|---|
| Délai d'affichage (fin de phrase → texte) | médiane **0,56 s**, max 1,07 s |
| Délai du texte affiné | médiane 4,15 s |
| Erreurs de mots : direct → affiné | 15,4 % → **10,6 %** |
| Termes techniques : direct → affiné | 8/16 → **13/16** |
| Interventions bien attribuées | **21/21** (5 voix sur 5) |
| Charge : calcul / durée | 0,09 (direct) ; affinage terminé 2 s après la fin |

## 3. Test de bout en bout dans Chromium (32 vérifications)

Vrai Chromium, vraie extension chargée, vrai moteur, sous affichage virtuel :

```bash
cd engine && .venv/bin/pip install -r requirements-dev.txt && cd ..
xvfb-run -a -s "-screen 0 1280x900x24" node test/browser/e2e.mjs
# (Playwright requis : npm i playwright, ou PLAYWRIGHT_PATH=…)
```

Déroulé : la page `test/page/` joue la piste « autres participants » comme un
onglet de réunion ; le micro est simulé par Chrome à partir de la piste
« moi ». L'extension est invoquée par un **vrai raccourci clavier**
(Ctrl+Maj+U, envoyé au serveur X), comme le ferait l'utilisateur — c'est ce
qui accorde l'autorisation de capture.

Résultat : **32/32 vérifications réussies** :

* panneau ouvert par le raccourci, connecté au moteur ;
* information des participants : bouton inactif tant que la case n'est pas
  cochée ; annulation → aucune capture ;
* capture démarrée, pastille « REC », onglet signalé comme capturé par
  Chrome, **la page continue de jouer** (le son n'est pas coupé) ;
* premier texte affiché 5,6 s après le lancement de l'audio (première phrase
  de 3,8 s + délai de traitement) ;
* pause : pastille « II », **micro réellement fermé** ; reprise ;
* arrêt : document de capture fermé, plus aucun onglet capturé, pastille
  effacée ;
* 5 interventions « Said (moi) », 16 des autres, 4 voix sur 4 distinguées
  et numérotées sans trou, 21/21 interventions affinées, 12/16 termes
  techniques (ce passage contient une pause de 4 s), 18/18 interventions
  couvertes ;
* historique : recherche « Kubernetes », recherche sans résultat,
  renommage de la réunion et d'un interlocuteur, recherche par
  interlocuteur, correction (texte d'origine conservé), exports TXT
  (`10:02:20 – Said (moi) : …`), Markdown, JSON ;
* suppression définitive : la réunion disparaît et **aucun mot de la
  réunion ne subsiste dans le fichier de la base**.

Sorties : `test/out/` (captures d'écran du panneau et de l'historique,
transcriptions exportées, résultats JSON).

Défauts trouvés et corrigés grâce à ce test :

* les boutons Pause / Reprendre et l'interrupteur du micro n'atteignaient
  pas le document de capture (champ du message écrasé) ;
* espaces parasites dans l'affichage (« m 'en », « 2 .4 ») ;
* numérotation « Interlocuteur 5 » alors qu'il n'y avait que 4 voix.

Particularités du test (pas de la vraie utilisation) : l'option de test de
Chrome `--use-fake-ui-for-media-stream` refuse la capture d'onglet ;
l'autorisation du micro est donc inscrite dans le profil de test. À la
reprise après pause, le micro simulé repart du début de son fichier : deux
phrases « moi » apparaissent en double dans ce test.

## 4. Mesures comparatives des modèles (`bench/`)

Pour reproduire (outils : `engine/requirements-dev.txt`) :

```bash
# Jeux publics : Multilingual LibriSpeech FR « test » et LibriSpeech « test-clean »
# (fichiers parquet sur huggingface.co, CC-BY-4.0)
python bench/prepare_data.py mls_fr_test.parquet librispeech_test_clean.parquet donnees/set
python bench/bench_asr.py donnees/set whisper:small whisper:large-v3-turbo parakeet-v3
python bench/bench_speakers.py donnees/set engine/models
python bench/make_meeting.py voix_piper/ donnees/meeting      # nécessite piper-tts
python bench/bench_vocab.py donnees/meeting engine/models whisper:small whisper:small+glossaire parakeet-v3
```

Résultats détaillés et analyse : [etude.md](etude.md) (§4 et §5).

## Validation sur de vraies réunions

À faire lors de vos premières réunions ; notez les écarts (heure, plateforme,
ce qui était attendu) pour ajuster glossaire et seuils.

| # | Vérification | Teams web | Meet | Zoom web |
|---|---|---|---|---|
| 1 | Ctrl+Maj+U / icône sur l'onglet → panneau ouvert, « Démarrer » → message d'information affiché | ☐ | ☐ | ☐ |
| 2 | Les participants vous entendent normalement (micro partagé) et vous les entendez normalement | ☐ | ☐ | ☐ |
| 3 | Pastille REC ; indicateurs de Chrome (onglet capturé, micro) visibles | ☐ | ☐ | ☐ |
| 4 | Vos phrases sous « Prénom (moi) » ; aucune phrase des autres sous votre nom (avec casque, puis sans) | ☐ | ☐ | ☐ |
| 5 | Les autres voix séparées ; renommer un interlocuteur | ☐ | ☐ | ☐ |
| 6 | Texte affiché en 1 à 2 s ; termes du glossaire corrects après affinage | ☐ | ☐ | ☐ |
| 7 | Phrase en anglais transcrite en anglais (badge EN) | ☐ | ☐ | ☐ |
| 8 | Pause : indicateur micro de Chrome éteint ; reprise | ☐ | ☐ | ☐ |
| 9 | Partage d'écran / changement d'onglet pendant la réunion : la capture continue | ☐ | ☐ | ☐ |
| 10 | Arrêt : indicateurs éteints ; réunion dans l'historique, voix corrigées | ☐ | ☐ | ☐ |
| 11 | Réunion d'une heure : pas de message « le PC prend du retard » | ☐ | ☐ | ☐ |
| 12 | Export TXT et PDF lisibles ; suppression définitive | ☐ | ☐ | ☐ |
