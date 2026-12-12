"""Local structured stage updates; never read raw stdout or private paths for UI."""
import contextlib
import json
import math
import os
import time
from pathlib import Path

STAGES = ('Environnement Python', 'Dépendances et versions', 'Tests unitaires',
          'Autotest Qt des sources', 'Compilation PyInstaller', 'Autotest EXE', 'Publication')


class BuildProgress:
    def __init__(self, path=None, *, timings=False, timing_log=None):
        self.path = path
        self.timings = timings
        self.timing_log = timing_log
        self.measurements = {}
        self.started = time.monotonic()

    def emit(self, index, state):
        if self.path is None: return
        # Progress is advisory; it cannot change the publication gate.
        try:
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps({'index':index,'state':state}),encoding='utf-8')
            os.replace(temporary,self.path)
        except OSError:
            pass

    @contextlib.contextmanager
    def stage(self, index):
        self.emit(index,'EN_COURS')
        started=time.monotonic()
        try:
            yield
        except BaseException:
            self.emit(index,'ECHEC'); raise
        else:
            self.emit(index,'OK')
        finally:
            if self.timings:
                elapsed=round(time.monotonic()-started,3)
                self.measurements[str(index)]=elapsed
                line=f'ODK_BUILD_TIMING {index} {elapsed:.3f}'
                print(line,flush=True)
                if self.timing_log is not None:
                    self.timing_log.write(line+'\n'); self.timing_log.flush()

    def finish(self):
        data=dict(self.measurements)
        data['build_total_s']=round(time.monotonic()-self.started,3)
        if self.path is not None:
            # Dedicated parent-owned result, not the interleaved subprocess stdout.
            destination=self.path.with_suffix('.telemetry.json')
            temporary=destination.with_suffix('.tmp')
            try:
                temporary.write_text(json.dumps(data,sort_keys=True,allow_nan=False),encoding='utf-8')
                os.replace(temporary,destination)
            except OSError:
                pass  # Timing evidence is advisory and never controls publication.
        line='ODK_BUILD_TELEMETRY '+json.dumps(data,sort_keys=True,allow_nan=False)
        print(line,flush=True)
        if self.timing_log is not None:
            self.timing_log.write(line+'\n'); self.timing_log.flush()


def read_telemetry(progress_path):
    try:
        path=progress_path.with_suffix('.telemetry.json')
        if path.stat().st_size>4096: return None
        data=json.loads(path.read_text(encoding='utf-8'))
        required={str(i) for i in range(len(STAGES))}|{'build_total_s'}
        flags={'dependencies_reused','pyinstaller_cache_reused','analysis_cache_reused','preflight_parallel'}
        allowed=required|flags|{'build_source_probe_wall_s'}
        if not isinstance(data,dict) or not required<=set(data) or not set(data)<=allowed: return None
        if any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=1e9 for v in data.values()): return None
        if any(type(data[k]) is not int or data[k] not in (0,1) for k in flags&set(data)): return None
        return data
    except (OSError,ValueError,TypeError,AttributeError,OverflowError): return None


def read_progress(path):
    try:
        if path.stat().st_size>1024: return None
        value=json.loads(path.read_text(encoding='utf-8'))
        index=value['index']; state=value['state']
        if type(index) is int and 0<=index<len(STAGES) and state in ('EN_COURS','OK','ECHEC'):
            return index,state
    except (OSError,ValueError,TypeError,KeyError):
        pass
    return None


class ConsoleProgress:
    def __init__(self, path, *, clock=time.monotonic, output=print, panel=None, started=None, stages=STAGES):
        self.path=path; self.clock=clock; self.output=output; self.stages=stages
        self.start=clock() if started is None else started
        self.last_time=self.start; self.last=None; self.panel=panel
        if self.panel is not None and not self.panel.open(): self.panel=None
        if self.panel is not None: self.poll()

    def poll(self):
        now=self.clock(); value=read_progress(self.path)
        elapsed=max(0,int(now-self.start)); mins,secs=divmod(elapsed,60)
        line=None
        if value is not None and (value!=self.last or now-self.last_time>=5):
            i,state=value; complete=i+int(state=='OK')
            line=f'[{complete}/{len(self.stages)} étapes] {self.stages[i]} : {state} — {mins:02d}:{secs:02d} écoulées'
            self.last=value; self.last_time=now
        if self.panel is not None:
            current=value if value is not None else self.last
            complete=current[0]+int(current[1]=='OK') if current is not None else 0
            if self.panel.tick(elapsed,complete,len(self.stages),line): return
            self.panel=None
        if line is not None:
            try: self.output(line,flush=True)
            except (OSError,ValueError): pass

    def feed(self,line):
        # Child text is local only. Remove terminal controls (including ESC).
        line=''.join(c for c in line.expandtabs(4) if c.isprintable())
        if self.panel is not None:
            self.panel.logs.append(line)
        else:
            try: self.output(line,flush=True)
            except (OSError,ValueError): pass

    def close(self):
        if self.panel is not None:
            self.panel.close(); self.panel=None
