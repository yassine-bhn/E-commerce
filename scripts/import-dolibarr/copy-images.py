#!/usr/bin/env python3
"""Copy matched supplier pictures into public/uploads/catalogue/<supplier>/<slug>/.

Reads out/manifest.json built by match.py (absolute source and
destination paths per product). Refuses to start when the bytes still
to copy exceed 90% of the free disk space. Idempotent: a destination
file with the same size as the source is skipped.
"""
import json
import os
import shutil
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.environ.get("IMPORT_MANIFEST", os.path.join(BASE, "out", "manifest.json"))


def main() -> int:
    rows = json.load(open(MANIFEST, encoding="utf-8"))
    jobs = []
    for row in rows:
        for src, dst in zip(row.get("source_images_abs") or [], row.get("dest_files_abs") or []):
            jobs.append((src, dst))
    missing = [(s, d) for s, d in jobs if not os.path.isfile(s)]
    needed = 0
    for src, dst in jobs:
        if not os.path.isfile(src):
            continue
        if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src):
            continue
        needed += os.path.getsize(src)
    free = shutil.disk_usage(os.path.dirname(os.path.abspath(__file__))).free
    print(f"products: {len(rows)} image jobs: {len(jobs)} missing sources: {len(missing)}")
    print(f"bytes to copy: {needed} free disk: {free}")
    if needed > free * 0.9:
        print("REFUSING to copy: not enough free disk space", file=sys.stderr)
        return 1
    copied = skipped = 0
    for src, dst in jobs:
        if not os.path.isfile(src):
            continue
        if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src):
            skipped += 1
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
    print(f"copied: {copied} already present: {skipped} missing: {len(missing)}")
    for s, d in missing[:20]:
        print(f"  MISSING {s}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
