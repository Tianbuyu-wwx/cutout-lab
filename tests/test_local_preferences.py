import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import local_preferences as pref


class PrivatePreferences(unittest.TestCase):
    def setUp(self):
        home=TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root=Path(home.name).resolve()
        self.values=dict(batch=dict(model="single_ben2",size=512),
                         mask=dict(base=1,radius=12,hardness=70,strength=90),
                         export=dict(sizes=[256,512],percent=84,categories=True,named=False))

    def test_never_write_on_read_or_failed_preview(self):
        for name,values in self.values.items():
            self.assertFalse(pref.preferences(self.root,name)["enabled"])
            with self.assertRaises(ValueError):
                pref.preferences(self.root,name,"save",revision="new",settings={**values,"filename":"x"})
        self.assertFalse((self.root/"out").exists())

    def test_game_scope_stale_writers_and_individual_clear(self):
        for name,value in self.values.items():
            pref.preferences(self.root,name,"save",revision="new",settings=value)
            with self.assertRaises(RuntimeError):
                pref.preferences(self.root,name,"clear",revision="new")
        with patch.object(pref.game_spaces,"TAG","another"):
            with self.assertRaises(ValueError):
                pref.preferences(self.root,"mask")
        current=pref.preferences(self.root,"mask")
        off=pref.preferences(self.root,"mask","disable",revision=current["revision"])
        self.assertFalse(off["enabled"])
        self.assertTrue(off["history"])
        cleared=pref.preferences(self.root,"mask","clear",revision=off["revision"])
        self.assertFalse(cleared["history"])
        self.assertTrue(pref.preferences(self.root,"export")["enabled"])
        self.assertFalse((self.root/"out/_preferences/mask.json").exists())

    def test_history_limit_rollback_and_file_validation(self):
        rev="new"
        for r in range(1,11):
            item=pref.preferences(self.root,"mask","save",revision=rev,settings=dict(self.values["mask"],radius=r))
            rev=item["revision"]
        self.assertEqual(len(item["history"]),8)
        reverted=pref.preferences(self.root,"mask","rollback",revision=rev)
        self.assertEqual(reverted["history"][-1]["radius"],9)
        f=self.root/"out/_preferences/mask.json"
        bad=json.loads(f.read_bytes())
        bad["history"][-1]["radius"]=True
        f.write_text(json.dumps(bad),encoding="utf8")
        with self.assertRaises(ValueError):
            pref.preferences(self.root,"mask")
        for invalid in ["../bad",None,{},123]:
            with self.assertRaises(ValueError):
                pref.preferences(self.root,invalid)

    def test_opt_in_three_matching_uses_out_of_five_never_apply_or_retain_when_off(self):
        model=self.values["batch"]
        def observe(value):
            return pref.preferences(self.root,"batch","observe",settings=value)
        self.assertFalse(observe(model)["recent"])
        self.assertFalse((self.root/"out").exists())
        pref.preferences(self.root,"batch","learn",revision="new")
        for size in (256,512,1024,512):
            self.assertIsNone(pref.suggestion(observe(dict(model,size=size))))
        record=observe(model)
        self.assertEqual(pref.suggestion(record),model)
        self.assertFalse(record["history"])
        saved=pref.preferences(self.root,"batch","save",settings=model,revision=record["revision"])
        self.assertIsNone(pref.suggestion(saved))
        pref.preferences(self.root,"batch","disable",revision=saved["revision"])
        stopped=observe(model)
        self.assertFalse(stopped["learning"])
        self.assertFalse(stopped["recent"])
        self.assertEqual(stopped["history"],[model])
