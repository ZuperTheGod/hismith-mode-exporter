# Hismith `modePoints` format

The Hismith app loads a user's modes from `POST https://www.hismiths.com/api/playModeList`
(form fields include `token`, `type=my`, `requestId` for paging; 10 modes per page, plus a
`totalCount`). Each mode object includes `modeId`, `modeName`, `modeTime` (`mm:ss` or `h:mm:ss`),
`createDate` and the pattern itself in **`modePoints`**, a compact text encoding.

Worked out by comparing decoded lengths with `modeTime` across real modes. It matches to within
the last 100 ms tick on every undamaged mode tested (410 of 414).

## Layout

```
V01T64*<dictionary>*<timeline>
│  │   │            └ the pattern, as tokens
│  │   └ reusable phrases, separated by '$'
│  └ T + tick interval in hex milliseconds (0x64 = 100 ms)
└ V + format version
```

The value is the **stroke position (0–100)** for each tick (modes with `modeClass: "P"`). The rapid up/down in the decoded values is the stroking itself, so the samples map straight to funscript `{at, pos}` actions.

## Tokens

Tokens (in the timeline *and* inside each dictionary phrase) are separated by `G`:

| token | meaning |
|---|---|
| `SSnnn` | 2 hex digits of position `SS`, repeated `nnn` (hex, any length) ticks. `271` = position 0x27 (39) for 1 tick, `00268` = position 0 for 0x268 (616) ticks |
| `Hiii,rrr` | insert dictionary phrase `iii` (hex index, 0-based), repeated `rrr` (hex) times |

Phrases can reference earlier phrases with `H` too, so expand them recursively.

### Example

```
V01T64*0A2G141$052*H0,2GH1,1G003
dictionary: phrase0 = [10,10,20]   phrase1 = [5,5]
timeline:   [10,10,20, 10,10,20, 5,5, 0,0,0]   -> 11 ticks = 1.1 s
```

## Glitches seen in real data

Some long modes contain encoder glitches. The decoder accepts them:

- a missing `G` before an `H` reference: `G0H180,1`
- an empty repeat count: `H0,` (treated as 1)

A small number of very long modes decode to a different length than the app's `modeTime`.
The app reports impossible times for these too (e.g. `16:11:58`), so the stored data itself is
damaged. They're exported as-is and flagged.

## Reference implementation

See [`hsdecode.py`](../hsdecode.py). It's about 40 lines and depends only on the Python standard library.
