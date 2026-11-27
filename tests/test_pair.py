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


class TwitterIdTests(unittest.TestCase):
    """Downloads named <site>_<account>_<hexid>.mp4: the id is what identifies the video."""

    def setUp(self):
        self.args = SimpleNamespace(name_strong=88, dur_tol=1.5, len_only_min_name=0)
        self.vids = [{"path": Path(f"twittervid.com_SomeArtist_{h}.mp4"), "dur": d, "title": ""}
                     for h, d in [("969533", 634.4), ("aaa638", 250.0), ("583afd", 210.8), ("0945ab", 210.5)]]
        self.vids += [{"path": Path("480P_600K_136038292.mp4"), "dur": 632.2, "title": ""},   # exact-length decoy
                      {"path": Path("twittervid.com_f78468.mp4"), "dur": 153.0, "title": ""}]

    def run_match(self, name, dur):
        return hp.match([{"name": name, "points": [(0, 40.0)], "duration_s": dur}], self.vids, self.args)[0]

    def test_bare_hex_id(self):
        r = self.run_match("969533", 632.2)
        self.assertTrue(r["auto"], r["why"])
        self.assertEqual(r["top"][0]["video"].name, "twittervid.com_SomeArtist_969533.mp4")

    def test_id_with_extra_words(self):
        r = self.run_match("f78468 (remina HMV)", 151.7)
        self.assertTrue(r["auto"], r["why"])
        self.assertEqual(r["top"][0]["video"].name, "twittervid.com_f78468.mp4")

    def test_account_prefix_alone_is_not_a_match(self):
        r = self.run_match("someartist", 300.0)
        self.assertFalse(r["auto"])

    def test_wrong_id_does_not_match(self):
        r = self.run_match("999999", 400.0)
        self.assertFalse(r["auto"])


class RespectDecisionsTests(unittest.TestCase):
    def test_pair_keeps_review_choices(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            work, lib = d / "work", d / "lib"
            work.mkdir()
            lib.mkdir()
            (lib / "Caramel Girls.mp4").write_bytes(b"x")
            raw = [{"name": "Caramel Girls", "points": [[0, 40]], "duration_field": 210000},
                   {"name": "Other", "points": [[0, 40]], "duration_field": 99000}]
            (work / "patterns_raw.json").write_text(json.dumps(raw))
            fs_other = str(work / "funscripts" / "Other.funscript")
            (work / "review_decisions.json").write_text(json.dumps({fs_other: {"video": None, "status": "skipped"}}))
            script = Path(__file__).resolve().parent.parent / "hismith_pair.py"
            out = subprocess.run([sys.executable, str(script), "--work", str(work), "--library", str(lib),
                                  "--stash-db", "none", "--dry-run"], capture_output=True, text=True).stdout
            self.assertIn("1 already decided", out)
            import csv
            rows = list(csv.DictReader((work / "pairing_review.csv").open(encoding="utf-8-sig")))
            other = [r for r in rows if r["pattern"] == "Other"][0]
            self.assertTrue(other["status"].startswith("DONE"))


class PrefilterTieTests(unittest.TestCase):
    def test_real_match_survives_many_subset_ties(self):
        # 300 videos that merely contain "collection" must not crowd out the real one
        vids = [{"path": Path(f"collection_{i:04d}_HD.mp4"), "dur": 500.0 + i, "title": ""} for i in range(300)]
        vids.append({"path": Path("Easter Collection [Diives].mp4"), "dur": 300.0, "title": ""})
        args = SimpleNamespace(name_strong=88, dur_tol=1.5, len_only_min_name=0)
        r = hp.match([{"name": "Easter Collection", "points": [(0, 40.0)], "duration_s": 299.0}], vids, args)[0]
        self.assertEqual(r["top"][0]["video"].name, "Easter Collection [Diives].mp4")
        self.assertTrue(r["auto"], r["why"])


class LengthCrowdTests(unittest.TestCase):
    def test_name_beats_crowded_exact_length(self):
        # 50 random videos share the pattern's exact length; the right one has the name but a different length
        vids = [{"path": Path(f"480P_600K_{100000 + i}.mp4"), "dur": 300.0, "title": ""} for i in range(50)]
        vids.append({"path": Path("Easter Collection [Diives].mp4"), "dur": 144.0, "title": ""})
        args = SimpleNamespace(name_strong=88, dur_tol=1.5, len_only_min_name=0)
        r = hp.match([{"name": "Easter Collection", "points": [(0, 40.0)], "duration_s": 300.0}], vids, args)[0]
        self.assertEqual(r["top"][0]["video"].name, "Easter Collection [Diives].mp4")


class SameStrokesTests(unittest.TestCase):
    def test_metadata_change_is_not_a_new_script(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            video = d / "clip.mp4"
            video.write_bytes(b"x")
            acts = [{"at": 0, "pos": 0}, {"at": 500, "pos": 100}]
            (d / "clip.funscript").write_text(json.dumps({"metadata": {"description": "old"}, "actions": acts}))
            src = d / "new.funscript"
            src.write_text(json.dumps({"metadata": {"description": "new text"}, "actions": acts}))
            dest, st = hp.place(src, video, dry=False)
            self.assertEqual(st, "already there")
            self.assertFalse((d / "clip.hismith.funscript").exists())
