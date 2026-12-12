# Recette Windows — NEXUS RC2 / avant GA
Aucune ligne ci-dessous n'est marquée réussie par défaut. Répéter sur Windows 10 et Windows 11 réels, sur une copie sauvegardée ou une VM de test, sans administrateur. Ne pas transmettre d'informations personnelles. Le workflow Windows Server inclus est un complément, pas une substitution aux postes client. En cas d'échec, conserver le dernier runtime et la sauvegarde.

| Contrôle | Procédure et résultat attendu | État |
|---|---|---|
| SETUP à froid | Dossier neuf sans runtime voisin ; `SETUP_EXE.bat --fresh` ; relever rapport, mode runtime_build, zéro test unitaire, contrôle natif positif. | À exécuter |
| SETUP chaud | Conserver runtime, appliquer cette version, lancer SETUP ; noter durée totale, mode et zéro test. Refaire trois fois avec source inchangée et noter séparément. Un contrôle inchangé ne vaut pas une mise à jour ni une qualification. Tester le nouveau contrôle court sur une vraie modification. | À exécuter |
| Portabilité | Après ODK Complet et export autorisé, décompresser archive sur poste compatible sans Python ; LANCER, vérifier affichage et base de test. | À exécuter |
| Collecte Chrome | Profil fictif consenti, navigation de test, relancer import, vérifier domaine/temps et absence de doublon ; pause/exclusion ; pas de profil réel transmis. | À exécuter |
| Collecte Steam et VLC | Jeu et média de test, comparer les traces aux actions réellement effectuées, distinguer références et observations ; vérifier relance et absence de doublon. | À exécuter |
| Historique Windows | Créer fichier et dossier fictifs, ouvrir/renommer, vérifier source, date et confiance ; ne pas assimiler une référence à une ouverture prouvée. | À exécuter |
| Veille / verrouillage | Journal actif, noter durée, verrouiller puis mettre en veille, reprendre ; vérifier absence de temps inventé et reprise de collecte. | À exécuter |
| Glass | Flou, transparent, opaque ; déplacer, redimensionner, maximiser/restaurer, changer DPI/écran, veille/reprise ; absence de coins carrés ou d'écran noir. | À exécuter |
| Endurance et ressources | ODK Endurance 24/72 h sans veille, puis utilisation réelle d'ORBIT 24–72 h séparément ; noter CPU/RAM et échantillons, erreurs, réponse, nombre de traces. | À exécuter |
| Perte de données | ODK validation sur copie consentie ; comparer comptes, dates, schéma et archives avant/après mise à jour. | À exécuter |
| Publication | ODK Complet exact, rapport et recette précédente, absence de régression critique ; exporter candidat uniquement après réussite. Exporter aussi le candidat complet avec `ODK.bat --export-portable-complet` ; vérifier le lancement sur poste sans Python et l’ODK séparément sur poste avec Python. Signature et publication GA restent à finaliser. | À exécuter |

## Actualisation ODK 1.4.7
Les sondes GPU/VRAM ne sont plus exécutées dans les campagnes ordinaires. Le contrôle du paquet précompilé et la sonde Chrome isolée sont décrits dans `docs/RELEASE_ODK_1.4.7.md`.
