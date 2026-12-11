"""Custom minimaps for modded maps that sqreader doesn't ship."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
from pathlib import Path

REGISTRY_FILE = "custom_maps.json"
MAX_COORD = 5_000_000
MAX_SIZE = 32 * 1024 * 1024


class CustomMapError(ValueError):
    pass


def norm(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def parse_point(text):
    parts = text.split(",")
    if len(parts) != 2:
        raise CustomMapError(f"expected X,Y, got {text!r}")
    try:
        return {"x": float(parts[0]), "y": float(parts[1])}
    except ValueError:
        raise CustomMapError(f"not a number pair: {text!r}") from None


def check_bounds(tl, br):
    try:
        x1, y1 = float(tl["x"]), float(tl["y"])
        x2, y2 = float(br["x"]), float(br["y"])
    except (KeyError, TypeError, ValueError):
        raise CustomMapError("bounds need numeric x and y") from None
    for v in (x1, y1, x2, y2):
        if not math.isfinite(v) or abs(v) > MAX_COORD:
            raise CustomMapError(f"coordinate out of range: {v}")
    if x1 >= x2 or y1 >= y2:
        raise CustomMapError("top-left must be smaller than bottom-right")
    return {"x": x1, "y": y1}, {"x": x2, "y": y2}


def load(folder):
    if folder is None:
        return {}
    try:
        data = json.loads((Path(folder) / REGISTRY_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}

    maps = {}
    for name, entry in data.items():
        try:
            tex = entry["texture"]
            if not re.fullmatch(r"custom_[a-z0-9_]+", tex):
                continue
            tl, br = check_bounds(entry["topLeft"], entry["bottomRight"])
        except (CustomMapError, KeyError, TypeError):
            continue
        maps[name] = {"texture": tex, "topLeft": tl, "bottomRight": br}
    return maps


def save(folder, maps):
    path = Path(folder) / REGISTRY_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(maps, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def delete_images(folder, tex):
    for ext in (".png", ".jpg", ".webp"):
        (Path(folder) / (tex + ext)).unlink(missing_ok=True)


def add(folder, name, image, tl, br, replace=False):
    name = name.strip()
    if not name or len(name) > 120:
        raise CustomMapError("map name must be 1-120 characters")
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not slug:
        raise CustomMapError("map name needs letters or digits")
    tl, br = check_bounds(tl, br)

    image = Path(image)
    try:
        size = image.stat().st_size
        with open(image, "rb") as f:
            head = f.read(12)
    except OSError as e:
        raise CustomMapError(f"cannot read image: {e}") from None
    if size > MAX_SIZE:
        raise CustomMapError("image is larger than 32 MB")
    if head.startswith(b"\x89PNG"):
        ext = ".png"
    elif head.startswith(b"\xff\xd8\xff"):
        ext = ".jpg"
    elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        ext = ".webp"
    else:
        raise CustomMapError("image must be PNG, JPEG or WebP")

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    maps = load(folder)
    for old in list(maps):
        if norm(old) == norm(name):
            if not replace:
                raise CustomMapError(f"{old!r} is already registered (use --replace)")
            delete_images(folder, maps.pop(old)["texture"])

    tex = "custom_" + slug
    shutil.copyfile(image, folder / (tex + ext))
    maps[name] = {"texture": tex, "topLeft": tl, "bottomRight": br}
    save(folder, maps)
    return maps[name]


def remove(folder, name):
    maps = load(folder)
    for old in list(maps):
        if norm(old) == norm(name):
            delete_images(folder, maps.pop(old)["texture"])
            save(folder, maps)
            return True
    return False
