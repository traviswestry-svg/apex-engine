"""Verify original or installed hashes; never writes repository files."""
import argparse, hashlib, json
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument("--repo",required=True,type=Path)
p.add_argument("--phase",required=True,choices=("base","installed"))
a=p.parse_args()
manifest=json.loads((Path(__file__).resolve().parent/"PATCH_MANIFEST.json").read_text())
errors=[]
for name, hashes in manifest["files"].items():
    file=a.repo/name
    expected=hashes["before_sha256" if a.phase=="base" else "after_sha256"]
    if expected is None:
        if file.exists(): errors.append(f"{name}: expected absent")
    elif not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest()!=expected:
        errors.append(f"{name}: missing or different hash")
if errors:
    print("\n".join(errors))
    raise SystemExit("ABORT: source mismatch; do not apply blindly")
print(f"APEX {manifest['release']} {a.phase}: {len(manifest['files'])} paths verified")
