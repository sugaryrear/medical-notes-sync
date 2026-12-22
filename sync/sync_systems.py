"""Preview, publish and roll back individual Systems Explorer documents."""
import argparse
from collections import Counter
import hashlib
from io import BytesIO
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import parse_qs, urlsplit

from classify_excerpts import classify
from compare_system import compare, html_report
from extract_document import Extractor
from google_client import ExpiredImage, Google
from model import DOC_ID, SLUG, VERSION, bundle, content_hash, digest, file_hash, legacy, read, stats, walk, write
from publish_system import Store, identifier, timestamp

ROOT = Path(__file__).resolve().parent
PILOT = "genitourinary-system"
INDEX = legacy.DEFAULT_INDEX.resolve()


def name_key(name):
    return " ".join(name.casefold().split())


def new_document_url(value):
    value = value.strip()
    legacy.docs_url(value, "Google Docs URL")
    parsed = urlsplit(value)
    ident = parsed.path.split("/")[3]
    tabs = parse_qs(parsed.query, keep_blank_values=True).get("tab", [])
    if len(tabs) > 1 or (tabs and not re.fullmatch(r"[A-Za-z0-9._-]+", tabs[0])):
        raise ValueError("Use a Google Docs URL with one valid tab parameter.")
    return ident, tabs[0] if tabs else None, f"https://docs.google.com/document/d/{ident}/edit"


class Sync:
    def __init__(self, index, root, google=None):
        self.store = Store(index, root)
        self.root = root
        self.google = google
        self.registry = root / "registry.json"
        self.production = index.resolve() == INDEX

    def connect(self, interactive=False):
        if self.google is None:
            self.google = Google(self.root/"credentials", interactive)
        return self.google

    def register(self):
        previous = read(self.registry) if self.registry.exists() else {}
        sources = {}
        seen = set()
        shared_rows = read(self.store.index/"systems-explorer.json")
        active_versions = self.store.manifest()
        keys = {file.stem for file in (self.store.index/"outlines").glob("*.json")} | active_versions.keys()
        for key in sorted(keys):
            active = active_versions.get(key)
            directory = self.store.version(key, active) if active else None
            file = directory/"outline.json" if directory else self.store.index/"outlines"/f"{key}.json"
            outline = read(file)
            if not SLUG.fullmatch(key) or outline["key"] != key:
                raise ValueError(f"Invalid registered outline key {key}.")
            legacy.docs_url(outline["url"], key)
            ident = urlsplit(outline["url"]).path.split("/")[3]
            if not DOC_ID.fullmatch(ident) or ident in seen:
                raise ValueError(f"Duplicate or invalid document ID for {key}.")
            seen.add(ident)
            entry = previous.get(key,{})
            if (ident, outline["tab"]) != (entry.get("documentId"),entry.get("tab")):
                entry = {}
            selected = [r for r in shared_rows if r["system"] == outline["system"]]
            sources[key] = {**entry, **{k:outline[k] for k in ("key","system","url","tab")},
                            "documentId":ident,"installed":stats(outline),
                            "excerptCounts":dict(Counter(r["kind"] for r in selected))}
            if active:
                rows = read(directory/"excerpts.json")
                meta = read(directory/"version.json")
                sources[key].update(excerptCounts=dict(Counter(r["kind"] for r in rows)),
                                    active=active, importedFingerprint=meta["fingerprint"],
                                    lastSuccessfulSync=None, publishedSource=meta.get("source"),
                                    reviewCount=len(read(directory/"review.json")))
            else:
                sources[key].update(active=None,publishedSource=None)
            folder = self.root/"versions"/key
            sources[key]["versions"] = sorted(p.name for p in folder.glob("*") if (p/"version.json").is_file())
        events = self.history(emit=False)
        for key in sources:
            successful = [e for e in events if e["system"] == key and e["status"] == "success"]
            if successful:
                latest_sync = next((e for e in successful if e["action"] in ("update", "install")), None)
                sources[key]["lastSuccessfulSync"] = latest_sync["finished"] if latest_sync else None
        write(self.registry,sources)
        return sources

    def current(self, key):
        outline, excerpts, images, version = self.store.snapshot(key)
        names = {r["image"] for block in walk(outline["blocks"]) for r in block.get("runs", []) if "image" in r}
        return outline, excerpts, images, version, {n:file_hash(images/n) for n in sorted(names)}

    def status(self, sources):
        google = self.connect()
        changes, errors = [], []
        for key, source in sources.items():
            try:
                meta = google.metadata(source["documentId"])
                source["lastObserved"] = meta
                baseline = source.get("publishedSource")
                if source.get("unchangedActive") == source.get("active"):
                    baseline = source.get("unchangedSource") or baseline
                unchanged = baseline and meta["version"] == baseline["version"]
                print(f"{source['system']} — {'unchanged' if unchanged else 'preview needed'}", flush=True)
                if not unchanged:
                    changes.append(key)
            except (OSError, ValueError) as e:
                errors.append(key)
                print(f"{source['system']} — {e}", flush=True)
        write(self.registry,sources)
        return changes, errors

    def check_new_source(self, document_id, name, sources, key=None):
        for existing_key, registered in sources.items():
            if (registered["documentId"] == document_id or name_key(registered["system"]) == name_key(name)
                    or existing_key == key):
                raise ValueError(f"Already registered as {registered['system']} ({existing_key}). Use the existing system.")
        if key and (self.root/"versions"/key).exists():
            raise ValueError(f"Outline key {key} now has version history. Generate a fresh preview.")

    def legacy_rows(self, name):
        return [row for row in read(self.store.index/"systems-explorer.json")
                if name_key(row["system"]) == name_key(name)]

    def stage_new(self, url, name, sources):
        document_id, tab, canonical_url = new_document_url(url)
        name = " ".join(name.split())
        if not name or name_key(name) == "bacteriology":
            raise ValueError("Enter a valid Systems Explorer system name.")
        self.check_new_source(document_id, name, sources)
        ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        base = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:80].rstrip("-") or "system"
        key, number = base, 2
        while (key in sources or (self.root/"versions"/key).exists()
               or (self.store.index/"outline-images"/key).exists()):
            key = f"{base}-{number}"
            number += 1
        source = dict(key=key, system=name, documentId=document_id, tab=tab, url=canonical_url)
        return key, self.stage(key, sources, new_source=source)

    def stage(self, key, sources, new_source=None):
        from PIL import Image
        first_install = new_source is not None
        source = new_source if first_install else sources[key]
        google = self.connect()
        if first_install:
            old_rows = self.legacy_rows(source["system"])
            outline, old_images, active, old_hashes = {"title":"New system","blocks":[]}, None, None, {}
        else:
            outline, old_rows, old_images, active, old_hashes = self.current(key)
        meta = google.metadata(source["documentId"])
        source["lastObserved"] = meta
        ident = identifier()
        folder = self.root/"staging"/key/ident
        images = folder/"images"
        images.mkdir(parents=True)
        cached = {}
        warnings = []
        total = 0

        def figure(object_id, uri):
            nonlocal total
            if object_id in cached:
                return cached[object_id]
            data = google.image(uri)
            with Image.open(BytesIO(data)) as img:
                ext = {"PNG":"png","JPEG":"jpg","GIF":"gif","WEBP":"webp"}.get(img.format)
                size = img.size
                img.verify()
            if not ext:
                raise ValueError("Unsupported image encoding returned by Google.")
            stem = object_id if re.fullmatch(r"kix\.[A-Za-z0-9_-]+", object_id) else "kix."+hashlib.sha256(object_id.encode()).hexdigest()
            name = f"{stem}.{ext}"
            checksum = hashlib.sha256(data).hexdigest()
            if old_hashes.get(name) == checksum:
                import shutil
                shutil.copyfile(old_images/name,images/name)
            else:
                for prior in (f"{stem}.{suffix}" for suffix in ("jpg","png","gif","webp")):
                    if prior not in old_hashes:
                        continue
                    with Image.open(old_images/prior) as original:
                        if any(a < b for a,b in zip(size,original.size)):
                            warnings.append(dict(message=f"{prior} is larger than the Google download {size}. Review the figure before publishing.",
                                                 blocking=True))
                (images/name).write_bytes(data)
            cached[object_id] = name
            total += 1
            if total == 1 or total % 25 == 0:
                print(f"  Retrieved {total} figures",flush=True)
            return name

        print(f"Retrieving {source['system']} from Google Docs",flush=True)
        tab_info = None
        for attempt in range(2):
            doc = google.document(source["documentId"])
            if first_install:
                tabs = list(doc.get("tabs", []))
                if not tabs:
                    raise ValueError("Google Docs returned no readable tabs.")
                if source["tab"] is None:
                    source["tab"] = tabs[0]["tabProperties"]["tabId"]
                while tabs:
                    tab = tabs.pop(0)
                    info = tab["tabProperties"]
                    if info["tabId"] == source["tab"]:
                        tab_info = info
                        break
                    tabs.extend(tab.get("childTabs", []))
                if tab_info is None:
                    raise ValueError(f"Requested tab {source['tab']} was not found. Copy its URL from Google Docs.")
            try:
                updated, extraction_warnings = Extractor(doc,source,figure).extract()
                break
            except ExpiredImage:
                if attempt or google.metadata(source["documentId"])["version"] != meta["version"]:
                    raise
                print("Refreshing temporary Google image URLs",flush=True)
        if google.metadata(source["documentId"])["version"] != meta["version"]:
            raise ValueError("The Google Doc changed during the preview. Run preview again.")
        old_ids = {b["id"] for b in walk(outline["blocks"]) if b["type"] == "section"}
        new_ids = {b["id"] for b in walk(updated["blocks"]) if b["type"] == "section"}
        shared = old_ids & new_ids
        if not first_install and not shared:
            warnings.append(dict(message="No native heading IDs match the installed outline. Verify the authoritative document.", blocking=True))
        canonical_title = lambda title: " ".join(title.casefold().replace("_", " ").split())
        if not first_install and canonical_title(doc["title"]) != canonical_title(outline["title"]):
            warnings.append(dict(message=f"Source title differs from installed title ({outline['title']} → {doc['title']}). Confirm the source identity.",blocking=True))
        rows, review = classify(updated,old_rows,read(ROOT/"rules.json"))
        review = [*warnings,*extraction_warnings,*review]
        write(folder/"outline.json",updated)
        write(folder/"excerpts.json",rows)
        write(folder/"review.json",review)
        try:
            installed, checked, hashes = bundle(folder)
        except (OSError, ValueError) as error:
            review.append(dict(message=f"Validation failed: {error}",blocking=True))
            write(folder/"review.json",review)
            html_report(updated,compare(outline,updated,old_rows,rows,old_hashes,{}),review,folder/"preview.html",not active,tab_info)
            print(f"Validation failed. Review {folder / 'preview.html'}")
            raise
        preview = dict(id=ident,key=key,firstInstall=first_install,base=content_hash(outline,old_rows,old_hashes),
                       target=dict(fingerprint=content_hash(installed,checked,hashes), images=hashes,
                                   source=meta, docsRevision=doc.get("revisionId"),
                                   sourceTitle=doc["title"], matchedHeadingIds=len(shared)),
                       reviewHash=digest(review), created=timestamp())
        diff = compare(outline,updated,old_rows,rows,old_hashes,hashes)
        write(folder/"changes.json",diff)
        html_report(updated,diff,review,folder/"preview.html",not active,tab_info)
        write(folder/"preview.json",preview)
        source.update(verifiedTitle=doc["title"], verifiedTab=source["tab"], matchedHeadingIds=len(shared),
                      lastPreview=ident, reviewCount=len(review), importedFingerprint=preview["base"])
        if preview["target"]["fingerprint"] == preview["base"]:
            source.update(unchangedSource=meta, unchangedActive=active)
        if not first_install:
            write(self.registry,sources)
        print("Validation passed.")
        for metric in ("chapters","headings","figures","images","tables"):
            print(f"  {metric.capitalize():12} {diff['before'][metric]:>5} -> {diff['after'][metric]:>5}")
        print(f"  {len(diff['headings'])} heading/content changes, {len(diff['images'])} image changes, {len(review)} review items.")
        print(f"Preview {ident}\n{folder / 'preview.html'}")
        return ident

    def install_new(self, key, ident, sources, confirm=input):
        if not SLUG.fullmatch(key) or not VERSION.fullmatch(ident):
            raise ValueError("Invalid system key or preview ID.")
        folder = self.root/"staging"/key/ident
        preview, review = read(folder/"preview.json"), read(folder/"review.json")
        outline, rows, hashes = bundle(folder)
        target = preview["target"]
        document_id, _, _ = new_document_url(outline["url"])
        if (not preview.get("firstInstall") or preview["key"] != key or preview["id"] != ident
                or outline["key"] != key or target["source"]["id"] != document_id
                or target["fingerprint"] != content_hash(outline, rows, hashes)
                or target["images"] != hashes or preview["reviewHash"] != digest(review)):
            raise ValueError("Staged registration changed. Generate a fresh preview.")
        if any(item.get("blocking") for item in review):
            raise ValueError("Resolve blocking review items in preview.html before installation.")
        self.check_new_source(document_id, outline["system"], sources, key)
        print(f"Review {folder / 'preview.html'}")
        if confirm(f"Type {key} to install this system: ").strip() != key:
            print("Installation cancelled.")
            return
        self.check_new_source(document_id, outline["system"], self.register(), key)
        if self.connect().metadata(document_id)["version"] != target["source"]["version"]:
            raise ValueError("The Google Doc has changed. Generate a fresh preview.")
        if preview["base"] != content_hash({"title":"New system","blocks":[]}, self.legacy_rows(outline["system"]), {}):
            raise ValueError("Legacy excerpts changed. Generate a fresh preview.")
        version = self.store.save(key, outline, rows, folder/"images", target, review)
        self.store.switch(key, version, "install", None)
        self.register()
        print(f"Installed {outline['system']} as {version}.")

    def history(self, key=None, emit=True):
        events = [read(p) for p in (self.root/"logs").glob("*.json")]
        events = sorted((e for e in events if key is None or e["system"] == key),
                        key=lambda e:e["finished"], reverse=True)
        if emit:
            for e in events:
                print(f"{e['finished']}  {e['system']}  {e['action']}  {e['status']}  {e['to']}")
            if not events:
                print("No publication or rollback history.")
        return events

    def pilot_published(self):
        return any(e["status"] == "success" and e["action"] == "update" for e in self.history(PILOT,False))

    def update(self,key,ident,sources,approve_pilot=False, reviewed=False, confirm=input):
        if not VERSION.fullmatch(ident):
            raise ValueError("Invalid preview ID.")
        if self.production and not self.pilot_published():
            if key != PILOT or not approve_pilot:
                raise ValueError("The first publication requires the reviewed Genitourinary staging preview and --approve-pilot.")
        source = sources[key]
        folder = self.root/"staging"/key/ident
        preview, review = read(folder/"preview.json"), read(folder/"review.json")
        outline, rows, hashes = bundle(folder)
        target = preview["target"]
        if (preview.get("firstInstall") or preview["key"] != key or preview["id"] != ident or target["source"]["id"] != source["documentId"] or
                target["fingerprint"] != content_hash(outline,rows,hashes) or target["images"] != hashes
                or preview["reviewHash"] != digest(review)):
            raise ValueError("Staged preview content changed. Generate a fresh preview.")
        if self.production and not Path("C:/xampp/htdocs/genesonafork/study-versions.php").is_file():
            raise ValueError("Deploy and verify the staged PHP version reader before publishing the pilot.")
        if not target["matchedHeadingIds"]:
            raise ValueError("The source identity could not be confirmed. Verify the document ID.")
        if preview["base"] == target["fingerprint"]:
            print("Document content is unchanged.")
            return
        if any(r.get("blocking") for r in review) and not reviewed:
            raise ValueError("Review the flagged extraction losses in preview.html. Use --accept-review only after accepting those differences.")
        print(f"Review {folder / 'preview.html'}")
        if confirm(f"Type {key} to publish this preview: ").strip() != key:
            print("Publication cancelled.")
            return
        current = self.current(key)
        if self.connect().metadata(source["documentId"])["version"] != target["source"]["version"]:
            raise ValueError("The Google Doc has changed. Generate a fresh preview.")
        event = self.store.publish(key,folder,preview,current)
        self.register()
        print(f"Published {source['system']} as {event['to']}.")

    def rollback(self,key,target=None,confirm=input):
        current = self.store.manifest().get(key)
        history = [e for e in self.history(key,False) if e["status"] == "success" and e["to"] == current]
        if not target:
            if not history:
                raise ValueError("No previous version is available for this system.")
            # An initial registration has no previous installed snapshot.
            target = None if any(event["action"] == "install" for event in history) else history[0]["backup"]
        if target == current:
            raise ValueError("That version is already active.")
        if target:
            self.store.verify(key,target)
        prompt = f"restore {target}" if target else "remove this first installation from Systems Explorer"
        if confirm(f"Type {key} to {prompt}: ").strip() == key:
            self.store.switch(key,target,"rollback",current)
            self.register()
            print(f"Restored {key} to {target}." if target else f"Removed {key} from Systems Explorer. Version history was retained.")
        else:
            print("Rollback cancelled.")


def main():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("--index",type=Path,default=INDEX,help="Private study index or isolated test copy")
    subs = command.add_subparsers(dest="action",required=True)
    for name in ("register","list","auth"):
        subs.add_parser(name)
    subs.add_parser("check").add_argument("--all",action="store_true")
    subs.add_parser("preview").add_argument("system")
    history = subs.add_parser("history")
    history.add_argument("system",nargs="?")
    rollback = subs.add_parser("rollback")
    rollback.add_argument("system")
    rollback.add_argument("--version")
    update = subs.add_parser("update")
    update.add_argument("system",nargs="?")
    update.add_argument("--preview")
    update.add_argument("--all-changed",action="store_true")
    update.add_argument("--approve-pilot",action="store_true")
    update.add_argument("--accept-review",action="store_true")
    stage_new = subs.add_parser("preview-new")
    stage_new.add_argument("--url", required=True)
    stage_new.add_argument("--name", required=True)
    install_new = subs.add_parser("install-new")
    install_new.add_argument("key")
    install_new.add_argument("--preview", required=True)
    args = command.parse_args()
    sync = Sync(args.index,args.index.resolve()/"sync")
    try:
        with sync.store.lock():
            sources = sync.register()
            key = getattr(args,"system",None)
            if key and key not in sources and args.action != "history":
                raise ValueError(f"Unknown system {key}. Use the list command.")
            if args.action == "auth":
                google = sync.connect(interactive=True)
                sample = sources.get(PILOT) or next(iter(sources.values()))
                google.metadata(sample["documentId"])
                print("Google authorization is active and Drive can read the pilot.")
            elif args.action == "register":
                sync.store.baseline_substances()
                print(f"Registered {len(sources)} local outlines. Source access is verified during preview.")
            elif args.action == "list":
                for name, row in sorted(sources.items(),key=lambda pair:pair[1]["system"]):
                    print(f"{name}\t{row['system']}")
            elif args.action == "check":
                _, errors = sync.status(sources)
                return 1 if errors else 0
            elif args.action == "preview":
                sync.stage(key,sources)
            elif args.action == "preview-new":
                new_key, ident = sync.stage_new(args.url, args.name, sources)
                print(f"{new_key}\t{ident}")
            elif args.action == "install-new":
                sync.install_new(args.key, args.preview, sources)
            elif args.action == "update":
                if args.all_changed:
                    changed, errors = sync.status(sources)
                    if sync.production and not sync.pilot_published():
                        raise ValueError("Stage the Genitourinary pilot individually before running batch updates.")
                    for selected in changed:
                        try:
                            ident = sync.stage(selected,sources)
                            sync.update(selected,ident,sources)
                        except (OSError, ValueError) as error:
                            errors.append(selected)
                            print(f"{selected} skipped: {error}",file=sys.stderr)
                    print(f"Checked {len(sources)} systems. {len(changed)} required a preview and {len(errors)} could not complete.")
                    return 1 if errors else 0
                elif key:
                    ident = args.preview or sync.stage(key,sources)
                    sync.update(key,ident,sources,args.approve_pilot and bool(args.preview),args.accept_review)
                else:
                    command.error("update requires a system key or --all-changed")
            elif args.action == "history":
                sync.history(key)
            elif args.action == "rollback":
                sync.rollback(key,args.version)
    except (OSError,ValueError,KeyError,ImportError,EOFError) as error:
        print(f"Systems Explorer sync: {error}",file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.",file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())

