"""Audit the 33 GA roadmap points against a real verbose unittest run.
A passing lab precondition does not certify a Windows feature or GA gate.
Run outside SETUP: python scripts/run_tests.py --parallel > suite.txt 2>&1
then python scripts/qualify_roadmap.py --log suite.txt --out roadmap.json.
"""
import argparse
import collections
import json
from pathlib import Path
import re
import sys
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.odk_core.report import unittest_summary,source_hash,harness_hash,version_of_app

# id, exact roadmap item, relevant test modules, scope of evidence / remaining gate
POINTS = [
('S01','SETUP courant ≤30 s',('test_setup_auto','test_setup_modular'),'BIS.6 Windows: 13,25 s, à revalider RC2 ; première construction distincte.'),
('S02','Mise à jour idéale ≤10 s',('test_bis7_consolidation','test_bis9_consolidation'),'Chronométrage Windows réel requis ; démarrage court implémenté.'),
('S03','Optimisation première compilation',('test_bis6_setup_glass','test_bis8_consolidation','test_bis9_consolidation'),'Recette COM réduite, gain à froid Windows non mesuré.'),
('S04','Réutilisation automatique du runtime',('test_setup_auto','test_bis6_setup_glass','test_bis9_consolidation'),'Import natif déjà confirmé BIS.6 ; anciennes recettes explicitement vérifiées en simulation.'),
('S05','Préparer distribution précompilée',('test_bis8_consolidation','test_bis9_consolidation','test_prebuilt_bundle'),'Export complet avec ODK implémenté ; véritable archive Windows à produire.'),
('E01','Fusion complète des optimisations CORE',('test_large_history','test_engine3','test_bis9_consolidation'),'Optimisations compatibles intégrées ; archive historique CORE complète non récupérée.'),
('E02','Optimiser CPU et RAM',('test_resource_budget','test_analysis_background','test_bis9_consolidation'),'Mesures du worker et des intervalles CPU renforcées ; application complète au repos à mesurer.'),
('E03','Accélérer recherche sur plusieurs millions de traces',('test_large_history','test_rare_search_export','test_bis9_consolidation'),'Recherche exacte testée ; cible 100 ms non atteinte. Mesures synthétiques séparées.'),
('E04','Précision des collecteurs',('test_sources','test_details','test_process_identity','test_historical_sources'),'Fixtures et contrats ; précision sur activités Windows réelles à vérifier.'),
('E05','Récupération automatique après erreur',('test_reader_recovery','test_worker','test_storage_failure_contracts'),'Régression laboratoire ; comportement natif en panne réelle à vérifier.'),
('E06','Corrélation intelligente des activités',('test_engine3','test_bis_hardening','test_nexus_engine3_bis'),'Oracle synthétique, provenance et confidentialité ; ne prouve pas une causalité.'),
('F01','Collecte réelle Chrome, Steam et VLC',('test_chrome_sync','test_browser_persistent','test_details','test_reference_sync'),'Parcours fictifs testés ; profil consenti réel NON_EXECUTE.'),
('F02','Précision historique Windows',('test_sources','test_historical_sources','test_native_contracts'),'Fixtures, datation et références ; journal réel à contrôler.'),
('F03','Statistiques et temps écran',('test_analytics','test_archive_usage','test_bis9_consolidation'),'Ruptures de session et durées simulées contrôlées ; observation réelle distincte.'),
('F04','Archivage automatique et manuel',('test_archive_usage','test_maintenance'),'Archivage, restauration, rollback et sauvegardes testés sur SQLite fictif.'),
('F05','Recherche, filtres et exports',('test_history','test_large_history','test_timed_history_exports'),'Égalité des résultats, annulation et export ; cible vitesse indépendante.'),
('F06','Confidentialité et exclusions',('test_phase2_privacy','test_intelligence','test_odk_bundle'),'Contrats de confidentialité et absence de données privées dans exports de test.'),
('T01','Qualification Windows 10 et 11',('test_native_contracts','test_setup_modular'),'Contrats simulés uniquement ; Windows 10/11 réels RC2 NON_EXECUTE.'),
('T02','Endurance réelle 24–72 h',('test_bis8_consolidation','test_worker'),'Protocole prêt ; endurance longue NON_EXECUTE.'),
('T03','Recherche fuites mémoire',('test_analysis_background','test_resource_budget','test_bis8_consolidation'),'Vérifications bornées et instrumentation ; aucune absence de fuite longue déduite.'),
('T04','Veille et reprise',('test_bis8_consolidation','test_bis9_consolidation','test_controller'),'Sauts temporels et sessions isolés simulés ; veille native NON_EXECUTE.'),
('T05','Stabilité Liquid Glass',('test_bis6_setup_glass','test_glass_bis5','test_liquid_glass'),'Rendu BIS.6 accepté, code UI intact ; endurance/DPI natifs NON_EXECUTE.'),
('T06','Mise à jour sans perte historique',('test_migration','test_validation_copy','test_setup_modular'),'Copies SQLite et rollback testés ; migration réelle RC2 à valider.'),
('O01','Diagnostics automatiques',('test_odk','test_odk_hardening','test_odk_release131'),'Orchestration, statuts et erreurs testés ; diagnostic Windows RC2 à effectuer.'),
('O02','Simplifier rapports ODK',('test_odk_bundle','test_bis8_consolidation','test_bis9_consolidation'),'Rapports et identités exactes, preuves sans logs privés.'),
('O03','Comparaison performances entre versions',('test_odk_hardening','test_bis7_consolidation','test_bis9_consolidation'),'Refus des intervalles CPU incomplets et protocoles incompatibles.'),
('O04','Diagnostic EXE modulaire',('test_bis8_consolidation','test_setup_modular','test_bis9_consolidation'),'Gates de rapport et runtime vérifiées en fixture ; EXE natif RC2 à qualifier.'),
('G01','Nettoyage arborescence',('test_setup_auto','test_odk_bundle'),'Trois BAT et dossiers techniques contrôlés ; pas de suppression des données.'),
('G02','Livraison EXE précompilé',('test_prebuilt_bundle','test_bis9_consolidation'),'Export vérifié sur PE factice, aucun EXE Windows produit.'),
('G03','Portabilité sans installation',('test_modular_payload_rd','test_setup_modular','test_bis9_consolidation'),'Paquet portable testé avec fixture ; exécution Windows sans Python ouverte.'),
('G04','Documentation finale',(),'Recette Windows, README et roadmap mis à jour ; revue finale GA à faire.'),
('G05','Qualification finale',('test_rc_qualification','test_rc4_release'),'Gates de preuve vérifiées ; qualification finale native NON_EXECUTE.'),
('G06','Publication officielle 5.0 GA',(),'Bloquée tant que preuves Windows, stabilité et distribution ne sont pas réunies.'),
]
# Standard unittest verbose line, Python 3.11+ (class-only and full method).
ROW=re.compile(r'^(test_[A-Za-z0-9_]+) \(tests\.(test_[A-Za-z0-9_]+)\.([A-Za-z0-9_.]+)\) \.\.\. (ok|skipped(?: .*)?|FAIL|ERROR|expected failure|unexpected success)\s*$',re.M)

def audit(raw):
    summary=unittest_summary(raw)
    if not summary or not summary[0] or summary[1].get('tests',0)<=0 or 'ODK_PARALLEL_INCOMPLETE' in raw:
        raise ValueError('Suite complète positive absente.')
    found=collections.defaultdict(set)
    for match in ROW.finditer(raw):
        if match[4]=='ok': found[match[2]].add((match[1],match[3]))
    results=[]
    for code,point,modules,limit in POINTS:
        evidence={name:len(found[name]) for name in modules}
        state='LAB_OK' if modules and all(evidence.values()) else 'NON_EXECUTE' if modules else 'DOCUMENTATION' if code=='G04' else 'BLOQUE'
        results.append({'id':code,'point':point,'preuve_laboratoire':state,'tests_par_module':evidence,'limite':limit,'ga_certified':False})
    return {'version':version_of_app(ROOT),'source_sha256':source_hash(ROOT),'harness_sha256':harness_hash(ROOT),'suite':summary[1],
            'points_reviewed':len(results),'points_with_lab_evidence':sum(r['preuve_laboratoire']=='LAB_OK' for r in results),'points':results,
            'warning':'Les tests peuvent soutenir plusieurs points ; ne jamais additionner leurs comptes. Aucun point GA certifié par ce rapport seul.'}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--log',required=True,type=Path);p.add_argument('--out',required=True,type=Path);args=p.parse_args()
    raw=args.log.read_text(encoding='utf-8',errors='replace'); data=audit(raw);args.out.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');print(f"{data['points_reviewed']} points examinés ; {data['points_with_lab_evidence']} avec preuves laboratoire. Aucune certification GA automatique.")
    return 0
if __name__=='__main__': raise SystemExit(main())
