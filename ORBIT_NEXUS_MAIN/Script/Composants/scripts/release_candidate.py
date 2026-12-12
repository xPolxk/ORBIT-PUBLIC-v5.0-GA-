"""Publish an exact minimal portable candidate only after its native probe.
Caller holds ODK and build locks. No source or history is sent externally.
"""
import os
import tempfile
import zipfile
import subprocess
from pathlib import Path
from scripts import setup_modular as modular, verify_portable_start as portable
from scripts.odk_core.bundle import share_folder
from scripts.odk_core.report import atomic_json, file_hash
from scripts.rd_modulaire import payload

REPORT = 'DISTRIBUTION_VERIFIEE.json'


def publish(root, report, *, probe=None):
    root=Path(root)
    if os.name!='nt' and probe is None:
        raise OSError('Windows requis pour la livraison native.')
    probe=portable.native_start if probe is None else probe
    report_path=share_folder(root)/REPORT
    if os.path.lexists(report_path) and not payload.plain(report_path):
        raise ValueError('Rapport de livraison non ordinaire.')
    evidence={'status':'ECHEC','stage':'qualification','published':False}
    atomic_json(report_path,evidence)
    try:
        modular.authorize_odk_export(root,report)
        wanted=modular.identity(root)
        runtime=modular.checked_runtime(root/modular.RUNTIME,wanted)
        evidence['stage']='export'
        with tempfile.TemporaryDirectory(prefix='.orbit-release-',dir=root) as tmp:
            stage=Path(tmp)/'candidate.zip'
            modular.export_runtime(root,output=stage)
            digest=file_hash(stage)
            evidence['stage']='native_probe'
            proof=probe(root,stage,include_odk=False)
            if (not isinstance(proof,dict) or proof.get('archive_sha256')!=digest or
                proof.get('payload_id')!=wanted['payload_id'] or proof.get('runtime_sha256')!=runtime or
                proof.get('native_probe_ok') is not True or proof.get('native_exit_code')!=0 or
                proof.get('windows_native') is not True or proof.get('reduced_path') is not True or
                proof.get('include_odk') is not False or proof.get('staging_unchanged') is not True):
                raise ValueError('Preuve de démarrage incomplète.')
            if file_hash(stage)!=digest or modular.identity(root)!=wanted or modular.checked_runtime(root/modular.RUNTIME,wanted)!=runtime:
                raise ValueError('Candidat ou producteur modifié après contrôle.')
            evidence['stage']='publication'
            # Content-addressed output: never overwrite a different candidate.
            output=root/f'ORBIT_PORTABLE_VERIFIE_{digest[:16]}.zip'
            if os.path.lexists(output):
                if not payload.plain(output) or file_hash(output)!=digest:
                    raise ValueError('Destination existante différente.')
            elif os.name=='nt':
                os.rename(stage,output)
            else:
                os.link(stage,output)
            evidence.update(status='OK_CANDIDAT',stage='complete',published=True,
                archive_name=output.name,archive_sha256=digest,payload_id=wanted['payload_id'],
                runtime_sha256=runtime,source_sha256=wanted['source_sha256'],
                harness_sha256=wanted['harness_sha256'],native_probe_ok=True,
                reduced_path=True,staging_unchanged=True,physical_python_absence_certified=False)
        return output
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,zipfile.BadZipFile,subprocess.SubprocessError) as exc:
        evidence['reason']=type(exc).__name__
        raise
    finally:
        atomic_json(report_path,evidence)
