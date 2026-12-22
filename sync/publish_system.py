"""Publish and restore complete snapshots with a single atomic manifest switch."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import os
import re
import shutil
import uuid

from model import KINDS, SLUG, VERSION, bundle, content_hash, read, write


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def identifier():
    return uuid.uuid4().hex


class Store:
    def __init__(self, index, sync):
        self.index = index.resolve()
        if self.index.is_relative_to(Path("C:/xampp/htdocs").resolve()):
            raise ValueError("Study data must stay outside the public document root.")
        self.sync = sync.resolve()
        self.active = sync / "active.json"
        self.journal = sync / "pending.json"

    @contextmanager
    def lock(self):
        # Keep the existing importer sentinel for compatibility. The OS lock is
        # released if the sync process dies, so a later sync can reclaim its sentinel.
        import msvcrt
        runtime = self.sync / "sync.lock"
        runtime.parent.mkdir(parents=True, exist_ok=True)
        with runtime.open("a+b") as handle:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ValueError("Another synchronization is running.") from None
            sentinel = self.index / ".outline-import.lock"
            try:
                with sentinel.open("x", encoding="utf8") as stream:
                    stream.write("systems-explorer-sync\n")
            except FileExistsError:
                if sentinel.read_text(encoding="utf8") != "systems-explorer-sync\n":
                    raise ValueError("The existing importer holds its lock. Finish that import first.") from None
            try:
                self.recover()
                yield
            finally:
                sentinel.unlink(missing_ok=True)

    def manifest(self):
        active = read(self.active) if self.active.exists() else {}
        if not isinstance(active, dict) or any(not SLUG.fullmatch(k) or not VERSION.fullmatch(v) for k,v in active.items()):
            raise ValueError("The active version manifest is invalid.")
        return active

    def version(self, key, ident):
        if not SLUG.fullmatch(key) or not VERSION.fullmatch(ident):
            raise ValueError("Invalid system or version ID.")
        return self.sync / "versions" / key / ident

    def snapshot(self, key):
        version = self.manifest().get(key)
        if version:
            folder = self.version(key,version)
            return read(folder/"outline.json"), read(folder/"excerpts.json"), folder/"images", version
        outline = read(self.index/"outlines"/f"{key}.json")
        rows = [row for row in read(self.index/"systems-explorer.json") if row["system"] == outline["system"]]
        return outline, rows, self.index/"outline-images"/key, None

    def event(self, payload):
        write(self.sync/"logs"/f"{payload['transaction']}.json", payload)

    def recover(self):
        if not self.journal.exists():
            return
        event = read(self.journal)
        manifest = self.manifest()
        key = event["system"]
        if manifest.get(key) == event["to"]:
            previous = event["from"]
            if previous:
                self.verify(key, previous)
                manifest[key] = previous
            else:
                manifest.pop(key, None)
            write(self.active, manifest)
        self.event({**event, "status":"interrupted and recovered", "finished":timestamp()})
        self.journal.unlink()

    def verify(self, key, ident):
        folder = self.version(key, ident)
        outline, rows, hashes = bundle(folder)
        meta = read(folder/"version.json")
        if outline["key"] != key or hashes != meta["images"] or content_hash(outline,rows,hashes) != meta["fingerprint"]:
            raise ValueError("Version content failed the integrity check.")
        for kind in KINDS:
            if read(folder/"substances"/f"{kind}.json") != [r for r in rows if r["kind"] == kind]:
                raise ValueError("Version substance extracts failed the integrity check.")
        return meta

    def save(self, key, outline, rows, images, metadata, review):
        ident = identifier()
        folder = self.version(key, ident)
        folder.mkdir(parents=True)
        write(folder/"outline.json",outline)
        write(folder/"excerpts.json",rows)
        write(folder/"review.json",review)
        for kind in KINDS:
            write(folder/"substances"/f"{kind}.json",[r for r in rows if r["kind"] == kind])
        if images.is_dir():
            shutil.copytree(images,folder/"images")
        _, _, hashes = bundle(folder)
        if hashes != metadata["images"] or content_hash(outline, rows, hashes) != metadata["fingerprint"]:
            raise ValueError("Copied files differ from their verified source.")
        write(folder/"version.json",{**metadata,"version":ident,"created":timestamp()})
        self.verify(key,ident)
        return ident

    def switch(self, key, target, action, backup):
        old_manifest = self.manifest()
        next_manifest = dict(old_manifest)
        if target is None:
            next_manifest.pop(key)
        else:
            self.verify(key,target)
            next_manifest[key] = target
        event = dict(transaction=identifier(), system=key, action=action, started=timestamp(),
                     **{"from":old_manifest.get(key),"to":target,"backup":backup})
        write(self.journal,event)
        try:
            write(self.active,next_manifest)
            if self.manifest().get(key) != target:
                raise ValueError("Active version did not change.")
            if target is not None:
                self.verify(key,target)
            self.event({**event,"status":"success","finished":timestamp()})
            self.journal.unlink()
        except BaseException:
            self.recover()
            raise
        return event

    def baseline_substances(self):
        """Archive the original shared dataset once. Active versions carry scoped refreshes."""
        folder = self.sync/"substances"/"legacy"
        rows = read(self.index/"systems-explorer.json")
        for kind in KINDS:
            destination = folder/f"{kind}.json"
            if not destination.exists():
                write(destination,[row for row in rows if row["kind"] == kind])

    def publish(self, key, staged, preview, old):
        outline, rows, _ = bundle(staged)
        previous, excerpts, images, active, hashes = old
        if outline["key"] != key or preview["base"] != content_hash(previous,excerpts,hashes):
            raise ValueError("Installed content changed since preview. Generate a fresh preview.")
        backup = active
        if not backup:
            backup = self.save(key,previous,excerpts,images,dict(
                fingerprint=preview["base"],images=hashes,source=None,legacy=True),[])
        target = self.save(key,outline,rows,staged/"images",preview["target"],read(staged/"review.json"))
        return self.switch(key,target,"update",backup)

