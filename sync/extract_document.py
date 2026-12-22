"""Convert a single Docs tab to an outline with native source order."""
from collections import Counter
import copy
import re
from urllib.parse import quote

from model import anchor, legacy, link_ok


def get_tab(doc, ident):
    tabs = list(doc.get("tabs", []))
    while tabs:
        tab = tabs.pop(0)
        if tab["tabProperties"]["tabId"] == ident:
            return tab["documentTab"]
        tabs.extend(tab.get("childTabs", []))
    raise ValueError(f"Registered tab {ident} was not found.")


def roman(n):
    if not 0 < n < 4000:
        return str(n)
    result = ""
    for value, symbol in ((1000,"M"),(900,"CM"),(500,"D"),(400,"CD"),(100,"C"),(90,"XC"),
                          (50,"L"),(40,"XL"),(10,"X"),(9,"IX"),(5,"V"),(4,"IV"),(1,"I")):
        count, n = divmod(n, value)
        result += symbol * count
    return result


def alphabetic(n):
    result = ""
    while n > 0:
        n, digit = divmod(n-1, 26)
        result = chr(65+digit) + result
    return result


class Extractor:
    def __init__(self, doc, source, fetch_image):
        self.tab = get_tab(doc, source["tab"])
        self.outline = {k: source[k] for k in ("key", "system", "url", "tab")}
        self.outline.update(title=doc["title"], blocks=[])
        self.fetch_image = fetch_image
        self.figures = {}
        self.warnings = []
        self.heading = None
        self.counts = Counter()

    def warn(self, message, blocking=False):
        item = dict(message=message, heading=self.heading, blocking=blocking)
        if item not in self.warnings:
            self.warnings.append(item)

    def image(self, ident, objects):
        if ident in self.figures:
            return self.figures[ident]
        props = objects.get(ident, {})
        obj = (props.get("inlineObjectProperties") or props.get("positionedObjectProperties") or {}).get("embeddedObject", {})
        uri = obj.get("imageProperties", {}).get("contentUri")
        if not uri:
            self.warn("Embedded object has no downloadable image representation.", True)
            return {"text": "[Embedded object in source]", "link": anchor(self.outline, self.heading)}
        alt = obj.get("description") or obj.get("title") or ""
        name = self.fetch_image(ident, uri)
        if not legacy.FIGURE.fullmatch(name):
            raise ValueError("Downloaded figure has an invalid filename.")
        props = obj.get("imageProperties", {})
        if any(props.get(k) for k in ("cropProperties", "angle", "transparency", "contrast", "brightness", "recolor")):
            self.warn("The figure's source crop or effects may differ from the original image.")
        self.figures[ident] = {"image": name, "alt": alt}
        return self.figures[ident]

    def text(self, value, style):
        run = {"text": value}
        for key in ("bold", "italic", "underline"):
            if style.get(key):
                run[key] = True
        shift = style.get("baselineOffset")
        if shift in ("SUPERSCRIPT", "SUBSCRIPT"):
            run["shift"] = shift
        color = style.get("backgroundColor", {}).get("color", {}).get("rgbColor")
        if color is not None:
            run["highlight"] = "".join(f"{round(255 * color.get(c, 0)):02x}" for c in ("red", "green", "blue"))
        link = style.get("link", {})
        url = link.get("url")
        for kind in ("heading", "bookmark"):
            target = link.get(kind, {})
            if target.get(f"{kind}Id"):
                url = anchor(self.outline, tab=quote(target.get("tabId", self.outline["tab"]), safe=""))
                url += f"#{kind}=" + quote(target[f"{kind}Id"], safe="")
        if url and link_ok(url):
            run["link"] = url
        elif link:
            self.warn("A hyperlink uses an unsupported target or scheme.")
        return run

    def marker(self, bullet):
        ident = bullet["listId"]
        depth = bullet.get("nestingLevel", 0)
        levels = self.tab.get("lists", {}).get(ident, {}).get("listProperties", {}).get("nestingLevels", [])
        level = levels[depth] if depth < len(levels) else {}
        self.counts[ident, depth] += 1
        for index in range(depth + 1, 9):
            self.counts.pop((ident,index), None)
        pattern = level.get("glyphFormat")
        if pattern:
            for index, rules in enumerate(levels):
                n = rules.get("startNumber") or 1
                n += max(0, self.counts[ident,index]-1)
                style = rules.get("glyphType")
                number = roman(n) if style in ("UPPER_ROMAN","ROMAN") else alphabetic(n) if style in ("UPPER_ALPHA","ALPHA") else f"{n:02}" if style == "ZERO_DECIMAL" else str(n)
                if style in ("ROMAN","ALPHA"):
                    number = number.lower()
                pattern = pattern.replace(f"%{index}", number)
        return dict(id=ident, depth=depth, marker=pattern or level.get("glyphSymbol") or "•")

    def paragraph(self, paragraph):
        runs = []
        for element in paragraph.get("elements", []):
            if "textRun" in element:
                text = element["textRun"]
                runs.append(self.text(text.get("content", ""), text.get("textStyle", {})))
            elif "inlineObjectElement" in element:
                runs.append(self.image(element["inlineObjectElement"]["inlineObjectId"], self.tab.get("inlineObjects", {})))
            elif "equation" in element:
                self.warn("Equation displayed as a link to its source.")
                runs.append({"equation": True})
            elif "footnoteReference" in element:
                ref = element["footnoteReference"]
                note = self.tab.get("footnotes", {}).get(ref["footnoteId"], {}).get("content", [])
                text = "".join(e.get("textRun", {}).get("content","") for u in note
                               for e in u.get("paragraph", {}).get("elements", []))
                self.warn("Footnote position is represented inline. Review any rich footnote content.")
                runs.append({"text": f"[{ref.get('footnoteNumber', 'note')}: {text.strip()}]",
                             "link": anchor(self.outline, self.heading)})
            elif "person" in element or "richLink" in element:
                chip = element.get("person", element.get("richLink", {}))
                props = chip.get("personProperties") or chip.get("richLinkProperties") or {}
                runs.append(self.text(props.get("title") or props.get("name") or "[Source chip]", {"link":{"url":props.get("uri")}} if props.get("uri") else {}))
            elif "pageBreak" in element or "columnBreak" in element:
                runs.append({"text":"\n"})
            elif "horizontalRule" in element:
                runs.append({"text":"―"})
            else:
                self.warn(f"Unsupported paragraph element ({', '.join(sorted(set(element)-{'startIndex','endIndex'}))}).", True)
                runs.append({"text":"[Element in source]","link":anchor(self.outline,self.heading)})
        if runs and "text" in runs[-1]:
            runs[-1]["text"] = runs[-1]["text"].removesuffix("\n")
        for ident in paragraph.get("positionedObjectIds", []):
            self.warn("Floating image is displayed at its anchor paragraph.")
            runs.append(self.image(ident, self.tab.get("positionedObjects", {})))
        result = {"type":"paragraph", "runs":runs or [{"text":""}]}
        if "bullet" in paragraph.get("paragraphStyle", {}):
            result["list"] = self.marker(paragraph["paragraphStyle"]["bullet"])
        return result

    def table(self, table):
        width = table["columns"]
        cells, rows, occupied = [], [], set()
        for y,row in enumerate(table["tableRows"]):
            row_cells, words = [], [""] * width
            x = 0
            for entry in row["tableCells"]:
                while (y,x) in occupied:
                    x += 1
                style = entry.get("tableCellStyle", {})
                rs, cs = style.get("rowSpan", 1), style.get("columnSpan", 1)
                blocks = list(self.structural(entry.get("content", [])))
                row_cells.append(dict(rowSpan=rs,colSpan=cs,blocks=blocks))
                if x >= width:
                    raise ValueError("Docs returned a table cell outside its grid.")
                words[x] = "\n".join(plain(b) for b in blocks)
                occupied.update((i,j) for i in range(y,y+rs) for j in range(x,x+cs))
                x += cs
            cells.append(row_cells)
            rows.append(words)
        return {"type":"table", "rows":rows, "cells":cells}

    def structural(self, entries):
        for entry in entries:
            if "paragraph" in entry:
                yield self.paragraph(entry["paragraph"])
            elif "table" in entry:
                yield self.table(entry["table"])
            elif "sectionBreak" in entry:
                continue
            elif "tableOfContents" in entry:
                self.warn("Generated table of contents is represented by the searchable outline.")
            else:
                self.warn("An unsupported structural element needs review.", True)
                yield {"type":"paragraph","runs":[{"text":"[Element in source]","link":anchor(self.outline,self.heading)}]}

    def extract(self):
        stack = [(0, self.outline["blocks"])]
        if self.tab.get("headers") or self.tab.get("footers"):
            self.warn("Headers and footers are available in the source document.")
        for entry in self.tab["body"]["content"]:
            p = entry.get("paragraph", {})
            style = p.get("paragraphStyle", {})
            level = re.fullmatch(r"HEADING_([1-6])", style.get("namedStyleType", ""))
            ident = style.get("headingId")
            if level and ident:
                number = int(level[1])
                while stack[-1][0] >= number:
                    stack.pop()
                self.heading = ident
                title = "".join(e.get("textRun", {}).get("content", "") for e in p.get("elements", [])).strip()
                if title:
                    node = dict(type="section", title=title, id=ident, level=number, blocks=[])
                    stack[-1][1].append(node)
                    stack.append((number, node["blocks"]))
                    rendered = self.paragraph(p)
                    unusual = [r for r in rendered["runs"] if "text" not in r or "link" in r]
                    if unusual:
                        node["blocks"].append({"type":"paragraph","runs":unusual})
                    continue
            if level:
                elements = p.get("elements", [])
                blank = (not p.get("positionedObjectIds") and not style.get("bullet")
                         and all("textRun" in e and not e["textRun"].get("content", "").strip()
                                 and not e["textRun"].get("textStyle", {}).get("link")
                                 for e in elements))
                if not blank:
                    self.warn("A heading has no usable title or native ID and is displayed as body text.", True)
            stack[-1][1].extend(self.structural([entry]))
        return self.outline, self.warnings


def plain(block):
    if block["type"] == "table":
        return "\n".join(" | ".join(row) for row in block["rows"])
    return "".join(r.get("text", r.get("alt", "")) for r in block.get("runs", []))

