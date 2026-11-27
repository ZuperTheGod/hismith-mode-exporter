import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import hssync as S  # noqa: E402


class ApplySyncTests(unittest.TestCase):
    def setUp(self):
        # 2 s of nothing, strokes, a 3 s flat "inserted" gap, strokes
        self.s = [0] * 20 + [10, 50, 90, 50, 20] * 4 + [30] * 30 + [10, 60, 95, 60] * 5

    def test_no_sync_is_identity(self):
        out, src = S.apply_sync(self.s, None)
        self.assertEqual(out, self.s)
        self.assertEqual(src, list(range(len(self.s))))

    def test_positive_offset_drops_front(self):
        out, _ = S.apply_sync(self.s, {"offset": 20, "edits": []})
        self.assertEqual(out[:5], [10, 50, 90, 50, 20])

    def test_negative_offset_holds_front(self):
        out, src = S.apply_sync([5, 6, 7], {"offset": -2, "edits": []})
        self.assertEqual(out, [5, 5, 5, 6, 7])
        self.assertEqual(src[:2], [-1, -1])

    def test_cut_removes_ticks(self):
        out, _ = S.apply_sync(self.s, {"offset": 0, "edits": [{"at": 41, "delta": 25}]})
        self.assertEqual(len(out), len(self.s) - 25)
        self.assertEqual(out[40:45], [30] * 5)
        self.assertEqual(out[45:49], [10, 60, 95, 60])

    def test_insert_holds(self):
        out, src = S.apply_sync([1, 2, 3], {"edits": [{"at": 1, "delta": -2}]})
        self.assertEqual(out, [1, 2, 2, 2, 3])
        self.assertEqual(src, [0, -1, -1, 1, 2])

    def test_holds(self):
        self.assertIn((40, 30), S.holds(self.s, 10))
        self.assertIn((0, 20), S.holds(self.s, 10))


class AnchorTests(unittest.TestCase):
    def test_anchor_cuts_from_pause_before_playhead(self):
        s = [0] * 20 + [10, 50, 90, 50, 20] * 4 + [30] * 30 + [10, 60, 95, 60] * 5
        e, note = S.anchor_edit(s, {"edits": []}, playhead_pattern_tick=80, shift=25)
        self.assertEqual(e["delta"], 25)
        self.assertTrue(40 <= e["at"] <= 41, e)
        out, _ = S.apply_sync(s, {"edits": [e]})
        self.assertEqual(out[45:49], [10, 60, 95, 60])     # strokes now 2.5 s earlier, untouched

    def test_anchor_respects_previous_anchor(self):
        s = [0] * 20 + [1, 2] * 10 + [5] * 30 + [1, 2] * 10
        e, _ = S.anchor_edit(s, {"edits": []}, playhead_pattern_tick=95, shift=5, after_tick=30)
        self.assertGreaterEqual(e["at"], 40)               # not the opening pause at 0

    def test_anchor_insert(self):
        s = [0] * 20 + [1, 2] * 10
        e, note = S.anchor_edit(s, {"edits": []}, playhead_pattern_tick=35, shift=-7)
        self.assertEqual(e["delta"], -7)


class JsParityTests(unittest.TestCase):
    """The editor's JavaScript copy of apply_sync/holds must give identical results."""

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_js_matches_python(self):
        import random
        import re
        src = (Path(__file__).resolve().parent.parent / "sync_editor.py").read_text(encoding="utf-8")
        js = re.search(r"//<core>(.*?)//</core>", src, re.S).group(1)
        rnd = random.Random(7)
        cases = []
        for _ in range(60):
            s = []
            while len(s) < 400:
                if rnd.random() < 0.2:
                    s += [rnd.randint(0, 100)] * rnd.randint(5, 40)
                else:
                    s += [rnd.randint(0, 100) for _ in range(rnd.randint(3, 30))]
            edits = [{"at": rnd.randint(0, len(s)), "delta": rnd.choice([1, -1]) * rnd.randint(1, 30)}
                     for _ in range(rnd.randint(0, 5))]
            sync = {"offset": rnd.randint(-30, 30), "edits": edits}
            cases.append({"s": s, "sync": sync})
        prog = js + "\nconst cases=" + json.dumps(cases) + ";\nconsole.log(JSON.stringify(cases.map(c=>{const r=applySync(c.s,c.sync);return {out:r.out,src:r.src,holds:holds(c.s,10)};})));"
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(prog)
        res = json.loads(subprocess.run(["node", f.name], capture_output=True, text=True, check=True).stdout)
        os.unlink(f.name)
        for c, r in zip(cases, res):
            out, srcs = S.apply_sync(c["s"], c["sync"])
            self.assertEqual(r["out"], out)
            self.assertEqual(r["src"], srcs)
            self.assertEqual([tuple(h) for h in r["holds"]], S.holds(c["s"], 10))


class PairAppliesSyncTests(unittest.TestCase):
    def test_pair_uses_saved_sync(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import hismith_pair as hp
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            S.save_sync(work, "P1", {"offset": 10, "edits": []})
            pat = {"name": "P1", "points": [(0, 0.0), (2000, 50.0), (2100, 0.0)], "duration_s": 5.0}
            args = SimpleNamespace(work=str(work), convert="position", interval_ms=100, all_points=True, invert=False)
            out = work / "p.funscript"
            hp.write_funscript(out, pat, args, "t")
            acts = json.loads(out.read_text())["actions"]
            peak = [a for a in acts if a["pos"] == 50]
            self.assertEqual(peak[0]["at"], 1000)        # 2.0 s - 1.0 s offset


if __name__ == "__main__":
    unittest.main()
