"""Pure presentation helpers for the Developer Kit (no filesystem or Tk)."""
from .config import LABELS

MODE_HELP = {
    'rapide': 'Tests essentiels, interface ORBIT et EXE existant.',
    'complet': 'Qualification cumulative : tests, Win32, charge SQLite et endurance.',
    'performance': 'Mesures de recherche, export, CPU/RAM et latence (GPU/VRAM reportés).',
    'stress': 'Un million de traces fictives et 24 heures simulées.',
    'endurance': 'Worker et SQLite pendant la durée réelle sélectionnée.',
    'regression': 'Campagne complète et comparaison avec une référence compatible.',
    'confidentialite': 'Contrôles ciblés des sources, exclusions et confidentialité.',
    'validation': 'Vérification volontaire sur une copie de ton historique.',
    'setup': 'Compilation Windows et autotests ; peut télécharger des dépendances.',
    'kit': 'Autotests du Developer Kit seul : orchestration, rapports, interface.',
}
METRIC_LABELS = {
    'jump_list_probe': 'Aperçu Jump List OLE fictive', 'volume_fixture_probe': 'Vérification du volume fictif',
    'tests': 'Tests découverts', 'skipped': 'Tests ignorés', 'failures': 'Échecs',
    'errors': 'Erreurs', 'rows': 'Traces fictives', 'search_s': 'Recherche SQLite',
    'export_s': 'Export CSV', 'recent_s': 'Page récente', 'deep_s': 'Page profonde',
    'insertion_s': 'Insertion', 'db_mib': 'Taille SQLite', 'runtime': 'Durée du simulateur',
    'max_latency_ms': 'Latence maximale du worker', 'rss_peak_mib': 'Pic RAM worker',
    'observation_coverage_pct': 'Couverture temporelle des échantillons', 'max_sample_gap_s': 'Intervalle maximal entre échantillons',
    'rss_final_mib': 'RAM worker en fin de test', 'rss_min_mib': 'RAM worker minimale',
    'rss_growth_mib': 'Croissance nette positive RAM worker', 'rss_samples': 'Échantillons RAM worker',
    'worker_cpu_mean_pct': 'CPU moyen worker (machine entière)',
    'tree_cpu_intervals': 'Intervalles CPU complets', 'tree_cpu_gaps': 'Intervalles CPU non comparables',
    'tree_rss_peak_mib': 'Pic RAM arbre de test', 'tree_cpu_mean_pct': 'CPU moyen arbre de test',
    'coverage_core_lines_pct': 'Couverture du cœur', 'coverage_lines_pct': 'Couverture ORBIT',
    'coverage_odk_lines_pct': 'Couverture ODK', 'coverage_branches_pct': 'Couverture des branches',
    'traces': 'Traces', 'intervals': 'Intervalles', 'exe_bytes': 'Taille EXE',
}

def format_metric(key, value):
    if key.endswith('_pct'): return f'{value:.2f} %'
    if key.endswith('_mib'): return f'{value:.2f} Mio'
    if key.endswith('_ms'): return f'{value:.2f} ms'
    if key.endswith('_s') or key == 'runtime': return f'{value:.3f} s'
    return f'{value:,}'.replace(',', ' ') if isinstance(value, int) else f'{value:g}'

def step_summary(result):
    steps = result.get('steps', [])
    return tuple(sum(s.get('status') in states for s in steps) for states in (
        {'OK'}, {'NON_EXECUTE'}, {'ECHEC','DELAI_DEPASSE'}, {'ANNULE'}))

def comparison_rows(result):
    return [(LABELS.get(x['step'], x['step']), METRIC_LABELS.get(x['metric'], x['metric']),
             format_metric(x['metric'], x['avant']), format_metric(x['metric'], x['apres']),
             ('+' if x['delta'] > 0 else '') + format_metric(x['metric'], x['delta']))
            for x in result.get('comparison', [])]


def load_reference(path):
    """Voluntary local JSON or transmission ZIP, bounded and never extracted."""
    import json
    import zipfile
    from pathlib import Path
    from .bundle import ordinary
    from .report import usable_baseline
    path=Path(path); limit=1024*1024
    if not ordinary(path) or path.stat().st_size>8*limit:
        raise ValueError('Fichier de référence non admissible')
    if path.suffix.lower()=='.zip':
        with zipfile.ZipFile(path) as z:
            entries=[x for x in z.infolist() if x.filename=='ODK_RAPPORT.json']
            if len(entries)!=1 or entries[0].file_size>limit: raise ValueError('Rapport ZIP absent, dupliqué ou trop grand')
            with z.open(entries[0]) as f: raw=f.read(limit+1)
    else:
        with path.open('rb') as f: raw=f.read(limit+1)
    if len(raw)>limit: raise ValueError('Rapport trop grand')
    data=json.loads(raw)
    if not usable_baseline(data) or data.get('mode') not in ('complet','regression'):
        raise ValueError('Campagne de référence non admissible')
    return data


COMPARISON_HELP = {
    'MODE_NON_COMPARABLE':'Ce mode ne produit pas de comparaison automatique.',
    'CAMPAGNE_NON_ADMISSIBLE':'Campagne non admissible comme référence de performance.',
    'REFERENCE_ABSENTE':'Première campagne dans ce dossier ou référence locale illisible. Tu peux choisir un ancien rapport.',
    'REFERENCE_NON_ADMISSIBLE':'La référence locale ne remplit pas les conditions de comparaison.',
    'ENVIRONNEMENT_DIFFERENT':'Environnements différents : comparaison automatique désactivée.',
    'PROTOCOLE_DIFFERENT':'Protocoles de mesure différents.',
    'TESTS_IGNORES_DIFFERENTS':'Les tests ignorés ne correspondent pas.',
    'AUCUNE_MESURE_COMMUNE':'Aucune mesure commune admissible.',
    'COMPATIBLE':'Écarts mesurés ; une seule campagne ne prouve pas une régression.',
}
