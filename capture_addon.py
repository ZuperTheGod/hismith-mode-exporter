"""mitmproxy addon used by `hsx capture`.

Records only Hismith's own playModeList responses (your mode list) to
work/capture/flows.jsonl. Session tokens in the request are masked before
anything is written to disk.
"""
import json
import os
import re
import time
from pathlib import Path

OUT = Path(os.environ.get("HSX_WORK", Path(__file__).resolve().parent / "work")) / "capture"
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / "flows.jsonl"
SECRET = re.compile(r"((?:temp)?[Tt]oken|sign|password)=([^&]*)")


def response(flow):
    if "hismith" not in flow.request.pretty_host or "playModeList" not in flow.request.path:
        return
    try:
        req = flow.request.get_text(strict=False) or ""
        resp = flow.response.get_text(strict=False)
    except Exception:
        return
    rec = {
        "t": time.time(),
        "url": flow.request.pretty_url,
        "req_body": SECRET.sub(r"\1=***", req),
        "status": flow.response.status_code,
        "resp_body": resp,
    }
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
