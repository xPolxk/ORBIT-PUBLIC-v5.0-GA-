# O.R.B.I.T. 5.0 NEXUS — MAIN consolidé / candidat GA

12 décembre 2026 — NEXUS 5.0.0-rc3 · ENGINE 3.0 RC4 · ODK 1.4.18

**GO réunification locale ; NO GO diffusion GA grand public à ce stade.**

## Réunification
- Le paquet PUBLIC-BIS.3 devient la référence principale. Tous les 297 fichiers du paquet sont identiques octet pour octet ; seul le nom du conteneur ZIP et du dossier racine change. Les identifiants internes RC3/PUBLIC-BIS.3 sont conservés pour ne pas invalider les preuves.
- Comparaison directe avec le MAIN ODK 1.4.15 : orbit/ 94 → 96 fichiers (85 identiques, 9 modifiés, 2 nouveaux) ; tests/ 109 → 112 (104 identiques, 5 modifiés, 3 nouveaux) ; scripts/ 58 → 68 (48 identiques, 10 modifiés, 10 nouveaux). Aucun fichier manquant dans ces trois arbres. Les anciens documents de développement (434 fichiers absents du paquet public), la configuration Git et les workflows restent dans l'ancien MAIN archivé. Ce n'est pas une fusion Git ; aucun dépôt modifié. Ne pas supprimer l'ancien MAIN de développement.
- Setup et splash approuvés, cadre Glass, Chrome, historique et ODK conservés. Pas d'intégration de moteur R&D non qualifié.

## Vérifications finales réalisées
- Nouvelle exécution Linux isolée complète : 1 267 tests réussis, 0 échec, 0 ignoré, 21,739 s (2 processus).
- Rapport Windows ODK 1.4.18 du 12 décembre : 1 262 réussis, 5 ignorés, 0 échec ; état PARTIEL. Qt, Win32/COM, EXE, interface ODK, SQLite, simulation 24 h, endurance et validation de la copie d'historique : OK. Le contrôle interface ODK inclut le smoke du Setup pour le layout public ; pas de preuve séparée des gestes utilisateurs. La couverture moteur rapportée est 96,25 %.
- Les empreintes source et tests recalculées correspondent au manifeste et au rapport. Runtime déclaré conforme aux sources et inchangé pendant la campagne. Le rapport indique runtime_build, runtime_imported=false : le paquet autonome n'est pas testé.
- 296 entrées déclarées au manifeste + le manifeste ; toutes les empreintes vérifiées. Copie vers un dossier avec espaces et accent vérifiée sous Linux, réextraction du nouveau ZIP et comparaison octet par octet. Splash identique à l'exécutable approuvé. Scan de confidentialité sur 297 fichiers : aucun signal des motifs recherchés (non exhaustif). Aucun rapport personnel ajouté au paquet.
- Source SHA-256 : 0b2735b9032d4745dc33ce4a8e686c68851695aab2f5900ab34bf212cf50a396
- Suite SHA-256 : 8f1bbcc4b1659feb0219fb0016ddeb8a6a7ee219f1d00e97f90a18908e235421
- ZIP MAIN SHA-256 : cb36f66ddf819e2b7f4002ae9d2dd1fe576ec271cfbca7b763589f6b9de02a15

## Dernières portes de sortie GA
- [x] Réunification MAIN et PUBLIC-BIS.3
- [x] Tests de régression Linux sur le candidat exact
- [x] Comparaison des preuves ODK Windows et intégrité du candidat
- [ ] Confirmer manuellement : installation, splash 2 s, trois modes Glass, redimensionnement 8 directions, maximisation/restauration, tray et collecte arrière-plan, filtres archives, Chrome et téléchargements avec consentement.
- [ ] Documenter les 5 tests ignorés : 1 hors Windows, 4 liens symboliques nécessitant une configuration adaptée ; qualifier la protection Windows correspondante, ne pas modifier artificiellement les résultats.
- [ ] Produire le paquet autonome Windows x64 via la recette Docs/Qualification Windows.txt (producteur Windows propre, CPython officiel et dépendances).
- [ ] Tester sur une deuxième installation Windows x64 propre sans Python externe et réseau coupé : Setup, import du runtime sans recompilation, lancement, ODK, retrait et données locales. Windows 10 non qualifié : ne pas annoncer sa compatibilité comme validée.
- [ ] Revue confidentialité et licences des composants du paquet autonome réellement produit ; signature Authenticode à traiter ou distribution non signée explicitement assumée. Ne pas contourner les protections Windows.
- [ ] Prononcer GO GA et figer les empreintes de l'artefact final.

## Règles
Aucun ajout fonctionnel ni retouche graphique avant GA, sauf anomalie démontrée. Pas de renommage interne en 5.0.0 avant décision de publication et validation du paquet exact. Les anciennes preuves privées et les sources de développement restent archivées séparément. Le paquet présent est un candidat de qualification, exige encore Python pour la préparation et ODK, et ne constitue pas un runtime autonome précompilé. Les EXE sont non signés. Les données existantes restent dans AppData ; leur suppression est indépendante.
