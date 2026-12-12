"""Report protocol: bounded numeric data and source-relative evidence only."""
import ast, hashlib, importlib.metadata, json, math, os, platform, re, sqlite3, sys, tempfile
from pathlib import Path
from .config import ROOT, KEYS, LABELS, KNOWN_WINDOWS_SKIPS

def numeric_metrics(values):
    return {k:v for k,v in values.items() if k in KEYS and type(v) in (int,float)
            and 0 <= v <= (100 if k.endswith('_pct') else 1e15) and math.isfinite(v)}


def atomic_json(path, data):
    temp = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False, prefix='.odk-') as f:
            temp = Path(f.name); json.dump(data,f,ensure_ascii=False,indent=2,allow_nan=False); f.write('\n'); f.flush(); os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        if temp is not None and temp.exists(): temp.unlink()


def _portable_order(root, paths):
    # Path ordering itself is case-insensitive on Windows, unlike POSIX.
    # Sort the exact relative strings, preserving spelling and group order.
    return sorted(paths,key=lambda p:p.relative_to(root).as_posix())


def source_hash(root):
    h = hashlib.sha256()
    paths = [root/'app.py',root/'requirements.txt', *_portable_order(root,(root/'orbit').rglob('*.py')), *_portable_order(root,(p for p in (root/'orbit'/'assets').rglob('*') if p.is_file()))]
    for p in paths:
        h.update(p.relative_to(root).as_posix().encode()); h.update(b'\0'); h.update(p.read_bytes()); h.update(b'\0')
    return h.hexdigest()


def harness_hash(root):
    h=hashlib.sha256()
    paths=[*(root/'tests').rglob('*.py'), *(root/'scripts').rglob('*.py'), *(root/'scripts').rglob('*.ps1'), *(root/'scripts').rglob('*.c'), *(root/'scripts').rglob('*.go')]
    if (root/'requirements-odk.txt').is_file(): paths.append(root/'requirements-odk.txt')
    for p in _portable_order(root,paths):
        h.update(p.relative_to(root).as_posix().encode()); h.update(b'\0'); h.update(p.read_bytes()); h.update(b'\0')
    return h.hexdigest()


def file_hash(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''): h.update(block)
    return h.hexdigest()


def version_of_app(root):
    tree=ast.parse((root/'orbit'/'__init__.py').read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='__version__' for t in node.targets):
            v=ast.literal_eval(node.value)
            if isinstance(v,str) and re.fullmatch(r'[0-9.]+(?:-[a-zA-Z0-9.-]+)?',v): return v
    return 'inconnue'


def environment():
    packages={}
    for name in ('PySide6','PySide6-Essentials','pywin32','pyinstaller','psutil','coverage'):
        try:
            value=importlib.metadata.version(name)
            if re.fullmatch(r'[0-9][0-9.a-zA-Z+-]{0,40}',value): packages[name]=value
        except importlib.metadata.PackageNotFoundError: pass
    return {'systeme': {'Windows':'Windows','Linux':'Linux','Darwin':'macOS'}.get(platform.system(),'Autre'),
            'windows_build': sys.getwindowsversion().build if os.name == 'nt' else None,
            'python': '.'.join(map(str,sys.version_info[:3])), 'sqlite': sqlite3.sqlite_version,
            'logical_cpu_count': os.cpu_count(), 'architecture_bits': 64 if sys.maxsize > 2**32 else 32,'dependencies_odk':packages}


def normalize_output(raw):
    # Python and child commands on Windows may emit CRLF even when redirected.
    return raw.replace('\r\n','\n').replace('\r','\n')


def unittest_summary(raw):
    """Parse the final unittest summary, rejecting unknown or contradictory counts."""
    raw=normalize_output(raw)
    summaries=list(re.finditer(r'^Ran (\d+) tests? in [0-9.]+s$',raw,re.M))
    if not summaries: return None
    summary=summaries[-1]
    outcomes=list(re.finditer(r'^(OK|FAILED)(?: \(([^\n]*)\))?$',raw[summary.end():],re.M))
    if len(outcomes)!=1: return None
    outcome=outcomes[0]; total=int(summary[1]); counts={}
    for item in outcome[2].split(',') if outcome[2] else []:
        match=re.fullmatch(r'(failures|errors|skipped|expected failures|unexpected successes)=(\d+)',item.strip())
        if not match: return None
        key=match[1].replace(' ','_')
        if key in counts: return None
        counts[key]=int(match[2])
    # A test may produce more than one failure (subtests); such a run cannot qualify.
    positive=outcome[1]=='OK'
    if positive and (counts.get('failures',0) or counts.get('errors',0) or counts.get('unexpected_successes',0) or sum(counts.values())>total): return None
    return positive, {'tests':total, **counts}


def test_summary_ok(raw):
    parsed=unittest_summary(raw)
    return bool(parsed and parsed[0])


def parse_metrics(kind, raw, *, build_telemetry=None):
    raw=normalize_output(raw)
    result={}
    if kind in ('tests','privacy','odk_unit'):
        summary=unittest_summary(raw)
        if summary: result.update(summary[1])
        for k in ('coverage_lines_pct','coverage_branches_pct','coverage_core_lines_pct','coverage_odk_lines_pct'):
            m=re.search(r'^'+k+r': ([0-9.]+)$',raw,re.M)
            if m and 0 <= float(m[1]) <= 100: result[k]=float(m[1])
    elif kind=='build':
        # Only the pre-build test phase, not messages from simulated tests or the EXE.
        start='=== Tests automatisés ==='
        end='=== Compilation PyInstaller ==='
        if start in raw:
            section=raw.rsplit(start,1)[1].split(end,1)[0].split('=== Autotest sources :',1)[0]
            summary=None if 'ODK_PARALLEL_INCOMPLETE' in section else unittest_summary(section)
            if summary: result.update(summary[1])
        names=('build_env_s','build_deps_s','build_tests_s','build_source_probe_s','build_pack_s','build_exe_probe_s','build_publish_s')
        for m in re.finditer(r'^ODK_BUILD_TIMING ([0-6]) ([0-9]+(?:\.[0-9]+)?)$',raw,re.M):
            result[names[int(m[1])]]=float(m[2])
        for m in re.finditer(r'^ODK_BUILD_FLAG (dependencies_reused|pyinstaller_cache_reused|analysis_cache_reused|preflight_parallel) ([01])$',raw,re.M):
            result[m[1]]=int(m[2])
        match=re.search(r'^ODK_SOURCE_PROBE_WALL ([0-9]+(?:\.[0-9]+)?)$',raw,re.M)
        if match: result['build_source_probe_wall_s']=float(match[1])
        # The final parent-owned record supersedes diagnostic lines emitted by tests.
        records=re.findall(r'^ODK_BUILD_TELEMETRY (.+)$',raw,re.M)
        if build_telemetry is not None:
            # Modern ODK explicitly supplies the isolated sidecar (or empty on
            # failure). Do not use any simulated timing lines from unit tests.
            for k in (*names,'dependencies_reused','pyinstaller_cache_reused','analysis_cache_reused','preflight_parallel','build_source_probe_wall_s'):
                result.pop(k,None)
        if build_telemetry is not None or records:
            try:
                final=build_telemetry if build_telemetry is not None else json.loads(records[-1])
                allowed=set(names)|{'build_total_s','dependencies_reused','pyinstaller_cache_reused','analysis_cache_reused','preflight_parallel','build_source_probe_wall_s'}
                values={names[int(k)] if k in '0123456' and len(k)==1 else k:v for k,v in final.items()}
                if all(key in values for key in (*names,'build_total_s')):
                    for key in allowed: result.pop(key,None)
                    result.update({k:v for k,v in values.items() if k in allowed})
                    result['build_unaccounted_s']=max(0.,round(values['build_total_s']-sum(values[k] for k in names),3))
            except (ValueError,TypeError,AttributeError,KeyError,OverflowError): pass

    elif kind=='benchmark':
        for label,key in [('Insertion','insertion_s'),('Page récente et compteurs','recent_s'),('Page profonde','deep_s'),('Recherche littérale','search_s'),('Export CSV complet','export_s')]:
            m=re.search(r'^'+re.escape(label)+r' : ([0-9.]+) s$',raw,re.M)
            if m: result[key]=float(m[1])
        m=re.search(r'^Taille SQLite : ([0-9.]+) Mio$',raw,re.M)
        if m: result['db_mib']=float(m[1])
        m=re.search(r'\| (\d+) lignes synthétiques$',raw,re.M)
        if m: result['rows']=int(m[1])
    elif kind=='soak':
        for k in ('seconds','expected','duration','traces','spans','max_pending','max_seen','runtime'):
            m=re.search(r'^'+k+r': ([0-9.]+)$',raw,re.M)
            if m: result[k]=float(m[1])
    elif kind in ('native','endurance','gpu'):
        for line in raw.splitlines():
            if line.startswith('ODK_METRICS '):
                try:
                    data=json.loads(line[12:]); result=data if isinstance(data,dict) else {}
                except ValueError: pass
    return numeric_metrics(result)


def gpu_permission_denied(raw):
    # A permission failure is a missing measurement, not a successful GPU probe.
    return bool(re.search(r'(?<![A-Za-z0-9_])(?:UnauthorizedAccess|PSSecurityException|ScriptNotAllowed|AccessDenied)(?![A-Za-z0-9_])', raw))


def safe_evidence(kind, raw):
    raw=normalize_output(raw)
    evidence={}
    if kind=='build':
        # Avoid attributing deliberate unit-test exceptions to the failing build stage.
        stages=('Création de l’environnement isolé','Installation des dépendances',
                'Vérification des dépendances','Vérification des dépendances réutilisées','Versions des dépendances','Tests automatisés',
                'Autotest sources : Qt réel hors écran, base temporaire',
                'Compilation PyInstaller','Autotest EXE : Qt réel hors écran, base temporaire')
        matches=[m for m in re.finditer(r'^=== (.+) ===$',raw,re.M) if m[1] in stages]
        if matches:
            evidence['last_stage']=matches[-1][1].split(' : Qt réel',1)[0]
            raw=raw[matches[-1].end():]
    errors=[]
    for value in ('ModuleNotFoundError','ImportError','PermissionError','FileNotFoundError','TimeoutExpired','OperationalError','IntegrityError','AssertionError','RuntimeError','OSError','ValueError','AttributeError','TypeError','MemoryError'):
        if re.search(r'^'+value+r'(?::|$)',raw,re.M): errors.append(value)
    if errors: evidence['error_types']=errors
    # Only known source-relative Python paths and line numbers. No arbitrary path segments.
    allowed={p.relative_to(ROOT).as_posix() for folder in ('orbit','scripts','tests') for p in (ROOT/folder).rglob('*.py')}
    allowed.add('app.py'); frames=[]
    for m in re.finditer(r'^\s*File "([^"\r\n]+)", line (\d+)',raw,re.M):
        path=m[1].replace('\\','/'); number=int(m[2])
        for name in sorted(allowed):
            if (path==name or path.endswith('/'+name)) and 0<number<100000:
                frame={'file':name,'line':number}
                if frame not in frames: frames.append(frame)
    if frames: evidence['frames']=frames[-12:]
    if kind=='gpu':
        # PowerShell error IDs are language independent. No raw lines/paths.
        ids=('PSSecurityException','UnauthorizedAccess','ScriptNotAllowed','ParserError',
             'CommandNotFoundException','CimException','InvalidClass','AccessDenied')
        found=[value for value in ids if re.search(r'(?<![A-Za-z0-9_])'+value+r'(?![A-Za-z0-9_])',raw)]
        if found: evidence['powershell_error_ids']=found
    if kind=='build':
        codes=sorted({int(m) for m in re.findall(r'\[WinError (\d{1,5})\]',raw) if 0<int(m)<65536})
        if codes: evidence['windows_error_codes']=codes
        artifacts=[name for name in ('ORBIT.pkg','base_library.zip','ORBIT.exe') if re.search(r'(?m)^(?:PermissionError|FileNotFoundError):[^\n]*[\\/]'+re.escape(name)+r"['\"]?\s*$",raw)]
        if artifacts: evidence['build_artifacts']=artifacts
        if 'verrou de compilation occupé' in raw: evidence['build_busy']=True
        if 'Autotest EXE échoué' in raw: evidence['last_stage']='Autotest EXE'
    if kind in ('tests','privacy','odk_unit'):
        failed=[]
        for m in re.finditer(r'^(?:FAIL|ERROR): (test_[A-Za-z0-9_]+) \((tests\.test_[A-Za-z0-9_]+\.[A-Za-z0-9_]+(?:\.test_[A-Za-z0-9_]+)?)\)$',raw,re.M):
            module=m[2].split('.')[:2]
            if '/'.join(module)+'.py' in allowed: failed.append({'test':m[1],'class':m[2]})
        if failed: evidence['failed_tests']=failed[:20]
        skipped=[]
        for m in re.finditer(r'^(test_[A-Za-z0-9_]+) \((tests\.test_[A-Za-z0-9_]+\.[A-Za-z0-9_]+(?:\.test_[A-Za-z0-9_]+)?)\) \.\.\. skipped(?: |$)',raw,re.M):
            module=m[2].split('.')[:2]
            entry={'test':m[1],'class':m[2]}
            if '/'.join(module)+'.py' in allowed and entry not in skipped:
                skipped.append(entry)
        if skipped: evidence['skipped_tests']=skipped[:50]
    if kind=='copy':
        stages=['préparation du dossier local','verrou d’instance : quitter O.R.B.I.T. complètement','détection de la base configurée','contrôle des transactions SQLite','création de la copie isolée','intégrité et conservation de la copie']
        for name in stages:
            if 'RÉSULTAT : ÉCHEC — '+name+' (' in raw: evidence['last_stage']=name
        if 'copie privée temporaire non supprimée' in raw: evidence['temporary_copy_cleanup_failed']=True
    return evidence


def _baseline_tests(data):
    """Return the proven skip set or None; unknown/failed suites never qualify.

    This is only a comparison gate, not a release qualification gate.
    """
    steps = [s for s in data['steps'] if isinstance(s, dict) and s.get('id')=='tests']
    if len(steps)!=1: return None
    step=steps[0]; metrics=step.get('metrics',{})
    if not isinstance(metrics,dict): return None
    n=metrics.get('tests'); skipped=metrics.get('skipped',0)
    if type(n) is not int or type(skipped) is not int or not 0<=skipped<n: return None
    if any(type(metrics.get(k,0)) is not int or metrics.get(k,0)!=0 for k in ('failures','errors','expected_failures','unexpected_successes')): return None
    if step.get('status')=='OK' and skipped==0 and step.get('exit_code',0)==0:
        return frozenset()
    if (step.get('status')!='NON_EXECUTE' or not skipped or type(step.get('exit_code')) is not int or step['exit_code']!=0
            or data.get('environment',{}).get('systeme')!='Windows'):
        return None
    entries=step.get('evidence',{}).get('skipped_tests',[])
    if not isinstance(entries,list) or len(entries)!=skipped: return None
    ids=set()
    for entry in entries:
        if not isinstance(entry,dict): return None
        name=entry.get('class'); method=entry.get('test')
        if not isinstance(name,str) or not isinstance(method,str): return None
        if not name.endswith('.'+method): name=name+'.'+method
        if name not in KNOWN_WINDOWS_SKIPS or method!=name.rsplit('.',1)[-1]: return None
        ids.add(name)
    if len(ids)!=skipped: return None
    progress=data.get('test_progress',{})
    if any(type(progress.get(k)) is not int or progress[k]!=v for k,v in {'discovered':n,'passed':n-skipped,'skipped':skipped,'failed':0,'expected_failures':0}.items()): return None
    return frozenset(ids)


def usable_baseline(data):
    """Completed unchanged run with successful executed tests (known skips allowed)."""
    try:
        return (isinstance(data,dict) and data.get('finished') is True
                and data.get('status') in ('OK','PARTIEL')
                and data.get('source_unchanged_during_run') is True
                and not data.get('temp_cleanup_incomplete')
                and isinstance(data.get('steps'),list)
                and _baseline_tests(data) is not None)
    except (TypeError,AttributeError,KeyError):
        return False


def read_comparison_reference(path):
    """Only a local ordinary, bounded report; never follow a link."""
    import stat
    try:
        info=path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                or getattr(info,'st_file_attributes',0)&0x400 or info.st_size>1024*1024):
            return None
        with path.open('rb') as f: raw=f.read(1024*1024+1)
        if len(raw)>1024*1024: return None
        data=json.loads(raw)
        return data if isinstance(data,dict) else None
    except (OSError,ValueError,TypeError,RecursionError): return None


def comparison_context(old,current):
    """Provide an explicit reason, never infer a regression from one run."""
    if current.get('mode') not in ('complet','regression'): return [], 'MODE_NON_COMPARABLE'
    if not usable_baseline(current): return [], 'CAMPAGNE_NON_ADMISSIBLE'
    if old is None: return [], 'REFERENCE_ABSENTE'
    if not usable_baseline(old) or old.get('mode') not in ('complet','regression'): return [], 'REFERENCE_NON_ADMISSIBLE'
    if old.get('environment')!=current.get('environment'): return [], 'ENVIRONNEMENT_DIFFERENT'
    if old.get('measurement_protocol')!=current.get('measurement_protocol'): return [], 'PROTOCOLE_DIFFERENT'
    if _baseline_tests(old)!=_baseline_tests(current): return [], 'TESTS_IGNORES_DIFFERENTS'
    rows=compare_reports(old,current)
    return rows, 'COMPATIBLE' if rows else 'AUCUNE_MESURE_COMMUNE'


def previous_metrics(path, current):
    old=read_comparison_reference(path)
    return compare_reports(old,current) if old is not None else []


def compare_reports(old,current):
    """Pure comparison, including user-selected reports from another release."""
    try:
        if not usable_baseline(old) or not usable_baseline(current): return []
        if old.get('environment')!=current['environment']: return []
        if _baseline_tests(old)!=_baseline_tests(current): return []
        if old.get('measurement_protocol')!=current.get('measurement_protocol'): return []
        if old.get('mode')!=current['mode'] and {old.get('mode'),current['mode']}!={'complet','regression'}: return []
        old_steps={s['id']:s for s in old['steps'] if s['id'] in LABELS and s['status']=='OK'}
        differences=[]
        for step in current['steps']:
            prev=old_steps.get(step['id'])
            if not prev or step['status']!='OK': continue
            if step['id']=='exe':
                def matching(report):
                    return report.get('exe_matches_last_setup') is True or (report.get('modular_install_matches_sources') is True and report.get('source_unchanged_during_run') is True and all(isinstance(report.get(k),str) and re.fullmatch(r'[a-f0-9]{64}',report[k]) for k in ('modular_exe_sha256','modular_payload_id')))
                if not (matching(old) and matching(current)): continue
                if bool(old.get('modular_install_matches_sources')) != bool(current.get('modular_install_matches_sources')): continue
            before=numeric_metrics(prev['metrics']); after=numeric_metrics(step['metrics'])
            if any(before.get(k)!=after.get(k) for k in ('rows','seconds') if k in before or k in after): continue
            for key in ('insertion_s','recent_s','deep_s','search_s','export_s','db_mib','runtime','max_latency_ms','rss_peak_mib','tree_rss_peak_mib','tree_cpu_mean_pct'):
                if key in before and key in after:
                    if key.startswith('tree_') and (not before.get('resource_samples') or not after.get('resource_samples') or before.get('resource_gaps',0) or after.get('resource_gaps',0)): continue
                    if key=='tree_cpu_mean_pct':
                        if ('tree_cpu_intervals' in before)!=('tree_cpu_intervals' in after): continue
                        if 'tree_cpu_intervals' in before and (not before.get('tree_cpu_intervals') or not after.get('tree_cpu_intervals') or before.get('tree_cpu_gaps',0) or after.get('tree_cpu_gaps',0)): continue
                    differences.append({'step':step['id'],'metric':key,'avant':before[key],'apres':after[key],'delta':round(after[key]-before[key],4)})
        return differences
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError): return []
