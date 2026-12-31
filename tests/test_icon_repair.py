"""Fixtures with known defects and legitimate pale, blue and hollow subjects."""
import sys
import unittest
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import icon_repair as repair


def clean(color=(82,49,54),dx=0):
    image=Image.new("RGBA",(96,96))
    pen=ImageDraw.Draw(image)
    pen.rectangle((16+dx,22,79+dx,73),fill=color+(255,))
    return image


class Repairs(unittest.TestCase):
    def test_position_boundary_and_gap_are_advisory(self):
        image=clean(dx=-16)
        draw=ImageDraw.Draw(image)
        draw.line((63,25,76,25),fill="blue")
        draw.rectangle((40,40,43,43),fill=(0,0,0,0))
        notes,plans=repair.inspect(image)
        self.assertEqual({x['why'] for x in notes},{"可能裁断","细长边缘","内部透明区"})
        self.assertFalse(plans)
        self.assertIn("主体偏移",{x['why'] for x in repair.inspect(clean(dx=15))[0]})
        self.assertEqual(repair.inspect(Image.new("RGBA",(96,96)))[1],{})

    def test_colour_proposals_preserve_core_alpha_and_native_paint(self):
        for color,name in [((225,235,238),'white'),((123,190,240),'blue')]:
            with self.subTest(color=color):
                for native in [True,False]:
                    im=clean(color) if native else clean()
                    ImageDraw.Draw(im).line((17,21,78,21),fill=color+(117,))
                    notes,candidates=repair.inspect(im)
                    if native:
                        self.assertFalse(candidates)
                        continue
                    self.assertEqual(set(candidates),{name})
                    fix=candidates[name]
                    self.assertEqual(fix.getchannel("A").tobytes(),im.getchannel("A").tobytes())
                    self.assertEqual(fix.crop((0,22,96,96)).tobytes(),im.crop((0,22,96,96)).tobytes())
                    self.assertLess(fix.getpixel((24,21))[2],im.getpixel((24,21))[2])

    def test_independent_dust_proposal_never_erases_nearby_pixels(self):
        im=clean()
        im.putpixel((4,5),(255,255,255,200))
        im.putpixel((15,20),(255,255,255,200))
        candidate=repair.inspect(im)[1]["dust"]
        self.assertEqual(candidate.getpixel((15,20)),im.getpixel((15,20)))
        self.assertEqual(candidate.getpixel((4,5))[3],0)
        self.assertEqual(im.getpixel((4,5))[3],200)

    def test_native_colour_nearby_and_sparse_pixels_suppress_fringe_prompts(self):
        for colour in [(225,235,238),(123,190,240)]:
            image=clean()
            pen=ImageDraw.Draw(image)
            for x in range(17,78,6):
                pen.point((x,21),fill=colour+(117,))
            self.assertFalse(repair.inspect(image)[1])
            pen.line((17,21,78,21),fill=colour+(117,))
            self.assertTrue(repair.inspect(image)[1])
            pen.line((17,25,78,25),fill=colour+(255,))
            self.assertFalse(repair.inspect(image)[1])

    def test_consensus_beats_even_the_best_incomplete_frame_but_cannot_improve_a_clean_input(self):
        truth=clean()
        frames=[]
        for offset,hole in [(0,25),(1,43),(-1,60)]:
            frame=clean(dx=offset)
            ImageDraw.Draw(frame).rectangle((hole+offset,36,hole+offset+2,38),fill=(0,0,0,0))
            frames.append(frame)
        repaired,_,_,_=repair.consensus(frames[0],frames[1:],truth.convert("RGB"),[16,22,80,74])
        def error(im):
            return int(np.abs(np.asarray(im)[:,:,3].astype(float)-np.asarray(truth)[:,:,3]).sum())
        # Compare in the same registered coordinates, giving the single
        # frames the exact known translation, even when registration is noisy.
        single=[]
        for im,shift in zip(frames,[0,1,-1]):
            registered=Image.new("RGBA",truth.size)
            registered.paste(im,(-shift,0))
            single.append(error(registered))
        best=min(single)
        self.assertEqual(best,9*255)
        self.assertLess(error(repaired),best)
        self.assertEqual(error(repaired),0)
        self.assertEqual(repaired.tobytes(),truth.tobytes())
        self.assertIsNone(repair.consensus(truth,frames[1:],truth.convert("RGB"),[16,22,80,74]))

    def test_consensus_uses_observed_opacity_and_withholds_weak_edges(self):
        truth=clean()
        current=truth.copy()
        ImageDraw.Draw(current).rectangle((31,32,34,35),fill=(0,0,0,0))
        views=[clean(dx=-2),clean(dx=1)]
        rect=[16,22,80,74]
        source=truth.convert("RGB")
        def set_alpha(im,x,y,a):
            im.putpixel((x,y),(*im.getpixel((x,y))[:3],a))
        set_alpha(views[0],29,32,226)
        fixed=repair.consensus(current,views,source,rect)[0]
        self.assertEqual(fixed.getpixel((31,32))[3],226)
        self.assertEqual(fixed.getpixel((32,33))[3],255)
        set_alpha(current,30,32,212)
        fixed=repair.consensus(current,views,source,rect)[0]
        self.assertEqual(fixed.getpixel((31,32))[3],212)
        set_alpha(current,27,28,146)
        self.assertIsNone(repair.consensus(current,views,source,rect))

    def test_consensus_repairs_only_missing_area_with_support_from_target_source(self):
        truth=clean()
        current=truth.copy()
        ImageDraw.Draw(current).rectangle((31,32,34,35),fill=(0,0,0,0))
        views=[clean(dx=-2),clean(dx=1)]
        rect=[16,22,80,74]
        source=truth.convert("RGB")
        fixed,seen,region,count=repair.consensus(current,views,source,rect)
        self.assertEqual((seen,region,count),(2,[31,32,35,36],16))
        self.assertTrue(np.array_equal(np.asarray(fixed)[:,:,3]>=128,np.asarray(truth)[:,:,3]>=128))
        self.assertEqual(fixed.crop((0,0,96,32)).tobytes(),current.crop((0,0,96,32)).tobytes())
        for invalid in [views[:1],[views[0],views[0]],[views[0],clean(dx=12)],
                        [views[0],clean((140,140,140),dx=1)]]:
            self.assertIsNone(repair.consensus(current,invalid,source,rect))
        self.assertIsNone(repair.consensus(current,views,current.convert("RGB"),rect))
        self.assertIsNone(repair.consensus(current,views,source,[16,22,31,74]))
        self.assertIsNone(repair.consensus(truth,views,source,rect))


if __name__=="__main__":
    unittest.main()
