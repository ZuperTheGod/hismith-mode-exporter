import re

_TOK = re.compile(r'H([0-9A-Fa-f]+),([0-9A-Fa-f]*)|([0-9A-Fa-f]{2})([0-9A-Fa-f]*)|([0-9A-Fa-f])')


def decode(points: str):
    """Decode Hismith modePoints -> (interval_ms, [speed 0-100 per tick]).
    Format: V<ver>T<interval hex>*<dictionary phrases sep by $>*<timeline>
    Tokens sep by G: <2-hex speed><hex repeat count>  or  H<phrase idx hex>,<repeat hex>
    Tolerates encoder glitches seen in the wild (missing G, empty repeat count)."""
    parts = points.split('*')
    m = re.match(r'V(\w\w)T([0-9A-Fa-f]+)', parts[0])
    interval = int(m.group(2), 16) if m else 100
    dict_src = parts[1] if len(parts) > 2 else ''
    seq_src = parts[-1]
    phrases_raw = dict_src.split('$') if dict_src else []
    cache = {}

    def expand_tokens(src, depth=0):
        out = []
        for chunk in src.split('G'):
            if not chunk:
                continue
            # split chunk where an H-reference starts mid-chunk (missing G)
            for piece in re.split(r'(?=H)', chunk):
                if not piece:
                    continue
                mm = _TOK.fullmatch(piece)
                if not mm:
                    continue
                if mm.group(1) is not None:
                    rep = int(mm.group(2), 16) if mm.group(2) else 1
                    out.extend(phrase(int(mm.group(1), 16), depth + 1) * rep)
                elif mm.group(3) is not None:
                    out.extend([int(mm.group(3), 16)] * (int(mm.group(4), 16) if mm.group(4) else 1))
                else:  # stray single hex digit
                    out.append(int(mm.group(5), 16))
        return out

    def phrase(i, depth):
        if i in cache:
            return cache[i]
        if depth > 60 or i >= len(phrases_raw):
            return []
        cache[i] = []  # guard recursion
        cache[i] = expand_tokens(phrases_raw[i], depth)
        return cache[i]

    return interval, expand_tokens(seq_src)
