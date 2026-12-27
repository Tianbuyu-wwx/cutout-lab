"""No live repository, tokens or uploads needed."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packaging"))
import release_order as order


def release(n, time=None, **state):
    return dict(tag_name=f"v1.8.{n}", published_at=time or f"2026-05-{n:02d}T12:30:00Z",
                **{"draft":False, "prerelease":False, **state})


class ReleaseOrder(unittest.TestCase):
    notes = "\n".join(f"## v1.8.{n} · Test" for n in (11,10,9,8))

    def check(self, stage="before", target=10, live=9, more=(), **options):
        order.check(stage, f"v1.8.{target}", options.get("notes",self.notes),
                    [release(8),release(live),*more], options.get("latest",f"v1.8.{live}"),
                    options.get("first",f"v1.8.{live}"))

    def test_allow_next_stable_and_partial_draft_only(self):
        self.check()
        self.check(more=[release(10,draft=True),release(12,prerelease=True)])
        self.check("after",10,10,more=[release(9)])

    def test_never_skip_backfill_or_publish_out_of_order(self):
        for opts in [dict(target=11),dict(target=8),dict(target=9),dict(target=12),
                     dict(more=[release(11,draft=True)]),dict(first="v1.8.8"),
                     dict(latest="v1.8.8"),dict(notes=self.notes+"\n## v1.8.10 · duplicate")]:
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.check(**opts)

    def test_latest_needs_both_first_position_and_last_publication(self):
        for opts in [dict(live=10,more=[release(9,time="2026-06-11T00:00:00Z")]),
                     dict(live=10,first="v1.8.9"),dict(live=10,latest="v1.8.9"),
                     dict(live=10),dict(live=11,target=11,more=[release(9)]),
                     dict(live=9),dict(live=10,more=[release(9),release(11,draft=True)])]:
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.check("after",**opts)

    def test_page_one_and_api_across_pages(self):
        with patch.object(order,"github",side_effect=[[[release(9)],[release(8)]],{"tag_name":"v1.8.9"}]), \
                patch.object(order,"urlopen") as request,patch.object(order,"NOTES") as notes, \
                patch.object(sys,"argv",["release_order.py","before","v1.8.10"]),patch("builtins.print"):
            notes.read_text.return_value=self.notes
            response=request.return_value.__enter__.return_value
            response.read.return_value=f'<a href="/{order.REPO}/releases/tag/v1.8.9">'.encode()
            order.main()
