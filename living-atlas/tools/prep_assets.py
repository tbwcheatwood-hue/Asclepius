#!/usr/bin/env python3
"""Prepare the downloaded media for the app.

- resamples the NASA Blue Marble basemap to a power-of-two equirectangular map,
- derives an ocean mask from the map, so the globe shader can give water a
  different roughness and a cooler tint than land,
- resizes the CC0 museum photograph so the build stays small.

Run after tools/fetch_assets.py. Outputs are written to assets/ and are
committed; the raw downloads in assets/raw/ are not required at run time.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "assets" / "raw"
ASSETS = ROOT / "assets"


def resample(src: Path, dest: Path, size: tuple[int, int], quality: int = 88) -> None:
    image = Image.open(src).convert("RGB").resize(size, Image.LANCZOS)
    image.save(dest, quality=quality, optimize=True, progressive=True)
    print(f"{dest.relative_to(ROOT)}  {size[0]}x{size[1]}")


def ocean_mask(src: Path, dest: Path, size: tuple[int, int]) -> None:
    """Bright value where the map is blue water, dark where it is land or ice."""
    image = Image.open(src).convert("RGB").resize(size, Image.LANCZOS)
    pixels = image.load()
    mask = Image.new("L", size)
    out = mask.load()
    for y in range(size[1]):
        for x in range(size[0]):
            r, g, b = pixels[x, y]
            # Water in the Blue Marble mosaic is blue dominant and reasonably
            # dark; ice and cloud are bright and neutral.
            blueness = b - max(r, g)
            value = 0
            if blueness > 14 and b > 24:
                value = min(255, 120 + blueness * 4)
            out[x, y] = value
    mask = mask.filter(ImageFilter.GaussianBlur(1.2))
    mask.save(dest)
    print(f"{dest.relative_to(ROOT)}  {size[0]}x{size[1]}")


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    basemap = RAW / "earth_equirect.jpg"
    if basemap.exists():
        resample(basemap, ASSETS / "earth_albedo.jpg", (4096, 2048), 86)
        ocean_mask(basemap, ASSETS / "earth_ocean_mask.png", (1024, 512))
    else:
        print("missing assets/raw/earth_equirect.jpg - run tools/fetch_assets.py")

    photo = RAW / "stick_chart_1884.jpg"
    if photo.exists():
        image = Image.open(photo).convert("RGB")
        scale = min(1.0, 1400 / max(image.size))
        size = (int(image.width * scale), int(image.height * scale))
        image.resize(size, Image.LANCZOS).save(ASSETS / "object_stick_chart.jpg", quality=86, optimize=True, progressive=True)
        print(f"assets/object_stick_chart.jpg  {size[0]}x{size[1]}")
    else:
        print("missing assets/raw/stick_chart_1884.jpg - run tools/fetch_assets.py")


if __name__ == "__main__":
    main()
