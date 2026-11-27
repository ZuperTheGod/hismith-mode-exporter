import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import hismith_pair as hp  # noqa: E402


def score(a, b):
    return hp.coverage_score(hp.norm(a), hp.norm(b))


class NameScoreTests(unittest.TestCase):
    def test_title_with_extra_tags_matches(self):
        self.assertGreaterEqual(score("Absolutte", "Absolutte - HMV SFM Vol.1"), 88)
        self.assertGreaterEqual(score("GYM SLUTS SFM BLENDER PMV 40MAX", "GYM SLUTS SFM BLENDER PMV"), 95)

    def test_generic_filename_does_not_match_long_title(self):
        self.assertLess(score("Rex Craft Compilation Submitting", "Compilation _HD"), 60)
        self.assertLess(score("Fucked by a white angel", "angel_HD"), 60)

    def test_numeric_ids_must_be_exact(self):
        self.assertLess(score("3570045_360", "3500415_360"), 60)
        self.assertEqual(score("3329474_360 (unfinished)", "3329474_360"), 100)

    def test_typos_still_match(self):
        self.assertGreaterEqual(score("Fearless High", "Fearess_High"), 88)


class FunscriptTests(unittest.TestCase):
    def test_speed_becomes_strokes(self):
        pts = [(0, 50.0), (10000, 0.0)]
        acts = hp.speed_to_funscript(pts, 12000, max_hz=2.0, lo=0, hi=100, min_speed=3)
        moving = [a for a in acts if a["at"] < 10000]
        # 50% of 2 Hz = 1 stroke/s = 2 moves/s -> ~20 moves in 10 s
        self.assertTrue(18 <= len(moving) <= 22, len(moving))
        self.assertTrue(all(b["at"] > a["at"] for a, b in zip(acts, acts[1:])))


class PlaceTests(unittest.TestCase):
    def test_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            video = d / "clip.mp4"
            video.write_bytes(b"x")
            (d / "clip.funscript").write_text("ORIGINAL")
            src = d / "new.funscript"
            src.write_text(json.dumps({"actions": []}))
            dest, st = hp.place(src, video, dry=False)
            self.assertEqual(dest.name, "clip.hismith.funscript")
            self.assertEqual((d / "clip.funscript").read_text(), "ORIGINAL")
            self.assertEqual(hp.place(src, video, dry=False)[1], "already there")


class MatchTests(unittest.TestCase):
    def test_end_to_end(self):
        pats = [{"name": "Caramel Girls", "points": [(0, 40.0)], "duration_s": 210.0},
                {"name": "pattern 7", "points": [(0, 40.0)], "duration_s": 125.0}]
        vids = [{"path": Path("Caramel Girls[HMV].mp4"), "dur": 210.3, "title": ""},
                {"path": Path("Some Random Clip.mp4"), "dur": 125.4, "title": ""},
                {"path": Path("Long thing.mp4"), "dur": 900.0, "title": ""}]
        args = SimpleNamespace(name_strong=88, dur_tol=1.5, len_only_min_name=0)
        res = hp.match(pats, vids, args)
        self.assertTrue(res[0]["auto"])
        self.assertEqual(res[0]["top"][0]["video"].name, "Caramel Girls[HMV].mp4")
        self.assertTrue(res[1]["auto"])
        self.assertEqual(res[1]["top"][0]["video"].name, "Some Random Clip.mp4")


if __name__ == "__main__":
    unittest.main()
