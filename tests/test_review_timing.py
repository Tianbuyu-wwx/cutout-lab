"""Opt-in timing must not retain field contents or inherit another batch."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from gui import app
import dataset
import hardware


class ReviewTiming(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        active=patch.object(dataset,"DATA",self.folder)
        active.start()
        self.addCleanup(active.stop)
        (self.folder/"_raw.json").write_text(json.dumps({"meta":{"import_id":"first","source":"private"}}),"utf8")
        self.file=self.folder/"_timing.json"
        self.row=dict(batch="first",pages=7,failed=1,fallback=False,wall_ms=1500,first_ms=210,
                      size=512,model="single_u2",prefetch=1,peak_mib=240.2,path="private",
                      phases=dict(ocr=dict(n=7,p95_ms=91.2,sum_ms=980,span_ms=1390,secret="private"),
                                  private={"file":"private"}))
        self.client=app.app.test_client()

    def read(self):
        res=self.client.get("/api/review/timing")
        self.assertEqual(res.status_code,200)
        self.assertNotIn("private",json.dumps(res.json))
        return res.json

    def save(self,**changes):
        self.file.write_text(json.dumps({**self.row,**changes}),"utf8")
        return self.read()

    def test_show_separate_title_reread_without_leaking_words(self):
        report=self.save(phases={"title_reread":dict(n=3,p95_ms=10,sum_ms=30,span_ms=90,words="private")})
        self.assertEqual(report["phases"],{"标题字形复读":dict(n=3,p95_ms=10,sum_ms=30,span_ms=90)})

    def test_body_review_timing_does_not_expose_readings(self):
        phase=dict(n=1,p95_ms=40,sum_ms=40,span_ms=40)
        report=self.save(phases={"edu_review":dict(**phase,body="private")})
        self.assertEqual(report["phases"],{"科普跨页复核":phase})

    def test_only_sanitized_timings_for_current_batch(self):
        self.assertEqual(self.read(),{"available":False})
        report=self.save()
        self.assertEqual(report["phases"],{"文字识别":{"n":7,"p95_ms":91.2,"sum_ms":980,"span_ms":1390}})
        self.assertEqual(report["peak_mib"],240.2)
        self.assertEqual(report["failed"],1)
        self.assertNotIn("batch",report)
        self.assertTrue(self.save(first_ms=None,peak_mib=None)["available"])
        self.assertEqual(self.save(batch="other"),{"available":False})
        (self.folder/"_raw.json").unlink()
        self.assertEqual(self.save(),{"available":False})

    def test_ocr_budget_is_optional_and_does_not_leak_unknown_values(self):
        self.assertNotIn("ocr_threads",self.save())
        for limit in (1,2,4,8):
            self.assertEqual(self.save(ocr_threads=limit)["ocr_threads"],limit)
        for limit in (None,-1,0,True,1.3,9,"private"):
            self.assertEqual(self.save(ocr_threads=limit),{"available":False})

    def test_cutout_budget_is_optional_and_restricted(self):
        self.assertNotIn("cutout_threads", self.save())
        for limit in (2, 4, 8):
            self.assertEqual(self.save(cutout_threads=limit)["cutout_threads"], limit)
        for limit in (None, -1, 0, True, 4.0, "private", 3, 9):
            self.assertEqual(self.save(cutout_threads=limit), {"available":False})

    def test_dual_report_is_optional_and_bounded_to_real_batch(self):
        self.row.update(ocr_threads=8,model="single_ben2",prefetch=2,resumed=1)
        self.assertNotIn("dual_ocr",self.save())
        for count,reason in ((6,None),(2,"layout"),(2,"input"),(0,"ram"),(0,"init"),(5,"gpu")):
            info=dict(pages=count,stop=reason)
            self.assertEqual(self.save(dual_ocr=dict(info,secret="private"))["dual_ocr"],info)
        for count,reason in ((7,None),(8,"input"),(1,"ineligible"),(1,"init"),(0,None),
                             (True,"read"),(-1,"gpu"),(1,"private")):
            self.assertEqual(self.save(dual_ocr=dict(pages=count,stop=reason)),dict(available=False))

    def test_buffer_reuse_reports_only_valid_runtime_states(self):
        self.assertNotIn("ocr_memory",self.save())
        for state in ("off","active","fallback"):
            self.assertEqual(self.save(ocr_memory=state)["ocr_memory"],state)
        for value in (None,True,123,{},["off"],"ready","private"):
            self.assertEqual(self.save(ocr_memory=value),{"available":False})

    def test_scheduling_is_optional_rejects_impossible_counts_and_strips_paths(self):
        data=dict(prefetched=4,same_page=2,overlap_ms=310,min_ram_mib=6530)
        self.assertNotIn("prefetched",self.save())
        report=self.save(**data,samples=["private"])
        self.assertEqual({k:report[k] for k in data},data)
        self.assertIsNone(self.save(**{**data,"min_ram_mib":None})["min_ram_mib"])
        self.assertEqual(self.save(prefetched=1),{"available":False})
        for change in [dict(prefetched=5),dict(same_page=-1),dict(same_page=True),
                       dict(min_ram_mib="private"),dict(prefetch=0),dict(overlap_ms=1501),
                       dict(overlap_ms=5.1),dict(overlap_ms=None)]:
            self.assertEqual(self.save(**{**data,**change}),{"available":False})

    def test_resources_only_for_current_batch_no_paths_or_driver_messages(self):
        self.row.update(ocr_threads=8, ocr_memory="active", prefetched=4, same_page=2,
                        overlap_ms=100, min_ram_mib=6200)
        info = dict(start_ram_mib=9200, fast_ocr=True, prefetch_status="ready", prefetch_ram_skips=2,
                    devices=["cpu","gpu"], gpu_shortfall=False, gpu_stop=None, ocr_fallback=None)
        self.assertNotIn("resources",self.save())
        report = self.save(resources={**info,"error":"private"})
        self.assertEqual(report["resources"],info)
        for field, invalid in (("devices",["private"]),("devices",["gpu","gpu"]),("devices",{}),
                               ("fast_ocr",1),("gpu_shortfall",True),("ocr_fallback","private"),
                               ("ocr_fallback","ram"),("prefetch_status","disabled"),("prefetch_status","private"),
                               ("prefetch_ram_skips",3),("prefetch_ram_skips",True),("prefetch_ram_skips",1.2),
                               ("start_ram_mib",True),("start_ram_mib",-1),("start_ram_mib","private")):
            with self.subTest(field=field, invalid=invalid):
                self.assertEqual(self.save(resources={**info,field:invalid}),{"available":False})
        self.assertFalse(self.save(fallback=True, resources=dict(info, gpu_stop="private"))["available"])
        for stop in ("budget","inference"):
            self.assertEqual(self.save(fallback=True, resources=dict(info, gpu_stop=stop))["resources"]["gpu_stop"], stop)
        for reason in ("init","unknown","ram"):
            degraded = dict(info, ocr_fallback=reason, gpu_shortfall=True, start_ram_mib=None)
            self.assertEqual(self.save(fallback=True, ocr_memory="fallback", resources=degraded)["resources"],degraded)
        self.assertEqual(self.save(batch="other", resources=info),{"available":False})
        for missing in (None,{},False,[],{"start_ram_mib":128}):
            self.assertEqual(self.save(resources=missing),{"available":False})

    def test_detector_input_counts_are_optional_and_never_include_pixels(self):
        self.assertNotIn("ocr_pixels", self.save())
        for count in (0, 57):
            for fallback in (True, False):
                stats = dict(converted=count, fallback=fallback)
                actual = self.save(ocr_pixels=dict(stats, image="private"))
                self.assertEqual(actual["ocr_pixels"], stats)
        for data in (None, [], {}, {"converted": 0}, {"fallback": True}, {"converted": 4, "fallback": 1},
                     *[dict(converted=value, fallback=False) for value in (False, -1, 1.5, None, "private")]):
            self.assertEqual(self.save(ocr_pixels=data), {"available": False})

    def test_malformed_profile_is_not_an_application_error(self):
        for changes in (dict(batch=None),dict(peak_mib=float("nan")),dict(size=123),dict(model="private"),
                        dict(pages=-1),dict(failed=True),dict(phases={"ocr":{}}),dict(wall_ms="private"),
                        dict(fallback=0),dict(phases=None),dict(phases=[]),dict(prefetch=2**60)):
            with self.subTest(changes=changes):
                self.assertEqual(self.save(**changes),{"available":False})
        self.file.write_bytes(b"{")
        self.assertEqual(self.read(),{"available":False})

    def test_working_set_optional(self):
        self.assertTrue((hardware.process_peak_mib() or 0)>=0)
        with patch.object(hardware.os,"name","posix"):
            self.assertIsNone(hardware.process_peak_mib())

    @unittest.skipUnless(shutil.which("node"),"Node.js required for the review clock")
    def test_overlapping_requests_away_intervals_and_late_replies(self):
        script=r"""
const assert=require('node:assert/strict'),make=require(process.argv[1]);
let t=0;
const clock=make(()=>t);
clock.mark('click','private');assert.equal(clock.report(),null);
clock.start('private');
clock.mark('click','private');clock.mark('keydown','修改');
t=5;const left=clock.pending();
t=7;const right=clock.pending();
t=10;clock.focus(true);clock.focus(true);
t=11;left();left();
t=13;clock.focus(false);
t=17;right();
t=20;clock.stop();t=90;clock.mark('click','修改');
assert.deepEqual(clock.report(),{task:'校对全程',stopped:true,front:8,waiting:9,outside:3,
  exits:1,clicks:1,keys:1,calls:2,steps:{其他:1,修改:1},wall:20});
clock.clear();assert.equal(clock.report(),null);
clock.start('复制与撤回');const stale=clock.pending();
clock.clear();clock.start('修改与确认');
t=94;stale();const done=clock.pending();
t=95;clock.stop();done();t=100;
assert.equal(clock.report().front,4);assert.equal(clock.report().waiting,1);
assert.equal(clock.report().calls,1);assert.equal(clock.report().task,'修改与确认');
"""
        subprocess.run(["node","-e",script,str(ROOT/"gui/static/review-timing.js")],check=True,timeout=10)


if __name__=="__main__":
    unittest.main()
