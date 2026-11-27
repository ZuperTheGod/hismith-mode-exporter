"""
review_server.py  -  click-to-approve review page for Hismith pattern -> video pairing.
  python hsx.py review --library "D:\\Videos"      -> opens http://127.0.0.1:8765
Reads work/pairing_review.csv, lets you preview candidate videos, pick one (or search
your library), and writes <video>.funscript immediately (never overwrites).
Only listens on 127.0.0.1 and only streams files that are in your library.
"""
import csv, json, mimetypes, os, re, sys, threading, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hismith_pair as hp  # noqa: E402
import sync_editor  # noqa: E402

WORK = Path(os.environ.get("HSX_WORK", HERE / "work"))
CSV = WORK / "pairing_review.csv"
DECISIONS = WORK / "review_decisions.json"
VIDS, VBYPATH, VNAMES, ROWS, DEC = [], {}, [], [], {}
LOCK = threading.Lock()


def load(library, stash_db):
    global VIDS, VBYPATH, VNAMES, ROWS, DEC
    if not CSV.exists():
        sys.exit(f"!! {CSV} not found - run `hsx.py pair` first")
    print("loading library...")
    VIDS = hp.stash_videos(stash_db, library) if stash_db and Path(stash_db).exists() else []
    if not VIDS:
        VIDS = hp.scan_videos(library, WORK)
    VBYPATH = {str(v["path"]): v for v in VIDS}
    VNAMES = [hp.norm(v["path"].stem + " " + (v.get("title") or "")) for v in VIDS]
    ROWS = list(csv.DictReader(CSV.open(encoding="utf-8-sig")))
    DEC = json.loads(DECISIONS.read_text(encoding="utf-8")) if DECISIONS.exists() else {}
    sync_editor.init(WORK, hp, ROWS, DEC, VBYPATH)
    print(f"  {len(VIDS)} videos, {len(ROWS)} patterns")


def save_dec():
    DECISIONS.write_text(json.dumps(DEC, indent=1, ensure_ascii=False), encoding="utf-8")


def curve(fs_path, n=240):
    try:
        d = json.loads(Path(fs_path).read_text(encoding="utf-8"))
        md = d["metadata"]
        pts = md.get("hismith_points") or md["hismith_speed_points"]
        dur = max(d["metadata"].get("duration", 0) * 1000, pts[-1][0] + 100)
    except Exception:
        return []
    out, k = [], 0
    for i in range(n):
        t = dur * i / n
        while k + 1 < len(pts) and pts[k + 1][0] <= t:
            k += 1
        out.append(pts[k][1])
    return out


def vinfo(path):
    v = VBYPATH.get(path)
    return {"path": path, "name": Path(path).name, "folder": str(Path(path).parent),
            "dur": (v or {}).get("dur"), "has_script": Path(path).with_suffix(".funscript").exists()}


def items(show_all=False):
    out = []
    for r in ROWS:
        auto = r["status"].startswith("AUTO")
        if auto and not show_all:
            continue
        cands = []
        for i in (1, 2, 3):
            p = r.get(f"cand{i}")
            if p:
                c = vinfo(p)
                c["name_pct"] = r.get(f"cand{i}_name%")
                c["len_diff"] = r.get(f"cand{i}_len_diff_s")
                cands.append(c)
        out.append({"pattern": r["pattern"], "len": float(r["pattern_len_s"] or 0), "status": r["status"],
                    "funscript": r["funscript"], "placed": r["placed"], "cands": cands,
                    "decision": DEC.get(r["funscript"]), "curve": curve(r["funscript"])})

    def key(x):
        try:
            return -float(x["cands"][0]["name_pct"])
        except Exception:
            return 0
    out.sort(key=lambda x: (x["decision"] is not None, key(x)))
    return out


def search(q, plen):
    qn = hp.norm(q)
    if not qn:
        return []
    if hp.fuzz:
        from rapidfuzz import process
        res = process.extract(qn, VNAMES, scorer=hp.fuzz.WRatio, limit=15)
        idx = [r[2] for r in res]
    else:
        idx = [i for i, n in enumerate(VNAMES) if qn in n][:15]
    out = []
    for j in idx:
        c = vinfo(str(VIDS[j]["path"]))
        c["len_diff"] = round(abs((c["dur"] or 0) - plen), 1) if c["dur"] else ""
        out.append(c)
    return out


def apply(fs, video):
    dest, st = hp.place(Path(fs), Path(video), False)
    with LOCK:
        DEC[fs] = {"video": video, "dest": str(dest), "status": st}
        save_dec()
    return {"dest": str(dest), "status": st}


def undo(fs):
    with LOCK:
        d = DEC.get(fs)
        if not d:
            return {"ok": False}
        if d.get("dest") and d.get("status") in ("written",):
            p = Path(d["dest"])
            if p.exists() and p.read_bytes() == Path(fs).read_bytes():
                p.unlink()
        DEC.pop(fs, None)
        save_dec()
    return {"ok": True}


def skip(fs):
    with LOCK:
        DEC[fs] = {"video": None, "status": "skipped"}
        save_dec()
    return {"ok": True}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/":
            b = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif u.path == "/api/items":
            self._json(items(q.get("all", ["0"])[0] == "1"))
        elif u.path == "/api/search":
            self._json(search(q.get("q", [""])[0], float(q.get("len", ["0"])[0] or 0)))
        elif u.path == "/video":
            self.video(unquote(q.get("p", [""])[0]))
        elif sync_editor.handle_get(self, u.path, q):
            pass
        else:
            self.send_error(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/apply":
            if body.get("video") not in VBYPATH:
                return self._json({"error": "unknown video"}, 400)
            self._json(apply(body["funscript"], body["video"]))
        elif self.path == "/api/undo":
            self._json(undo(body["funscript"]))
        elif self.path == "/api/skip":
            self._json(skip(body["funscript"]))
        elif sync_editor.handle_post(self, self.path, body):
            pass
        else:
            self.send_error(404)

    def video(self, p):
        if p not in VBYPATH or not os.path.exists(p):   # only serve library videos
            return self.send_error(404)
        size = os.path.getsize(p)
        ctype = mimetypes.guess_type(p)[0] or "video/mp4"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = int(m.group(2))
                elif not m.group(1):
                    pass
            end = min(end, size - 1, start + 8 * 1024 * 1024 - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        try:
            with open(p, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(262144, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            pass


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Hismith pairing review</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#121016;--card:#1c1922;--line:#2c2833;--txt:#ece8f1;--mut:#9a93a6;--acc:#e64ac0;--ok:#3ccf8e;--warn:#f2b84b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.45 system-ui,Segoe UI,sans-serif}
header{position:sticky;top:0;z-index:5;background:#121016ee;backdrop-filter:blur(6px);border-bottom:1px solid var(--line);padding:12px 20px;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
h1{font-size:16px;margin:0 12px 0 0}.pill{background:var(--card);border:1px solid var(--line);border-radius:99px;padding:3px 10px;color:var(--mut)}
.pill b{color:var(--txt)}label{color:var(--mut);display:flex;gap:6px;align-items:center}
input[type=text]{background:#0e0c12;border:1px solid var(--line);color:var(--txt);border-radius:8px;padding:7px 10px;min-width:220px}
main{max-width:1180px;margin:0 auto;padding:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:14px}
.card.done{opacity:.55}.top{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
.pname{font-size:16px;font-weight:600}.meta{color:var(--mut);font-size:12px;margin-top:2px}
canvas{width:100%;height:46px;display:block;margin:10px 0 12px;border-radius:6px;background:#15121a}
.cands{display:grid;gap:8px}.cand{display:grid;grid-template-columns:1fr auto;gap:10px;align-items:center;border:1px solid var(--line);border-radius:10px;padding:9px 11px;background:#17141d}
.vn{font-weight:500;word-break:break-word}.vf{color:var(--mut);font-size:12px;word-break:break-all}
.tags{display:flex;gap:6px;margin-top:4px;flex-wrap:wrap}.tag{font-size:11px;padding:1px 7px;border-radius:99px;border:1px solid var(--line);color:var(--mut)}
.tag.g{color:var(--ok);border-color:#2f6b52}.tag.y{color:var(--warn);border-color:#6b5a2f}
.btns{display:flex;gap:6px}button{background:#2a2531;color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:6px 11px;cursor:pointer;font:inherit}
button:hover{border-color:var(--acc)}button.use{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:600}
button.ghost{background:none}.row{display:flex;gap:8px;margin-top:10px;align-items:center;flex-wrap:wrap}
.res{margin-top:8px}.status{font-weight:600}.status.ok{color:var(--ok)}.status.sk{color:var(--mut)}
video{width:100%;max-height:300px;margin-top:8px;border-radius:8px;background:#000}
.empty{color:var(--mut);text-align:center;padding:40px}
</style></head><body>
<header><h1>Hismith pattern → video</h1>
<span class="pill">to review <b id="nleft">…</b></span><span class="pill">paired here <b id="ndone">0</b></span>
<input type="text" id="filter" placeholder="Filter patterns…">
<label><input type="checkbox" id="showall"> include auto-paired</label>
<label><input type="checkbox" id="hidedone" checked> hide finished</label>
<a href="/sync" style="margin-left:auto;color:#e64ac0;font-weight:600">Sync editor →</a></header>
<main id="list"><div class="empty">Loading…</div></main>
<script>
let DATA=[];const $=s=>document.querySelector(s);
const fmt=s=>{if(s===null||s===undefined||s==='')return'?';s=Math.round(+s);const h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;return(h?h+':'+String(m).padStart(2,'0'):m)+':'+String(x).padStart(2,'0')};
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function load(){const r=await fetch('/api/items?all='+($('#showall').checked?1:0));DATA=await r.json();render()}
function draw(cv,arr){const d=devicePixelRatio||1,w=cv.clientWidth,h=cv.clientHeight;cv.width=w*d;cv.height=h*d;const g=cv.getContext('2d');g.scale(d,d);
 if(!arr.length)return;const gr=g.createLinearGradient(0,0,0,h);gr.addColorStop(0,'#e64ac0cc');gr.addColorStop(1,'#e64ac022');g.fillStyle=gr;g.beginPath();g.moveTo(0,h);
 arr.forEach((v,i)=>g.lineTo(i/(arr.length-1)*w,h-(v/100)*(h-4)));g.lineTo(w,h);g.closePath();g.fill()}
function candHTML(c,i,fs){const nd=c.len_diff===''||c.len_diff===undefined?null:+c.len_diff;
 const lt=nd===null?'':`<span class="tag ${nd<=3?'g':nd<=30?'y':''}">len ±${fmt(nd)}</span>`;
 const nt=c.name_pct?`<span class="tag ${+c.name_pct>=85?'g':+c.name_pct>=60?'y':''}">name ${c.name_pct}%</span>`:'';
 return `<div class="cand"><div><div class="vn">${esc(c.name)}</div><div class="vf">${esc(c.folder)}</div>
 <div class="tags"><span class="tag">${fmt(c.dur)}</span>${nt}${lt}${c.has_script?'<span class="tag y">has script</span>':''}</div>
 <div class="pv"></div></div><div class="btns"><button class="ghost" data-pv="${esc(c.path)}">▶ Preview</button>
 <button class="use" data-use="${esc(c.path)}" data-fs="${esc(fs)}">Use this</button></div></div>`}
function render(){const f=$('#filter').value.toLowerCase(),hide=$('#hidedone').checked;
 const left=DATA.filter(x=>!x.decision).length;$('#nleft').textContent=left;$('#ndone').textContent=DATA.filter(x=>x.decision&&x.decision.video).length;
 const L=DATA.filter(x=>(!f||x.pattern.toLowerCase().includes(f))&&!(hide&&x.decision));
 if(!L.length){$('#list').innerHTML='<div class="empty">Nothing left here 🎉</div>';return}
 $('#list').innerHTML=L.slice(0,60).map((x,k)=>{const d=x.decision;
  const st=d?(d.video?`<span class="status ok">✓ ${esc(d.status)} → ${esc(d.dest)}</span>`:'<span class="status sk">skipped</span>'):'';
  return `<div class="card ${d?'done':''}" data-fs="${esc(x.funscript)}"><div class="top"><div><div class="pname">${esc(x.pattern)}</div>
  <div class="meta">pattern length ${fmt(x.len)} · ${esc(x.status)}</div></div>
  <div class="btns">${d?`<button data-undo="${esc(x.funscript)}">Undo</button>`:`<button class="ghost" data-skip="${esc(x.funscript)}">No match</button>`}</div></div>
  <canvas data-k="${k}"></canvas>${st}
  ${d?'':`<div class="cands">${x.cands.map((c,i)=>candHTML(c,i,x.funscript)).join('')}</div>
  <div class="row"><input type="text" placeholder="Search your library…" data-q="${esc(x.funscript)}" data-len="${x.len}" value="${esc(x.pattern)}">
  <button data-search="${esc(x.funscript)}">Search</button></div><div class="res"></div>`}</div>`}).join('')+
  (L.length>60?`<div class="empty">Showing 60 of ${L.length} — finish some or use the filter.</div>`:'');
 document.querySelectorAll('canvas[data-k]').forEach(cv=>draw(cv,L[+cv.dataset.k].curve))}
document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b)return;
 if(b.dataset.pv){const box=b.closest('.cand').querySelector('.pv');if(box.innerHTML){box.innerHTML='';return}
  box.innerHTML=`<video controls autoplay muted preload="metadata" src="/video?p=${encodeURIComponent(b.dataset.pv)}"></video>`}
 if(b.dataset.use){b.disabled=true;const r=await(await fetch('/api/apply',{method:'POST',body:JSON.stringify({funscript:b.dataset.fs,video:b.dataset.use})})).json();
  const it=DATA.find(x=>x.funscript===b.dataset.fs);it.decision={video:b.dataset.use,dest:r.dest,status:r.status};render()}
 if(b.dataset.skip){await fetch('/api/skip',{method:'POST',body:JSON.stringify({funscript:b.dataset.skip})});DATA.find(x=>x.funscript===b.dataset.skip).decision={video:null,status:'skipped'};render()}
 if(b.dataset.undo){await fetch('/api/undo',{method:'POST',body:JSON.stringify({funscript:b.dataset.undo})});DATA.find(x=>x.funscript===b.dataset.undo).decision=null;render()}
 if(b.dataset.search){const inp=b.parentElement.querySelector('input'),res=b.closest('.card').querySelector('.res');
  res.innerHTML='<div class="meta">searching…</div>';const r=await(await fetch(`/api/search?q=${encodeURIComponent(inp.value)}&len=${inp.dataset.len}`)).json();
  res.innerHTML=r.length?`<div class="cands">${r.map((c,i)=>candHTML(c,i,b.dataset.search)).join('')}</div>`:'<div class="meta">no results</div>'}});
document.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.dataset.q){e.target.parentElement.querySelector('button').click()}});
$('#filter').oninput=render;$('#hidedone').onchange=render;$('#showall').onchange=load;load();
</script></body></html>"""

def main():
    import argparse
    ap = argparse.ArgumentParser(prog="hsx.py review")
    ap.add_argument("--library", action="append", required=True, help="video folder (repeatable)")
    ap.add_argument("--stash-db", default=str(Path.home() / ".stash" / "stash-go.sqlite"),
                    help="Stash database for fast durations/titles (optional)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    load(a.library, a.stash_db)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    url = f"http://127.0.0.1:{a.port}"
    print("review page:", url, "   sync editor:", url + "/sync", "  (Ctrl+C to stop)")
    if not a.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
