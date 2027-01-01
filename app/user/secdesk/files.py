"""Atomic writes of operator-local artifacts. Credentials are never serialized."""
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

def save(path, obj):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with NamedTemporaryFile('w', encoding='utf-8',dir=path.parent,delete=False) as tmp:
        json.dump(obj,tmp,ensure_ascii=False,indent=2)
        tmp.write('\n')
    Path(tmp.name).replace(path)
