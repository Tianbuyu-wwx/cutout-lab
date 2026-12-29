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

    def test_dual_requires_explicit_budget_and_a_large_batch(self):
        self.args.dual_ocr=True
        def eligible(threads=8,n=32,ram=11264,plan=self.plan):
            return pp.can_pair_ocr(self.args,plan,threads,n,ram)
        self.assertTrue(eligible())
        for bad in [dict(threads=7),dict(n=31),dict(ram=11263),dict(ram=9216),dict(ram=None),dict(plan=None),
                    dict(plan=cutout.InferencePlan()),dict(plan=cutout.InferencePlan(("ben2",),self.adapter,0))]:
            self.assertFalse(eligible(**bad))
        for name, value in (("dual_ocr",False),("fast_ocr",False),("no_prefetch",True),("cpu",True),
                            ("mode","manual"),("model","single_lite"),("defer_pages",True),("reuse_subject",True)):
            with patch.object(self.args,name,value):
                self.assertFalse(eligible())

    def pair(self):
        self.enterContext(patch("hardware.available_ram_mib",return_value=12000))
        self.enterContext(patch.object(ocr_desc,"_detector_input",None))
        self.make=self.enterContext(patch.object(ocr_desc,"_cpu_engine",side_effect=[object(),object()]))
        return pp.OcrPair()

    def test_two_readers_own_sessions_order_and_cleanup(self):
        pair=self.pair()
        stats=pp.BatchTimes()
        gate=threading.Barrier(2,timeout=5)
        later=threading.Event()
        readers={}
        def read(path,item):
            readers[path]=(threading.current_thread(),ocr_desc.get_ocr())
            if path<2:
                gate.wait()
                if path==0:self.assertTrue(later.wait(5))
                else:later.set()
            return ("D",path,item[2],None)
        batch=pp.paired_images(range(7),"auto",lambda p,l:self.item,read,lambda:None,stats,pair)
        self.assertEqual([(p,v[1],icon) for p,v,icon in batch],[(n,n,None) for n in range(7)])
        self.assertIsNot(readers[0][1],readers[1][1])
        self.assertTrue(all(not worker.is_alive() for worker,_ in readers.values()))
        self.assertEqual((stats.prefetched,stats.dual_pages,stats.dual_stop),(6,7,None))
        self.assertEqual([c.args for c in self.make.call_args_list],[(4,True)]*2)
        self.assertIsNone(pair.engines)
        # A second call ending early must join even an already submitted page.
        self.make.side_effect=[object(),object()]
        readers.clear()
        batch=pp.paired_images(range(70),"auto",lambda p,l:self.item,read,lambda:None,pp.BatchTimes(),pp.OcrPair())
        self.assertEqual(next(batch)[0],0)
        batch.close()
        self.assertLessEqual(len(readers),3)
        self.assertTrue(all(not worker.is_alive() for worker,_ in readers.values()))

    def test_dual_counters_are_final_when_last_page_is_pulled(self):
        # with_history pulls one result per pending input, without an extra next().
        pair=self.pair()
        stats=pp.BatchTimes()
        with patch.object(ocr_desc,"_detector_input",ocr_desc._DetectorInput()), \
             patch.object(ocr_desc._DetectorInput,"install"):
            def read(path,item):
                pair.pixels[0].converted=3
                pair.pixels[1].converted=4
                return item
            pages=pp.paired_images(range(5),"auto",lambda p,l:self.item,read,lambda:None,stats,pair)
            self.assertEqual([next(pages)[0] for _ in range(5)],list(range(5)))
            self.assertIsNone(pair.engines)
            self.assertEqual(ocr_desc.detector_input_stats(),dict(converted=7,fallback=False))
            pages.close()
            self.assertEqual(ocr_desc.detector_input_stats()["converted"],7)

    def test_dual_stop_finishes_pending_and_retries_same_pixels_only_after_join(self):
        pair=self.pair()
        stats=pp.BatchTimes()
        failed=[]
        first=threading.current_thread()
        versions=[("D",i,(object_with_size,1,[],str(i)),None)
                  for i,object_with_size in enumerate([Image.new("RGB",(20,20)) for _ in range(4)])]
        def read(path,item):
            self.assertIs(item,versions[path])
            if path==0 and threading.current_thread() is not first:
                failed.append(path)
                return ("D",0,None,"读取失败")
            if path==0:self.assertIsNone(pair.engines)
            return item
        result=list(pp.paired_images(range(4),"auto",lambda p,l:versions[p],read,lambda:None,stats,pair))
        self.assertEqual([(i,r[2][-1]) for i,r,_ in result],[(0,"0"),(1,"1")])
        self.assertEqual((stats.dual_stop,stats.dual_pages,failed),("read",1,[0]))

    def test_dual_low_memory_and_gpu_drop_never_submit_an_extra_page(self):
        pair=self.pair()
        for reason in ("ram","gpu"):
            self.make.side_effect=[object(),object()]
            stats=pp.BatchTimes()
            decode=Mock(return_value=self.item)
            seen=list(pp.paired_images(range(7),"auto",decode,lambda p,d:d,
                                      Mock(side_effect=[None,None,reason]),stats,pp.OcrPair()))
            self.assertEqual([p for p,_,_ in seen],[0,1])
            self.assertEqual((decode.call_count,stats.dual_stop,stats.dual_pages),(2,reason,2))
        for err,reason in [(MemoryError(),"ram"),(RuntimeError(),"init")]:
            self.make.side_effect=[object(),err]
            stats=pp.BatchTimes()
            decode.reset_mock()
            pair=pp.OcrPair()
            self.assertFalse(list(pp.paired_images(range(8),"auto",decode,None,None,stats,pair)))
            self.assertEqual(stats.dual_stop,reason)
            decode.assert_not_called()
            self.assertIsNone(pair.engines)

    def test_ocr_overlap_deduplicates_two_lanes_and_out_of_order_completions(self):
        self.assertEqual(pp.overlap_ms([(2,5),(1,6),(7,9),(0,3)],[(1,2),(4,8)]),4000)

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
