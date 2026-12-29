"""CPU/GPU scheduling tests with a fake GPU, plus real files and journal writes."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline as pp
import cutout
import ocr_desc
import dataset


class PageSchedule(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(fast_ocr=True, cpu=False, mode="auto", model="single_ben2",
                                    no_prefetch=False, defer_pages=False, reuse_subject=False)
        self.engine = cutout.Models()
        self.adapter = SimpleNamespace(index=1, name="test GPU", free_mib=6144, dedicated_mib=12288,
                                       shared_mib=20, device_free_mib=6144, process_free_mib=6144)
        self.plan = cutout.InferencePlan(("ben2",), self.adapter, 1)
        self.engine.devices["ben2"] = 1
        self.item = ("D", 0, (Image.new("RGB", (64,64)), 1, []), None)
        self.enterContext(patch.object(self.engine, "_current_budget", return_value=self.adapter))
        self.enterContext(patch("os.cpu_count", return_value=16))
        self.enterContext(patch.object(pp, "ocr_memory_mode", return_value="active"))

    def test_fast_cpu_only_for_opted_in_cpu_ben2_with_headroom(self):
        cpu = cutout.InferencePlan()
        model = "single_ben2"
        for opt, key, plan, cores, ram, expected in (
                (False, model, cpu, 32, 32768, 4), (True, model, cpu, 16, 8192, 8),
                (True, model, cpu, 15, 8192, 4), (True, model, cpu, 16, 8191, 4),
                (True, model, cpu, None, 16384, 4), (True, model, cpu, 16, None, 2),
                (True, model, cpu, 16, 4095, 2), (True, model, cpu, 16, 4096, 4),
                (True, model, None, 32, 8192, 4), (True, model, self.plan, 32, 8192, 4),
                (True, model, cutout.InferencePlan(rotate_gpu=True), 16, 8192, 4),
                (True, "single_lite", cpu, 32, 16384, 4), (True, "fuse_union", cpu, 32, 16384, 4),
                (True, cutout.ASSISTED_MODE, cpu, 32, 16384, 2)):
            with self.subTest(opt=opt, key=key, plan=plan, cores=cores, ram=ram):
                self.assertEqual(pp.cutout_threads(opt, key, plan, cores, ram), expected)

    def eligible(self, ram=6144):
        return pp.can_share_page(self.args, self.plan, self.engine, self.item, ram)

    def test_prefetch_status_uses_planning_snapshot_not_a_later_low(self):
        adapter = cutout.Adapter(0,"sample",16384,15000,0,0,device_free_mib=14999)
        for ram, cores, status in ((None,16,"unknown"),(8191,16,"ram"),(8192,7,"cores"),(8192,8,"ready")):
            plan = cutout.plan_inference(("ben2",), [adapter], ram=ram, cores=cores)
            self.assertEqual(pp.prefetch_status(plan, False, 9000), status)
            self.assertEqual(pp.prefetch_status(plan, True, 9000), "disabled")
            self.assertEqual(bool(plan.prefetch), status == "ready")
        self.assertEqual(pp.prefetch_status(plan, False, 4095), "ram")
        self.assertEqual(pp.prefetch_status(plan, False, None), "unknown")
        self.assertEqual(pp.prefetch_status(None, False, 16384), "cpu")
        with patch("cutout.available_ram_mib", side_effect=AssertionError("snapshot already sampled")):
            self.assertFalse(self.engine.can_prefetch(ram_mib=0))
            self.assertFalse(self.engine.can_prefetch(ram_mib=8191))
            self.assertTrue(self.engine.can_prefetch(ram_mib=8192))

    def test_plan_must_use_a_warm_healthy_gpu(self):
        self.assertTrue(self.eligible())
        for device in (None,-1,0):
            with patch.dict(self.engine.devices, ben2=device):
                self.assertFalse(self.eligible())
        self.engine._current_budget.return_value = None
        self.assertFalse(self.eligible())
        self.engine._current_budget.return_value = self.adapter
        for field, value in (("free_mib", 128), ("shared_mib", 1024)):
            with patch.object(self.adapter, field, value):
                self.assertFalse(self.eligible())
        for field, value in (("cpu",True),("gpu_error","fallback"),("gpu_disabled",{"ben2"})):
            with patch.object(self.engine, field, value):
                self.assertFalse(self.eligible())
        self.plan = cutout.InferencePlan()
        self.assertFalse(self.eligible())

    def test_excludes_low_memory_other_modes_and_invalid_inputs(self):
        for field, value in (("fast_ocr",False),("cpu",True),("mode","manual"),("model","single_u2"),
                             ("model","fuse_union"),("no_prefetch",True),("defer_pages",True),
                             ("reuse_subject",True)):
            with self.subTest(field=field), patch.object(self.args,field,value):
                self.assertFalse(self.eligible())
        for ram in (None,0,6143):
            self.assertFalse(self.eligible(ram))
        for n in (7,None):
            with patch("os.cpu_count",return_value=n):
                self.assertFalse(self.eligible())
        with patch.object(pp,"ocr_memory_mode",return_value="fallback"):
            self.assertFalse(self.eligible())
        for key in ("A","S","B"):
            with patch.object(self,"item",(key,*self.item[1:])):
                self.assertFalse(self.eligible())
        self.item = ("D",0,None,"bad")
        self.assertFalse(self.eligible())
        self.item = ("D",0,(SimpleNamespace(width=3841,height=2160),1,[]),None)
        self.assertFalse(self.eligible())

    def test_overlap_counts_intersections_not_idle_gaps_or_spans(self):
        t = pp.BatchTimes()
        self.assertEqual(t.scheduling()["overlap_ms"],0)
        self.assertIsNone(t.scheduling()["min_ram_mib"])
        t.spans = {"ocr":[(0,3),(5,7),(7,8)], "cutout":[(1,2),(2,5),(6,7.5),(8,12)]}
        for free in (None,9000,6144,8300):
            t.sample_ram(free)
        self.assertEqual(t.scheduling(), dict(prefetched=0,same_page=0,min_ram_mib=6144,overlap_ms=3500))

    def test_mixed_resource_gates_keep_order_and_release_readers_on_close(self):
        owner = threading.current_thread()
        readers = []
        calls = []
        def ahead(path, layout):
            readers.append(threading.current_thread())
            calls.append((path, "ahead"))
            return path
        def inline(path, layout):
            self.assertIs(threading.current_thread(),owner)
            calls.append((path, "inline"))
            return path
        gen = pp.prepared_images(range(5),"museum",1,Mock(side_effect=[True,False,True,False]),
                                 prepare=ahead,inline=inline)
        self.assertEqual(list(gen),[(i,i) for i in range(5)])
        self.assertEqual(calls,[(0,"inline"),(1,"ahead"),(2,"inline"),(3,"ahead"),(4,"inline")])
        gen = pp.prepared_images(range(3),"museum",1,lambda:True,prepare=ahead,inline=inline)
        self.assertEqual(next(gen),(0,0))
        gen.close()
        self.assertTrue(all(r is not owner and not r.is_alive() for r in readers))

    def test_same_page_joins_on_failure_and_never_swaps_evidence(self):
        gate = threading.Barrier(2, timeout=5)
        readers = []
        def read(path, decoded):
            readers.append(threading.current_thread())
            self.assertIs(decoded,self.item)
            gate.wait()
            return decoded
        def infer(img,key):
            self.assertIs(img,self.item[2][0])
            self.assertEqual(key,"D")
            gate.wait()
            raise MemoryError("out of room")
        item, problem = pp.read_with_icon("a",self.item,read,infer)
        self.assertIs(item,self.item)
        self.assertIsInstance(problem,MemoryError)
        self.assertFalse(readers[0].is_alive())
        with self.assertRaisesRegex(ValueError,"bad read"):
            pp.read_with_icon("b",self.item,Mock(side_effect=ValueError("bad read")),Mock())

    def test_mixed_real_batch_round_trip_and_bad_image(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root/"in"
            folder.mkdir()
            for n in range(5):
                Image.new("RGB",(80,80),(n,0,0)).save(folder/f"{n}.png")
            (folder/"2.png").write_bytes(b"bad png")
            output = root/"result"
            self.enterContext(patch.object(dataset, "DATA", output))
            self.enterContext(patch.object(dataset, "HIST", output/"hist"))
            self.enterContext(patch.object(pp, "OUT", output))
            self.enterContext(patch.multiple(ocr_desc,_ocr=None,_ocr_cpu_threads=None,_arena="off",_detector_input=None))
            self.enterContext(patch.object(pp,"Models",return_value=self.engine))
            self.enterContext(patch.object(self.engine,"plan",return_value=self.plan))
            self.enterContext(patch.object(self.engine,"can_prefetch",side_effect=[True,False,False,True]))
            self.enterContext(patch("hardware.available_ram_mib",return_value=7680))
            self.enterContext(patch.object(pp,"resolve_layout",return_value=("D",1,[])))
            self.enterContext(patch.object(pp.title_reread,"inspect",return_value=None))
            self.enterContext(patch.object(pp,"possible_gap",return_value=None))
            self.enterContext(patch.object(sys,"argv",["pipeline.py",str(folder),"--model","single_ben2",
                                                         "--layout","museum","--output",str(output),"--fast-ocr"]))
            barrier = threading.Barrier(2, timeout=5)
            self.engine.devices.clear()
            def parse(img):
                n = img.getpixel((0,0))[0]
                if n == 3:
                    barrier.wait()
                return dict(名称="鱼"+str(n),编号=f"{n:03}",类别="鱼",标签页="基础信息")
            def infer(img,key,predict,**kwargs):
                n = img.getpixel((0,0))[0]
                self.engine.devices["ben2"] = 1
                if n == 3:
                    barrier.wait()
                return img.convert("RGBA"),None,dict(crop_box=[0,0,80,80])
            with patch.object(pp.ocr_museum,"parse",side_effect=parse),patch.object(pp,"cutout_image",side_effect=infer):
                pp.main()
            meta = json.loads((output/"_timing.json").read_bytes())
            self.assertEqual((meta["pages"],meta["failed"],meta["prefetched"],meta["same_page"]),(5,1,2,1))
            self.assertEqual(meta["phases"]["cutout"]["n"],4)
            self.assertEqual(meta["resources"]["prefetch_ram_skips"], 2)
            self.assertEqual(meta["resources"]["prefetch_status"], "ready")
            rows = dataset.load()["details"]
            good = [r for r in rows if not r.get("处理错误")]
            self.assertEqual(len(good),4)
            for row in good:
                n = int(Path(row["源文件路径"]).stem)
                self.assertEqual(row["名称"],"鱼"+str(n))
                with Image.open(output/row["图标"]) as icon:
                    self.assertEqual(icon.getpixel((0,0)),(n,0,0,255))
