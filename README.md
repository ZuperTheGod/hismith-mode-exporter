# Hismith Mode Exporter

Export the patterns ("modes") you made in the **Hismith app** as `.funscript` files, then
automatically pair each one with the video it was made for.

The Hismith app has no export button. Your modes live on Hismith's servers, are only
downloaded when you open your profile, and can't be played or copied without a connected
machine. This tool lets the app download your mode list inside an Android emulator on your
PC, records that download, decodes Hismith's compressed pattern format, and writes standard
funscripts that work with Intiface/Buttplug players, Stash, OpenFunScripter and so on.

**No Hismith machine needed.** It only reads **your own** modes, from **your own** logged-in account.

```
phone ──APK──► rooted emulator ──(your mode list)──► local proxy ──► decoder ──► .funscript ──► auto-pair ──► review page
```

> Related: [hismith-funscript-capture](https://github.com/ZuperTheGod/hismith-funscript-capture)
> records a pattern *while it plays* on your machine (Bluetooth). This repo exports your saved
> modes in bulk with no machine needed.

## What you get

- Every mode in your account decoded at its full resolution: one stroke position (0–100) every 100 ms.
- A `.funscript` per mode that reproduces those positions. It keeps every turn plus any point needed to
  stay within 1 position unit of the original, and the raw samples are kept in the funscript metadata.
- Auto-pairing to your video library by **name** and/or **length**:
  - **name**: fuzzy title match that ignores tags like `HMV`, `PMV`, `1080p`, `(60 max)`
  - **name + length**: a partial title plus a matching duration
  - **ID**: download-style names like `twittervid.com_Artist_969533.mp4` pair with a mode named `969533`.
    A rare exact code wins, and prefixes shared by thousands of files are ignored
  - **length only**: used when exactly one video in your library has that duration
- A local **review page** for everything it isn't sure about: stroke curve, top 3 candidates,
  in-page video preview, library search, one-click approve, undo.
- Funscripts are written next to the video as `<video>.funscript`. **Existing scripts are never
  overwritten**. If one is already there, the new one becomes `<video>.hismith.funscript`.
- If you use [Stash](https://stashapp.cc), durations and titles are read from its database, so even
  a 60k+ video library pairs in about a minute.

## Requirements

- Windows, macOS or Linux, with **Python 3.10+**
- **Android Studio** (or just the SDK command-line tools) with the emulator
- An Android phone with the Hismith app installed, used once to copy the app across
  (USB debugging, or Wireless debugging on Android 11+)
- Your Hismith account login

```bash
pip install -r requirements.txt
```

## One-time setup: a rooted emulator

The emulator must use a **"Google APIs"** system image. **Not "Google Play"**, because Play images can't be rooted.
Tested with Android 14 (API 34) x86_64.

Android Studio → *Device Manager* → *Create device* → any phone → system image tab **x86 Images** →
pick **API 34, "Google APIs"**. Or from a terminal:

```bash
sdkmanager "system-images;android-34;google_apis;x86_64"
avdmanager create avd -n hsx -k "system-images;android-34;google_apis;x86_64"
emulator -avd hsx
```

## Usage

```bash
# 1. Copy the Hismith app from your phone into the emulator (once)
python hsx.py install-app            # USB
python hsx.py install-app --wifi     # no cable: Wireless debugging + pairing code
#    -> then open Hismith in the emulator and log in

# 2. Capture + decode all your modes (it navigates and scrolls by itself)
python hsx.py capture

# 3. Make funscripts and pair them with your videos
python hsx.py pair --library "D:\Videos" --dry-run     # preview, writes nothing
python hsx.py pair --library "D:\Videos"

# 4. Sort out the rest with the review page (opens in your browser)
python hsx.py review --library "D:\Videos"
```

On Windows you can double-click `hsx.bat` for a guided run.

### Syncing scripts to videos (sync editor)

Modes recorded in the Hismith app usually don't start at 0:00 of the video, and the app can insert
extra pauses while saving, so the script drifts further off after each one. The review server has a
sync editor for this at **http://127.0.0.1:8765/sync** (linked from the review page):

1. **Start offset**: nudge the whole script earlier/later (`[` `]`, Shift for 1 s) until the first strokes
   line up. *Suggest from video* gives a rough first guess from the video's motion.
2. **Drift**: when it goes out of sync later on, pause there, nudge (`-` `=`) until it lines up, press **Anchor**
   (`Enter`). The difference is taken out of (or added to) the nearest pause *before* that point, so the
   strokes themselves are never stretched. Repeat for each place it drifts.
3. **Save** (`Ctrl+S`) writes the synced funscript next to the video and stores the sync in `work/sync/`,
   so re-running `pair` reproduces it.

The pink bar next to the video shows the script's position live. Optionally press **Connect** with
[Intiface Central](https://intiface.com/central/) running to drive your device while you watch.

### Useful options

| command | option | what it does |
|---|---|---|
| `pair` | `--library` (repeatable) | folders to search |
| `pair` | `--stash-db PATH` | Stash database (default `~/.stash/stash-go.sqlite`; skipped if missing) |
| `pair` | `--probe-missing` | also `ffprobe` videos Stash doesn't know about |
| `pair` | `--invert` | flip positions if strokes feel upside down on your device |
| `pair` | `--all-points` | write every 100 ms sample instead of the simplified curve |
| `pair` | `--name-strong 88` / `--dur-tol 1.5` | how strict auto-pairing is |
| `pair` | `--apply-review` | apply `y` rows from `work/pairing_review.csv` if you edit it by hand |
| `pair` | | re-running is safe: choices you made on the review page are kept, and identical scripts are never written twice |
| `capture` | `--port 8080` | local proxy port |
| `collect` | | re-decode an existing capture without the emulator |
| `off` | | clear the emulator proxy if a capture was interrupted |

Everything the tool produces goes in `work/`:

| file | contents |
|---|---|
| `work/patterns_raw.json` | every decoded mode |
| `work/funscripts/` | one funscript per mode |
| `work/pairing_review.csv` | every mode with its top 3 candidate videos |
| `work/review_decisions.json` | what you chose on the review page |

## Privacy & safety

- The proxy only listens on `127.0.0.1`, and only the emulator is pointed at it.
- Only Hismith's mode-list responses are saved. Your session token is **masked before anything is
  written to disk** (`token=***`).
- The emulator's trusted-certificate change lives in memory and disappears when the emulator reboots.
  The proxy setting is removed when `capture` finishes (or run `hsx.py off`).
- Nothing is sent anywhere. The review page is local-only and will only stream files that are in your library.
- `work/` is git-ignored. Don't share it: it holds your mode list.

## Limitations

- A few very long modes can be **damaged on Hismith's side**. The app itself shows impossible
  lengths for them. The tool still exports them, flags them, and tells you which ones.
- Pairing is only as good as your file names. Modes with generic names (`My Movie 3`) or videos
  that aren't in your library end up on the review page.
- Modes are treated as **positions** (Hismith `modeClass: "P"`). If you have speed-type modes, `--convert speed`
  is available.
- Funscripts from versions before this fix used a wrong speed-based conversion. Re-running `pair`
  replaces those files automatically (only ones this tool wrote).
- If Hismith changes their app or format, the capture or decoder may need updating. See
  [docs/FORMAT.md](docs/FORMAT.md) for how the format works.

## Tests

```bash
python -m unittest discover -s tests -v
```

## Disclaimer

Unofficial, personal-use interoperability tool for exporting your own content. Not affiliated with
or endorsed by Hismith. Use it only with your own account. Don't use it to copy other people's modes.

## License

MIT
