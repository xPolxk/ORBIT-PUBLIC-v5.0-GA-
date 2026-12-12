# O.R.B.I.T. — PUBLIC-BIS.3 / ODK 1.4.18
Base : NEXUS 5.0 RC3 · ENGINE INTELLIGENCE 3.0 RC4 · PUBLIC-BIS.2 Frame Test.
MAIN préservé. Livraison unique de qualification, pas de publication GA.

## Intégration de l'ergonomie approuvée
- [x] Setup natif Windows x64 issu du UI Lab validé : fenêtre personnalisée arrondie, barre de titre discrète, étapes en pilules, champs et boutons arrondis, halo violet, typographie et composition conservées.
- [x] Logo officiel `wordmark_dark.png` sur les trois écrans, sans double O ; icône officielle de la barre de titre.
- [x] Liaison de la nouvelle interface au backend réel de préparation, progression d'après les étapes achevées, succès uniquement après activation du lanceur ; les commandes de démonstration sont retirées.
- [x] Splash natif validé (2 000 ms cible, rotation inchangée, fond transparent, traînée violette et fondu) : binaire repris à l'identique, SHA-256 contrôlé. Lancement séparé par ORBIT.exe à la racine ; ancien écran noir retiré. Aucun délai ajouté au moteur. Une initialisation dépassant 2 s peut continuer après disparition du logo. Le lanceur technique interne n'affiche pas cette animation.
- [x] Frame Test intégré : arrondis 28 px en mode opaque, transparent ou verre flouté lorsque Glass est activé ; redimensionnement quatre bords/quatre coins, minimum 960 × 600 adapté à l'écran ; état maximisé sans arrondis.
- [x] Racine publique simplifiée, protections de confidentialité, stockage local existant, Chrome et ODK conservés.
- [x] ODK 1.4.18 : contrôle du manifeste et de l'empreinte du splash, autotest du Setup natif sous Windows (rendu des trois écrans sans installation) associé au contrôle interface ODK. L'ODK ne remplace pas les gestes manuels de redimensionnement ou l'installation réelle.
- [x] Suite Linux isolée complète : 1 267 tests réussis, zéro échec et zéro ignoré, 15,798 s. 4 nouveaux tests d'intégration en plus des 7 tests Frame Test. Exécutables Windows compilés en croisé, sans exécution Windows ici.

## Qualification manuelle Windows — à réaliser
1. Fermer l'ancienne instance via Quitter dans la zone de notification. Extraire entièrement le ZIP dans un nouveau dossier.
2. Double-cliquer sur Setup.exe. Vérifier les trois écrans et le logo, la progression réelle et l'ouverture d'ORBIT en fin de préparation.
3. Depuis la racine, double-cliquer sur ORBIT.exe : vérifier le splash transparent, durée cible 2 s, même rotation, aucun rectangle noir.
4. Activer Liquid Glass. Tester opaque, transparent, verre flouté : coins arrondis (hors maximisation), redimensionnement par 4 bords et 4 coins, maximiser/restaurer et mémorisation de la géométrie.
5. Vérifier la zone de notification et la collecte en arrière-plan, les périodes et filtres des archives, la synchronisation Chrome et ses téléchargements si autorisés.
6. Lancer ODK/ODK.exe > Complet ; transmettre uniquement ODK/Rapport ODK/A_TRANSMETTRE.zip après lecture. Noter séparément les résultats visuels et manuels.

## Limites et suite
- Paquet de qualification source : Python 3.11+ avec Tk encore nécessaire à la première préparation et à ODK, dépendances éventuellement téléchargées. Aucun runtime Windows autonome précompilé. Les EXE sont non signés. Ne pas désactiver les protections Windows.
- Le constructeur autonome de PUBLIC-BIS.2 reste à exécuter sur Windows ; validation sur une VM distincte sans Python ni réseau, licences et signature à traiter avant diffusion publique.
- Pas de déplacement ni suppression automatique de l'historique existant. Les filtres de confidentialité ne sont pas exhaustifs.
- MAIN reste intact jusqu'à qualification réelle et intégration explicitement décidée.
