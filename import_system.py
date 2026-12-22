"""Validate and install a prepared Systems Explorer system. Python 3.10+, stdlib only."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from urllib.parse import urlsplit

DEFAULT_INDEX = Path("C:/xampp/genesonafork-private/study-index")
KINDS = {"must", "personal", "alcohol", "thc", "nicotine"}
FIGURE = re.compile(r"kix\.[A-Za-z0-9_-]+\.(png|jpg|gif|webp)")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
HEADING = re.compile(r"h\.[A-Za-z0-9_-]+")
DOC_PREFIX = "https://docs.google.com/document/"


def require(condition, where, explanation):
    if not condition:
        raise ValueError(f"{where}: {explanation}")


def shape(value, required, optional, where):
    require(isinstance(value, dict), where, "expected a JSON object")
    missing, extra = required - value.keys(), value.keys() - required - optional
    require(not missing and not extra, where, f"missing {sorted(missing)}, unexpected {sorted(extra)}")


def string(value, where, allow_empty=False):
    require(isinstance(value, str) and (allow_empty or bool(value.strip())), where, "expected a string")


def array(value, where, allow_empty=False):
    require(isinstance(value, list) and (allow_empty or bool(value)), where, "expected a JSON array")


def docs_url(value, where, allow_empty=False):
    string(value, where, allow_empty)
    if value or not allow_empty:
        parsed = urlsplit(value)
        require(parsed.scheme == "https" and parsed.netloc == "docs.google.com"
                and re.fullmatch(r"/document/d/[A-Za-z0-9_-]+(?:/edit)?/?", parsed.path),
                where, "expected an HTTPS Google Docs document URL")


def no_duplicate_keys(items):
    result = {}
    for key, value in items:
        require(key not in result, "JSON", f"duplicate property {key!r}")
        result[key] = value
    return result


def invalid_number(value):
    raise ValueError(f"JSON: {value} is not a valid JSON number")


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"),
                          object_pairs_hook=no_duplicate_keys, parse_constant=invalid_number)
    except (OSError, ValueError) as error:
        raise ValueError(f"{path}: {error}") from error


def validate_outline(outline):
    shape(outline, {"key", "system", "title", "url", "tab", "blocks"}, {"excerptTopics"}, "outline")
    for field in ("key", "system", "title", "tab"):
        string(outline[field], f"outline.{field}")
    require(SLUG.fullmatch(outline["key"]), "outline.key", "use a lowercase slug with letters, digits and hyphens")
    require(outline["system"] == outline["system"].strip(), "outline.system", "trim surrounding whitespace")
    require(outline["system"].casefold() != "bacteriology", "outline.system", "this document is excluded by the site")
    require(re.fullmatch(r"[A-Za-z0-9._-]+", outline["tab"]), "outline.tab", "use the original Google Docs tab ID")
    docs_url(outline["url"], "outline.url")
    require(not urlsplit(outline["url"]).fragment, "outline.url", "use the base document URL without a fragment")
    topics = outline.get("excerptTopics", {})
    require(isinstance(topics, dict), "outline.excerptTopics", "expected a page-to-title object")
    for page, title in topics.items():
        string(page, "excerpt topic page")
        string(title, f"excerpt topic title for {page}")

    ids, figures = set(), set()

    def visit(blocks, where, depth=0):
        array(blocks, where, allow_empty=depth > 0)
        require(depth <= 6, where, "at most six levels of Google Docs headings")
        for index, block in enumerate(blocks):
            loc = f"{where}[{index}]"
            require(isinstance(block, dict), loc, "expected a block object")
            kind = block.get("type")
            if kind == "section":
                shape(block, {"type", "id", "title", "blocks"}, set(), loc)
                ident = block["id"]
                string(ident, f"{loc}.id")
                require(HEADING.fullmatch(ident), f"{loc}.id", "use the original h.<id>")
                require(ident not in ids, f"{loc}.id", f"duplicate heading ID {ident}")
                ids.add(ident)
                string(block["title"], f"{loc}.title")
                visit(block["blocks"], f"{loc}.blocks", depth + 1)
            elif kind == "table":
                shape(block, {"type", "rows"}, set(), loc)
                array(block["rows"], f"{loc}.rows")
                width = None
                for row in block["rows"]:
                    array(row, f"{loc}.rows[]")
                    width = len(row) if width is None else width
                    require(len(row) == width, loc, "table rows must have equal length")
                    for cell in row:
                        string(cell, f"{loc} cell", allow_empty=True)
            elif kind == "paragraph":
                shape(block, {"type", "runs"}, set(), loc)
                array(block["runs"], f"{loc}.runs")
                for offset, run in enumerate(block["runs"]):
                    at = f"{loc}.runs[{offset}]"
                    require(isinstance(run, dict), at, "expected a run object")
                    if "image" in run:
                        shape(run, {"image", "alt"}, set(), at)
                        string(run["image"], f"{at}.image")
                        require(FIGURE.fullmatch(run["image"]), at, "invalid image filename")
                        string(run["alt"], f"{at}.alt", allow_empty=True)
                        figures.add(run["image"])
                    elif "equation" in run:
                        shape(run, {"equation"}, set(), at)
                        require(run["equation"] is True, at, "equation must be true")
                    else:
                        shape(run, {"text"}, {"shift"}, at)
                        string(run["text"], f"{at}.text", allow_empty=True)
                        require("shift" not in run or run["shift"] in ("SUPERSCRIPT", "SUBSCRIPT"),
                                at, "shift must be SUPERSCRIPT or SUBSCRIPT")
            else:
                raise ValueError(f"{loc}: unknown block type {kind!r}")

    visit(outline["blocks"], "outline.blocks")
    require(ids, "outline.blocks", "include at least one source heading")
    require(len({name.casefold() for name in figures}) == len(figures),
            "outline images", "filenames must be distinct on Windows")
    return len(ids), figures


def matches_image(header, suffix):
    if suffix == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix == ".jpg":
        return header.startswith(b"\xff\xd8\xff")
    if suffix == ".gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    return header.startswith(b"RIFF") and header[8:12] == b"WEBP"


def validate_images(folder, names):
    require(folder.is_dir() or not (names or folder.exists()), str(folder), "expected an images directory")
    actual = {p.name for p in folder.iterdir()} if folder.is_dir() else set()
    require(names == actual, str(folder),
            f"missing {sorted(names - actual)}, unreferenced {sorted(actual - names)}")
    seen = {}
    for name in sorted(names):
        path = folder / name
        require(path.is_file() and not path.is_symlink(), str(path), "expected a regular file")
        with path.open("rb") as stream:
            require(matches_image(stream.read(12), path.suffix), str(path), "file signature disagrees with extension")
            stream.seek(0)
            digest = hashlib.file_digest(stream, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(stream.read()).hexdigest()
        if digest in seen:
            print(f"Warning: {name} duplicates {seen[digest]} byte for byte.", file=sys.stderr)
        seen[digest] = name


def validate_excerpts(rows, system):
    array(rows, "excerpts", allow_empty=True)
    seen = set()
    for index, row in enumerate(rows):
        where = f"excerpts[{index}]"
        shape(row, {"kind", "system", "page", "text", "url"}, set(), where)
        for field, value in row.items():
            string(value, f"{where}.{field}", allow_empty=field in {"page", "url"})
        require(row["system"] == system, where, f"system must be {system!r}")
        require(row["kind"] in KINDS, where, "unknown collection kind")
        docs_url(row["url"], f"{where}.url", allow_empty=True)
        signature = tuple(row[field] for field in ("kind", "page", "text", "url"))
        require(signature not in seen, where, "duplicate excerpt")
        seen.add(signature)


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="directory containing outline.json, images/, and optional excerpts.json")
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX, help="private study-index directory")
    parser.add_argument("--apply", action="store_true", help="install files after validation")
    parser.add_argument("--replace-excerpts", action="store_true",
                        help="replace existing rows for this system only in kinds supplied by excerpts.json")
    args = parser.parse_args()
    try:
        outline = read_json(args.bundle / "outline.json")
        headings, names = validate_outline(outline)
        images = args.bundle / "images"
        validate_images(images, names)
        excerpt_file = args.bundle / "excerpts.json"
        excerpts = read_json(excerpt_file) if excerpt_file.exists() else []
        validate_excerpts(excerpts, outline["system"])
        message = f"{outline['system']}: {headings} headings, {len(names)} image files, {len(excerpts)} supplied excerpts"
        if args.apply:
            install(args.index.resolve(), outline, images, names, excerpts, args.replace_excerpts)
            print(f"Installed {message}.")
        else:
            print(f"Validated {message}. No files installed.")
    except (ValueError, OSError, RecursionError) as error:
        parser.exit(1, f"Import failed: {error}\n")


def install(index, outline, images, names, excerpts, replace_excerpts):
    require(not index.is_relative_to(Path("C:/xampp/htdocs").resolve()), str(index), "use a private directory outside the web root")
    collection = index / "systems-explorer.json"
    require(collection.is_file(), str(index), "expected existing systems-explorer.json (use [] in a clean test index)")
    lock = index / ".outline-import.lock"
    with lock.open("x", encoding="utf-8") as stream:
        stream.write(f"pid {os.getpid()}\n")
    try:
        outlines = index / "outlines"
        image_root = index / "outline-images"
        key, system = outline["key"], outline["system"]
        target = outlines / f"{key}.json"
        figures = image_root / key
        require(not target.exists() and not figures.exists(), system, "an outline or image directory already exists for this key")
        installed = list(outlines.glob("*.json"))
        manifest = index / "sync" / "active.json"
        if manifest.is_file():
            for active_key, version in read_json(manifest).items():
                require(SLUG.fullmatch(active_key) and re.fullmatch(r"[a-f0-9]{32}", version),
                        system, "invalid active version")
                installed.append(index / "sync" / "versions" / active_key / version / "outline.json")
        incoming_doc = urlsplit(outline["url"]).path.split("/")[3]
        for other in installed:
            current = read_json(other)
            require(urlsplit(current["url"]).path.split("/")[3] != incoming_doc,
                    system, f"Google Doc already registered under {current['key']}")
            require(current["key"].casefold() != key.casefold() and current["system"].casefold() != system.casefold(),
                    system, f"already registered in {other.name}")
        existing = read_json(collection)
        array(existing, str(collection), allow_empty=True)
        spellings = {row["system"] for row in existing if row["system"].casefold() == system.casefold()}
        require(not (spellings - {system}), system, f"match existing document spelling {sorted(spellings)}")
        kinds = {row["kind"] for row in excerpts}
        collision = {row["kind"] for row in existing if row["system"] == system and row["kind"] in kinds}
        require(not collision or replace_excerpts, system,
                f"existing excerpts for {sorted(collision)}; omit excerpts.json or use --replace-excerpts")
        final_rows = [row for row in existing if not (row["system"] == system and row["kind"] in kinds)] + excerpts
        pages = {row["page"] for row in final_rows if row["system"] == system and row["kind"] in {"alcohol", "thc", "nicotine"}}
        unmatched = set(outline.get("excerptTopics", {})) - pages
        if unmatched:
            print(f"Warning: excerptTopics entries without a matching substance page: {sorted(unmatched)}.", file=sys.stderr)
        outlines.mkdir(exist_ok=True)
        image_root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=index, prefix=".outline-import-") as directory:
            temp = Path(directory)
            write_json(temp / "outline.json", outline)
            if excerpts:
                write_json(temp / "new-excerpts.json", final_rows)
                shutil.copyfile(collection, temp / "old-excerpts.json")
            if names:
                (temp / "images").mkdir()
                for name in names:
                    shutil.copyfile(images / name, temp / "images" / name)
            figures_installed = excerpts_installed = False
            try:
                if names:
                    os.replace(temp / "images", figures)
                    figures_installed = True
                if excerpts:
                    os.replace(temp / "new-excerpts.json", collection)
                    excerpts_installed = True
                os.replace(temp / "outline.json", target)
            except BaseException:
                if not target.exists():
                    if excerpts_installed:
                        os.replace(temp / "old-excerpts.json", collection)
                    if figures_installed:
                        os.replace(figures, temp / "images")
                raise
    finally:
        lock.unlink()


if __name__ == "__main__":
    main()

