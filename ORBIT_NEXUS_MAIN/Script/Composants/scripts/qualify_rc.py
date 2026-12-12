"""Check the automated part of an ORBIT RC Windows qualification.

This never upgrades the application to stable. The independent/manual gates
are outside this tool, and an ODK JSON is evidence, not a signed attestation.
"""
import argparse
import json
import math
from pathlib import Path
import re
import sys
import zipfile
import stat

if __package__:
    from .odk_core.report import source_hash, harness_hash, version_of_app, file_hash
    from .odk_core.config import VERSION as ODK_VERSION, KNOWN_WINDOWS_SKIPS
else:
    from odk_core.report import source_hash, harness_hash, version_of_app, file_hash
    from odk_core.config import VERSION as ODK_VERSION, KNOWN_WINDOWS_SKIPS

ROOT=Path(__file__).resolve().parents[1]
MANIFEST=ROOT/'docs'/'QUALIFICATION_MANIFEST.json'
SKIPS=KNOWN_WINDOWS_SKIPS
NATIVE=('native_window','shortcut_import','critical_api_available','com_lane_probe',
        'wal_probe','junction_probe','process_identity_probe','session_observable_probe')
RC4_NATIVE=('jump_list_probe','volume_fixture_probe')
MANUAL=('Rendu, DPI, navigation et fluidité Qt sur Windows réel.',
        'Journal et sources consenties réelles ; confidentialité, pause et fermeture.',
        'Endurance réelle 24 h et qualification Windows 10/11, selon disponibilité.',
        'Relecture indépendante et traitement documenté des risques restants.')


def number(value, lower=0, upper=1e15):
    return type(value) in (int,float) and math.isfinite(value) and lower<=value<=upper


def digest(value):
    return isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value) is not None


def check(full,setup,build,*,version,source,suite,count,actual_exe=None):
    errors=[]
    def require(ok,message):
        if not ok: errors.append(message)
    def steps(report):
        items=report['steps']
        if not isinstance(items,list) or any(not isinstance(s,dict) or not isinstance(s.get('id'),str) for s in items):
            raise ValueError('Étapes invalides')
        result={s['id']:s for s in items}
        require(len(result)==len(items),'Étapes dupliquées.')
        return result
    def succeeded(s):
        return s.get('status')=='OK' and type(s.get('exit_code')) is int and s['exit_code']==0
    try:
        require(type(count) is int and count>0 and digest(source) and digest(suite),'Manifeste local invalide.')
        for report,mode in ((full,'complet'),(setup,'setup')):
            require(report.get('mode')==mode and report.get('finished') is True, f'Rapport {mode} incomplet ou mode incorrect.')
            require(report.get('orbit_version')==version and report.get('odk_version')==ODK_VERSION,f'Version {mode} différente de la RC.')
            require(report.get('environment',{}).get('systeme')=='Windows',f'Rapport {mode} non Windows.')
            require(report.get('source_sha256')==source and report.get('test_suite_sha256')==suite,f'Empreintes {mode} différentes des fichiers RC.')
            require(report.get('source_unchanged_during_run') is True and report.get('temp_cleanup_incomplete') is False,f'Intégrité ou nettoyage {mode} non confirmé.')
            require(report.get('exe_matches_last_setup') is True and report.get('report_bundle_ready') is True,f'Publication {mode} non confirmée.')
        require(full['run_id']!=setup['run_id'],'Rapports non distincts.')
        exe=full.get('exe_sha256')
        require(digest(exe) and exe==setup.get('exe_sha256')==build.get('exe_sha256'),'Empreintes EXE discordantes.')
        if actual_exe is not None:
            require(actual_exe==exe,'EXE local différent du rapport.')
        require(build.get('empreinte_correspond_au_rapport') is True and build.get('autotest_sources_ok') is True and build.get('autotest_exe_ok') is True and build.get('publication_signalee') is True,'Résumé de compilation incomplet.')
        require(build.get('preuve',{}).get('last_stage')=='Autotest EXE','Dernière étape de compilation non confirmée.')
        bs=steps(setup)
        require(set(bs)=={'build'} and setup.get('status')=='OK' and succeeded(bs.get('build',{})),'Compilation non réussie.')
        bm=bs['build']['metrics']; require(number(bm.get('exe_bytes'),1),'Taille EXE absente.')
        fs=steps(full)
        mandatory={'tests','toolkit','qt','native','exe','benchmark','soak','endurance'}
        if full.get('history_copy_requested') is True: mandatory.add('copy')
        require(mandatory<=set(fs),'Étape obligatoire absente.')
        require(full.get('status') in ('OK','PARTIEL','ECHEC'),'Diagnostic interrompu ou annulé.')
        require(full.get('status')!='ECHEC' or fs.get('gpu',{}).get('status') in ('ECHEC','DELAI_DEPASSE'),'Échec global non expliqué par le GPU facultatif.')
        for name,s in fs.items():
            if name in ('gpu','tests') or (name=='copy' and full.get('history_copy_requested') is not True): continue
            require(succeeded(s),f'Étape {name} non réussie.')
        # GPU is informational only, even when its tool invocation fails.
        t=fs['tests']; tm=t['metrics']; p=full['test_progress']; skipped=p['skipped']
        require(type(skipped) is int and 0<=skipped<=len(SKIPS),'Nombre de skips inattendu.')
        require(p['discovered']==count and tm.get('tests')==count and bm.get('tests')==count and build.get('tests',{}).get('tests')==count,'Nombre de tests différent de la suite locale.')
        require(p['passed']==count-skipped and p['failed']==p['expected_failures']==0,'Tests échoués ou attendus en échec.')
        require(tm.get('skipped',0)==skipped==bm.get('skipped',0)==build.get('tests',{}).get('skipped',0),'Skips discordants entre compilation et diagnostic.')
        require(all(tm.get(k,0)==0 for k in ('failures','errors','expected_failures','unexpected_successes')),'Compteurs de tests contradictoires.')
        entries=t.get('evidence',{}).get('skipped_tests',[])
        ids={e['class'] for e in entries if e['class'].rsplit('.',1)[-1]==e['test']}
        require(len(entries)==len(ids)==skipped and ids<=SKIPS,'Skips non identifiés ou non autorisés.')
        require(t['status']==('NON_EXECUTE' if skipped else 'OK') and t['exit_code']==0,'Statut des tests incohérent.')
        require(number(tm.get('coverage_lines_pct'),70,100),'Couverture globale Windows inférieure à 70 % ou absente.')
        nm=fs['native']['metrics']; require(all(type(nm.get(k)) is int and nm[k]==1 for k in NATIVE),'Preuves Win32/COM, session, WAL ou jonction absentes.')
        if version.startswith(('4.0.0-rc','4.7.','5.0.0')):
            require(all(type(nm.get(k)) is int and nm[k]==1 for k in RC4_NATIVE),'Preuves de lecture OLE et du volume local absentes.')
            require(number(tm.get('coverage_core_lines_pct'),95,100),'Couverture du cœur Windows inférieure à 95 % ou absente.')

        bench=fs['benchmark']['metrics']; require(bench.get('rows')==100000 and all(number(bench.get(k)) for k in ('insertion_s','recent_s','deep_s','search_s','export_s')),'Mesures SQLite incomplètes.')
        soak=fs['soak']['metrics']; require(soak.get('seconds')==86400 and soak.get('expected')==soak.get('duration')==85392 and soak.get('max_pending',99)<=15,'Invariants des 24 h virtuelles non satisfaits.')
        endurance=fs['endurance']['metrics']; require(number(endurance.get('wall_seconds'),15) and number(endurance.get('samples'),1),'Endurance courte non mesurée.')
        if full.get('history_copy_requested') is True:
            cm=fs['copy']['metrics']; require(cm.get('schema')==1 and number(cm.get('traces')) and number(cm.get('intervals')),'Copie historique non qualifiée.')
    except (AttributeError,KeyError,TypeError,ValueError,OverflowError):
        errors.append('Structure des rapports ou métriques invalide.')
    return {'automated_windows_ok':not errors, 'stable':False, 'errors':errors,
            'manual_remaining':list(MANUAL),'gpu_required':False}


def load(path):
    with Path(path).open('r',encoding='utf-8-sig') as f:
        text=f.read(1024*1024+1)
    if len(text)>1024*1024: raise ValueError('Rapport trop volumineux.')
    data=json.loads(text)
    if not isinstance(data,dict): raise ValueError('Rapport invalide.')
    return data


def load_bundle(path):
    """Read the three necessary JSONs from the transmission ZIP, never extract.

    Bound the compressed file and all entry sizes; refuse duplicate names,
    nested paths, unexpected members, encrypted files and Unix link entries.
    """
    from stat import S_IFMT, S_IFREG
    limit=1024*1024
    required=('ODK_RAPPORT.json','ODK_RAPPORT_SETUP.json','BUILD_RESUME.json')
    allowed=set(required)|{'ODK_RAPPORT_PRECEDENT.json','ODK_RAPPORT_AUTOTEST.json'}
    path=Path(path)
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size>8*limit
            or getattr(info,'st_file_attributes',0)&0x400):
        raise ValueError('Archive non admissible.')
    with zipfile.ZipFile(path) as archive:
        entries=archive.infolist(); names=[item.filename for item in entries]
        if (len(names)!=len(set(names)) or not set(required)<=set(names)<=allowed
                or any(item.file_size>limit or item.flag_bits&1 or item.is_dir()
                       or (item.create_system==3 and S_IFMT(item.external_attr>>16) not in (0,S_IFREG))
                       for item in entries)):
            raise ValueError('Contenu de l’archive non admissible.')
        results=[]
        for name in required:
            with archive.open(name) as stream: raw=stream.read(limit+1)
            if len(raw)>limit: raise ValueError('Rapport trop volumineux.')
            data=json.loads(raw.decode('utf-8-sig'))
            if not isinstance(data,dict): raise ValueError('Rapport invalide.')
            results.append(data)
    return tuple(results)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('complete',nargs='?'); parser.add_argument('setup',nargs='?'); parser.add_argument('build_resume',nargs='?')
    parser.add_argument('--bundle',type=Path,help='Archive unique A_TRANSMETTRE.zip ; aucune extraction.')
    parser.add_argument('--exe',type=Path,help='Optionnel : vérifie aussi le fichier EXE local.')
    args=parser.parse_args(argv)
    if (args.bundle and any((args.complete,args.setup,args.build_resume))) or (not args.bundle and not all((args.complete,args.setup,args.build_resume))):
        parser.error('Fournir --bundle OU les trois rapports JSON.')
    try:
        manifest=load(MANIFEST); source=source_hash(ROOT); suite=harness_hash(ROOT); version=version_of_app(ROOT)
        if (manifest.get('source_sha256'),manifest.get('test_suite_sha256'),manifest.get('version'))!=(source,suite,version):
            raise ValueError('Manifeste divergent.')
        reports=load_bundle(args.bundle) if args.bundle else tuple(load(p) for p in (args.complete,args.setup,args.build_resume))
        data=check(*reports,version=version,source=source,suite=suite,
                   count=manifest['tests_passed'],actual_exe=file_hash(args.exe) if args.exe else None)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,zipfile.BadZipFile,RecursionError):
        data={'automated_windows_ok':False,'stable':False,'errors':['Impossible de lire ou de vérifier les rapports ou le manifeste local.'],'manual_remaining':list(MANUAL),'gpu_required':False}
    print(json.dumps(data,ensure_ascii=False,indent=2))
    return 0 if data['automated_windows_ok'] else 1


if __name__=='__main__': raise SystemExit(main())
