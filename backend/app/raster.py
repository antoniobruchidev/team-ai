"""Opening an image that a run, a workflow or an upload made: only as one of the usual picture formats."""
from __future__ import annotations

from typing import BinaryIO

# Pillow goes by the content, not the name, and knows formats that start another program (EPS: Ghostscript) or that
# nobody needs here. MPO, as many phones write .jpg, opens as JPEG.
FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "BMP", "TIFF", "AVIF", "ICO")


def open_image(file: BinaryIO):
    """PIL.Image.open for one of FORMATS. UnidentifiedImageError for anything else."""
    from PIL import Image  # not everywhere: a package may come without it
    Image.init()
    return Image.open(file, formats=[f for f in FORMATS if f in Image.OPEN])  # an old Pillow has no AVIF
