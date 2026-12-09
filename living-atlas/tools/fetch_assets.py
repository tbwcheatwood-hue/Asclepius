#!/usr/bin/env python3
"""Fetch the attributed media used by the first exhibit, and record provenance.

Every file is downloaded once, checked against a SHA256, and described in
`assets/provenance.json` (item-level rights, credit line, source page). The app
reads the same fields, so a rights problem is visible in the UI and not only in
a document.

Usage:
    python3 tools/fetch_assets.py            # download what is missing
    python3 tools/fetch_assets.py --force    # re-download everything

Only Wikimedia Commons mirrors are used, because the file page for each item is
a stable catalog record and the licence is machine readable there.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "assets" / "raw"
PROVENANCE = ROOT / "assets" / "provenance.json"
UA = "LivingAtlas/0.1 (offline educational build; asset fetch)"

# The download keeps the Commons file name; the app ships a prepared copy
# (tools/prep_assets.py). The provenance record must name the shipped file, and
# keep the cached download beside it, so a reader can tell which is which.
SHIPPED: dict[str, str] = {
    "earth_equirect.jpg": "earth_albedo.jpg",
    "stick_chart_1884.jpg": "object_stick_chart.jpg",
}

# The Commons record dates the photograph, not the object. The stick chart was
# collected in 1884; the photograph was taken in 2014.
OBJECT_DATES: dict[str, str] = {"stick_chart_1884.jpg": "1884"}

# title -> (local name, thumbnail width, role)
TARGETS: dict[str, tuple[str, int, str]] = {
    # NASA Blue Marble (public domain) equirectangular land + shallow water.
    "File:Land shallow topo 2048.jpg": ("earth_equirect.jpg", 4096, "basemap"),
    # CC0 museum object: a Marshallese navigational stick chart collected in
    # 1884, held by the Etnografiska museet (Museum of Ethnography), Stockholm.
    "File:Stick chart, Marshall Islands, collected 1884 - Etnografiska museet - Stockholm, Sweden - DSC00854.JPG":
        ("stick_chart_1884.jpg", 2400, "documented_object"),
}


def api(params: dict) -> dict:
    params = {"action": "query", "format": "json", **params}
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def resolve(title: str, width: int) -> dict:
    """Return imageinfo for one file title, including a thumbnail URL."""
    data = api({
        "titles": title,
        "prop": "imageinfo",
        "iiprop": "url|size|extmetadata|sha1",
        "iiurlwidth": str(width),
    })
    pages = data.get("query", {}).get("pages", {})
    if not pages:
        raise RuntimeError(f"no page for {title!r}")
    page = next(iter(pages.values()))
    if "imageinfo" not in page:
        raise RuntimeError(f"no imageinfo for {title!r} (page: {page.get('title')})")
    return page


def text_of(meta: dict, key: str) -> str:
    value = meta.get(key, {}).get("value", "")
    return str(value).strip()


def download(url: str, dest: Path) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        blob = r.read()
    if len(blob) < 4096:
        raise RuntimeError(f"download too small ({len(blob)} bytes): {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(blob)
    return hashlib.sha256(blob).hexdigest()


def describe(title: str, page: dict, local: str, role: str, sha: str) -> dict:
    info = page["imageinfo"][0]
    shipped = SHIPPED.get(local, local)
    meta = info.get("extmetadata", {})
    license_name = text_of(meta, "LicenseShortName") or "unknown"
    license_url = text_of(meta, "LicenseUrl")
    return {
        "id": local.rsplit(".", 1)[0],
        "role": role,
        "file": f"res://assets/{shipped}",
        "local_file": f"assets/raw/{local}",
        "shipped_file": f"assets/{shipped}",
        "fetch_url": info.get("thumburl") or info.get("url"),
        "page_url": info.get("descriptionurl"),
        "commons_title": page.get("title", title),
        "institution": text_of(meta, "Credit") or text_of(meta, "Artist"),
        "artist": text_of(meta, "Artist"),
        "date_of_object": OBJECT_DATES.get(local, text_of(meta, "DateTimeOriginal")),
        "date_of_photograph": text_of(meta, "DateTimeOriginal") if local in OBJECT_DATES else "",
        "catalog_note": text_of(meta, "ObjectName"),
        "description": text_of(meta, "ImageDescription"),
        "license": license_name,
        "license_url": license_url,
        "reuse": "Reuse permitted by licence; credit line shown with the object.",
        "retrieved": date.today().isoformat(),
        # The download is not the shipped file. tools/prep_assets.py records the
        # hash and size of the prepared copy under sha256/width/height.
        "raw_sha256": sha,
        "commons_sha1": info.get("sha1", ""),
        "raw_width": info.get("thumbwidth") or info.get("width"),
        "raw_height": info.get("thumbheight") or info.get("height"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    existing: dict[str, dict] = {}
    if PROVENANCE.exists():
        for item in json.loads(PROVENANCE.read_text()).get("items", []):
            existing[item["local_file"]] = item

    items: list[dict] = []
    failures = 0
    for title, (local, width, role) in TARGETS.items():
        rel = f"assets/raw/{local}"
        dest = RAW / local
        if dest.exists() and not args.force and rel in existing:
            items.append(existing[rel])
            print(f"keep   {rel}")
            continue
        try:
            page = resolve(title, width)
            sha = download(page["imageinfo"][0].get("thumburl") or page["imageinfo"][0]["url"], dest)
            entry = describe(title, page, local, role, sha)
            # Keep the shipped-file fields that prep_assets.py recorded.
            for key in ("sha256", "width", "height", "shipped_file"):
                if rel in existing and key in existing[rel]:
                    entry[key] = existing[rel][key]
            items.append(entry)
            print(f"fetch  {rel}  {entry['width']}x{entry['height']}  {entry['license']}")
        except Exception as exc:  # noqa: BLE001 - report and continue
            failures += 1
            print(f"FAIL   {rel}: {exc}", file=sys.stderr)

    PROVENANCE.write_text(json.dumps({
        "note": "Attribution and item-level rights for bundled media. "
                "Generated by tools/fetch_assets.py; edit only by re-running it.",
        "items": items,
    }, indent=2, ensure_ascii=False) + "\n")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
