#!/usr/bin/env python3
"""
hsx - Hismith mode exporter

  python hsx.py install-app [--wifi]        copy the Hismith app from your phone into a rooted emulator
  python hsx.py capture                     capture + decode every mode in your account -> work/patterns_raw.json
  python hsx.py pair --library "D:\\Videos"  convert to .funscript and auto-pair with your videos
  python hsx.py review --library "D:\\Videos" click-to-approve page for the leftovers
  python hsx.py collect                     re-decode an existing capture (no emulator needed)
  python hsx.py off                         undo the emulator proxy setting if a capture was interrupted

See README.md for the full walkthrough.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("HSX_WORK", HERE / "work"))
FLOWS = WORK / "capture" / "flows.jsonl"
DEFAULT_PKG = "com.hismith.hismithapp"


# ------------------------------------------------------------------ adb helpers
def sdk_root():
    for k in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        if os.environ.get(k):
            return Path(os.environ[k])
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Android" / "sdk"
    return Path.home() / "Android" / "Sdk"


def tool(name, sub):
    exe = name + (".exe" if os.name == "nt" else "")
    p = sdk_root() / sub / exe
    return str(p) if p.exists() else (shutil.which(name) or str(p))


ADB = tool("adb", "platform-tools")
EMU = tool("emulator", "emulator")


def run(args, timeout=60, check=False):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, errors="replace")
    except subprocess.TimeoutExpired:
        if check:
            sys.exit(f"!! timed out: {' '.join(map(str, args))}")
        return ""
    except FileNotFoundError:
        sys.exit(f"!! not found: {args[0]}  (install Android SDK platform-tools / emulator, or set ANDROID_SDK_ROOT)")
    out = (p.stdout or "") + (p.stderr or "")
    if check and p.returncode != 0:
        sys.exit(f"!! failed: {' '.join(map(str, args))}\n{out}")
    return out


def adb(serial, *a, timeout=60, check=False):
    return run([ADB, "-s", serial, *a], timeout=timeout, check=check)


def devices():
    out = run([ADB, "devices"], timeout=20)
    return [tuple(l.split()[:2]) for l in out.splitlines()[1:] if len(l.split()) >= 2]


def find_emulator():
    for s, st in devices():
        if s.startswith("emulator-") and st == "device":
            return s
    return None


def ensure_emulator(avd=None):
    s = find_emulator()
    if not s:
        if not avd:
            sys.exit("!! no emulator running. Start your rooted AVD (Google APIs image) or pass --avd NAME")
        print(f"   starting AVD {avd} ...")
        flags = 0x00000008 if os.name == "nt" else 0
        subprocess.Popen([EMU, "-avd", avd], creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            time.sleep(3)
            s = find_emulator()
            if s:
                break
        if not s:
            sys.exit("!! emulator did not start")
    for _ in range(120):
        if adb(s, "shell", "getprop", "sys.boot_completed", timeout=15).strip() == "1":
            break
        time.sleep(3)
    adb(s, "root", timeout=30)
    time.sleep(3)
    adb(s, "wait-for-device", timeout=60)
    if adb(s, "shell", "id", "-u", timeout=15).strip() != "0":
        sys.exit("!! emulator isn't rootable. Create an AVD with a 'Google APIs' system image "
                 "(NOT 'Google Play') - see README.")
    return s


def app_package(serial, forced=None):
    if forced:
        return forced
    pk = [l.replace("package:", "").strip() for l in adb(serial, "shell", "pm", "list", "packages").splitlines()]
    hits = [p for p in pk if "hismith" in p.lower()]
    return hits[0] if hits else None


# ------------------------------------------------------------------ install-app
def cmd_install_app(a):
    run([ADB, "start-server"], timeout=30)
    apk_dir = WORK / "apk"
    apk_dir.mkdir(parents=True, exist_ok=True)
    if a.wifi:
        print("On the phone: Developer options > Wireless debugging ON > 'Pair device with pairing code'")
        pair = input("  pairing IP:port: ").strip()
        code = input("  pairing code: ").strip()
        print("  ", run([ADB, "pair", pair, code], timeout=40).strip())
        conn = input("  IP:port shown on the main Wireless debugging screen: ").strip()
        print("  ", run([ADB, "connect", conn], timeout=40).strip())
    phone = None
    for i in range(60):
        ok = [s for s, st in devices() if not s.startswith("emulator-") and st == "device"]
        if ok:
            phone = ok[0]
            break
        if i % 10 == 0:
            print(".. waiting for phone (USB debugging on, tap 'Allow' on the phone)")
        time.sleep(3)
    if not phone:
        sys.exit("!! no authorized phone found")
    pkg = app_package(phone, a.package)
    if not pkg:
        sys.exit("!! Hismith app not found on phone; pass --package")
    paths = [l.replace("package:", "").strip() for l in adb(phone, "shell", "pm", "path", pkg).splitlines()
             if l.startswith("package:")]
    for old in apk_dir.glob("*.apk"):
        old.unlink()
    for p in paths:
        print("   pulling", Path(p).name)
        adb(phone, "pull", p, str(apk_dir / Path(p).name), timeout=300, check=True)
    if a.wifi:
        run([ADB, "disconnect"], timeout=15)
    emu = ensure_emulator(a.avd)
    apks = sorted(map(str, apk_dir.glob("*.apk")))
    args = ["install-multiple", "-r", "-g", *apks] if len(apks) > 1 else ["install", "-r", "-g", apks[0]]
    out = adb(emu, *args, timeout=600)
    if "Success" not in out:
        sys.exit("!! install failed:\n" + out)
    print(f"== installed {pkg} on {emu}. Open it there and log into your Hismith account, then run: hsx capture")


# ------------------------------------------------------------------ capture
def mitmdump_exe():
    exe = shutil.which("mitmdump")
    if exe:
        return exe
    cand = Path(sys.executable).parent / ("Scripts" if os.name == "nt" else "") / (
        "mitmdump.exe" if os.name == "nt" else "mitmdump")
    if cand.exists():
        return str(cand)
    sys.exit("!! mitmdump not found - pip install -r requirements.txt")


def ca_hash_name(pem_path):
    from cryptography import x509
    cert = x509.load_pem_x509_certificate(pem_path.read_bytes())
    h = hashlib.md5(cert.subject.public_bytes()).digest()   # OpenSSL subject_hash_old
    return "%08x.0" % int.from_bytes(h[:4], "little")


def inject_ca(emu, pem):
    """Trust mitmproxy's CA on a rooted Android 14+ emulator (APEX cert store). Temporary - gone after reboot."""
    name = ca_hash_name(pem)
    script = f"""set -e
if ! mount | grep -q ' /system/etc/security/cacerts '; then
  mkdir -p -m 700 /data/local/tmp/hsx-ca
  cp /apex/com.android.conscrypt/cacerts/* /data/local/tmp/hsx-ca/ 2>/dev/null || cp /system/etc/security/cacerts/* /data/local/tmp/hsx-ca/
  mount -t tmpfs tmpfs /system/etc/security/cacerts
  mv /data/local/tmp/hsx-ca/* /system/etc/security/cacerts/
fi
cp /data/local/tmp/{name} /system/etc/security/cacerts/
chown root:root /system/etc/security/cacerts/*
chmod 644 /system/etc/security/cacerts/*
chcon u:object_r:system_file:s0 /system/etc/security/cacerts/*
if [ -d /apex/com.android.conscrypt/cacerts ]; then
  for Z in $(pidof zygote) $(pidof zygote64); do
    nsenter --mount=/proc/$Z/ns/mnt -- /bin/mount --bind /system/etc/security/cacerts /apex/com.android.conscrypt/cacerts
  done
fi
echo CA_OK
"""
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / name).write_bytes(pem.read_bytes())
    (WORK / "inject_ca.sh").write_bytes(script.encode())
    adb(emu, "push", str(WORK / name), f"/data/local/tmp/{name}")
    adb(emu, "push", str(WORK / "inject_ca.sh"), "/data/local/tmp/hsx_inject_ca.sh")
    out = adb(emu, "shell", "sh /data/local/tmp/hsx_inject_ca.sh", timeout=60)
    if "CA_OK" not in out:
        sys.exit("!! could not install proxy certificate:\n" + out)


def read_modes():
    modes, total = {}, None
    if not FLOWS.exists():
        return modes, total
    for line in FLOWS.open(encoding="utf-8"):
        try:
            r = json.loads(line)
            if "type=my" not in (r.get("req_body") or ""):
                continue
            j = json.loads(r["resp_body"])
        except Exception:
            continue
        total = int(j.get("totalCount") or 0) or total
        for m in j.get("playModes", []):
            modes[m["modeId"]] = m
    return modes, total


def ui_nodes(emu):
    """(text, resource-id, (cx, cy)) for every node on screen, via uiautomator."""
    import re
    adb(emu, "shell", "uiautomator", "dump", "/sdcard/hsx_ui.xml", timeout=30)
    xml = adb(emu, "shell", "cat", "/sdcard/hsx_ui.xml", timeout=30)
    out = []
    for n in re.findall(r"<node [^>]*>", xml):
        t = re.search(r'text="([^"]*)"', n)
        r = re.search(r'resource-id="([^"]*)"', n)
        b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', n)
        if b:
            x1, y1, x2, y2 = map(int, b.groups())
            out.append((t.group(1) if t else "", r.group(1) if r else "", ((x1 + x2) // 2, (y1 + y2) // 2)))
    return out


def open_mode_tab(emu, timeout=600):
    """Me -> profile -> 'Mode N' tab. Returns True once the Mode tab was tapped."""
    import re
    t0, told = time.time(), False
    while time.time() - t0 < timeout:
        nodes = ui_nodes(emu)
        mode = [c for t, r, c in nodes if re.fullmatch(r"Mode\s*\d+", t.strip())]
        prof = [c for t, r, c in nodes if r.endswith("personal_layout_info")]
        me = [c for t, r, c in nodes if t.strip() == "Me" or r.endswith("main_layout_me")]
        target = mode or prof or me
        if target:
            x, y = target[0]
            adb(emu, "shell", "input", "tap", str(x), str(y))
            if mode:
                return True
            time.sleep(3)
            continue
        if not told:
            print("      (log into your Hismith account in the emulator - I'll take it from there)")
            told = True
        time.sleep(4)
    return False


def swipe(emu):
    size = adb(emu, "shell", "wm", "size").split()[-1]
    try:
        w, h = map(int, size.split("x"))
    except ValueError:
        w, h = 1080, 2400
    adb(emu, "shell", "input", "swipe", str(w // 2), str(int(h * .82)), str(w // 2), str(int(h * .18)), "250", timeout=20)


def cmd_capture(a):
    emu = ensure_emulator(a.avd)
    pkg = app_package(emu, a.package) or DEFAULT_PKG
    WORK.mkdir(parents=True, exist_ok=True)
    if FLOWS.exists() and not a.append:
        FLOWS.unlink()
    env = dict(os.environ, HSX_WORK=str(WORK))
    mitm = subprocess.Popen([mitmdump_exe(), "--listen-host", "127.0.0.1", "--listen-port", str(a.port),
                             "-s", str(HERE / "capture_addon.py"), "-q"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        pem = Path.home() / ".mitmproxy" / "mitmproxy-ca-cert.pem"
        for _ in range(30):
            if pem.exists():
                break
            time.sleep(1)
        if mitm.poll() is not None:
            sys.exit(f"!! mitmdump exited - is port {a.port} in use? try --port 8090")
        print("[1/4] trusting capture certificate inside the emulator")
        inject_ca(emu, pem)
        adb(emu, "shell", "settings", "put", "global", "http_proxy", f"10.0.2.2:{a.port}")
        adb(emu, "shell", "am", "force-stop", pkg)
        adb(emu, "shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1")
        print("[2/4] opening your Mode list in the emulator")
        time.sleep(5)
        if not open_mode_tab(emu):
            print("      couldn't navigate automatically - tap  Me -> your name -> 'Mode' tab yourself")
        t0 = time.time()
        while not read_modes()[1]:
            if time.time() - t0 > 600:
                sys.exit("!! no mode list seen after 10 minutes")
            time.sleep(2)
        print("[3/4] mode list detected - scrolling to load every page")
        last, stale = -1, 0
        while True:
            modes, total = read_modes()
            print(f"\r      captured {len(modes)}/{total}", end="", flush=True)
            if total and len(modes) >= total:
                break
            stale = stale + 1 if len(modes) == last else 0
            last = len(modes)
            if stale >= 10:
                print()
                ans = input("      stuck - scroll the list a little by hand, then ENTER (or 'q' to stop here): ")
                if ans.strip().lower() == "q":
                    break
                stale = 0
            swipe(emu)
            time.sleep(1.2)
        print()
    finally:
        adb(emu, "shell", "settings", "put", "global", "http_proxy", ":0")
        mitm.terminate()
    print("[4/4] decoding")
    collect()


def collect():
    sys.path.insert(0, str(HERE))
    from hsdecode import decode
    modes, total = read_modes()
    if not modes:
        sys.exit("!! nothing captured yet")
    out, suspect = [], []
    for m in modes.values():
        iv, vals = decode(m.get("modePoints") or "")
        pts, prev = [], None
        for i, v in enumerate(vals):
            if v != prev:
                pts.append([i * iv, v])
                prev = v
        secs = len(vals) * iv / 1000
        shown = 0
        for x in (m.get("modeTime") or "0").split(":"):
            shown = shown * 60 + int(x or 0)
        if shown and abs(secs - shown) > max(3, shown * 0.05):
            suspect.append((m["modeName"], m.get("modeTime"), round(secs)))
        out.append({"source": "hismith:playModeList", "name": (m.get("modeName") or "").strip(),
                    "field": "modePoints", "points": pts, "duration_field": len(vals) * iv,
                    "modeId": m["modeId"], "modeTime": m.get("modeTime"), "createDate": m.get("createDate")})
    (WORK / "patterns_raw.json").write_text(json.dumps(out), encoding="utf-8")
    print(f"== {len(out)} of {total} modes decoded -> {WORK / 'patterns_raw.json'}")
    if suspect:
        print(f"   {len(suspect)} look damaged on Hismith's side (decoded length != app length); exported anyway:")
        for n, t, s in suspect[:15]:
            print(f"     {n[:50]}  app says {t}, data has {s}s")
    print('Next:  python hsx.py pair --library "D:\\Your\\Videos"')


def cmd_off(a):
    emu = find_emulator()
    if emu:
        adb(emu, "shell", "settings", "put", "global", "http_proxy", ":0")
        print("proxy setting cleared on", emu)
    else:
        print("no emulator running")


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("pair", "review"):
        sub = sys.argv.pop(1)
        sys.path.insert(0, str(HERE))
        if sub == "pair":
            import hismith_pair
            return hismith_pair.main()
        import review_server
        return review_server.main()

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("install-app")
    p.add_argument("--wifi", action="store_true", help="use Wireless debugging instead of USB")
    p.add_argument("--package")
    p.add_argument("--avd", help="AVD name to boot if no emulator is running")
    p = sp.add_parser("capture")
    p.add_argument("--avd")
    p.add_argument("--package")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--append", action="store_true", help="keep earlier capture data")
    sp.add_parser("collect")
    sp.add_parser("off")
    sp.add_parser("pair", help="see: hsx.py pair --help")
    sp.add_parser("review", help="see: hsx.py review --help")
    a = ap.parse_args()
    {"install-app": cmd_install_app, "capture": cmd_capture,
     "collect": lambda _: collect(), "off": cmd_off}[a.cmd](a)


if __name__ == "__main__":
    main()
