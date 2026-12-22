"""Deterministic heading and block comparison and a private HTML report."""
from collections import Counter
from difflib import SequenceMatcher
from html import escape

from extract_document import plain
from model import anchor, digest, stats


def sections(outline):
    result = {}
    def visit(node, parent=None, path=(), order=0):
        uid = node.get("id", "")
        route = (*path, node["title"])
        body = [b for b in node["blocks"] if b["type"] != "section"]
        result[uid] = dict(title=node["title"], parent=parent, path=route, order=order,
                           level=node.get("level"), body=body, bodyHash=digest(body))
        for index, child in enumerate(b for b in node["blocks"] if b["type"] == "section"):
            visit(child,uid,route,index)
    visit(outline)
    return result


def compare(old, new, old_rows, rows, old_images, images):
    before, after = sections(old), sections(new)
    removed = sorted(before.keys() - after.keys())
    added = sorted(after.keys() - before.keys())
    shared = before.keys() & after.keys()
    changes = []
    for ident in added:
        moves = [x for x in removed if before[x]["body"] and before[x]["bodyHash"] == after[ident]["bodyHash"]]
        changes.append(dict(id=ident, changes=["Added"], new=after[ident], possibleReplacement=moves))
    changes.extend(dict(id=ident,changes=["Deleted"],old=before[ident]) for ident in removed)
    parents = {before[i]["parent"] for i in shared if before[i]["parent"] == after[i]["parent"]}
    reordered = set()
    for parent in parents:
        ids = [i for i in shared if before[i]["parent"] == parent == after[i]["parent"]]
        a,b = [sorted(ids,key=lambda i: data[i]["order"]) for data in (before,after)]
        for op,i,j,k,l in SequenceMatcher(None,a,b,autojunk=False).get_opcodes():
            if op != "equal":
                reordered.update(a[i:j])
                reordered.update(b[k:l])
    def structure(body,kind):
        if kind == "formatting, links or lists":
            return [b for b in body if b["type"] == "paragraph"]
        return [b for b in body if b["type"] == kind]
    for ident in sorted(shared):
        a,b = before[ident],after[ident]
        tags = []
        if a["title"] != b["title"]:
            tags.append("Renamed")
        if a["parent"] != b["parent"]:
            tags.append("Moved")
        if ident in reordered:
            tags.append("Reordered")
        if a["level"] != b["level"] and a["level"] is not None:
            tags.append("Heading level")
        if a["bodyHash"] != b["bodyHash"]:
            if [plain(x) for x in a["body"]] != [plain(x) for x in b["body"]]:
                tags.append("Text or block order")
            for kind, tag in (("table","Tables"),("formatting, links or lists","Paragraphs, styles or links")):
                if structure(a["body"],kind) != structure(b["body"],kind):
                    tags.append(tag)
            if not tags:
                tags.append("Content or placement")
        if tags:
            changes.append(dict(id=ident,changes=tags,old=a,new=b))
    def placement(outline):
        groups = sections(outline)
        locations = {}
        def figures(blocks, position=()):
            for i, block in enumerate(blocks):
                if block["type"] == "paragraph":
                    for j, run in enumerate(block["runs"]):
                        if "image" in run:
                            yield run["image"], (*position,i,j)
                for y,row in enumerate(block.get("cells",[])):
                    for x,cell in enumerate(row):
                        yield from figures(cell["blocks"],(*position,i,y,x))
        for ident, section in groups.items():
            for name, pos in figures(section["body"]):
                locations.setdefault(name,[]).append([ident,list(pos)])
        return locations
    a,b = placement(old),placement(new)
    image_diff = [dict(name=name,old=old_images.get(name),new=images.get(name),
                       oldPlacements=a.get(name,[]),newPlacements=b.get(name,[]))
                  for name in sorted(old_images.keys() | images.keys())
                  if old_images.get(name) != images.get(name) or a.get(name) != b.get(name)]
    old_by_hash, new_by_hash = ({digest(r):r for r in group} for group in (old_rows,rows))
    return dict(before=stats(old),after=stats(new),headings=changes,images=image_diff,
                kindsBefore=dict(Counter(r["kind"] for r in old_rows)),kindsAfter=dict(Counter(r["kind"] for r in rows)),
                removedExcerpts=[old_by_hash[k] for k in sorted(old_by_hash.keys()-new_by_hash.keys())],
                addedExcerpts=[new_by_hash[k] for k in sorted(new_by_hash.keys()-old_by_hash.keys())])


def html_report(outline, diff, review, path, first, tab_info=None):
    esc = lambda s: escape(str(s), quote=True)
    parts = ["<!doctype html><html lang='en'><meta charset='utf-8'><title>Systems Explorer preview</title>",
             "<style>body{font:16px system-ui;max-width:1000px;margin:2em auto;padding:0 1em}pre{white-space:pre-wrap;background:#eee;padding:1em}details{margin:.6em 0}td,th{padding:.3em .8em;text-align:left}</style>",
             f"<h1>{esc(outline['system'])}</h1><p>Private staging preview. Publication requires confirmation.</p>"]
    if tab_info is not None:
        parts.append(f"<p>First installation · <a href='{esc(anchor(outline))}'>Open Google Docs tab</a> "
                     f"{esc(tab_info.get('title', ''))} ({esc(tab_info['tabId'])})</p>")
    elif first:
        parts.append("<p>First Google API comparison. Differences can include extraction and formatting differences as well as source edits.</p>")
    parts.append("<table><tr><th>Metric<th>Installed<th>Proposed")
    for label, old in diff["before"].items():
        parts.append(f"<tr><td>{esc(label)}<td>{old}<td>{diff['after'][label]}")
    parts.append("</table><h2>Headings and content</h2>")
    for change in diff["headings"]:
        section = change.get("new") or change["old"]
        parts.append(f"<details><summary>{esc(', '.join(change['changes']))} · {esc(' / '.join(section['path']))}</summary>")
        ident = change["id"]
        if ident and "new" in change:
            parts.append(f"<a href='{esc(anchor(outline,ident))}'>Open Google Docs heading</a>")
        if change.get("possibleReplacement"):
            parts.append(f"<p>Possible replacement of {esc(', '.join(change['possibleReplacement']))}</p>")
        for field in ("old","new"):
            if field in change:
                data = change[field]
                parts.append(f"<h3>{field.title()} · {esc(' / '.join(data['path']))}</h3><pre>")
                parts.append(esc("\n\n".join(plain(block) for block in data["body"])))
                # Expose format, link, list and table details separately from readable text.
                parts.append("</pre><details><summary>Structure and formatting</summary><pre>")
                import json
                parts.append(esc(json.dumps(data["body"],ensure_ascii=False,indent=2)))
                parts.append("</pre></details>")
        parts.append("</details>")
    for title, items in (("Images",diff["images"]),("Added excerpts",diff["addedExcerpts"]),
                         ("Removed excerpts",diff["removedExcerpts"]),("Review items",review)):
        parts.append(f"<h2>{title} ({len(items)})</h2>")
        for item in items:
            parts.append(f"<pre>{esc(item)}</pre>")
    path.write_text("\n".join(parts)+"</html>",encoding="utf8")

