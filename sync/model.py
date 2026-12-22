"""Read and validate the legacy data plus the optional synchronized outline fields."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import import_system as legacy

SLUG = legacy.SLUG
VERSION = re.compile(r"[a-f0-9]{32}")
DOC_ID = re.compile(r"[A-Za-z0-9_-]+")
KINDS = ("alcohol", "thc", "nicotine")
read = legacy.read_json


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def walk(blocks):
    for block in blocks:
        yield block
        if block["type"] == "section":
            yield from walk(block["blocks"])
        elif block["type"] == "table":
            for row in block.get("cells", []):
                for cell in row:
                    yield from walk(cell["blocks"])


def stats(outline):
    blocks = list(walk(outline["blocks"]))
    images = [run["image"] for block in blocks for run in block.get("runs", []) if "image" in run]
    return dict(chapters=sum(b["type"] == "section" for b in outline["blocks"]),
                headings=sum(b["type"] == "section" for b in blocks),
                paragraphs=sum(b["type"] == "paragraph" for b in blocks),
                figures=len(images), images=len(set(images)),
                tables=sum(b["type"] == "table" for b in blocks))


def link_ok(url):
    return (isinstance(url, str) and not re.search(r"[\x00-\x20\\]", url)
            and urlsplit(url).scheme in ("http", "https") and bool(urlsplit(url).hostname)
            and urlsplit(url).username is None)


def validate_outline(outline):
    """Project optional fields to the legacy schema while validating their values."""
    def project(blocks):
        for b in blocks:
            kind = b["type"]
            if kind == "section":
                legacy.shape(b, {"type", "id", "title", "blocks"}, {"level"}, "heading")
                if "level" in b and (type(b["level"]) is not int or not 1 <= b["level"] <= 6):
                    raise ValueError("Invalid heading level.")
                yield {**{k:v for k,v in b.items() if k != "level"}, "blocks": list(project(b["blocks"]))}
            elif kind == "table":
                legacy.shape(b, {"type", "rows"}, {"cells"}, "table")
                yield {"type": "table", "rows": b["rows"]}
                if "cells" in b:
                    if len(b["cells"]) != len(b["rows"]):
                        raise ValueError("Rich table row count differs from text row count.")
                    width, height = len(b["rows"][0]), len(b["rows"])
                    occupied = set()
                    for y, row in enumerate(b["cells"]):
                        x = 0
                        for cell in row:
                            legacy.shape(cell, {"rowSpan", "colSpan", "blocks"}, set(), "table cell")
                            while (y, x) in occupied:
                                x += 1
                            rs, cs = cell["rowSpan"], cell["colSpan"]
                            if any(type(n) is not int or n < 1 for n in (rs, cs)) or y + rs > height or x + cs > width:
                                raise ValueError("Invalid table spans.")
                            area = {(i, j) for i in range(y, y+rs) for j in range(x, x+cs)}
                            if area & occupied:
                                raise ValueError("Overlapping table spans.")
                            occupied.update(area)
                            x += cs
                            if any(child["type"] == "section" for child in cell["blocks"]):
                                raise ValueError("Headings inside a table must be rendered as paragraphs.")
                            yield from project(cell["blocks"])
                    if len(occupied) != width * height:
                        raise ValueError("Incomplete table grid.")
            elif kind == "paragraph":
                legacy.shape(b, {"type", "runs"}, {"list"}, "paragraph")
                if "list" in b:
                    li = b["list"]
                    legacy.shape(li, {"id", "depth", "marker"}, set(), "list")
                    if (not isinstance(li["id"], str) or type(li["depth"]) is not int
                            or not 0 <= li["depth"] <= 8 or not isinstance(li["marker"], str)):
                        raise ValueError("Invalid list marker.")
                runs = []
                for r in b["runs"]:
                    if "text" in r:
                        legacy.shape(r, {"text"}, {"shift", "bold", "italic", "underline", "highlight", "link"}, "text")
                        if any(type(r[k]) is not bool for k in ("bold", "italic", "underline") if k in r):
                            raise ValueError("Invalid text style.")
                        if "highlight" in r and not re.fullmatch(r"[a-f0-9]{6}", r["highlight"]):
                            raise ValueError("Invalid highlight color.")
                        if "link" in r and not link_ok(r["link"]):
                            raise ValueError("Invalid hyperlink.")
                    runs.append({k:v for k,v in r.items() if k not in {"bold","italic","underline","highlight","link"}} if "text" in r else r)
                yield {"type": "paragraph", "runs": runs}
            else:
                raise ValueError("Unknown outline block.")
    return legacy.validate_outline({**outline, "blocks": list(project(outline["blocks"]))})


def bundle(folder):
    outline = read(folder / "outline.json")
    _, images = validate_outline(outline)
    legacy.validate_images(folder / "images", images)
    excerpts = read(folder / "excerpts.json")
    legacy.validate_excerpts(excerpts, outline["system"])
    hashes = {name: file_hash(folder / "images" / name) for name in sorted(images)}
    return outline, excerpts, hashes


def content_hash(outline, excerpts, images):
    return digest([outline, sorted(excerpts, key=encoded), images])


def anchor(outline, heading=None, tab=None):
    base = outline["url"].split("?")[0].rstrip("/")
    if not base.endswith("/edit"):
        base += "/edit"
    return f"{base}?tab={tab or outline['tab']}" + (f"#heading={heading}" if heading else "")

