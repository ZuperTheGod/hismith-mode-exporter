"""
hismith_pair.py  -  Convert extracted Hismith patterns to .funscript and auto-pair
                    them with the right video by NAME and/or LENGTH.

  python hsx.py pair --library "D:\\Videos" [--library "E:\\More"]
  python hsx.py pair --library "D:\\Videos" --dry-run
  python hsx.py pair --apply-review        # after editing pairing_review.csv by hand

Never overwrites an existing funscript: if <video>.funscript exists, it writes
<video>.hismith.funscript instead. Videos themselves are never touched.

Outputs (in work/):
  funscripts/<pattern>.funscript   every converted pattern
  pairing_review.csv               every pattern + best 3 video candidates
  video_durations.json             ffprobe cache (makes reruns instant)
"""
import argparse, csv, json, os, re, subprocess, sys, unicodedata
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

try:
    from rapidfuzz import fuzz
except ImportError:
    fuzz = None

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".wmv", ".flv", ".ts"}
STOP = {"funscript", "hismith", "pattern", "mode", "script", "the", "a", "an", "and", "of", "my", "new", "in", "to",
        "by", "with", "for", "on", "is", "1080p", "720p", "480p", "360p", "2160p", "4k", "hd", "uhd", "fhd", "full",
        "60fps", "30fps", "vr", "mp4", "copy", "final", "v1", "v2", "hmv", "pmv", "sfm", "max", "unfinished", "edit"}


# ------------------------------------------------------------- patterns
def load_patterns(work, interval_ms):
    raw = json.loads((work / "patterns_raw.json").read_text(encoding="utf-8"))
    pats = []
    for i, p in enumerate(raw):
        pts = p["points"]
        if pts and pts[0][0] is None:                      # fixed-interval list
            pts = [(k * interval_ms, s) for k, (_, s) in enumerate(pts)]
        else:
            pts = [(float(t), float(s)) for t, s in pts]
            # seconds -> ms heuristic
            if pts and pts[-1][0] < 5000 and len(pts) > 20:
                pts = [(t * 1000, s) for t, s in pts]
        pts.sort()
        mx = max((s for _, s in pts), default=0) or 1
        scale = 100.0 / mx if mx > 100 else (100.0 if mx <= 1.0 else 1.0)   # normalise to 0-100
        pts = [(t, max(0.0, min(100.0, s * scale))) for t, s in pts]
        last_t = (pts[-1][0] + interval_ms) if pts else 0
        df = float(p.get("duration_field") or 0)
        if df and df < 20000 and df * 1000 >= last_t * 0.8:
            df *= 1000                                       # field was in seconds
        dur_ms = max(df, last_t)
        name = (p.get("name") or f"pattern_{i:03d}").strip()
        pats.append({"name": name, "points": pts, "duration_s": dur_ms / 1000.0})
    # keep unique names
    seen = {}                       # case-insensitive: Windows treats "Abc" and "abc" as the same file
    for p in pats:
        n = p["name"]
        k = safe_name(n).lower()
        if k in seen:
            seen[k] += 1
            p["name"] = f"{n} ({seen[k]})"
            while safe_name(p["name"]).lower() in seen:
                seen[k] += 1
                p["name"] = f"{n} ({seen[k]})"
            seen[safe_name(p["name"]).lower()] = 1
        else:
            seen[k] = 1
    return pats


def position_to_funscript(points, duration_ms, interval_ms=100, keep_all=False, invert=False, tolerance=1.0):
    """Hismith modes (modeClass "P") store the stroke POSITION (0-100) every tick, so they map
    straight onto funscript actions. `points` are change points [(t_ms, pos)]; each value holds
    until the next one. By default it keeps turning points, the ends of flat stretches, and any other
    sample a straight line between those would miss by more than `tolerance`; keep_all=True writes
    every sample."""
    if not points:
        return [{"at": 0, "pos": 0}]
    full = []
    for i, (t, v) in enumerate(points):
        full.append((t, v))
        nxt = points[i + 1][0] if i + 1 < len(points) else max(duration_ms, t + interval_ms)
        if nxt - t > interval_ms * 1.5:                 # value held -> mark the end of the hold
            full.append((nxt - interval_ms, v))
    if not keep_all and len(full) > 2:
        keep = [True] + [False] * (len(full) - 2) + [True]
        for i in range(1, len(full) - 1):                      # turns and the ends of flat stretches
            d1, d2 = full[i][1] - full[i - 1][1], full[i + 1][1] - full[i][1]
            if (d1 > 0) != (d2 > 0) or (d1 < 0) != (d2 < 0):
                keep[i] = True
        anchors = [i for i, k in enumerate(keep) if k]
        for a, b in zip(anchors, anchors[1:]):                 # then any point a straight line can't reproduce
            stack = [(a, b)]
            while stack:
                lo, hi = stack.pop()
                if hi - lo < 2:
                    continue
                (t0, v0), (t1, v1) = full[lo], full[hi]
                worst, wi = 0.0, -1
                for i in range(lo + 1, hi):
                    t, v = full[i]
                    err = abs(v - (v0 + (v1 - v0) * (t - t0) / (t1 - t0)))
                    if err > worst:
                        worst, wi = err, i
                if worst > tolerance:
                    keep[wi] = True
                    stack += [(lo, wi), (wi, hi)]
        full = [p for p, k in zip(full, keep) if k]
    out, last = [], -1
    for t, v in full:
        t = int(round(t))
        if t > last:
            pos = int(round(max(0.0, min(100.0, v))))
            out.append({"at": t, "pos": 100 - pos if invert else pos})
            last = t
    return out


def speed_to_funscript(points, duration_ms, max_hz, lo, hi, min_speed):
    """LEGACY (--convert speed): treat values as rotation speed and synthesise strokes whose rate
    follows it. Only for modes that really are speed curves; Hismith position modes should use
    position_to_funscript."""
    actions, t, pos, k = [], 0.0, lo, 0
    actions.append({"at": 0, "pos": lo})

    def speed_at(tt):
        nonlocal k
        while k + 1 < len(points) and points[k + 1][0] <= tt:
            k += 1
        return points[k][1] if points else 0

    end = max(duration_ms, points[-1][0] if points else 0)
    while t < end:
        s = speed_at(t)
        if s < min_speed:
            t += 100
            if actions[-1]["pos"] != pos or actions[-1]["at"] < t - 1000:
                actions.append({"at": int(t), "pos": pos})
            continue
        hz = max_hz * s / 100.0
        t += 1000.0 / (2 * hz)
        pos = hi if pos == lo else lo
        actions.append({"at": int(t), "pos": pos})
    # dedupe timestamps
    out, last = [], -1
    for a in actions:
        if a["at"] > last:
            out.append(a)
            last = a["at"]
    return out


OLD_TYPES = {"hismith-speed-converted"}          # files written by earlier, wrong (speed) conversion


def write_funscript(path, pat, args, source_note):
    import hssync
    points, dur_ms = pat["points"], pat["duration_s"] * 1000
    sync = hssync.load_sync(getattr(args, "work", HERE / "work"), pat["name"])
    if sync:                                         # saved in the sync editor: offset + removed gaps
        out, _ = hssync.apply_sync(hssync.expand(points, dur_ms), sync)
        points, dur_ms = hssync.to_points(out), len(out) * hssync.TICK
    if getattr(args, "convert", "position") == "speed":
        acts = speed_to_funscript(points, dur_ms, args.max_hz, args.lo, args.hi, args.min_speed)
        kind = "hismith-speed-converted"
    else:
        acts = position_to_funscript(points, dur_ms, args.interval_ms,
                                     keep_all=args.all_points, invert=args.invert)
        kind = "hismith-position"
    doc = {
        "version": "1.0", "inverted": False, "range": 100,
        "metadata": {"title": pat["name"], "creator": "Hismith app",
                     "description": source_note, "duration": round(dur_ms / 1000),
                     "type": kind,
                     "hismith_points": [[int(t), round(s, 1)] for t, s in pat["points"]],
                     **({"sync": sync} if sync else {})},
        "actions": acts,
    }
    path.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")


# ------------------------------------------------------------- videos
def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\.(funscript|mp4|mkv|webm|mov|avi|m4v|wmv)$", "", s)
    s = re.sub(r"\b\d{2,3}\s*max\b|\bmax\s*\d{2,3}\b", " ", s)   # "(60 max)", "40max"
    s = re.sub(r"[_\.\-\[\]\(\)\{\}#@!,'\"|/:;+&]+", " ", s)
    return " ".join(w for w in s.split() if w not in STOP)


def name_score(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if fuzz:
        return max(fuzz.token_set_ratio(a, b) * (0.85 if min(len(a), len(b)) < 6 else 1), fuzz.ratio(a, b))
    sa, sb = set(a.split()), set(b.split())
    inter = " ".join(sorted(sa & sb))
    r = lambda x, y: SequenceMatcher(None, x, y).ratio() * 100
    return max(r(a, b), r(inter, " ".join(sorted(sa))) if inter else 0, r(inter, " ".join(sorted(sb))) if inter else 0)


_DF, _NV = {}, 1          # token -> number of library filenames containing it (set in match())


def _w(tok):
    """Weight of a token: its length, scaled down if it's in lots of filenames (twittervid, com, ...)."""
    df = _DF.get(tok, 0)
    return len(tok) * (1.0 if df <= 25 else max(0.08, 25.0 / df))


def is_id(tok):
    """ID-like token: hex/alnum codes such as 969533, aaa638, f74f89, 3329474."""
    return (len(tok) >= 5 and any(ch.isdigit() for ch in tok) and tok.isalnum()
            and (all(ch in "0123456789abcdef" for ch in tok) or sum(ch.isdigit() for ch in tok) * 2 >= len(tok)))


def coverage_score(pn, vn):
    """pn, vn: normalised names. High only when most of the PATTERN's words are in the video name;
    a short generic video name (e.g. 'futa') inside a long pattern name scores low. Words that are
    in lots of filenames (shared download prefixes) count for little; a rare exact ID counts as a match."""
    pt, vt = pn.split(), vn.split()
    if not pt or not vt:
        return 0.0
    vset = set(vt)
    floor = 99.0 if any(is_id(x) and x in vset and _DF.get(x, 1) <= 2 for x in pt) else 0.0   # rare exact ID

    def cov(a, b):
        tot = sum(_w(x) for x in a)
        hit = 0.0
        for x in a:
            if sum(ch.isdigit() for ch in x) * 2 >= len(x) or is_id(x):     # numbers / ids must match exactly
                best = 100 if x in b else 0
            else:
                best = max((fuzz.ratio(x, y) if fuzz else SequenceMatcher(None, x, y).ratio() * 100) for y in b)
            if best >= 85:
                hit += _w(x)
        return hit / tot if tot else 0
    cp, cv = cov(pt, vt), cov(vt, pt)
    whole = fuzz.ratio(pn, vn) if fuzz else SequenceMatcher(None, pn, vn).ratio() * 100
    if any(ch.isdigit() for ch in pn + vn) and whole < 100:
        whole = min(whole, 100 * min(1.0, 0.75 * cp + 0.25 * cv))
    return max(floor, whole, 100 * min(1.0, 0.75 * cp + 0.25 * cv) if cp >= 0.6 else 100 * 0.5 * cp)


def probe(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, timeout=60).stdout
        return float(out.strip())
    except Exception:
        return None


def stash_videos(db, libs):
    """Read path/duration/title straight from Stash's database (copied, read-only)."""
    import shutil, sqlite3, tempfile
    tmp = Path(tempfile.gettempdir()) / "hs_stash_copy.sqlite"
    shutil.copy2(db, tmp)
    c = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
    rows = c.execute("""select fo.path, f.basename, v.duration, v.interactive, s.title
                        from video_files v join files f on f.id=v.file_id
                        join folders fo on fo.id=f.parent_folder_id
                        left join scenes_files sf on sf.file_id=f.id
                        left join scenes s on s.id=sf.scene_id""").fetchall()
    c.close()
    libs_l = [str(Path(l).resolve()).lower().rstrip("\\/") for l in libs]
    vids = {}
    for folder, base, dur, inter, title in rows:
        p = str(Path(folder) / base)
        if Path(base).suffix.lower() not in VIDEO_EXT:
            continue
        if libs_l and not any(p.lower().startswith(l) for l in libs_l):
            continue
        vids[p] = {"path": Path(p), "dur": dur, "title": title or "", "interactive": bool(inter)}
    return list(vids.values())


def scan_videos(libs, work, stash_db=None, probe_missing=False):
    vids = []
    if stash_db and Path(stash_db).exists():
        vids = stash_videos(stash_db, libs)
        print(f"   {len(vids)} videos from Stash database")
        if not probe_missing:
            return vids
    known = {str(v["path"]).lower() for v in vids}
    cache_f = work / "video_durations.json"
    cache = json.loads(cache_f.read_text(encoding="utf-8")) if cache_f.exists() else {}
    disk = []
    for lib in libs:
        for root, _, files in os.walk(lib):
            for fn in files:
                if Path(fn).suffix.lower() in VIDEO_EXT:
                    p = Path(root) / fn
                    if str(p).lower() not in known:
                        disk.append(p)
    todo = [v for v in disk if str(v) not in cache or cache[str(v)][0] != v.stat().st_size]
    print(f"   {len(disk)} videos not in Stash, probing {len(todo)} new...")
    with ThreadPoolExecutor(8) as ex:
        for v, d in zip(todo, ex.map(probe, todo)):
            cache[str(v)] = [v.stat().st_size, d]
    cache_f.write_text(json.dumps(cache), encoding="utf-8")
    return vids + [{"path": v, "dur": cache[str(v)][1], "title": "", "interactive": False} for v in disk]


# ------------------------------------------------------------- matching
def dur_score(p, v):
    if not p or not v:
        return 0.0, None
    diff = abs(p - v)
    return max(0.0, 100 - (diff / v) * 100 * 10 - max(0, diff - 1) * 0.5), diff   # 1% off -> ~90


def classify(c, cands, args, near=None):
    """Return (auto?, reason). c = best candidate."""
    ns, dsc, diff = c["name"], c["dur"], c["diff"]
    second = cands[1] if len(cands) > 1 else None
    if ns >= args.name_strong and (not second or ns - second["name"] >= 8):
        vd = c["vdur"] or 0
        if diff is None or diff <= max(30, 0.5 * vd):
            return True, "name"
        toks = [t for t in norm(c["pname"]).split() if not t.isdigit()]
        ids = [t for t in norm(c["pname"]).split() if len(t) >= 5 and sum(ch.isdigit() for ch in t) * 2 >= len(t)]
        if ns >= 97 and (len(toks) >= 3 or ids):
            return True, "name (length differs)"
        return False, "name ok but length far off"
    if ns >= 65 and diff is not None and diff <= max(3, 0.03 * (c["vdur"] or 0)):
        return True, "name+length"
    if diff is not None and diff <= args.dur_tol:
        if near is None:
            near = 1 + len([x for x in cands[1:] if x["diff"] is not None and x["diff"] <= args.dur_tol * 3])
        if near == 1 and ns >= args.len_only_min_name:
            return True, "length (unique)"
    return False, "low confidence"


def match(pats, vids, args):
    import numpy as np
    global _DF, _NV
    from collections import Counter, defaultdict
    vnames = [norm(v["path"].stem) for v in vids]
    vtitles = [norm(v.get("title") or "") for v in vids]
    pnames = [norm(p["name"]) for p in pats]
    _NV = max(1, len(vids))
    _DF = Counter(t for n in vnames for t in set(n.split()))
    id_index = defaultdict(list)
    for j, n in enumerate(vnames):
        for t in set(n.split()):
            if is_id(t):
                id_index[t].append(j)
    K = min(200, len(vids))
    if fuzz:
        from rapidfuzz import process
        def prescore(names):
            # token_set gives 100 to any name that's a SUBSET of the pattern ("collection" vs "easter collection"),
            # so average it with token_sort, which penalises the missing words. Keeps true matches out of ties.
            a = process.cdist(pnames, names, scorer=fuzz.token_set_ratio, workers=-1, dtype=np.float32)
            b = process.cdist(pnames, names, scorer=fuzz.token_sort_ratio, workers=-1, dtype=np.float32)
            return (a + b) / 2
        pre = prescore(vnames)
        if any(vtitles):
            pre = np.maximum(pre, prescore(vtitles))
    else:
        pre = np.zeros((len(pats), len(vids)), dtype=np.float32)
    vd = np.array([v["dur"] if v["dur"] else np.nan for v in vids], dtype=np.float64)
    results = []
    for i, p in enumerate(pats):
        pdur = p["duration_s"] or np.nan
        diff_all = np.abs(vd - pdur)
        by_name = np.argpartition(-pre[i], K - 1)[:K] if len(vids) > K else np.arange(len(vids))
        dd = np.nan_to_num(diff_all, nan=1e12)
        by_len = np.argpartition(dd, K - 1)[:K] if len(vids) > K else np.arange(len(vids))
        near = int(np.nansum(diff_all <= args.dur_tol * 3))
        len_w = 0.9 if near <= 1 else 0.6        # length alone only counts heavily when it's unique in the library
        by_id = [j for t in pnames[i].split() if is_id(t) for j in id_index.get(t, [])[:5]]
        cands = []
        for j in set(by_name.tolist()) | set(by_len.tolist()) | set(by_id):
            ns = coverage_score(pnames[i], vnames[j])
            if vtitles[j]:
                ns = max(ns, coverage_score(pnames[i], vtitles[j]))
            d = diff_all[j]
            if np.isnan(d):
                ds, d = 0.0, None
            else:
                ds = float(max(0.0, 100 - (d / vd[j]) * 1000 - max(0, d - 1) * 0.5))
                d = float(d)
            cands.append({"pname": p["name"], "video": vids[j]["path"], "vdur": vids[j]["dur"], "name": ns, "dur": ds, "diff": d,
                          "score": max(ns, 0.55 * ns + 0.45 * ds, ds * len_w)})
        cands.sort(key=lambda x: -x["score"])
        top = cands[:3]
        auto, why = classify(top[0], top, args, near) if top else (False, "no videos")
        results.append({"pat": p, "top": top, "auto": auto, "why": why})
    taken = {}
    for r in sorted(results, key=lambda r: -(r["top"][0]["score"] if r["top"] else 0)):
        if r["auto"]:
            v = r["top"][0]["video"]
            if v in taken:
                r["auto"], r["why"] = False, f"video already claimed by '{taken[v]}'"
            else:
                taken[v] = r["pat"]["name"]
    return results


def _same_strokes(a_bytes, path):
    """True if the funscript at `path` has the same actions as a_bytes (metadata may differ)."""
    try:
        return json.loads(a_bytes).get("actions") == json.loads(path.read_bytes()).get("actions")
    except Exception:
        return False


def is_old_conversion(path):
    """True for a funscript this tool wrote with the old speed conversion (safe to replace)."""
    try:
        return json.loads(path.read_bytes()).get("metadata", {}).get("type") in OLD_TYPES
    except Exception:
        return False


def place(funscript_src, video, dry):
    data = funscript_src.read_bytes()
    for d in (video.with_suffix(".funscript"), video.with_name(video.stem + ".hismith.funscript")):
        if d.exists() and (d.read_bytes() == data or _same_strokes(data, d)):
            return d, "already there"
    for d in (video.with_suffix(".funscript"), video.with_name(video.stem + ".hismith.funscript")):
        if d.exists() and is_old_conversion(d) and json.loads(data).get("metadata", {}).get("type") not in OLD_TYPES:
            if not dry:
                d.write_bytes(data)
            return d, "replaced old conversion" if not dry else "would replace old conversion"
    new_title = json.loads(data).get("metadata", {}).get("title")
    for d in (video.with_suffix(".funscript"), video.with_name(video.stem + ".hismith.funscript")):
        if d.exists():                                   # our own earlier file for the SAME pattern -> update it
            try:
                md = json.loads(d.read_bytes()).get("metadata", {})
            except Exception:
                continue
            if md.get("type") == "hismith-position" and md.get("title") == new_title:
                if not dry:
                    d.write_bytes(data)
                return d, "updated" if not dry else "would update"
    dest = video.with_suffix(".funscript")
    if dest.exists():
        dest = video.with_name(video.stem + ".hismith.funscript")
        if dest.exists():
            return dest, "exists"
    if not dry:
        dest.write_bytes(funscript_src.read_bytes())
    return dest, "written" if not dry else "would write"


def safe_name(s):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")[:150] or "pattern"


def main():
    ap = argparse.ArgumentParser(prog="hsx.py pair")
    ap.add_argument("--work", default=os.environ.get("HSX_WORK", str(HERE / "work")))
    ap.add_argument("--library", action="append", default=[])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply-review", action="store_true")
    ap.add_argument("--interval-ms", type=float, default=100, help="spacing of plain speed lists")
    ap.add_argument("--invert", action="store_true", help="flip positions (100 - pos) if strokes feel upside down")
    ap.add_argument("--all-points", action="store_true", help="keep every 100 ms sample instead of just turning points")
    ap.add_argument("--convert", choices=["position", "speed"], default="position",
                    help="position (default, correct for Hismith 'P' modes) or legacy speed->strokes")
    ap.add_argument("--max-hz", type=float, default=3.0, help="(speed mode only) strokes/sec at 100%% speed")
    ap.add_argument("--lo", type=int, default=0)
    ap.add_argument("--hi", type=int, default=100)
    ap.add_argument("--min-speed", type=float, default=3)
    ap.add_argument("--name-strong", type=float, default=88)
    ap.add_argument("--dur-tol", type=float, default=1.5, help="seconds for length-only match")
    ap.add_argument("--len-only-min-name", type=float, default=0,
                    help="length-only matches still need this much name similarity (0 = pure length)")
    ap.add_argument("--stash-db", default=str(Path.home() / ".stash" / "stash-go.sqlite"))
    ap.add_argument("--probe-missing", action="store_true", help="also ffprobe videos Stash doesn't know")
    a = ap.parse_args()
    work = Path(a.work)
    fs_dir = work / "funscripts"
    review = work / "pairing_review.csv"

    if a.apply_review:
        n = 0
        with review.open(encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if row["action"].strip().lower() in ("y", "yes", "approve", "ok") and row["chosen_video"].strip():
                    dest, st = place(Path(row["funscript"]), Path(row["chosen_video"].strip().strip('"')), a.dry_run)
                    print(f"   {st}: {dest}")
                    n += 1
        print(f"== applied {n} rows")
        return

    if not a.library:
        sys.exit('Give your video folder(s):  --library "D:\\Videos"')
    pats = load_patterns(work, a.interval_ms)
    print(f"== {len(pats)} patterns")
    dec_f = work / "review_decisions.json"
    decided = json.loads(dec_f.read_text(encoding="utf-8")) if dec_f.exists() else {}
    fs_dir.mkdir(parents=True, exist_ok=True)
    for p in pats:
        p["fs"] = fs_dir / (safe_name(p["name"]) + ".funscript")
        write_funscript(p["fs"], p, a, "exported from the Hismith app with hismith-mode-exporter")
    print("== scanning library")
    vids = scan_videos(a.library, work, a.stash_db, a.probe_missing)
    todo = [p for p in pats if str(p["fs"]) not in decided]
    if len(todo) < len(pats):
        print(f"   keeping {len(pats) - len(todo)} choices already made on the review page")
    res = match(todo, vids, a)
    for p in pats:
        if str(p["fs"]) in decided:
            d = decided[str(p["fs"])]
            res.append({"pat": p, "top": [], "auto": False, "why": "", "decided": d})

    rows, auto_n = [], 0
    for r in res:
        p, top = r["pat"], r["top"]
        placed = ""
        if r.get("decided") is not None:
            d = r["decided"]
            dest = Path(d["dest"]) if d.get("dest") else None
            if dest and dest.exists() and is_old_conversion(dest):
                if not a.dry_run:
                    dest.write_bytes(p["fs"].read_bytes())
                d = dict(d, status="replaced old conversion" if not a.dry_run else "would replace old conversion")
            rows.append({"pattern": p["name"], "pattern_len_s": round(p["duration_s"], 1),
                         "status": "DONE review " + str(d.get("status")),
                         "placed": f'{d.get("status")}: {d.get("dest") or ""}', "action": "",
                         "chosen_video": d.get("video") or "", "funscript": str(p["fs"])})
            continue
        if r["auto"]:
            dest, st = place(p["fs"], top[0]["video"], a.dry_run)
            placed = f"{st}: {dest}"
            auto_n += 1
        row = {"pattern": p["name"], "pattern_len_s": round(p["duration_s"], 1),
               "status": "AUTO " + r["why"] if r["auto"] else "REVIEW " + r["why"],
               "placed": placed, "action": "" if r["auto"] else "",
               "chosen_video": "" if r["auto"] else (str(top[0]["video"]) if top else ""),
               "funscript": str(p["fs"])}
        for i in range(3):
            if i < len(top):
                c = top[i]
                row[f"cand{i+1}"] = str(c["video"])
                row[f"cand{i+1}_name%"] = round(c["name"])
                row[f"cand{i+1}_len_diff_s"] = "" if c["diff"] is None else round(c["diff"], 1)
        rows.append(row)
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with review.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    done_n = sum(1 for r in rows if r["status"].startswith("DONE"))
    print(f"\n== {auto_n}/{len(pats)} auto-paired{' (dry run)' if a.dry_run else ''}"
          + (f", {done_n} already decided on the review page" if done_n else ""))
    for r in rows:
        if r["status"].startswith("DONE"):
            continue
        print(f"   [{r['status'][:22]:22s}] {r['pattern'][:40]:40s} -> {Path(r.get('cand1','')).name[:60]}")
    left = len(pats) - auto_n - done_n
    if left:
        print(f"\n{left} need a look: open {review}")
        print("  put 'y' in the action column (chosen_video is pre-filled with the best guess, edit if wrong),")
        print("  then run:  python hismith_pair.py --apply-review")


if __name__ == "__main__":
    main()
