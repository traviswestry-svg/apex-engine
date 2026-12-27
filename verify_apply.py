#!/usr/bin/env python3
"""Validate the exact old PR and staged overlay; apply only on explicit request."""
from pathlib import Path
import argparse, hashlib, json, os, shutil, tempfile

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()
def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--apply", action="store_true", help="stage changed files locally; never commit, push or deploy")
    a = p.parse_args()
    kit = Path(__file__).resolve().parent
    repo = a.repo.resolve()
    if not (repo/"app.py").is_file():
        p.error("--repo must point to the root of the exact 69.10.50 PR")
    m = json.loads((kit/"PATCH_MANIFEST.json").read_text())
    mismatches=[]
    plan=[]
    for item in m["files"]:
        name = Path(item["path"])
        if name.is_absolute() or ".." in name.parts:
            p.error("unsafe manifest path")
        src = (kit/"files"/name).resolve()
        dst = (repo/name).resolve()
        if not src.is_relative_to(kit/"files") or not dst.is_relative_to(repo):
            p.error("unsafe resolved manifest path")
        if not src.is_file() or digest(src)!=item["sha256"]:
            mismatches.append(f"overlay hash mismatch: {name}")
            continue
        if not dst.is_file():
            mismatches.append(f"base missing: {name}")
            continue
        before = digest(dst)
        if before not in (item["base_sha256"], item["sha256"]):
            mismatches.append(f"base differs: {name}")
        elif before != item["sha256"]:
            plan.append((src,dst))
    if mismatches:
        for problem in mismatches: print(problem)
        raise SystemExit("Refused: inspect mismatches; nothing modified.")
    print(f"Verified {len(m['files'])} files. {len(plan)} pending. Review candidate; DO NOT DEPLOY.")
    if not a.apply: return
    for src,dst in plan:
        fd, tmp = tempfile.mkstemp(prefix=".apex-review-", dir=dst.parent)
        os.close(fd)
        try:
            shutil.copyfile(src,tmp)
            os.chmod(tmp, dst.stat().st_mode & 0o777)
            os.replace(tmp,dst)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    for item in m["files"]:
        assert digest(repo/item["path"]) == item["sha256"], item["path"]
    print("Local overlay verified. No Git commit, push, deploy or broker action performed.")
if __name__=="__main__":
    main()
