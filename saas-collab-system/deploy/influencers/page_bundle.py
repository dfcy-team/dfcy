"""Extract an isolated review candidate from a Vite --manifest build, never overlay the live web root."""
import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path

PAGES = {"sample": "SampleFulfillmentList", "bd": "BdPerformanceConfig", "outreach": "OutreachTaskList"}


def bundle(dist, pages, output):
    root = dist.resolve(strict=True)
    manifest = json.loads((root / ".vite/manifest.json").read_bytes())
    entries = ["src/views/influencers/" + PAGES[page] + ".vue" for page in pages]
    if not entries:
        raise ValueError("no pages")
    pending = entries.copy()
    seen, assets, shared = set(), set(), {}
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        chunk = manifest[key]
        if chunk.get("isEntry"):
            if key in entries:
                raise ValueError("page is a shared entry")
            shared[key] = chunk["file"]
            continue
        assets.add(chunk["file"])
        for field in ("css", "assets"):
            assets.update(chunk.get(field, []))
        for field in ("imports", "dynamicImports"):
            pending.extend(chunk.get(field, []))
    payload = {}
    for name in sorted(assets):
        if not re.fullmatch(r"assets/[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name):
            raise ValueError("unexpected asset path")
        path = root / name
        if path.resolve(strict=True) != path:
            raise ValueError("redirected asset")
        payload[name] = path.read_bytes()
    report = dict(status="REVIEW_ONLY", entries={k: manifest[k]["file"] for k in entries},
                  shared_entries=shared, files={k: hashlib.sha256(v).hexdigest() for k, v in payload.items()})
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in payload.items():
            archive.writestr(name, data)
        archive.writestr("review.json", json.dumps(report, sort_keys=True))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("dist", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("pages", nargs="+", choices=sorted(PAGES))
    args = parser.parse_args()
    result = bundle(args.dist, args.pages, args.output)
    print(result["status"], len(result["files"]), result["shared_entries"])
