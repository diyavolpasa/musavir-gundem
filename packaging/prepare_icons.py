"""Encode the approved PNG as a multi-resolution Windows icon, without redesigning it."""

from pathlib import Path

from PIL import Image

branding = Path(__file__).resolve().parents[1] / "app" / "web" / "static" / "branding"
with Image.open(branding / "mali-gundem.png") as source:
    source.convert("RGBA").save(
        branding / "mali-gundem.ico", format="ICO",
        sizes=[(size, size) for size in (16, 20, 24, 32, 40, 48, 64, 128, 256)],
    )
