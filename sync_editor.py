"""
sync_editor.py - the /sync page of the review server: line each script up with its video.

Open http://127.0.0.1:8765/sync (the review page links to it).
  - start offset: nudge the whole script earlier/later
  - gaps the Hismith app inserted: at the point where it drifts, nudge it back into line and
    press Anchor; the time is taken out of (or added to) the nearest pause before that point,
    so strokes are never stretched
  - Save writes the synced funscript next to the video (only replacing files this tool wrote)
    and stores the sync in work/sync/, so `hsx pair` reproduces it
  - optional: drive your device through Intiface Central while you watch
"""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import hssync as S

OURS = {"hismith-position", "hismith-speed-converted"}
CTX = {}


def init(work, hp, rows, decisions, vbypath):
    CTX.update(work=Path(work), hp=hp, rows=rows, dec=decisions, vby=vbypath)
    CTX["pats"] = {p["name"]: p for p in hp.load_patterns(Path(work), S.TICK)}


def _video_and_dest(name):
    row = next((r for r in CTX["rows"] if r["pattern"] == name), None)
    if not row:
        return None, None
    fs = row["funscript"]
    d = CTX["dec"].get(fs)
    if d and d.get("video"):
        return d["video"], d.get("dest")
    if row["status"].startswith("AUTO"):
        dest = row["placed"].split(": ", 1)[1] if ": " in row["placed"] else None
        return row.get("cand1") or None, dest
    if row["status"].startswith("DONE") and row.get("chosen_video"):
        dest = row["placed"].split(": ", 1)[1] if ": " in row["placed"] else None
        return row["chosen_video"], dest or None
    return None, None


def list_items():
    out = []
    for name, p in CTX["pats"].items():
        video, _ = _video_and_dest(name)
        if not video:
            continue
        sync = S.load_sync(CTX["work"], name)
        v = CTX["vby"].get(video) or {}
        out.append({"id": name, "name": name, "video": video, "vname": Path(video).name,
                    "plen": round(p["duration_s"], 1), "vlen": v.get("dur"),
                    "synced": bool(sync and sync.get("saved")),
                    "offset": (sync or {}).get("offset", 0), "edits": len((sync or {}).get("edits", []))})
    out.sort(key=lambda x: (x["synced"], x["name"].lower()))
    return out


def item(name):
    p = CTX["pats"][name]
    video, dest = _video_and_dest(name)
    samples = S.expand(p["points"], p["duration_s"] * 1000)
    sync = S.load_sync(CTX["work"], name) or {"offset": 0, "edits": [], "anchors": []}
    v = CTX["vby"].get(video) or {}
    return {"name": name, "video": video, "vname": Path(video).name if video else "", "vdur": v.get("dur"),
            "dest": dest, "samples": samples, "sync": sync}


def anchor(body):
    p = CTX["pats"][body["name"]]
    samples = S.expand(p["points"], p["duration_s"] * 1000)
    e, note = S.anchor_edit(samples, body.get("sync"), int(body["playhead_tick"]), int(body["shift"]),
                            int(body.get("after_tick", 0)))
    return {"edit": e, "note": note}


# ----------------------------------------------------------------- suggestion (rough)
def _motion(path, fps=10, w=96):
    import numpy as np
    pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                         "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip().split("\n")[0]
    W, H = map(int, pr.split(",")[:2])
    h = int(round(H * w / W / 2) * 2)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", f"fps={fps},scale={w}:{h},format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    fr = np.frombuffer(raw, np.uint8)
    n = fr.size // (w * h)
    fr = fr[:n * w * h].reshape(n, h, w).astype(np.float32)[:, h // 6:-h // 6, w // 6:-w // 6]
    m = np.abs(np.diff(fr, axis=0)).mean(axis=(1, 2))
    return np.concatenate([[0], m])


def suggest(name):
    """Rough guess at the start offset from video motion vs script activity. Often right for the
    start, unreliable for edits/cuts-heavy videos - always shown as a suggestion only."""
    import numpy as np
    it = item(name)
    if not it["video"]:
        return {"error": "no video"}
    cache = S.sync_dir(CTX["work"]).parent / "motion"
    cache.mkdir(exist_ok=True)
    cf = cache / (S.safe_key(name) + ".json")
    if cf.exists():
        m = np.array(json.loads(cf.read_text()))
    else:
        m = _motion(it["video"])
        cf.write_text(json.dumps([round(float(x), 2) for x in m]))
    sm = lambda x, k=5: np.convolve(x, np.ones(k) / k, mode="same")
    z = lambda x: (x - x.mean()) / (x.std() or 1)
    s = np.asarray(it["samples"], np.float64)
    P = z(sm(np.abs(np.diff(s, prepend=s[0]))))
    V = z(sm(m))
    first = 600 if len(V) > 900 else len(V)          # match on the first ~60 s, where the offset matters
    best, bo = -9.0, 0
    np.seterr(all="ignore")
    for o in range(-300, 601):
        a0, b0 = max(0, -o), max(0, o)
        n = min(first - a0, len(P) - b0)
        if n < 100:
            continue
        r = float(np.corrcoef(V[a0:a0 + n], P[b0:b0 + n])[0, 1])
        if r == r and r > best:
            best, bo = r, o
    if best < -1:
        return {"offset": 0, "corr": None, "motion": [round(float(x), 2) for x in m], "confidence": "no usable motion"}
    return {"offset": bo, "corr": round(best, 2), "motion": [round(float(x), 2) for x in m],
            "confidence": "ok" if best >= 0.5 else "low"}


# ----------------------------------------------------------------- save
def save(body):
    hp = CTX["hp"]
    name = body["name"]
    sync = {"offset": int(body["sync"].get("offset", 0)),
            "edits": [{"at": int(e["at"]), "delta": int(e["delta"])} for e in body["sync"].get("edits", [])],
            "anchors": body["sync"].get("anchors", []), "saved": True}
    S.save_sync(CTX["work"], name, sync)
    pat = CTX["pats"][name]
    fs = CTX["work"] / "funscripts" / (hp.safe_name(name) + ".funscript")
    fs.parent.mkdir(parents=True, exist_ok=True)
    args = SimpleNamespace(work=str(CTX["work"]), convert="position", interval_ms=S.TICK,
                           all_points=False, invert=bool(body.get("invert")))
    hp.write_funscript(fs, pat, args, "exported from the Hismith app with hismith-mode-exporter (synced)")
    video, dest = _video_and_dest(name)
    if not video:
        return {"saved": True, "dest": None, "status": "no video paired"}
    dest = Path(dest) if dest else None
    if dest and dest.exists():
        try:
            mine = json.loads(dest.read_bytes()).get("metadata", {}).get("type") in OURS
        except Exception:
            mine = False
        if mine:
            dest.write_bytes(fs.read_bytes())
            return {"saved": True, "dest": str(dest), "status": "updated"}
    d, st = hp.place(fs, Path(video), False)
    return {"saved": True, "dest": str(d), "status": st}


# ----------------------------------------------------------------- routing
def handle_get(h, path, q):
    if path == "/sync":
        b = PAGE.encode()
        h.send_response(200)
        h.send_header("Content-Type", "text/html; charset=utf-8")
        h.send_header("Content-Length", str(len(b)))
        h.end_headers()
        h.wfile.write(b)
    elif path == "/api/sync/list":
        h._json(list_items())
    elif path == "/api/sync/item":
        h._json(item(q.get("name", [""])[0]))
    else:
        return False
    return True


def handle_post(h, path, body):
    if path == "/api/sync/anchor":
        h._json(anchor(body))
    elif path == "/api/sync/suggest":
        h._json(suggest(body["name"]))
    elif path == "/api/sync/save":
        h._json(save(body))
    else:
        return False
    return True


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Sync editor</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#121016;--card:#1c1922;--line:#2c2833;--txt:#ece8f1;--mut:#9a93a6;--acc:#e64ac0;--ok:#3ccf8e;--warn:#f2b84b;--cut:#ff5d5d}
*{box-sizing:border-box}html,body{height:100%}body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.4 system-ui,Segoe UI,sans-serif;display:grid;grid-template-columns:300px 1fr;overflow:hidden}
aside{border-right:1px solid var(--line);display:flex;flex-direction:column;min-height:0}
aside header{padding:12px;border-bottom:1px solid var(--line)}aside h1{font-size:15px;margin:0 0 8px}
.small{font-size:12px;color:var(--mut)}a{color:var(--acc)}
input[type=text]{width:100%;background:#0e0c12;border:1px solid var(--line);color:var(--txt);border-radius:8px;padding:7px 10px}
#list{overflow:auto;flex:1}.it{padding:8px 12px;border-bottom:1px solid #1f1c25;cursor:pointer}.it:hover{background:#1a1720}.it.sel{background:#2a1f2c}
.it .n{font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.it .v{font-size:11px;color:var(--mut);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#555;margin-right:6px}.dot.ok{background:var(--ok)}
main{display:flex;flex-direction:column;min-height:0;overflow:auto;padding:12px 16px;gap:10px}
.title{display:flex;justify-content:space-between;align-items:baseline;gap:12px}.title b{font-size:16px}
.vwrap{position:relative;background:#000;border-radius:10px;overflow:hidden;display:flex;justify-content:center}
video{max-height:48vh;max-width:100%;display:block}
.pbar{position:absolute;right:10px;top:10px;bottom:10px;width:22px;border-radius:11px;background:#ffffff1a;border:1px solid #ffffff33}
.pdot{position:absolute;left:-4px;width:28px;height:10px;border-radius:5px;background:var(--acc);box-shadow:0 0 10px var(--acc)}
canvas{width:100%;display:block;border-radius:8px;background:#17141d;cursor:pointer}
#tl{height:150px}#mini{height:46px}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}.box{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.box h3{margin:0 0 6px;font-size:13px;color:var(--mut);font-weight:600}
button{background:#2a2531;color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:5px 10px;cursor:pointer;font:inherit}
button:hover{border-color:var(--acc)}button.p{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:600}
.val{min-width:70px;text-align:center;font-variant-numeric:tabular-nums;font-weight:600}
.grid{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px}
#edits{font-size:12px;color:var(--mut);max-height:90px;overflow:auto}#edits div{display:flex;justify-content:space-between;gap:8px}
#note{font-size:12px;color:var(--warn);min-height:16px}
kbd{background:#2a2531;border:1px solid var(--line);border-radius:4px;padding:0 4px;font-size:11px}
select{background:#0e0c12;color:var(--txt);border:1px solid var(--line);border-radius:6px;padding:4px}
.empty{color:var(--mut);padding:40px;text-align:center}
</style></head><body>
<aside><header><h1>Sync editor</h1>
<div class="small" id="prog"></div><div style="height:6px"></div>
<input type="text" id="q" placeholder="Filter…"><div class="small" style="margin-top:6px"><label><input type="checkbox" id="onlyopen"> hide synced</label> · <a href="/">review page</a></div></header>
<div id="list"></div></aside>
<main id="main"><div class="empty">Pick a script on the left.</div></main>
<script>
//<core>
function applySync(samples, sync){
  const edits=((sync&&sync.edits)||[]).map(e=>[e.at|0,e.delta|0]).sort((a,b)=>a[0]-b[0]);
  let out=[],src=[],skipUntil=-1,ei=0;
  for(let i=0;i<samples.length;i++){const v=samples[i];
    while(ei<edits.length&&edits[ei][0]<=i){const [at,d]=edits[ei];
      if(d>0){skipUntil=Math.max(skipUntil,at+d);}
      else if(d<0&&at===i){for(let k=0;k<-d;k++){out.push(v);src.push(-1);}}
      ei++;}
    if(i<skipUntil)continue;out.push(v);src.push(i);}
  const off=((sync&&sync.offset)||0)|0;
  if(off>0){out=out.slice(off);src=src.slice(off);}
  else if(off<0){const f=out.length?out[0]:0;out=Array(-off).fill(f).concat(out);src=Array(-off).fill(-1).concat(src);}
  return {out,src};
}
function holds(samples,minTicks){const res=[];let s=0;
  for(let i=1;i<=samples.length;i++){if(i===samples.length||samples[i]!==samples[s]){if(i-s>=minTicks)res.push([s,i-s]);s=i;}}
  return res;}
//</core>
const $=s=>document.querySelector(s);const TICK=100;
let LIST=[],CUR=null,SYNC=null,PENDING=0,PENDING_EDIT=null,VIEW=null,MOTION=null,NOTE='';
const fmt=t=>{t=Math.max(0,t/1000);const m=Math.floor(t/60),s=(t%60).toFixed(1);return m+':'+(s<10?'0':'')+s};
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function loadList(){LIST=await(await fetch('/api/sync/list')).json();renderList()}
function renderList(){const f=$('#q').value.toLowerCase(),oo=$('#onlyopen').checked;
  const done=LIST.filter(x=>x.synced).length;$('#prog').textContent=`${done} of ${LIST.length} synced`;
  $('#list').innerHTML=LIST.filter(x=>(!f||x.name.toLowerCase().includes(f)||x.vname.toLowerCase().includes(f))&&!(oo&&x.synced))
   .map(x=>`<div class="it ${CUR&&CUR.name===x.name?'sel':''}" data-n="${esc(x.name)}"><div class="n"><span class="dot ${x.synced?'ok':''}"></span>${esc(x.name)}</div><div class="v">${esc(x.vname)}</div></div>`).join('')}
$('#list').onclick=e=>{const d=e.target.closest('.it');if(d)open(d.dataset.n)};
$('#q').oninput=renderList;$('#onlyopen').onchange=renderList;

async function open(name){CUR=await(await fetch('/api/sync/item?name='+encodeURIComponent(name))).json();
  SYNC=JSON.parse(JSON.stringify(CUR.sync));SYNC.edits=SYNC.edits||[];SYNC.anchors=SYNC.anchors||[];
  PENDING=0;PENDING_EDIT=null;MOTION=null;NOTE='';recompute();renderMain();renderList()}
function recompute(){const s=PENDING_EDIT?Object.assign({},SYNC,{edits:SYNC.edits.concat([PENDING_EDIT])}):SYNC;VIEW=applySync(CUR.samples,s)}
function renderMain(){
  $('#main').innerHTML=`<div class="title"><div><b>${esc(CUR.name)}</b><div class="small">${esc(CUR.vname)} · script ${fmt(CUR.samples.length*TICK)} · video ${fmt((CUR.vdur||0)*1000)}</div></div>
   <div class="row"><select id="rate"><option value="0.5">0.5×</option><option value="0.75">0.75×</option><option value="1" selected>1×</option></select>
   <button class="p" id="save">Save <kbd>Ctrl+S</kbd></button></div></div>
  <div class="vwrap"><video id="v" src="/video?p=${encodeURIComponent(CUR.video)}" preload="auto" controls></video><div class="pbar"><div class="pdot" id="pdot"></div></div></div>
  <canvas id="tl"></canvas><canvas id="mini"></canvas><div id="note"></div>
  <div class="grid">
   <div class="box"><h3>1 · Start offset (whole script)</h3><div class="row">
     <button data-off="-10">−1s</button><button data-off="-1">−0.1</button><span class="val" id="offv"></span><button data-off="1">+0.1</button><button data-off="10">+1s</button></div>
     <div class="row" style="margin-top:6px"><button id="sug">Suggest from video</button><span class="small" id="sugv"></span></div>
     <div class="small" style="margin-top:4px">+ = script was late (moves it earlier). <kbd>[</kbd> <kbd>]</kbd> ±0.1 s, with Shift ±1 s</div></div>
   <div class="box"><h3>2 · Fix drift at the playhead</h3><div class="row">
     <button data-sh="-10">−1s</button><button data-sh="-1">−0.1</button><span class="val" id="shv">0.0s</span><button data-sh="1">+0.1</button><button data-sh="10">+1s</button></div>
     <div class="row" style="margin-top:6px"><button class="p" id="anchor">Anchor <kbd>Enter</kbd></button><button id="cancel">Cancel</button></div>
     <div class="small" style="margin-top:4px">Pause where it's out of sync, nudge until it lines up (+ = script late here), Anchor. <kbd>-</kbd> <kbd>=</kbd></div></div>
   <div class="box"><h3>Changes</h3><div id="edits"></div><div class="row" style="margin-top:6px"><button id="undo">Undo last</button><button id="reset">Reset all</button></div></div>
  </div>
  <div class="box"><h3>Device (optional): drive your machine through Intiface Central while you watch</h3><div class="row">
   <button id="dev">Connect</button><span class="small" id="devs">not connected</span>
   <label class="small">drive as <select id="dmode"><option value="stroke">stroke speed (how players drive it)</option><option value="raw">raw value as speed (like the Hismith app?)</option></select></label>
   <label class="small">max <input type="range" id="dmax" min="10" max="100" value="60"></label></div>
   <div class="small">Keys: <kbd>Space</kbd> play/pause · <kbd>←</kbd><kbd>→</kbd> 2 s · <kbd>,</kbd><kbd>.</kbd> 0.1 s · click the timeline to seek</div></div>`;
  const v=$('#v');v.playbackRate=1;$('#rate').onchange=e=>v.playbackRate=+e.target.value;
  document.querySelectorAll('[data-off]').forEach(b=>b.onclick=()=>nudgeOffset(+b.dataset.off));
  document.querySelectorAll('[data-sh]').forEach(b=>b.onclick=()=>nudgeShift(+b.dataset.sh));
  $('#anchor').onclick=commitAnchor;$('#cancel').onclick=()=>{PENDING=0;PENDING_EDIT=null;NOTE='';recompute();updateUI()};
  $('#undo').onclick=()=>{SYNC.edits.pop();SYNC.anchors.pop();recompute();updateUI()};
  $('#reset').onclick=()=>{if(confirmReset()){SYNC={offset:0,edits:[],anchors:[]};PENDING=0;PENDING_EDIT=null;recompute();updateUI()}};
  $('#save').onclick=save;$('#sug').onclick=suggest;$('#dev').onclick=devConnect;
  $('#tl').onclick=e=>{const r=e.target.getBoundingClientRect();const x=(e.clientX-r.left)/r.width;v.currentTime=Math.max(0,v.currentTime+(x-0.5)*WIN/1000)};
  $('#mini').onclick=e=>{const r=e.target.getBoundingClientRect();v.currentTime=(e.clientX-r.left)/r.width*Math.max(VIEW.out.length*TICK/1000,CUR.vdur||0)};
  v.onpause=()=>devStop();updateUI();}
function confirmReset(){return window.confirm('Remove all sync changes for this script?')}
function updateUI(){$('#offv').textContent=(SYNC.offset/10).toFixed(1)+'s';$('#shv').textContent=(PENDING/10).toFixed(1)+'s';
  $('#note').textContent=NOTE;
  $('#edits').innerHTML=(SYNC.edits.length?SYNC.edits.map((e,i)=>`<div><span>${e.delta>0?'removed':'held'} ${(Math.abs(e.delta)/10).toFixed(1)}s at script ${fmt(e.at*TICK)}</span></div>`).join(''):'<div>none yet</div>')}
function nudgeOffset(d){SYNC.offset+=d;recompute();updateUI()}
function playheadPatternTick(){const i=Math.floor($('#v').currentTime*1000/TICK);const src=applySync(CUR.samples,SYNC).src;
  for(let k=Math.min(i,src.length-1);k>=0;k--)if(src[k]>=0)return src[k];return 0}
let anchorTimer=null;
function nudgeShift(d){PENDING+=d;$('#shv').textContent=(PENDING/10).toFixed(1)+'s';clearTimeout(anchorTimer);anchorTimer=setTimeout(previewAnchor,120)}
async function previewAnchor(){if(!PENDING){PENDING_EDIT=null;NOTE='';recompute();updateUI();return}
  const after=SYNC.anchors.length?Math.max(...SYNC.anchors):0;
  const r=await(await fetch('/api/sync/anchor',{method:'POST',body:JSON.stringify({name:CUR.name,sync:SYNC,playhead_tick:playheadPatternTick(),shift:PENDING,after_tick:after})})).json();
  PENDING_EDIT=r.edit;NOTE=r.note+'  (preview - press Anchor to keep)';recompute();updateUI()}
async function commitAnchor(){if(!PENDING)return;if(!PENDING_EDIT)await previewAnchor();
  if(PENDING_EDIT){SYNC.edits.push(PENDING_EDIT);SYNC.anchors.push(playheadPatternTick())}
  NOTE=NOTE.replace('  (preview - press Anchor to keep)','  ✓ anchored');PENDING=0;PENDING_EDIT=null;recompute();updateUI()}
async function save(){const b=$('#save');b.disabled=true;b.textContent='Saving…';
  const r=await(await fetch('/api/sync/save',{method:'POST',body:JSON.stringify({name:CUR.name,sync:SYNC})})).json();
  b.disabled=false;b.innerHTML='Save <kbd>Ctrl+S</kbd>';NOTE=r.dest?`Saved: ${r.status} → ${r.dest}`:'Saved sync (no video file paired)';updateUI();
  const it=LIST.find(x=>x.name===CUR.name);if(it){it.synced=true;}renderList()}
async function suggest(){$('#sugv').textContent='analysing video…';
  const r=await(await fetch('/api/sync/suggest',{method:'POST',body:JSON.stringify({name:CUR.name})})).json();
  if(r.error){$('#sugv').textContent=r.error;return}MOTION=r.motion;
  $('#sugv').innerHTML=`${(r.offset/10).toFixed(1)}s <span class="small">(${r.confidence} confidence)</span> <button id="sugapply">Use</button>`;
  $('#sugapply').onclick=()=>{SYNC.offset=r.offset;recompute();updateUI()}}

// ---------- drawing
const WIN=16000;
function valAt(t){const o=VIEW.out;const i=Math.floor(t/TICK);if(i<0)return o[0]||0;if(i>=o.length-1)return o[o.length-1]||0;const f=(t-i*TICK)/TICK;return o[i]+(o[i+1]-o[i])*f}
function draw(){requestAnimationFrame(draw);if(!CUR||!VIEW||!$('#v'))return;const v=$('#v');const t=v.currentTime*1000;
  const p=valAt(t);const pb=document.querySelector('.pbar');if(pb){const H=pb.clientHeight-10;$('#pdot').style.top=((1-p/100)*H)+'px'}
  drawTL(t);drawMini(t);devTick(t,v.paused)}
function sizeCanvas(c){const d=devicePixelRatio||1;const w=c.clientWidth,h=c.clientHeight;if(c.width!==w*d||c.height!==h*d){c.width=w*d;c.height=h*d}const g=c.getContext('2d');g.setTransform(d,0,0,d,0,0);return [g,w,h]}
function drawTL(t){const c=$('#tl');const [g,w,h]=sizeCanvas(c);g.clearRect(0,0,w,h);const t0=t-WIN/2,x=tt=>(tt-t0)/WIN*w,y=v=>h-8-(v/100)*(h-16);
  const out=VIEW.out,src=VIEW.src;const i0=Math.max(0,Math.floor(t0/TICK)),i1=Math.min(out.length-1,Math.ceil((t0+WIN)/TICK));
  // flat stretches
  g.fillStyle='#ffffff0d';let s=i0;for(let i=i0+1;i<=i1+1;i++){if(i>i1||out[i]!==out[s]){if(i-s>=10)g.fillRect(x(s*TICK),0,x(i*TICK)-x(s*TICK),h);s=i}}
  // video motion (from Suggest)
  if(MOTION){let mx=0;for(let i=i0;i<=i1;i++)mx=Math.max(mx,MOTION[i]||0);g.strokeStyle='#5fb3ff88';g.beginPath();for(let i=i0;i<=i1;i++){const yy=h-4-((MOTION[i]||0)/(mx||1))*(h*0.45);i===i0?g.moveTo(x(i*TICK),yy):g.lineTo(x(i*TICK),yy)}g.stroke()}
  // edits: cuts (src jumps) and inserted holds
  for(let i=Math.max(1,i0);i<=i1;i++){if(src[i]>=0&&src[i-1]>=0&&src[i]-src[i-1]>1){g.fillStyle='#ff5d5d';g.fillRect(x(i*TICK)-1,0,3,h)}else if(src[i]===-1){g.fillStyle='#f2b84b33';g.fillRect(x(i*TICK),0,x((i+1)*TICK)-x(i*TICK),h)}}
  // script curve
  g.strokeStyle='#e64ac0';g.lineWidth=2;g.beginPath();for(let i=i0;i<=i1;i++){i===i0?g.moveTo(x(i*TICK),y(out[i])):g.lineTo(x(i*TICK),y(out[i]))}g.stroke();
  // video end, playhead
  if(CUR.vdur){g.fillStyle='#ffffff22';const ve=x(CUR.vdur*1000);if(ve<w)g.fillRect(ve,0,w-ve,h)}
  g.fillStyle='#fff';g.fillRect(w/2-1,0,2,h);g.fillStyle='#9a93a6';g.font='11px system-ui';g.fillText(fmt(t),w/2+6,12)}
function drawMini(t){const c=$('#mini');const [g,w,h]=sizeCanvas(c);g.clearRect(0,0,w,h);const out=VIEW.out;const T=Math.max(out.length*TICK,(CUR.vdur||0)*1000);
  const step=Math.max(1,Math.floor(out.length/w));g.strokeStyle='#e64ac099';g.beginPath();for(let i=0;i<out.length;i+=step){const xx=i*TICK/T*w,yy=h-3-out[i]/100*(h-6);i?g.lineTo(xx,yy):g.moveTo(xx,yy)}g.stroke();
  g.fillStyle='#ff5d5d';for(let i=1;i<VIEW.src.length;i++){if(VIEW.src[i]>=0&&VIEW.src[i-1]>=0&&VIEW.src[i]-VIEW.src[i-1]>1)g.fillRect(i*TICK/T*w-1,0,2,h)}
  if(CUR.vdur){g.fillStyle='#ffffff22';const ve=CUR.vdur*1000/T*w;g.fillRect(ve,0,w-ve,h)}
  g.fillStyle='#fff';g.fillRect(t/T*w-1,0,2,h)}
requestAnimationFrame(draw);

// ---------- keys
document.addEventListener('keydown',e=>{if(!CUR||e.target.tagName==='INPUT'||e.target.tagName==='SELECT')return;const v=$('#v');
  if(e.ctrlKey&&e.key.toLowerCase()==='s'){e.preventDefault();save();return}
  const k=e.key;if(k===' '){e.preventDefault();v.paused?v.play():v.pause()}
  else if(k==='ArrowLeft'){v.currentTime-=2}else if(k==='ArrowRight'){v.currentTime+=2}
  else if(k===','){v.pause();v.currentTime-=0.1}else if(k==='.'){v.pause();v.currentTime+=0.1}
  else if(k==='['||k==='{'){nudgeOffset(e.shiftKey?-10:-1)}else if(k===']'||k==='}'){nudgeOffset(e.shiftKey?10:1)}
  else if(k==='-'||k==='_'){nudgeShift(e.shiftKey?-10:-1)}else if(k==='='||k==='+'){nudgeShift(e.shiftKey?10:1)}
  else if(k==='Enter'){commitAnchor()}else return;e.preventDefault()});

// ---------- Intiface Central (Buttplug v3) - optional
let WS=null,DEV=null,MID=10,lastSend=0,lastScalar=-1;
function devConnect(){if(WS){WS.close();return}
  WS=new WebSocket('ws://127.0.0.1:12345');$('#devs').textContent='connecting…';
  WS.onopen=()=>{WS.send(JSON.stringify([{RequestServerInfo:{Id:1,ClientName:'hsx sync editor',MessageVersion:3}}]))};
  WS.onclose=()=>{WS=null;DEV=null;$('#devs').textContent='not connected (is Intiface Central running with its server started?)';$('#dev').textContent='Connect'};
  WS.onmessage=ev=>{for(const m of JSON.parse(ev.data)){
    if(m.ServerInfo){$('#dev').textContent='Disconnect';WS.send(JSON.stringify([{RequestDeviceList:{Id:2}}]));WS.send(JSON.stringify([{StartScanning:{Id:3}}]));$('#devs').textContent='connected, looking for devices…'}
    const add=d=>{const sc=(d.DeviceMessages||{}).ScalarCmd;if(!DEV&&sc&&sc.length){DEV={idx:d.DeviceIndex,act:sc[0].ActuatorType,name:d.DeviceName};$('#devs').textContent='device: '+d.DeviceName}};
    if(m.DeviceList)(m.DeviceList.Devices||[]).forEach(add);if(m.DeviceAdded)add(m.DeviceAdded);
    if(m.DeviceRemoved&&DEV&&m.DeviceRemoved.DeviceIndex===DEV.idx){DEV=null;$('#devs').textContent='device removed'}}}}
function devSend(s){if(!WS||!DEV||WS.readyState!==1)return;s=Math.max(0,Math.min(1,s));if(Math.abs(s-lastScalar)<0.01)return;lastScalar=s;
  WS.send(JSON.stringify([{ScalarCmd:{Id:MID++,DeviceIndex:DEV.idx,Scalars:[{Index:0,Scalar:s,ActuatorType:DEV.act}]}}]))}
function devStop(){if(WS&&DEV&&WS.readyState===1){WS.send(JSON.stringify([{StopDeviceCmd:{Id:MID++,DeviceIndex:DEV.idx}}]));lastScalar=0}}
function devTick(t,paused){if(paused||!DEV)return;const now=performance.now();if(now-lastSend<100)return;lastSend=now;
  const max=(+$('#dmax').value)/100;let s;
  if($('#dmode').value==='raw'){s=valAt(t)/100}
  else{const v=Math.abs(valAt(t+200)-valAt(t-200))/0.4;s=v/250}
  devSend(s*max)}
loadList();
</script></body></html>"""
