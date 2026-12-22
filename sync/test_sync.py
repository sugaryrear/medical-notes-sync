"""Exercise synchronization on an isolated Windows study index."""
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from extract_document import Extractor
from google_client import ExpiredImage, GoogleError
from model import bundle, read, write
from publish_system import identifier
from sync_systems import Sync

INDEX = Path("C:/xampp/genesonafork-private/study-index")


def paragraph(text, heading=None, level=1, style=None):
    p = {"elements":[{"textRun":{"content":text+"\n","textStyle":style or {}}}]}
    if heading:
        p["paragraphStyle"] = {"headingId":heading, "namedStyleType":f"HEADING_{level}"}
    return {"paragraph":p}


class Source:
    version = "2"
    expire = True
    ident = "fake_document"
    title = "Test System"

    def metadata(self, key):
        if key != self.ident:
            raise GoogleError("Invalid document ID.")
        return dict(id=key, version=self.version, name=self.title)

    def document(self, key):
        cell = dict(tableCellStyle={"columnSpan":2},content=[paragraph("Merged cell")])
        table = {"table":{"columns":2,"tableRows":[{"tableCells":[cell]}]}}
        img = {"inlineObjectElement":{"inlineObjectId":"kix.test"}}
        p = {"paragraph":{"elements":[img,img]}}
        tab = dict(body={"content":[paragraph("Chapter","h.a"),paragraph("Renamed topic","h.b",2),
            paragraph("Personal Notes: Original note"),paragraph("Alcohol intake and liver effects."),
            paragraph("A bookmark link",style={"link":{"bookmark":{"bookmarkId":"id.fake","tabId":"t.0"}}}),
            p, table, paragraph("New chapter","h.c"),paragraph("New level three","h.add",3),
            paragraph("Moved topic","h.move",4),paragraph("","h.blank")]},
            inlineObjects={"kix.test":{"inlineObjectProperties":{"embeddedObject":{"imageProperties":{"contentUri":"https://lh3.googleusercontent.com/fake"}}}}})
        return dict(documentId=key, title=self.title, tabs=[dict(tabProperties={"tabId":"t.0"},documentTab=tab)])

    def image(self, url):
        if self.expire:
            self.expire = False
            raise ExpiredImage("Expired test fixture.")
        image = BytesIO()
        Image.new("RGB",(2,2),"red").save(image,"PNG")
        return image.getvalue()


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.index = Path(self.temp.name)
        self.source = Source()
        self.sync = Sync(self.index,self.index/"sync",self.source)
        self.original = dict(key="test-system",system="Test System",title="Test System",
                            url="https://docs.google.com/document/d/fake_document",tab="t.0",blocks=[
                                dict(type="section",title="Chapter",id="h.a",blocks=[
                                    dict(type="section",title="Original title",id="h.b",blocks=[]),
                                    dict(type="section",title="Moved topic",id="h.move",blocks=[]),
                                    dict(type="section",title="Removed topic",id="h.remove",blocks=[])])])
        self.outline_file = self.index/"outlines"/"test-system.json"
        write(self.outline_file,self.original)
        write(self.index/"outlines"/"other.json",{**self.original,"key":"other","system":"Other",
                                                  "url":"https://docs.google.com/document/d/other"})
        write(self.index/"systems-explorer.json",[])
        self.sources = self.sync.register()

    def preview(self):
        ident = self.sync.stage("test-system",self.sources)
        return ident,self.sync.root/"staging"/"test-system"/ident

    def test_extract_preview_and_publish_rollback(self):
        with self.sync.store.lock():
            ident, path = self.preview()
            diff = read(path/"changes.json")
            changes = {e["id"]:e["changes"] for e in diff["headings"]}
            self.assertIn("Renamed",changes["h.b"])
            self.assertIn("Moved",changes["h.move"])
            self.assertIn("Deleted",changes["h.remove"])
            self.assertIn("Added",changes["h.add"])
            self.assertEqual(diff["after"]["figures"],2)
            self.assertEqual(diff["after"]["images"],1)
            self.assertEqual(diff["after"]["tables"],1)
            self.assertEqual(diff["kindsAfter"],{"alcohol":1,"personal":1})
            self.assertIn("#bookmark=id.fake",(path/"outline.json").read_text("utf8"))
            self.sync.update("test-system",ident,self.sources,confirm=lambda _: "")
            self.assertEqual(self.sync.store.manifest(),{})
            self.sync.update("test-system",ident,self.sources,confirm=lambda _: "test-system")
            self.assertEqual(len(self.sync.store.manifest()),1)
            self.assertEqual(read(self.outline_file),self.original)
            ident2,path2 = self.preview()
            meta2 = read(path2/"preview.json")
            self.assertEqual(meta2["base"],meta2["target"]["fingerprint"])
            self.sync.rollback("test-system",confirm=lambda _: "test-system")
            self.assertEqual(self.sync.store.snapshot("test-system")[0],self.original)
            self.assertEqual(self.sync.store.snapshot("other")[0]["key"],"other")
            self.assertEqual(len(self.sync.history("test-system",False)),2)

    def new_preview(self, tab=""):
        self.source.ident = "new_document"
        self.source.title = "Anatomy"
        url = f"https://docs.google.com/document/d/{self.source.ident}/edit{tab}"
        return self.sync.stage_new(url, "Anatomy", self.sync.register())

    def test_new_document_install_update_and_rollback(self):
        with self.sync.store.lock():
            for number in range(18):
                key = f"existing-{number}"
                write(self.index/"outlines"/f"{key}.json", {**self.original, "key":key,
                      "system":f"Existing {number}", "url":f"https://docs.google.com/document/d/{key}"})
            key, ident = self.new_preview("?tab=t.0#heading=h.b")
            folder = self.sync.root/"staging"/key/ident
            self.assertIn("t.0", (folder/"preview.html").read_text("utf8"))
            self.assertNotIn(key, self.sync.register())
            self.sync.install_new(key, ident, self.sync.register(), confirm=lambda _: "")
            self.assertEqual(self.sync.store.manifest(), {})
            self.sync.install_new(key, ident, self.sync.register(), confirm=lambda _: key)
            first = self.sync.store.manifest()[key]
            sources = self.sync.register()
            self.assertEqual(len(sources), 21)
            self.assertFalse((self.index/"outlines"/f"{key}.json").exists())
            self.assertEqual(sources[key]["excerptCounts"], {"personal":1,"alcohol":1})
            self.assertEqual(sources[key]["tab"], "t.0")
            version = self.sync.store.version(key,first)
            self.assertEqual(len(read(version/"substances"/"alcohol.json")),1)
            self.assertEqual(self.sync.status({key:sources[key]}),([],[]))
            self.source.version = "3"
            original_document = self.source.document

            def updated_document(doc_id):
                doc = original_document(doc_id)
                doc["tabs"][0]["documentTab"]["body"]["content"].append(
                    paragraph("New material", "h.new"))
                return doc

            with patch.object(self.source,"document",side_effect=updated_document):
                update_id = self.sync.stage(key,sources)
            self.sync.update(key,update_id,sources,confirm=lambda _: key)
            self.sync.rollback(key,confirm=lambda _: key)
            self.assertEqual(self.sync.store.manifest()[key],first)
            self.sync.rollback(key,confirm=lambda _: key)
            self.assertNotIn(key,self.sync.register())
            self.sync.store.verify(key,first)
            self.assertEqual(read(self.outline_file),self.original)

    def test_registration_duplicate_collision_and_default_tab(self):
        self.source.ident = "unique_document"
        url = "https://docs.google.com/document/d/unique_document/edit"
        with self.assertRaisesRegex(ValueError,"Already registered"):
            self.sync.stage_new(url," TEST   system ",self.sources)
        with self.assertRaisesRegex(ValueError,"Already registered"):
            self.sync.stage_new(self.original["url"],"Anatomy",self.sources)
        with self.assertRaisesRegex(ValueError,"Requested tab"):
            self.sync.stage_new(url+"?tab=t.invalid","Anatomy",self.sources)
        key, ident = self.sync.stage_new(url,"Test-System",self.sources)
        self.assertEqual(key,"test-system-2")
        folder = self.sync.root/"staging"/key/ident
        self.assertEqual(read(folder/"outline.json")["tab"],"t.0")
        write(self.index/"outlines"/"duplicate.json",{**self.original,"key":"duplicate",
              "system":"Duplicate","url":url})
        with self.assertRaisesRegex(ValueError,"Already registered"):
            self.sync.install_new(key,ident,self.sync.register(),confirm=lambda _:key)

    def test_registration_stale_and_invalid_bundle(self):
        key, ident = self.new_preview()
        folder = self.sync.root/"staging"/key/ident
        self.source.version = "3"
        with self.assertRaisesRegex(ValueError,"has changed"):
            self.sync.install_new(key,ident,self.sources,confirm=lambda _:key)
        (folder/"images"/"kix.test.png").unlink()
        with self.assertRaisesRegex(ValueError,"missing"):
            self.sync.install_new(key,ident,self.sources,confirm=lambda _:key)
        self.assertEqual(self.sync.store.manifest(),{})

    def test_interrupted_registration_and_removal_recover(self):
        key, ident = self.new_preview()
        store = self.sync.store
        with store.lock():
            self.sync.install_new(key,ident,self.sources,confirm=lambda _:key)
            version = store.manifest()[key]
            write(store.active,{})
            write(store.journal,dict(transaction=identifier(),system=key,
                                     **{"to":None,"from":version}))
        with store.lock():
            self.assertEqual(store.manifest()[key],version)
            write(store.journal,dict(transaction=identifier(),system=key,
                                     **{"to":version,"from":None}))
        with store.lock():
            self.assertNotIn(key,self.sync.register())
            store.verify(key,version)

    def test_stale_google_revision(self):
        ident,_ = self.preview()
        self.source.version = "3"
        with self.assertRaisesRegex(ValueError,"has changed"):
            self.sync.update("test-system",ident,self.sources,confirm=lambda _: "test-system")

    def test_tampered_asset(self):
        ident,path = self.preview()
        file = path/"images"/"kix.test.png"
        file.write_bytes(file.read_bytes()+b"modified")
        with self.assertRaisesRegex(ValueError,"content changed"):
            self.sync.update("test-system",ident,self.sources,confirm=lambda _: "test-system")

    def test_missing_asset(self):
        _,path = self.preview()
        (path/"images"/"kix.test.png").unlink()
        with self.assertRaisesRegex(ValueError,"missing"):
            bundle(path)

    def test_lock_and_crash_recovery(self):
        with self.sync.store.lock():
            with self.assertRaisesRegex(ValueError,"Another"):
                with self.sync.store.lock():
                    self.fail("Concurrent sync got the lock.")
            ident,_ = self.preview()
            store = self.sync.store
            self.sync.update("test-system",ident,self.sources,confirm=lambda _: "test-system")
            active = store.manifest()["test-system"]
            write(store.journal,dict(transaction=identifier(),system="test-system",
                                     **{"to":active,"from":None}))
        with store.lock():
            self.assertEqual(store.manifest(),{})
            self.assertFalse(store.journal.exists())

    def test_source_identity_and_tab(self):
        with self.assertRaisesRegex(ValueError,"Registered tab"):
            Extractor(self.source.document(self.source.ident),{**self.sources["test-system"],"tab":"wrong"},self.source.image)
        self.assertRaises(GoogleError,self.source.metadata,"other")


if __name__ == "__main__":
    unittest.main()

