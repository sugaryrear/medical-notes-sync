"""Build verbatim excerpts and preserve unresolved legacy selections for review."""
import re
import unicodedata

from extract_document import plain
from model import anchor

def normalize(text):
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def passages(blocks, section=None, categories=(), labels=None):
    for b in blocks:
        if b["type"] == "section":
            classified = tuple(k for k,rx in labels.items() if rx.match(b["title"]))
            yield from passages(b["blocks"], b, tuple(set(categories)|set(classified)), labels)
        else:
            text = plain(b).strip()
            if text:
                yield ((section or {}).get("id"), (section or {}).get("title", ""), text, categories)


def classify(outline, old, rules):
    labels = {k:re.compile(r"^[\s*•-]*(?:"+"|".join(map(re.escape,v))+r")(?=$|[\s:–-])",re.I)
              for k,v in rules["labels"].items()}
    regex = {k:re.compile(r"(?<!\w)(?:"+"|".join(map(re.escape,v))+r")(?!\w)", re.I)
             for k,v in rules["substances"].items()}
    ambiguous = set(rules["ambiguous"])
    exclusions = re.compile("|".join(rules["excludeAlcohol"]), re.I)
    context = re.compile("|".join(map(re.escape,rules["physiology"])), re.I)
    units = list(passages(outline["blocks"], labels=labels))
    pairs = [(u,normalize(u[2])) for u in units]
    entries, review, keys = [], [], set()

    def add(kind, unit, text=None):
        ident, title, passage, _ = unit
        row = dict(kind=kind, system=outline["system"], page=title or outline["title"],
                   text=text if text is not None else passage, url=anchor(outline, ident))
        signature = (kind,row["url"],normalize(row["text"]))
        if signature not in keys:
            keys.add(signature)
            entries.append(row)

    for unit in units:
        ident, title, text, inherited = unit
        for kind, rx in labels.items():
            if kind in inherited or rx.match(text):
                add(kind,unit)
        for kind,rx in regex.items():
            hits = {m[0].lower() for m in rx.finditer(text)}
            if not hits:
                continue
            combined = title + " " + text
            if kind == "alcohol" and exclusions.search(combined) and not context.search(combined):
                continue
            if hits <= ambiguous or (kind == "alcohol" and (outline["key"] in ("chemistry","organic-chemistry") or exclusions.search(combined)) and not context.search(combined)):
                review.append(dict(reason="Ambiguous substance match", kind=kind, url=anchor(outline,ident), text=text))
            else:
                add(kind,unit)

    for row in old:
        key = normalize(row["text"])
        if not key:
            continue
        same_doc = row["url"].split("?")[0].removesuffix("/edit") == outline["url"].split("?")[0].removesuffix("/edit")
        heading = row["url"].partition("#heading=")[2] if same_doc else ""
        exact = [(unit,n) for unit,n in pairs if key == n or (len(key) >= 25 and key in n)]
        local = [(u,n) for u,n in exact if heading and u[0] == heading]
        candidates = local or exact
        if len(candidates) == 1:
            unit, text = candidates[0]
            if row["kind"] in ("must","personal"):
                # Use the new source wording for whole-paragraph matches. Keep a curated
                # sub-selection only when the original wording still occurs verbatim.
                if key == text:
                    add(row["kind"], unit)
                    continue
                if row["text"] in unit[2]:
                    add(row["kind"],unit,row["text"])
                    continue
            else:
                # Keep manually selected context if it still exists verbatim.
                if key == text or row["text"] in unit[2]:
                    add(row["kind"],unit,None if key == text else row["text"])
                    continue
        review.append(dict(reason="Legacy excerpt has no unique reliable match", original=row))
    return entries, review

