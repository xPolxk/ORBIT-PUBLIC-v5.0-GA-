"""Explicitly authorized validation of real history, with existing ORBIT lock."""
import os
import sys
from pathlib import Path
from validate_copy import run_simple

if __name__=='__main__':
    if os.name!='nt' or len(sys.argv)!=2: sys.exit(2)
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    sys.exit(run_simple(Path(os.environ['LOCALAPPDATA']),Path(sys.argv[1]),retain_copy=False,workspace_root=Path(sys.argv[1]).parent))
