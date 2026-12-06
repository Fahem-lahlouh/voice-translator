# Transcripteur de réunions (local)

Extension Chrome qui transcrit vos réunions professionnelles (Teams, Google
Meet, Zoom… **dans Chrome**), distingue les interlocuteurs et conserve un
historique consultable. Tout est traité **sur votre PC** par un moteur local :
aucun abonnement, aucune donnée envoyée à l'extérieur.

```
10:02:15 – Tanguy : Est-ce que le ticket ABC-4512 a été livré en intégration ?
10:02:20 – Said (moi) : Oui, il a été livré et testé.
10:02:25 – Reda : Je vais faire les tests en préproduction.
```

## Ce que fait la version actuelle (étape 1, testée)

* capture du son de l'onglet de la réunion **et** de votre micro, sans
  perturber la réunion (vous continuez d'entendre normalement) ;
* transcription en direct (≈ 0,6 s après chaque phrase), français et anglais
  détectés automatiquement, puis **affinage** quelques secondes plus tard
  (vocabulaire technique, grâce à votre glossaire) ;
* « moi » reconnu de façon certaine (votre micro) ; les autres voix sont
  distinguées (« Interlocuteur 1, 2… », une couleur chacun), avec un indice
  de confiance ; un clic sur un nom pour le renommer ;
* passages inaudibles ou douteux signalés, jamais inventés ;
* information des participants demandée avant **chaque** démarrage ;
  pastille REC / II sur l'icône ; pause qui libère réellement le micro ;
* historique : recherche par mot-clé, date, interlocuteur ; renommer,
  corriger (texte d'origine conservé), exporter en TXT, Markdown, JSON, PDF ;
  supprimer définitivement.

À venir : mémorisation des voix avec consentement (étape 2), analyse de fin
de réunion — résumé, décisions, actions, échéances, mes tâches — (étape 3),
questions sur une réunion avec citations (étape 4). Voir
[docs/etude.md](docs/etude.md) pour l'étude complète, les mesures et le plan.

## Démarrage rapide (Windows)

1. Installez Python 3.13 (python.org, cochez « Add python.exe to PATH »).
2. Double-cliquez sur `scripts\installer.bat` (≈ 1,6 Go téléchargés au total,
   une seule fois).
3. Double-cliquez sur `scripts\demarrer-moteur.bat` et laissez la fenêtre
   ouverte.
4. Chrome → `chrome://extensions` → « Mode développeur » → « Charger
   l'extension non empaquetée » → dossier `extension`.
5. Sur l'onglet de votre réunion : icône de l'extension (ou **Ctrl+Maj+U**)
   → « Démarrer ».

Guide détaillé : [docs/installation.md](docs/installation.md).
Tests et validation : [docs/tests.md](docs/tests.md).

## Organisation

| Dossier | Contenu |
|---|---|
| `extension/` | Extension Chrome (Manifest V3) |
| `engine/` | Moteur local Python (`python -m mt_engine`) et ses tests |
| `scripts/` | Installation, démarrage, tests (Windows) |
| `test/` | Réunion de test enregistrée, test de bout en bout dans Chromium |
| `bench/` | Mesures comparatives des modèles (reconnaissance, voix, vocabulaire) |
| `docs/` | Étude, installation, tests |
