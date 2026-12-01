"""Контроль заморозки общих файлов при работе сервисных треков."""
import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
manifest = json.loads((ROOT/'docs/reports/phase2-contracts.json').read_text())
tracked = subprocess.check_output(['git','ls-files','--',*manifest['directories']],cwd=ROOT,text=True).splitlines()
actual = {name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in tracked}
expected = manifest['files']
changed = sorted(name for name in set(actual)|set(expected) if actual.get(name)!=expected.get(name))
if changed:
    raise SystemExit('Общий контракт изменён без координатора: '+', '.join(changed))
print(manifest['contract']+': proto, JSON Schema и libs/common соответствуют контракту координатора.')
