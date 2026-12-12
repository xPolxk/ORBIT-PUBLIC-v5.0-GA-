"""Produce the clean PUBLIC-BIS source candidate without any local runtime or data."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import zipfile
ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from scripts.setup_modular import portable_kit_files
from scripts.public_release.layout import FOLDERS, MANIFEST, digest, inventory, ordinary
from scripts.public_release.privacy_gate import scan_tree

GUIDE='''O.R.B.I.T. 5.0 NEXUS — PUBLIC-BIS.3 / ODK 1.4.18

1. Extrayez le ZIP complet dans un nouveau dossier. Fermez l'ancienne instance ORBIT via Quitter dans la zone de notification. Sauvegardez vos données locales si vous souhaitez les conserver.
2. Double-cliquez sur Setup.exe. Choisissez de préparer le dossier extrait (par défaut) ou un nouveau dossier. Ne choisissez pas un dossier existant d'une autre version. Le raccourci Bureau est facultatif.
3. La préparation utilise le SETUP modulaire existant. Les pourcentages représentent les étapes achevées, non une estimation du temps restant. La première préparation de ce candidat de test exige Windows x64, Python 3.11+ avec Tk et éventuellement un accès à Internet pour les dépendances Python déclarées. Ne désactivez pas SmartScreen ni l'antivirus. Les nouveaux lanceurs ne sont pas signés.
4. À la fin, lancez ORBIT.exe. Aucun Python externe n'est requis pour le fonctionnement du moteur compilé. ODK reste facultatif et utilise Python pour ses tests.
5. Ouvrez Paramètres pour contrôler les sources, le journal, les exclusions et la synchronisation Chrome. Les données existantes et les autorisations sont conservées. Aucune collecte n'est déclenchée par l'installation elle-même.
6. Pour retirer l'application, quittez ORBIT puis supprimez son dossier et le raccourci si créé. L'historique et les réglages existants sont conservés dans le dossier WindowsActivityExplorer sous %LOCALAPPDATA% (ou à l'emplacement de base configuré). Leur suppression est distincte : ne supprimez ce dossier qu'après sauvegarde et consentement explicite. Aucun service Windows ni élévation de privilèges n'est ajouté par ce SETUP.

Cette livraison est un candidat de test, pas une version GA signée ni une installation autonome qualifiée sans Python. Les binaires x64 de lancement ont été compilés sous Linux et doivent être testés sous Windows. Les anciens fichiers de développement et les rapports personnels ne sont pas livrés. Les empreintes vérifient l'intégrité, pas l'identité de l'éditeur.
'''
ODK='''ODK — mode d'emploi

Après avoir préparé ORBIT, ouvrez ODK.exe dans le dossier ODK. Choisissez la campagne Complet, puis lancez le diagnostic. La validation de votre historique réel est facultative : elle utilise une copie locale temporaire, ORBIT fermé. N'activez cette option que si vous le souhaitez. Ne partagez jamais cette copie.

Les résultats apparaissent dans ODK/Rapport ODK. Le ZIP A_TRANSMETTRE.zip contient uniquement les rapports structurés, un résumé lisible et les instructions destinées à l'IA. Les journaux bruts restent privés. Si un contrôle détecte une donnée sensible potentielle, la publication du ZIP est refusée ; ne transmettez pas un rapport ancien ou un journal brut à sa place.

Vous pouvez examiner et transmettre volontairement A_TRANSMETTRE.zip à ChatGPT ou Claude. Si votre offre gratuite ne permet pas de joindre un ZIP, ouvrez-le localement et copiez d'abord RESUME.txt et INSTRUCTIONS_IA.txt ; joignez ODK_RAPPORT.json ou copiez uniquement les sections nécessaires si l'IA demande des détails. Aucun abonnement payant n'est nécessaire pour lire les textes. Les limites de pièces jointes dépendent de l'offre.

OK : contrôle réussi. ECHEC : anomalie à analyser. NON_EXECUTE : non validé, pas nécessairement un défaut. PARTIEL : certaines preuves restent manquantes. Les tests de laboratoire ne constituent pas une qualification native intégrale. Le rapport ODK ne contient pas l'historique à analyser et n'est jamais envoyé automatiquement.
'''
PRIVACY='''Confidentialité et données locales

ORBIT enregistre localement des références Windows, événements de fenêtre/processus et, selon les réglages, des visites et téléchargements Chrome ou d'autres références. La synchronisation Chrome reste consentie. Par défaut, le mode hôte seul minimise les adresses. Les modes détaillés filtrent les paramètres connus susceptibles de contenir des mots de passe, jetons, e-mails, signatures et identifiants. Les titres associés aux URL filtrées sont remplacés par l'hôte. Le filtrage n'est pas exhaustif : une URL, un titre ou un chemin de fichier peut contenir une information privée non reconnaissable. Le mode domaine seul reste le choix le plus protecteur. Les traces anciennes ne sont pas modifiées automatiquement ; les fonctions existantes de réduction et d'oubli Chrome permettent de les traiter volontairement.

La collecte Chrome cible le fichier History et les tables de visites, URL et téléchargements autorisées ; elle ne lit pas les bases de mots de passe, cookies de session ou formulaires. Certaines méthodes de lecture nécessitent une copie temporaire locale du fichier History et de son journal SQLite ; celle-ci peut contenir des métadonnées supplémentaires et subsister après un arrêt brutal. Les fichiers d'historique et les sauvegardes ne sont pas chiffrés par ORBIT. Aucun envoi automatique de l'historique, des diagnostics ou des identifiants n'est ajouté. Le SETUP peut télécharger des dépendances Python : ce trafic ne contient pas l'historique ORBIT.

Le partage ODK est volontaire. Le filtre de publication recherche les formats courants de secrets, adresses e-mail, URL et chemins absolus ; les fichiers non autorisés et journaux bruts sont exclus. Un contrôle automatique ne prouve pas l'absence de toute information sensible imaginable. Relisez le rapport avant partage.
'''

QUALIFICATION = r"""RECETTE DE QUALIFICATION PUBLIC-BIS.3 / ODK 1.4.18

A. Candidat source (Windows x64, Python 3.11+ avec Tk).
1. Extraire entièrement dans un dossier neuf, idéalement avec espaces et accents. Arrêter l’ancienne instance via Quitter. Ne pas supprimer l’historique.
2. Double-cliquer sur Setup.exe. Vérifier les trois écrans du Setup natif, le véritable logo sur chacun, l’absence de console, la progression réelle et la sélection du dossier. Les étapes ne sont pas navigables pendant l’installation réelle ; aucun bouton de simulation ne subsiste. Tester un dossier déjà existant : refus sans modification. Ne pas lancer ORBIT à la fin lors du premier test.
3. Vérifier ORBIT.exe et les quatre dossiers racine. Lancer ORBIT depuis ORBIT.exe à la racine : animation transparente (2 s maximum cible), sans ancien panneau noir. Tester les arrondis en verre transparent, flouté et opaque avec Glass activé, ainsi que le redimensionnement par les huit bords/coins, puis fermer la fenêtre : icône de notification et journal toujours actifs. Quitter réellement depuis la zone de notification. Vérifier les périodes 2H–24H et les filtres Archives.
4. Activer Chrome avec consentement, choisir le niveau d’URL, ouvrir des pages de test et télécharger un fichier non sensible. Vérifier délai de collecte, fichier téléchargé et filtrage des paramètres sensibles fictifs. Ne jamais tester avec de vrais secrets.
5. Lancer ODK/ODK.exe, choisir Complet, ne pas activer la validation de données réelles si inutile. Transmettre uniquement ODK/Rapport ODK/A_TRANSMETTRE.zip après lecture. Noter les anomalies manuelles séparément. Un contrôle ignoré ne vaut pas réussite.

B. Production du candidat autonome (développeur, VM Windows x64 jetable).
Installer une distribution officielle CPython x64 propre avec Tcl/Tk, pip et venv (même version que le producteur). Conserver sa licence. Ne pas utiliser un environnement virtuel ni un Python contenant des données personnelles. Depuis le dossier public extrait, exécuter dans PowerShell :
  py -3 -c "import sys; print(sys.base_prefix)"
  py -3 Script/Composants/scripts/public_release/standalone.py --python-home "CHEMIN_CPYTHON_PROPRE" --output "C:\build\ORBIT_AUTONOME.zip"
Le producteur télécharge les roues épinglées et leurs dépendances résolues, compile et qualifie le runtime sur une copie isolée, exporte seulement les composants natifs vérifiés, puis vérifie la préparation d’une deuxième copie avec le Python et les roues inclus. Aucun rapport privé, venv local ou base d’activité n’est exporté. Les empreintes ne garantissent pas la provenance. Vérifier les licences et l’origine des composants tiers avant publication.

C. Qualification autonome finale (autre VM Windows x64 propre, sans Python système).
Couper le réseau, extraire le candidat autonome intégralement, double-cliquer sur Setup.exe et répéter A. Vérifier que le runtime est importé, que PyInstaller n’est pas relancé, et que ODK fonctionne sans téléchargement. Contrôler le retrait du dossier après Quitter, la conservation de l’historique et le raccourci facultatif. Ne pas désactiver SmartScreen ni l’antivirus. La signature Authenticode n’est pas fournie. Ne prononcer le GO qu’après ces preuves et la revue du paquet autonome.
"""

def build(root,launchers,out,roadmap=None):
    root=Path(root).resolve(); launchers=Path(launchers).resolve(); out=Path(out).resolve()
    if out.exists():raise FileExistsError('Destination existante : '+out.name)
    out.mkdir()
    for folder in FOLDERS:(out/folder).mkdir(parents=True,exist_ok=True)
    for name,target in [('Setup.exe','Setup.exe'),('ODK.exe','ODK/ODK.exe'),('ORBIT.exe','Script/Launchers/ORBIT.exe'),('Splash.exe','Script/Launchers/Splash.exe')]:
        p=launchers/name
        if not ordinary(p) or p.read_bytes()[:2]!=b'MZ':raise ValueError('Lanceur Windows absent.')
        shutil.copyfile(p,out/target)
    if digest(out/'Script/Launchers/Splash.exe')!='ac2561f63f5dc4857db57c56ba9cc8157c833fce3b4acb1debba565ad2a461aa':
        raise ValueError('Splash différent de la référence validée.')
    dest=out/'Script/Composants'
    for name,raw in portable_kit_files(root).items():
        p=dest/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(raw)
    # The internal fallback launcher script is not part of portable_kit_files.
    shutil.copyfile(root/'LANCER.bat',dest/'LANCER.bat')
    # Include the current source-side qualification documentation only.
    (out/'Read me'/'Bienvenue.txt').write_text(GUIDE,encoding='utf-8-sig')
    (out/'ODK'/'Read me'/'Mode emploi ODK.txt').write_text(ODK,encoding='utf-8-sig')
    (out/'ODK'/'marche a suivre.txt').write_text('Lire ODK/Read me/Mode emploi ODK.txt. Envoyer seulement A_TRANSMETTRE.zip, si vous le souhaitez.\n',encoding='utf-8-sig')
    (out/'Docs'/'Confidentialite.txt').write_text(PRIVACY,encoding='utf-8-sig')
    if roadmap: shutil.copyfile(roadmap,out/'Docs'/'Feuille de route PUBLIC-BIS.md')
    (out/'Docs'/'Qualification Windows.txt').write_text(QUALIFICATION,encoding='utf-8-sig')
    (dest/'README.md').write_text('# O.R.B.I.T. 5.0 NEXUS — RC3\nENGINE 3.0 INTELLIGENCE RC4 · ODK 1.4.18 · PUBLIC-BIS.3\n\nSources de qualification. Pour l’installation graphique, ouvrir Setup.exe à la racine publique. Voir ../../Read me et ../../Docs.\n',encoding='utf-8')
    count,findings=scan_tree(out)
    if findings:raise ValueError('Contrôle confidentialité refusé : '+str(findings))
    (out/'Docs'/'Audit distribution.txt').write_text(f'Contrôle automatique du paquet source : {count} fichiers inspectés avant ajout du rapport et du manifeste. Aucun signal sur les formats de secrets recherchés. Aucune base personnelle, archive imbriquée, journal brut ni lien autorisé. Contrôle non exhaustif.\n',encoding='utf-8-sig')
    files={p.relative_to(out).as_posix():{'bytes':p.stat().st_size,'sha256':digest(p)} for p in sorted(out.rglob('*')) if p.is_file()}
    (out/MANIFEST).write_text(json.dumps({'format':1,'candidate':'PUBLIC-BIS.3','files':files},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    inventory(out)
    return out

def archive(folder,output):
    output=Path(output);folder=Path(folder)
    if output.exists():raise FileExistsError(output.name)
    with zipfile.ZipFile(output,'x',zipfile.ZIP_DEFLATED,compresslevel=7) as z:
        for p in sorted(folder.rglob('*')):
            name=folder.name+'/'+p.relative_to(folder).as_posix()
            if p.is_dir():z.writestr(name+'/',b'')
            else:z.write(p,name)
    with zipfile.ZipFile(output) as z:
        if z.testzip() is not None:raise ValueError('ZIP invalide.')
    return output
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('launchers',type=Path);p.add_argument('folder',type=Path);p.add_argument('zip',type=Path);p.add_argument('--roadmap',type=Path);a=p.parse_args();print(archive(build(ROOT,a.launchers,a.folder,a.roadmap),a.zip))
