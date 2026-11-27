"""
hssync.py - the sync model shared by the sync editor and `hsx pair`.

A pattern is a list of samples, one per tick (100 ms). A sync is:
  offset  ticks; > 0 means the script started late, so that many ticks are dropped from the
          front; < 0 means it started early, so the first value is held for that long
  edits   [{"at": tick, "delta": ticks}] in PATTERN ticks. delta > 0 removes `delta` ticks
          starting at `at` (a gap the app inserted); delta < 0 holds the value at `at`
          for -delta extra ticks (the script ran early from there on)
The video-time script is apply_sync(samples, sync)[0]; index i = video time i * TICK ms.
sync_editor.py contains a JavaScript copy of apply_sync/holds; tests/test_sync.py checks both agree.
"""
import json
import re
from pathlib import Path

TICK = 100  # ms


def expand(points, duration_ms, tick=TICK):
    """change points [(t_ms, v)] -> one value per tick."""
    n = max(1, int(round(duration_ms / tick)))
    out, k = [], 0
    for i in range(n):
        t = i * tick
        while k + 1 < len(points) and points[k + 1][0] <= t:
            k += 1
        out.append(points[k][1] if points else 0)
    return out


def to_points(samples, tick=TICK):
    pts, prev = [], None
    for i, v in enumerate(samples):
        if v != prev:
            pts.append((i * tick, float(v)))
            prev = v
    return pts


def apply_sync(samples, sync):
    """-> (out_samples, src) where src[i] is the pattern tick shown at video tick i (-1 = inserted hold)."""
    edits = sorted(((int(e["at"]), int(e["delta"])) for e in (sync or {}).get("edits", [])), key=lambda e: e[0])
    out, src = [], []
    skip_until = -1
    ei = 0
    for i, v in enumerate(samples):
        while ei < len(edits) and edits[ei][0] <= i:
            at, d = edits[ei]
            if d > 0:
                skip_until = max(skip_until, at + d)
            elif d < 0 and at == i:
                out.extend([v] * (-d))
                src.extend([-1] * (-d))
            ei += 1
        if i < skip_until:
            continue
        out.append(v)
        src.append(i)
    off = int((sync or {}).get("offset", 0))
    if off > 0:
        out, src = out[off:], src[off:]
    elif off < 0:
        first = out[0] if out else 0
        out = [first] * (-off) + out
        src = [-1] * (-off) + src
    return out, src


def holds(samples, min_ticks=10):
    """Flat stretches: [(start_tick, length)] where the value doesn't change for >= min_ticks."""
    res, s = [], 0
    for i in range(1, len(samples) + 1):
        if i == len(samples) or samples[i] != samples[s]:
            if i - s >= min_ticks:
                res.append((s, i - s))
            s = i
    return res


def anchor_edit(samples, sync, playhead_pattern_tick, shift, after_tick=0):
    """Make the script `shift` ticks earlier (shift > 0) or later (< 0) from just before
    `playhead_pattern_tick`, taking/adding the time in the flat stretch nearest before it
    (but after `after_tick`, the previous anchor). Returns the edit dict and a note."""
    if shift == 0:
        return None, "nothing to change"
    existing = {int(e["at"]) for e in (sync or {}).get("edits", [])}
    cands = [(h0, n) for h0, n in holds(samples, 3) if h0 >= after_tick and h0 + n <= playhead_pattern_tick]
    if shift > 0:
        fit = [(h0, n) for h0, n in cands if n - 1 >= shift]
        if fit:
            h0, n = fit[-1]
            note = f"removed {shift / 10:.1f}s from the pause at {h0 / 10:.1f}s"
        elif cands:
            h0, n = max(cands, key=lambda c: c[1])
            note = (f"removed {shift / 10:.1f}s starting in the pause at {h0 / 10:.1f}s "
                    f"(longer than the pause, so {max(0, shift - (n - 1)) / 10:.1f}s of strokes were cut too)")
        else:
            h0, n = max(after_tick, playhead_pattern_tick - shift - 1), 0
            note = f"no pause found before this point; cut {shift / 10:.1f}s of strokes just before it"
        at = h0 + 1
    else:
        if cands:
            h0, n = cands[-1]
            at = h0 + 1
            note = f"held the pause at {h0 / 10:.1f}s {-shift / 10:.1f}s longer"
        else:
            at = max(after_tick, playhead_pattern_tick - 1)
            note = f"no pause found before this point; held the value {-shift / 10:.1f}s here"
    while at in existing:      # keep one edit per tick
        at += 1
    return {"at": int(at), "delta": int(shift)}, note


# ---------------------------------------------------------------- storage
def sync_dir(work):
    d = Path(work) / "sync"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_key(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:150] or "pattern"


def load_sync(work, name):
    f = Path(work) / "sync" / (safe_key(name) + ".json")
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def save_sync(work, name, sync):
    f = sync_dir(work) / (safe_key(name) + ".json")
    f.write_text(json.dumps(sync, indent=1), encoding="utf-8")
    return f
