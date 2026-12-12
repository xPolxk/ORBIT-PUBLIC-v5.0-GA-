from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION = '1.4.18'
TEST_TARGET = 500  # Advisory only; never a release gate.
REPORT = 'ODK_RAPPORT.json'
PREVIOUS = 'ODK_RAPPORT_PRECEDENT.json'
SETUP_REPORT = 'ODK_RAPPORT_SETUP.json'
KIT_REPORT = 'ODK_RAPPORT_AUTOTEST.json'
BASELINE = '.odk-baseline.json'
BUILD_ID = '.odk-build.json'
MODES = {'rapide':'Rapide', 'complet':'Complet', 'performance':'Performance',
         'stress':'Stress', 'endurance':'Endurance réelle (worker / SQLite)',
         'regression':'Régression', 'confidentialite':'Confidentialité', 'validation':'Validation de l’historique', 'setup':'Compilation EXE', 'kit':'Autotest ODK'}
LABELS = {'odk_unit':'Tests propres au Developer Kit', 'tests':'Tests unitaires isolés', 'privacy':'Tests de confidentialité',
          'toolkit':'Interface réelle du Developer Kit', 'qt':'Qt réel sur données fictives', 'native':'Win32 et COM sur données fictives',
          'exe':'Autotest de l’EXE actif', 'build':'Compilation et autotest du nouvel EXE',
          'copy':'Validation de l’historique sur copie', 'benchmark':'Charge SQLite synthétique',
          'gpu':'GPU / VRAM système (compteurs Windows)', 'soak':'24 heures virtuelles', 'endurance':'Endurance réelle du worker et SQLite'}
STATUSES = {'OK','ECHEC','NON_EXECUTE','ANNULE','DELAI_DEPASSE'}
KEYS = {'tests','failures','errors','skipped','expected_failures','unexpected_successes','rows','insertion_s','recent_s','deep_s','search_s','export_s',
        'db_mib','seconds','expected','duration','traces','spans','max_pending','max_seen','runtime',
        'jump_list_probe','volume_fixture_probe','native_window','shortcut_import','critical_api_available','com_lane_probe','wal_probe','junction_probe','process_identity_probe','session_observable_probe','wall_seconds','samples','max_latency_ms',
        'cpu_seconds','rss_initial_mib','rss_peak_mib','schema','intervals','exe_bytes','resource_samples','resource_gaps','tree_rss_initial_mib','tree_rss_peak_mib','tree_rss_last_mib','tree_cpu_mean_pct','tree_cpu_peak_pct','tree_cpu_sampled_s','coverage_lines_pct','coverage_branches_pct','coverage_core_lines_pct','coverage_odk_lines_pct','gpu_engine_peak_pct','gpu_adapter_dedicated_peak_mib','gpu_samples'}


KEYS.update({'build_env_s','build_deps_s','build_tests_s','build_source_probe_s','build_pack_s','build_exe_probe_s','build_publish_s','dependencies_reused','pyinstaller_cache_reused','analysis_cache_reused','preflight_parallel','build_source_probe_wall_s','build_total_s','build_unaccounted_s'})

# Known platform-dependent skips. A partial suite may serve as a performance
# reference, never as proof that the omitted checks passed.
KNOWN_WINDOWS_SKIPS = frozenset({
    'tests.test_details.DetailImports.test_source_links_refused',
    'tests.test_odk.ODKTests.test_non_windows_setup_never_builds',
    'tests.test_odk_bundle.BundleTests.test_linked_folder_refused',
    'tests.test_odk_bundle.BundleTests.test_linked_log_refused',
    'tests.test_explorer_beta.PreviewTests.test_folder_skips_reparse_or_link',
})

# Additional worker-only metrics; not full ORBIT idle measurements.
KEYS.update({'worker_cpu_mean_pct','rss_samples','rss_final_mib','rss_min_mib','rss_growth_mib','observation_coverage_pct','max_sample_gap_s'})

KEYS.update({'tree_cpu_intervals','tree_cpu_gaps'})
