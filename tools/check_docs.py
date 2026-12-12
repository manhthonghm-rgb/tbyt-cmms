"""Offline validation of the bilingual guide and its coverage matrix."""
import csv
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


def check():
    errors = []
    total = 0
    for page in [*ROOT.glob("*.md"), *DOCS.rglob("*.md")]:
        for link in re.findall(r"\]\(([^)]+)\)", page.read_text(encoding="utf-8")):
            target = urlsplit(link)
            if target.scheme in ("http", "https"):
                continue
            if not target.path and target.fragment:
                continue
            total += 1
            dest = (page.parent / unquote(target.path)).resolve()
            if not dest.is_relative_to(ROOT) or not dest.is_file():
                errors.append(f"{page.name} -> {link}")
    guide = (DOCS / "GUIDE.md").read_text(encoding="utf-8")
    with (DOCS / "coverage.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    ids = {row["ID"] for row in rows}
    modules = {str(i) for i in range(1, 19)}
    if len(ids) != len(rows) or not modules.issubset(ids):
        errors.append("Missing or duplicate screen identifiers")
    images = set()
    for row in rows:
        if not all(row.values()) or row["ID"].split(".")[0] not in modules:
            errors.append(f"Incomplete mapping {row['ID']}")
        image = row["Image"]
        test = row["Related checks"]
        if not re.fullmatch(r"images/[a-z0-9_-]+\.jpg", image) or f"]({image})" not in guide:
            errors.append(f"Unknown image {image}")
        if not re.fullmatch(r"tests/test_[a-z0-9_]+\.py", test) or not (ROOT / test).is_file():
            errors.append(f"Missing test file {test}")
        images.add(image)
    if images != {p.relative_to(DOCS).as_posix() for p in (DOCS / "images").iterdir()}:
        errors.append("Screenshots and coverage matrix differ")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"{len(modules)} modules, {len(images)} images, {total} local Markdown links")
    return 0


if __name__ == "__main__":
    sys.exit(check())
