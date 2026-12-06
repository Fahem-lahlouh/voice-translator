# Étude : faisabilité, choix techniques, architecture et plan

Ce document répond à la demande « analyser avant de développer ». Les chiffres
viennent de **mesures réelles** faites pour ce projet (scripts dans `bench/`,
procédure dans [tests.md](tests.md)), sur un PC sans carte graphique :
processeur Xeon 4 cœurs, modèles quantifiés en int8.

## 1. Résumé des décisions

| Sujet | Décision | Pourquoi (mesuré) |
|---|---|---|
| Capture | Extension Chrome MV3 : son de l'onglet (`tabCapture`) + micro, dans un document *offscreen* | Seule voie qui marche pour Teams/Meet/Zoom **dans Chrome** sans rien installer dans la réunion ; « moi » et « les autres » arrivent sur deux canaux séparés |
| Traitement | Moteur local Python (127.0.0.1) | Les modèles de qualité (Whisper, Parakeet, voix) ne tournent pas à une vitesse utile dans le navigateur ; Python les fait tourner 10 à 15 fois plus vite que le temps réel |
| Reconnaissance (direct) | **Parakeet TDT 0.6B v3** (ONNX, int8) | 8,4 % d'erreurs (FR), 2,3 % (EN), **16× plus rapide que le temps réel** ; texte affiché ≈ 0,6 s après la fin d'une phrase |
| Reconnaissance (affinage) | **Whisper small guidé par un glossaire**, en seconde passe, en arrière-plan | Sur une réunion technique : erreurs 15,4 % → **10,6 %**, termes techniques 8/16 → **13/16** ; le glossaire fait passer Whisper de 6/16 à 14/16 termes |
| Qui parle | Canal « micro » = moi ; autres voix : Silero VAD + pyannote segmentation-3.0 + WeSpeaker ResNet34 + regroupement en ligne, puis passe de fin de réunion | Vérification de voix : 3 % d'erreur (EER) ; diarisation en fin de réunion : **0 à 1,2 %** d'erreur d'attribution sur 3 conversations de 4 à 6 voix |
| Stockage | SQLite local (recherche plein texte FTS5), suppression sécurisée (`secure_delete` + `VACUUM`) | Rien ne quitte le PC ; suppression vérifiée octet par octet dans le fichier |
| Analyse (étape 3) | LLM **local** par défaut ; Claude API **seulement si vous l'activez** | Pas d'abonnement obligatoire ; option cloud à quelques centimes par réunion |

## 2. Ce que Chrome permet et interdit (limites à connaître)

| Limite | Conséquence | Ce que fait l'extension |
|---|---|---|
| `tabCapture` n'est accordé qu'après un geste de l'utilisateur sur l'onglet (clic sur l'icône ou raccourci) | Impossible de démarrer « tout seul » | C'est voulu : on ne démarre **jamais** à votre insu. Clic sur l'icône (ou **Ctrl+Maj+U**) sur l'onglet de la réunion, puis « Démarrer » |
| Capturer un onglet coupe son son pour vous | Vous n'entendriez plus la réunion | Le son est rejoué tel quel, sans modification (vérifié par le test de bout en bout) |
| Le document *offscreen* ne peut pas afficher la demande d'accès au micro | Le micro serait refusé | Page « Autoriser le micro » à ouvrir une fois (proposée automatiquement) |
| Les applications de bureau (Teams, Zoom installés) ne sont pas dans Chrome | Pas de capture possible par une extension | Utiliser la version web (teams.microsoft.com, meet.google.com, app.zoom.us). Une capture « système » relèverait d'un autre logiciel (hors périmètre) |
| Le son de l'onglet est **mixé** : on n'obtient pas une piste par participant | Il faut reconnaître les voix (diarisation) | Modèles de voix locaux, avec indice de confiance affiché |
| Votre voix n'est pas dans le son de l'onglet (la plateforme ne vous renvoie pas votre propre voix) | Il faut le micro | Second canal « moi » : votre attribution est donc **certaine** |
| Sans casque, le micro reprend le son des haut-parleurs (écho) | Des phrases des autres seraient attribuées à « moi » | Annulation d'écho de Chrome + détection d'écho par corrélation avec le son de l'onglet (les passages en écho sont ignorés) |
| Paroles simultanées | Un seul texte pour deux voix superposées | La parole dominante est transcrite ; passages douteux marqués « incertain » ou « inaudible » |
| Une seule capture par onglet | Si un autre outil capture déjà l'onglet, refus | Message clair |
| Option de test Chrome `--use-fake-ui-for-media-stream` | Refuse la capture d'onglet (`NO_HARDWARE`) | Découvert pendant les tests ; le test automatique s'en passe (voir tests.md) |

## 3. Faisabilité de chaque fonctionnalité demandée

Légende : ✅ fait et testé · 🟡 prévu (étape indiquée) · ⚠️ possible avec limite.

| Fonctionnalité | État | Comment / limite |
|---|---|---|
| Capturer Teams, Meet, Zoom web et autres sites dans Chrome | ✅ | Toute page Chrome qui joue du son ; testé automatiquement sur une page de réunion simulée. **À valider sur vos vraies plateformes** (procédure en §9) |
| Capturer mon micro sans gêner la réunion | ✅ | Le micro est partagé (Chrome l'autorise) ; rien n'est retiré à Teams/Meet/Zoom |
| Identifier automatiquement les interlocuteurs | ✅ | « Interlocuteur 1, 2… » + couleur ; 4 voix sur 4 retrouvées dans le test de bout en bout |
| Distinguer ma voix | ✅ | Par le canal micro (certain), pas par devinette |
| Nommer chaque voix | ✅ | Clic sur le nom dans le panneau ou l'historique ; s'applique à toute la réunion |
| Mémoriser les voix (avec consentement) | 🟡 étape 2 | Le moteur et la base sont prêts (empreintes stockées **uniquement** avec un consentement enregistré, effaçables) ; l'interface de gestion arrive à l'étape 2 |
| Indiquer quand l'identification est incertaine | ✅ | Étiquettes « probable » / « incertain » ; mesuré : « sûre » juste à 99-100 % |
| Transcription en temps réel | ✅ | ≈ 0,6 s (médiane) entre la fin d'une phrase et son affichage ; texte affiné ≈ 4 s plus tard |
| Multilingue FR/EN, détection automatique | ✅ | Par intervention ; Whisper : 100 % de langues correctes sur 61 extraits |
| Vocabulaire informatique, tickets, applications | ✅ ⚠️ | Glossaire personnel (Réglages) : guide Whisper et corrige la casse (« jenkins » → « Jenkins », « ABC 4512 » → « ABC-4512 ») ; reste imparfait sur les sigles prononcés à l'anglaise (« OAuth ») |
| Ponctuation | ✅ | Produite par les modèles |
| Ne rien inventer | ✅ ⚠️ | Filtres anti-hallucination (phrases parasites connues, répétitions, débit impossible, absence de parole) ; aucun LLM ne réécrit la transcription. Risque résiduel : un modèle peut **omettre** un mot (mesuré sur Parakeet) — l'affinage Whisper le corrige le plus souvent |
| Signaler inaudible / incertain | ✅ | « [passage inaudible] », mots peu sûrs soulignés en pointillé, intervention douteuse surlignée |
| Transcription complète en fin de réunion | ✅ | Historique + exports |
| Résumé, sujets, décisions, actions, responsables, échéances, questions sans réponse, mes tâches | 🟡 étape 3 | LLM local (ou Claude si activé) sur la transcription ; chaque élément renvoie à ses passages |
| Questions sur une réunion avec lien vers le passage | 🟡 étape 4 | Recherche des passages pertinents (plein texte + proximité) puis réponse **citant** les interventions (horodatage cliquable) ; « je ne trouve pas » si rien ne correspond |
| Historique, recherche mot-clé / date / interlocuteur | ✅ | Recherche plein texte insensible aux accents |
| Renommer réunion / interlocuteur, corriger le texte | ✅ | Le texte d'origine est conservé (traçabilité) |
| Export TXT / Markdown / JSON / PDF | ✅ | PDF via « Enregistrer au format PDF » de Chrome (mise en page d'impression dédiée) |
| Suppression définitive | ✅ | Vérifiée : aucune trace dans le fichier de la base après suppression |
| Démarrer / pause / arrêter, indicateur visible | ✅ | Pastille REC / II sur l'icône + indicateurs de Chrome ; en pause le micro est **réellement libéré** |
| Couleur par interlocuteur, page de réglages | ✅ | |
| Activer séparément transcription, résumé, conservation de l'audio | ✅ | + affinage, micro, distinction des voix ; l'audio n'est **pas** conservé par défaut |
| Information / consentement des participants avant capture | ✅ | Fenêtre obligatoire avant chaque démarrage, message prêt à copier dans le chat de la réunion |

## 4. Comparaison des solutions de reconnaissance vocale

Jeux de test : 40 extraits français (Multilingual LibriSpeech, 18 voix, 9,6 min),
21 extraits anglais (LibriSpeech test-clean, 3,5 min), et une **réunion
technique enregistrée** (89 s, 5 voix, 16 termes techniques, voix de synthèse
Piper). « Temps de calcul » = durée de calcul / durée de l'audio (0,10 = 10×
plus rapide que le temps réel), 4 cœurs, sans GPU.

| Moteur | Erreurs FR | Erreurs EN | Temps de calcul | Réunion technique (sans / avec glossaire) | Licence |
|---|---|---|---|---|---|
| Whisper small (CTranslate2) | 11,0 % | 5,1 % | 0,40 | 18,8 % / **10,1 %** — termes 6 → **14/16** | MIT |
| Whisper large-v3-turbo | **4,4 %** | 3,3 % | 0,75 à 1,07 | — / 10,1 % — 13/16 | MIT |
| Parakeet TDT 0.6B v3 (ONNX) | 8,4 % | **2,3 %** | **0,06** | 16,3 % / 16,3 % — 7 → 8/16 | CC-BY-4.0 |
| Services cloud (Azure, Google, Deepgram…) | non mesuré | | | | payant à la minute, audio envoyé hors du PC : **écarté** par défaut |

Points décisifs :

* **Whisper traite toujours une fenêtre de 30 s**, même pour une phrase de
  2 s : sur 4 cœurs, ≈ 3 à 4 s par intervention, quelle que soit sa longueur.
  En direct, cela donne un retard qui s'accumule dès que les interventions
  s'enchaînent. Parakeet n'a pas ce défaut (≈ 0,3 s par intervention).
* **Le glossaire ne fonctionne qu'avec Whisper** (il guide le décodage) ;
  Parakeet écrit « Janquin » pour Jenkins, « Gera » pour Jira.
* D'où l'architecture **en deux passes** : Parakeet affiche tout de suite,
  Whisper + glossaire remplace le texte quelques secondes après, quand le
  processeur est libre. Mesure en temps réel sur la réunion technique :

| | Direct (Parakeet) | Après affinage (Whisper small + glossaire) |
|---|---|---|
| Erreurs de mots | 15,4 % | **10,6 %** |
| Termes techniques reconnus | 8/16 | **13/16** |
| Délai d'affichage (médiane) | **0,56 s** (max 1,07 s) | 4,15 s |
| Charge processeur | 0,09 | +0,95 (rattrapée pendant les silences ; l'affinage finit 2 s après la réunion) |

Profils proposés à l'installation : **équilibre** (défaut, ci-dessus),
**léger** (Parakeet seul, PC modeste), **qualité** (affinage par
large-v3-turbo, PC 8 cœurs ou GPU).

## 5. Comparaison des solutions « qui parle ? »

| Solution | Direct | Qualité | Contraintes | Retenue |
|---|---|---|---|---|
| Canal micro séparé pour « moi » | oui | certaine | aucune | ✅ |
| Silero VAD + pyannote segmentation-3.0 + WeSpeaker ResNet34 (ONNX) + regroupement en ligne + passe finale | oui | mesurée ci-dessous | 33 Mo de modèles, 3 % du temps réel | ✅ |
| pyannote community-1 (pipeline complet, PyTorch) | non (fin de réunion) | très bonne | PyTorch (~2 Go), accès « gated » sur Hugging Face | possible plus tard en option de repasse |
| NeMo Sortformer | oui | bonne | limité à 4 interlocuteurs, PyTorch/NeMo lourd | non |
| Services cloud | oui | bonne | audio envoyé, payant | non |

Mesures (WeSpeaker ResNet34-LM + chaîne du moteur) :

* vérification de voix (même voix ou non ?) : **EER 3 %** sur 1 830 paires
  (extraits FR et EN de voix différentes) ; calcul d'une empreinte : 1 % du temps réel ;
* diarisation (conversations reconstituées à partir de vraies voix) :

| Conversation | Direct : erreur / voix trouvées | Fin de réunion : erreur / voix trouvées |
|---|---|---|
| 4 voix FR, 5,7 min | 0,0 % / 4 sur 4 | 0,0 % / 4 sur 4 |
| 6 voix FR, 6,3 min | 3,9 % / 10 sur 6 | **1,0 %** / 7 sur 6 |
| 5 voix FR+EN, 4,6 min | 1,6 % / 6 sur 5 | **0,3 %** / 5 sur 5 |
| Réunion technique (test de bout en bout) | | 21/21 interventions bien attribuées, 4 voix sur 4 |

* indice de confiance affiché en direct : « sûre » est juste dans 99 à 100 %
  des cas, « probable » dans 80 à 100 %, « incertaine » dans 33 à 100 %.

Limites honnêtes : ces conversations n'ont pas de chevauchements ni de
mauvais micros ; une vraie réunion sera moins nette (voix proches, coupures
réseau). Le direct crée parfois un interlocuteur en double ; la passe de fin
de réunion les fusionne. Vous pouvez toujours renommer à la main.

## 6. Architecture retenue

```
 Chrome ────────────────────────────────────────────────────────────────
  Onglet Teams/Meet/Zoom ──tabCapture──┐            Panneau latéral
  Micro ──getUserMedia (anti-écho)─────┤            (Démarrer/Pause/Arrêter,
                                       ▼             texte en direct, noms)
           Document offscreen : AudioWorklet 16 kHz,     ▲
           2 canaux alignés, son de l'onglet rejoué      │ événements
                                       │ PCM 16 bits     │ (WebSocket « ui »)
 ──────────────────────────────────────┼─────────────────┼────────────────
  Moteur local (Python, 127.0.0.1:47900, origine de l'extension vérifiée)
     canal « me »     : VAD ─► écho ? ─► Parakeet ─► filtres ─► « Moi »
     canal « others » : VAD ─► changements de voix ─► empreinte ─► qui ?
                        ─► Parakeet ─► filtres ─► glossaire ─► SQLite ─► UI
     arrière-plan     : affinage Whisper + glossaire ─► remplace le texte
     fin de réunion   : regroupement des voix ─► corrections ─► UI
     (étape 3-4)      : analyse et questions ─► LLM local (ou Claude si activé)
```

Modules (dossier `engine/mt_engine/`) : `vad` (détection de parole),
`asr_parakeet` et `asr` (reconnaissance + filtres anti-invention),
`speakers` (voix), `textproc` (glossaire, références de tickets), `session`
(une réunion : deux canaux, horloge, écho, affinage), `store` (SQLite),
`server` (WebSocket), `models` (téléchargement vérifié SHA-256, versions
figées), `config`. Extension : `background.js` (autorisations, pastille),
`offscreen.js` (audio), `sidepanel.*`, `history.*`, `options.*`.

### Avantages / inconvénients

| | Avantages | Inconvénients |
|---|---|---|
| Moteur local séparé | Vitesse (CPU natif), modèles de qualité, données sur le PC, réutilisable | Une fenêtre à laisser ouverte ; installation Python (script fourni) |
| Deux passes | Texte immédiat **et** vocabulaire technique juste | Le texte change quelques secondes après l'affichage (signalé par un bref surlignage) ; ~1 Go de modèles en mémoire |
| Diarisation légère (ONNX) | Pas de PyTorch, rapide, fonctionne en direct | Moins robuste que les meilleurs systèmes hors ligne sur les chevauchements |

## 7. Coûts

| Poste | Coût |
|---|---|
| Extension, moteur, modèles de transcription et de voix | **0 €** (modèles libres, exécutés sur votre PC) |
| Matériel | PC 4 cœurs / 8 Go suffisant (mesuré) ; 16 Go conseillés pour l'analyse locale (étape 3) |
| Espace disque | ~1,2 Go de modèles (profil équilibre) ; texte : quelques centaines de Ko par heure ; audio (désactivé par défaut) : ≈ 11 Mo/h par canal |
| Analyse par Claude (option, étape 3-4, désactivée par défaut) | Une réunion d'une heure ≈ 15 000 mots-jetons en entrée. Tarifs par million de jetons (entrée / sortie) : Claude Haiku 5.5 0,10 $ / 0,50 $, Sonnet 5.5 2 $ / 10 $, Opus 5.5 4 $ / 20 $. Résumé complet d'une réunion d'une heure : ≈ 0,003 $ (Haiku) à ≈ 0,10 $ (Opus). Une question : seuls les passages pertinents sont envoyés (≈ 3 000 jetons), soit moins d'un centime. Mise en cache des consignes pour réduire encore la facture |

## 8. Confidentialité, consentement et RGPD

* Aucun envoi de données hors du PC par défaut ; le moteur n'écoute que sur
  127.0.0.1 et n'accepte que l'extension (origine vérifiée, jeton facultatif).
* Avant **chaque** capture : rappel d'informer les participants, message prêt
  à copier ; la case doit être cochée pour démarrer.
* Les empreintes vocales sont des **données biométriques** (RGPD, art. 9) :
  elles ne sont enregistrées qu'avec un consentement explicite consigné
  (qui, quand, comment) et sont effaçables individuellement (étape 2).
* L'audio n'est pas conservé par défaut ; s'il l'est, il est supprimé avec la
  réunion. La suppression d'une réunion efface aussi l'index de recherche et
  compacte la base (vérifié par test).
* Informez-vous des règles de votre entreprise : certaines interdisent
  l'enregistrement ou la transcription des réunions, même avec information.

## 9. Plan par étapes et état d'avancement

| Étape | Contenu | État |
|---|---|---|
| **1. Socle** | Capture onglet + micro, moteur local, transcription directe + affinage, glossaire, filtres anti-invention, distinction des voix en direct et en fin de réunion, panneau (démarrer / pause / arrêter, couleurs, noms), consentement, historique (recherche, renommage, correction, exports, suppression), réglages, scripts Windows | **Fait — testé** (tests unitaires + autotest + test de bout en bout dans Chromium : 32 vérifications) |
| 2. Voix mémorisées | Enregistrement d'une voix avec consentement (de la personne concernée), reconnaissance automatique aux réunions suivantes, page de gestion et de suppression des empreintes | À faire — moteur et base déjà prêts |
| 3. Analyse de fin de réunion | Résumé, sujets, décisions, actions + responsables + échéances, questions sans réponse, « mes tâches » ; chaque élément renvoie aux passages ; LLM local, Claude en option explicite | À faire |
| 4. Questions sur une réunion | « Qu'est-ce que Tanguy m'a demandé ? », tickets cités, engagements… avec citations cliquables | À faire |
| 5. Finitions | Repasse « qualité » facultative de toute la réunion (large-v3-turbo), import/export des réglages, démarrage automatique du moteur avec Windows | À faire |

**Validation sur vos vraies réunions** (impossible à automatiser ici :
nécessite vos comptes Teams/Meet/Zoom) : suivez la check-list de
[tests.md](tests.md#validation-sur-de-vraies-réunions) lors de vos premières
réunions et notez ce qui ne va pas ; les réglages fins (seuils des voix,
glossaire) se font à partir de ces retours.

## 10. Modèles utilisés et licences

| Modèle | Rôle | Taille | Licence |
|---|---|---|---|
| nvidia/parakeet-tdt-0.6b-v3 (conversion ONNX istupakov) | reconnaissance directe | 670 Mo | CC-BY-4.0 |
| Whisper small (Systran/faster-whisper-small) | affinage | 480 Mo | MIT |
| Whisper large-v3-turbo (profil qualité) | affinage | 1,6 Go | MIT |
| Silero VAD v6 (inclus dans faster-whisper) | détection de parole | 2 Mo | MIT |
| pyannote segmentation-3.0 (ONNX) | changements de voix | 6 Mo | MIT |
| WeSpeaker ResNet34-LM (VoxCeleb) | empreintes de voix | 27 Mo | CC-BY-4.0 |

Toutes les versions sont figées (révision + empreinte SHA-256 vérifiée au
téléchargement) : une mise à jour en amont ne peut pas modifier votre
installation sans que vous le décidiez.
