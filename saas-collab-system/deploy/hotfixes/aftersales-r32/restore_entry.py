"""Create a local candidate for the returns route. Never edit the live index in place."""
import hashlib
import json
import re
import sys
from pathlib import Path

OLD = "/assets/SalesReturnList-RukqSTw1.js"
CURRENT = "/assets/SalesReturnList-rev858-196f20f8f965b74a.js"
WRAPPER = "/assets/RuPage-47e52e145e473f73.js"
ENTRY = "/assets/index-rev861-95eb0399a0f9aa6c.js"


def restore(source, expected_sha256):
    if hashlib.sha256(source).hexdigest() != expected_sha256:
        raise ValueError("baseline changed")
    html = source.decode("utf-8")
    maps = list(re.finditer(r'<script type="importmap">(.*?)</script>', html, re.S))
    if len(maps) != 1 or f'src="{ENTRY}"' not in html:
        raise ValueError("unexpected entry")
    match = maps[0]
    raw = match[1]
    imports = json.loads(raw)["imports"]
    original = json.dumps(OLD) + ":" + json.dumps(WRAPPER)
    if imports.get(OLD) != WRAPPER or CURRENT in imports or raw.count(original) != 1:
        raise ValueError("unexpected or already mapped returns module")
    addition = "," + json.dumps(CURRENT) + ":" + json.dumps(WRAPPER)
    new = raw.replace(original, original + addition, 1)
    if json.loads(new)["imports"] != {**imports, CURRENT: WRAPPER}:
        raise ValueError("unrelated route change")
    return (html[:match.start(1)] + new + html[match.end(1):]).encode("utf-8")


if __name__ == "__main__":
    src, expected, dest = sys.argv[1:]
    result = restore(Path(src).read_bytes(), expected)
    with Path(dest).open("xb") as output:
        output.write(result)
    print(hashlib.sha256(result).hexdigest())
