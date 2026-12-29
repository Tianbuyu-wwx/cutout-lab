"""Workspace separation, stale sessions and scoped exchanges. No user folders are modified."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
import zipfile

from flask import Flask
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui import app, library_api, space_api
from config_io import ConfigError
import game_spaces as gs
import dataset
import library
import library_import
import proofdata
import version_store


class Spaces(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = gs.Registry(self.root)
        self.initial = self.store.read()
        self.first = self.store.change(self.initial["revision"], title="海 岸甲")
        self.a = self.first["active"]
        self.home = self.store.resolve(self.first, self.a)

    def test_default_unchanged_and_new_folder_is_independent(self):
        self.assertEqual(self.store.resolve(self.first,gs.DEFAULT),self.root)
        self.assertFalse((self.home/"out").exists())
        self.assertEqual(gs.identity(" Ａbc "),gs.identity("abc"))
        with self.assertRaises(ValueError):
            self.store.change(self.first["revision"],title="海　岸甲")
        with self.assertRaises(RuntimeError):
            self.store.change(self.initial["revision"],target=gs.DEFAULT)
        self.assertEqual(self.store.read(),self.first)
        origin = self.store.change(self.first["revision"],target=gs.DEFAULT)
        self.assertEqual(self.store.change(origin["revision"],target=self.a)["active"],self.a)
        self.assertEqual(self.home,self.store.resolve(self.store.read(), self.a))

    def test_refuse_missing_folder_changed_owner_and_invalid_choice(self):
        for item in ("", ".", "..", "x"*25, "A\\x", "demo/1", "<style>", "\u202e未知", 33):
            with self.assertRaises(ValueError):
                self.store.change(self.first["revision"],title=item)
        for item in ("", "f"*32, "../", {}, 12):
            with self.assertRaises(ValueError):
                self.store.change(self.first["revision"],target=item)
        (self.home/"owner.json").write_text("{}",encoding="utf8")
        with self.assertRaises(ValueError):
            self.store.resolve(self.first,self.a)
        self.assertEqual(self.store.read(),self.first)

    def test_atomic_registry_failure_never_switches_active_directory(self):
        before=self.store.file.read_bytes()
        with patch("os.replace",side_effect=OSError("full")),self.assertRaises(ConfigError):
            self.store.change(self.first["revision"],target=gs.DEFAULT)
        self.assertEqual(self.store.file.read_bytes(),before)
        for invalid in ["null", "bad", '{"names":[]}', '{"active":"default","revision":0,"names":{}}']:
            self.store.file.write_text(invalid,"utf8")
            with self.assertRaises(ValueError):
                self.store.read()

    def test_directory_link_is_refused_when_supported(self):
        link = self.home/"out"
        try:
            link.symlink_to(self.root/"out",target_is_directory=True)
        except OSError:
            with patch.object(Path,"is_symlink",lambda path:path==link),self.assertRaises(ValueError):
                self.store.resolve(self.first,self.a)
        else:
            with self.assertRaises(ValueError):
                self.store.resolve(self.first,self.a)

    def test_session_pin_and_child_fail_closed(self):
        second=self.store.change(self.first["revision"],title="乙")
        other=self.store.resolve(second,second["active"])
        with patch.object(gs,"CODE",self.root),patch.dict(os.environ,{gs.ENV:self.a}):
            self.assertEqual(gs.selection(),(self.home,"海 岸甲"))
            with patch.object(gs,"HOME",self.home):
                self.assertFalse(gs.allowed(other/"out"/"a.png"))
                self.assertFalse(gs.allowed(self.root/"out/wiki_data"))
                self.assertFalse(gs.allowed(self.root,tree=True))
                self.assertTrue(gs.allowed(self.home/"out"/"a.png"))
                self.assertTrue(gs.allowed(self.root.parent/"external"))
            with patch.object(gs,"HOME",self.root):
                self.assertFalse(gs.allowed(self.home/"out"))
                self.assertFalse(gs.allowed(self.root/"out",tree=True))
            os.environ[gs.ENV]="../escape"
            with self.assertRaises(ValueError):
                gs.selection()
            self.assertEqual(gs.boot(),second)
            self.assertEqual(gs.selection(),(other,"乙"))

    def service(self, record):
        service = Flask(__name__)
        win = space_api.Window(self.root)
        win.record = record
        win.restart = Mock()
        win.register(service,lambda view:view)
        service.add_url_rule("/api/example","example",lambda:{"ok":True},methods=["POST"])
        return win, service.test_client()

    def test_stale_window_port_reuse_and_busy_writer(self):
        win,c=self.service(self.first)
        action="/api/spaces/switch"
        headers={"X-Cutout-Window":win.session}
        data=dict(confirmed=True,revision=self.first["revision"],title="乙")
        self.assertEqual(c.post(action,json=data).status_code,409)
        self.assertEqual(c.post(action,json=data|dict(confirmed=False),headers=headers).status_code,400)
        win.writers=1
        self.assertEqual(c.post(action,json=data,headers=headers).status_code,409)
        win.writers=0
        self.assertEqual(c.post(action,json=data,headers=headers).status_code,200)
        win.restart.assert_called_once()
        self.assertTrue(c.post("/api/example",headers=headers).json["stale_window"])
        other,peer=self.service(self.store.read())
        self.assertTrue(peer.post("/api/example",headers=headers).json["stale_window"])
        self.assertTrue(peer.post("/api/example",headers={"X-Cutout-Window":other.session}).json["ok"])
        self.assertEqual(other.writers,0)

    def test_other_process_switch_or_owner_damage_blocks_write(self):
        win,c=self.service(self.first)
        headers={"X-Cutout-Window":win.session}
        other=self.store.change(self.first["revision"],target=gs.DEFAULT)
        self.assertEqual(c.post("/api/example",headers=headers).status_code,409)
        win.record=self.store.change(other["revision"],target=self.a)
        (self.home/"owner.json").write_text("{}","utf8")
        self.assertEqual(c.post("/api/example",headers=headers).status_code,409)

    def test_foreign_bundle_legacy_claim_and_private_confirmation(self):
        def bundle(mark):
            payload=io.BytesIO()
            with zipfile.ZipFile(payload,"w") as z:
                z.writestr("_raw.json",json.dumps(dict(meta=mark,details=[dict(id="k",名称="青鱼")])))
            payload.seek(0)
            return payload
        tag=gs.identity("甲")
        folder=self.home/"out/wiki_data"
        with patch.object(gs,"TAG",tag),patch.multiple(dataset,DATA=folder,HIST=folder/"history"),\
                patch.multiple(proofdata,DATA=folder,CORR=folder/"corrections.json"):
            dataset.save([dict(id="k",名称="原文")],[],import_id="a"*32,backup_first=False)
            proofdata.save_corr({"__review":{"k":"private"}})
            old=dataset.load()
            with self.assertRaises(gs.LegacyTransfer):
                dataset.import_bundle(bundle({}))
            with self.assertRaises(ValueError):
                dataset.import_bundle(bundle(dict(space=gs.identity("乙"))),allow_unmarked=True)
            self.assertEqual(dataset.load(),old)
            self.assertTrue(proofdata.load_corr()["__review"])
            dataset.import_bundle(bundle({}),allow_unmarked=True)
            self.assertEqual(dataset.load()["meta"]["space"],tag)
            self.assertFalse(proofdata.load_corr())
            dataset.import_bundle(bundle(dict(space=tag)))
            self.assertEqual(dataset.load()["details"][0]["名称"],"青鱼")

    def test_same_user_sealed_backup_cannot_replace_other_game(self):
        image=Image.new("RGBA",(96,96))
        ImageDraw.Draw(image).ellipse((12,8,80,88),fill="blue")
        png=io.BytesIO()
        image.save(png,"PNG")
        path=self.root/"transfer.zip"
        store=library.Library(self.home/"out/library/library.sqlite3")
        with patch.object(gs,"TAG",gs.identity("甲")):
            store.apply("new",dict(name="青鱼",png=png.getvalue()),store.snapshot()["revision"])
            store.backup(path)
            self.assertEqual(len(library_import.preview(path)),1)
        for tag in [gs.identity("乙"),""]:
            with patch.object(gs,"TAG",tag):
                with self.assertRaises(ValueError):
                    library_import.preview(path)
                with self.assertRaises(ValueError):
                    store.preview_restore(path)
                self.assertEqual(len(store.references()),1)

    def test_picker_rejects_other_space_and_parent_tree(self):
        with patch.object(gs,"CODE",self.root),patch.object(gs,"HOME",self.home), \
                patch.object(library_api.subprocess,"run") as run:
            for path in (self.root,self.root/"out"/"library.zip",self.root/"wiki截图"/"other.png"):
                run.return_value.stdout=str(path)+"\r\n"
                with self.assertRaises(ValueError):
                    library_api.picker("titles")
            run.return_value.stdout=str(self.home)
            self.assertEqual(library_api.picker("titles"),self.home)

    def test_collaboration_scope_matches_only_same_game_name(self):
        from gui.collaboration_api import identity_scope
        row=dict(名称="同名",编号="1",id="r")
        with patch.object(gs,"TAG",gs.identity("甲")):
            first=identity_scope(row,{})
        with patch.object(gs,"TAG",gs.identity("乙")):
            self.assertNotEqual(first,identity_scope(row,{}))
        with patch.object(gs,"TAG",gs.identity(" 甲 ")):
            self.assertEqual(first,identity_scope(row,{}))
