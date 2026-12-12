"""Fail-closed export checks for reports and candidate files. No secret values printed."""
import json
import re
from pathlib import Path

PATTERNS = {
    'credential': re.compile(rb'(?i)(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})'),
    'private_key': re.compile(rb'-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----'),
}
REPORT_PATTERNS = {
    **PATTERNS,
    'absolute_path': re.compile(rb'(?i)(?:[A-Z]:[\\/]|\\\\[^\\\s]+\\|/(?:home|Users|mnt/data|var/tmp)/)'),
    'email': re.compile(rb'(?i)\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,63}\b'),
    'url': re.compile(rb'(?i)https?://'),
    'secret_assignment': re.compile(rb'(?i)(?:password|passwd|api[_-]?key|token|secret|authorization|cookie)\s*[:=]\s*[^\s,;}]+'),
}

def hits(raw, patterns=PATTERNS):
    return sorted(k for k,p in patterns.items() if p.search(raw))

def check_report(raw):
    if len(raw)>1024*1024: raise ValueError('Rapport trop volumineux.')
    data=json.loads(raw)
    if not isinstance(data,dict): raise ValueError('Rapport non structuré.')
    def walk(value, depth=0):
        if depth>20: raise ValueError('Rapport trop imbriqué.')
        if isinstance(value,dict):
            for k,v in value.items():
                walk(k,depth+1); walk(v,depth+1)
        elif isinstance(value,list):
            for item in value: walk(item,depth+1)
        elif isinstance(value,str):
            if hits(value.encode('utf-8'), REPORT_PATTERNS): raise ValueError('Donnée privée potentielle dans le rapport ; transmission refusée.')
    walk(data)
    return data

FORBIDDEN_NAMES={'.env','login data','cookies','web data','local state','history','activity.db','settings.json','credentials.json','id_rsa','id_ed25519'}
def scan_tree(root):
    root=Path(root); found=[]; count=0
    for p in sorted(root.rglob('*')):
        if p.is_symlink(): found.append((p.relative_to(root).as_posix(),'link')); continue
        if not p.is_file(): continue
        count+=1; name=p.relative_to(root).as_posix()
        if p.name.casefold() in FORBIDDEN_NAMES or p.suffix.lower() in ('.db','.sqlite','.sqlite3','.pem','.pfx','.log','.zip'):
            found.append((name,'private_or_nested_file')); continue
        for hit in hits(p.read_bytes()): found.append((name,hit))
    return count,found
