# Limites connues

## Limites de fond (inhérentes à l'approche)

* **Le doublage est décalé, pas instantané.** Il faut attendre la fin d'une
  phrase pour la traduire : c'est structurel. Compter **1,5 à 3 s** après la
  fin de chaque phrase anglaise sur un PC correct. Une traduction réellement
  simultanée demanderait des modèles « streaming » bien plus lourds.
* **Pas de voix d'origine conservée.** La voix française est une voix de
  synthèse unique ; elle ne reproduit ni la voix ni le ton du formateur, et ne
  distingue pas plusieurs intervenants.
* **La traduction peut se tromper.** Elle est faite phrase par phrase, avec un
  contexte volontairement court. Sur un passage ambigu, le français peut être
  inexact. Les sous-titres anglais (option) permettent de recouper.
* **Seule la paire anglais → français est installée.** Le serveur refuse
  explicitement toute autre paire plutôt que de faire semblant. En ajouter une
  demande un modèle OPUS-MT et une voix supplémentaires.
* **La reconnaissance n'est pas parfaite.** Les noms propres rares, les
  acronymes épelés et les accents marqués posent problème. Le glossaire
  corrige les cas récurrents ; il ne fait pas de miracle.
* **Quand la reconnaissance est trop incertaine, rien n'est dit.** C'est un
  choix : mieux vaut un silence qu'une phrase inventée. Vous verrez alors un
  compteur « passages incertains » dans la fenêtre de l'extension.

## Limites techniques actuelles

* **Un seul onglet à la fois.** Le serveur n'accepte qu'une session.
* **Chrome 116 minimum** (consommation d'un flux de capture dans un document
  offscreen).
* **Le démarrage exige un geste de votre part** sur l'onglet (icône ou
  `Ctrl+Maj+Y`). Imposé par Chrome, pas contournable.
* **La fenêtre du serveur doit rester ouverte.** Il n'est pas installé comme
  service Windows.
* **Pas de rattrapage après une pause.** « Reprendre » repart du son présent ;
  ce qui a été manqué est perdu.
* **Le premier démarrage est lent** : chargement des modèles en mémoire
  (quelques secondes à une minute selon le profil et le disque).
* **Les sous-titres existants ne sont pas exploités.** Ils pourraient servir à
  fiabiliser la reconnaissance ; ce n'est pas fait (et c'était une exigence :
  ne pas en dépendre).

## Ce qui n'a pas été vérifié

Par honnêteté, voici ce qui n'a **pas** été testé et ne doit donc pas être
présenté comme acquis :

| Point | État |
| --- | --- |
| **Fonctionnement sur Udemy** | **Non testé.** Pas de compte Udemy dans l'environnement de développement. L'adaptateur est écrit d'après la structure des adresses Udemy et testé sur une page qui reproduit le même comportement. Procédure de validation : [udemy.md](udemy.md). |
| **Windows** | **Non testé.** Le développement et les tests ont eu lieu sous Linux. Le code est multiplateforme (Python + extension Chrome) et les dépendances ont toutes des versions Windows 64 bits vérifiées, mais les scripts `.bat` n'ont pas été exécutés sur une vraie machine Windows. |
| **Accélération GPU** | **Non testée.** `"device": "cuda"` est accepté par la configuration, mais rien n'a été mesuré. |
| **Longues sessions (> 20 min)** | **Non testées.** Le plus long essai continu a duré environ 2 minutes. La mémoire est bornée par construction (files limitées, aucun historique conservé), mais ce n'est pas une mesure. |
| **Plein écran sur un vrai site** | Partiellement : le repositionnement des sous-titres en plein écran est écrit et lu, mais pas testé sur un lecteur réel. |
| **Autres navigateurs** (Edge, Brave) | Non testés. L'API utilisée existe chez eux, mais l'identifiant d'extension et donc l'autorisation côté serveur peuvent différer. |
| **Voix `upmc`** | Téléchargement et synthèse testés hors ligne ; pas essayée en session complète. |

Ce qui **a** été testé, et comment, est détaillé dans [tests.md](tests.md).

## Améliorations possibles après le MVP

Par ordre d'utilité estimée :

1. **Rattrapage intelligent après une pause** : reprendre là où la traduction
   s'était arrêtée plutôt qu'au son présent.
2. **Mémoire de traduction par cours** : réutiliser les traductions déjà
   faites d'une phrase identique (les formateurs se répètent beaucoup), ce qui
   réduit à la fois le retard et les incohérences.
3. **Glossaire par domaine**, avec des listes prêtes à l'emploi (TIBCO, AWS,
   Kubernetes, Java…) et import/export.
4. **Apprentissage du glossaire** : proposer d'ajouter un terme quand le même
   mot inconnu revient souvent.
5. **Utiliser les sous-titres quand ils existent** pour corriger la
   reconnaissance (en **option**, jamais comme dépendance).
6. **Installation du serveur en service Windows**, ou démarrage automatique au
   lancement de Chrome, pour ne plus avoir de fenêtre à garder ouverte.
7. **Prise en charge du GPU** documentée et mesurée (CTranslate2 CUDA).
8. **Autres paires de langues** (allemand, espagnol) : la structure est déjà
   prête, il ne manque que les modèles et les voix.
9. **Export des sous-titres** d'une leçon en `.srt` français, pour relire
   après coup — avec une option claire, puisque par défaut rien n'est
   conservé.
10. **Meilleure gestion des changements d'intervenant** (diarisation légère),
    pour alterner deux voix françaises.
11. **Un paquet d'installation unique** (`.exe`) embarquant Python, pour
    supprimer l'étape « installer Python ».

## Résumés

* Le résumé par IA est rédigé par un **petit modèle local** : il peut
  mélanger des personnages, inventer un détail ou reprendre une erreur de
  reconnaissance (un nom mal entendu peut devenir un nouveau personnage ou
  un nouveau lieu). Le marquage « appuyé / à vérifier » aide à repérer
  certaines erreurs, pas toutes.
* Il ne connaît que **ce qui est dit** : rien de ce qui se voit à l'image.
* Il ne couvre que les passages déjà doublés (la partie de la vidéo
  enregistrée dans la bibliothèque).
* Calcul lent sur un portable (plusieurs minutes pour 10 min de vidéo) et
  mémoire importante (≈ 6,5 Go pour le modèle standard) : le doublage peut
  ralentir s'il tourne en même temps.

## Vitesses et transcription téléchargée

* La vitesse de la vidéo est imposée au lecteur de la page. Un lecteur qui
  impose sa propre vitesse (rare) peut la remettre à 1× ; dans ce cas,
  utilisez le réglage de vitesse du site.
* En dehors d'un doublage en cours, la vitesse n'est appliquée qu'à la vidéo
  de l'onglet où vous la changez ; elle est ensuite réappliquée au début de
  chaque doublage.
* Une voix française à 0,5× prend du retard sur une vidéo à vitesse normale :
  ralentissez aussi la vidéo.
* La transcription téléchargée ne contient que les passages déjà doublés
  (enregistrés dans la bibliothèque). Si la bibliothèque est désactivée dans
  les options, il n'y a rien à télécharger.
* Le PDF utilise les polices standard (Helvetica) : les caractères hors
  alphabet latin (rares dans un cours en anglais) y sont remplacés par « ? ».
  Le TXT, le HTML et le SRT les conservent tous.
