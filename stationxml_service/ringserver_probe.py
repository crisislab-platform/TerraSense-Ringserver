"""
ringserver_probe.py — Non-blocking live stream monitor for EarthScope Ringserver
================================================================================
Reads Ringserver's local HTTP status endpoints (/id and /streams) to enrich the
TerraSense Web Portal with live waveform streaming indicators per station.

Completely optional: if Ringserver is offline or unreachable (e.g. during local
development or unit testing), all functions return empty status gracefully.
"""

from __future__ import annotations

import datetime
import json
import re
import time
import urllib.request

LIVE_STREAM_MAX_AGE_SEC = 180.0  # 3 minutes (covers 60s quiet miniSEED flush + jitter)

# Matches either:
#   - Ringserver v4 FDSN Source ID: FDSN:CL_CVGSA_00_E_N_Z/MSEED
#   - Legacy Ringserver v3 ID:      CL_CVGSA_00_ENZ/MSEED
_FDSN_STREAM_RE = re.compile(
    r"^(?:FDSN:)?([A-Z0-9]{1,8})_([A-Z0-9]{1,8})_([A-Z0-9\-]{0,4})_([A-Z0-9_]+)(?:/[A-Z0-9]+)?$",
    re.IGNORECASE,
)

# Matches ISO-8601 UTC timestamps ("2026-12-29T16:10:05.894544Z" or space-separated)
# as well as SEED day-of-year strings ("2026,363,16:10:05.894544").
_TIMESTAMP_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?"
    r"|\d{4},\d{3},\d{2}:\d{2}:\d{2}(?:\.\d+)?"
)


def parse_stream_identifier(stream_id: str) -> tuple[str, str, str, str] | None:
    """
    Parse a Ringserver stream ID into `(network, station, location, channel)`.
    Example: `'FDSN:CL_CVGSA_00_E_N_Z/MSEED'` -> `('CL', 'CVGSA', '00', 'ENZ')`.
    """
    m = _FDSN_STREAM_RE.match(stream_id.strip())
    if not m:
        return None
    net, sta, loc, raw_chan = m.groups()
    chan = raw_chan.replace("_", "").upper()
    return (net.upper(), sta.upper(), loc.upper(), chan)


def parse_utc_timestamp(ts_str: str) -> float | None:
    """Parse an ISO-8601 or SEED day-of-year UTC timestamp string into Unix epoch seconds."""
    s = (ts_str or "").strip()
    if not s:
        return None
    try:
        if "," in s:
            # YYYY,DDD,HH:MM:SS(.ffffff)
            date_part = s.split(",")
            year = int(date_part[0])
            jday = int(date_part[1])
            t_str = date_part[2].rstrip("Z")
            if "." in t_str:
                hms, frac = t_str.split(".", 1)
                us = int((frac + "000000")[:6])
            else:
                hms, us = t_str, 0
            hh, mm, ss = (int(x) for x in hms.split(":"))
            dt = datetime.datetime(year, 1, 1, hh, mm, ss, us, tzinfo=datetime.timezone.utc)
            dt += datetime.timedelta(days=jday - 1)
            return dt.timestamp()

        norm = s.rstrip("Z").replace(" ", "T")
        dt = datetime.datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _extract_latest_timestamp(text_values: list[str]) -> tuple[str, float | None]:
    """Return `(raw_timestamp_str, epoch_seconds)` for the newest timestamp found."""
    best_raw = ""
    best_epoch: float | None = None
    for val in text_values:
        for match in _TIMESTAMP_RE.findall(val):
            ep = parse_utc_timestamp(match)
            if ep is not None and (best_epoch is None or ep > best_epoch):
                best_epoch = ep
                best_raw = match if match.endswith("Z") else f"{match}Z"
    return best_raw, best_epoch


def _collect_strings(obj) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() not in ("id", "streamid"):
                out.extend(_collect_strings(v))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_collect_strings(item))
    return out


def _http_get_text(url: str, timeout: float = 1.5) -> str | None:
    try:
        req = urllib.request.Request(url, method="GET")
        # Bypass any system HTTP_PROXY when probing local Ringserver
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def probe_ringserver_streams(
    ringserver_http_url: str,
    timeout: float = 1.5,
    live_max_age_sec: float = LIVE_STREAM_MAX_AGE_SEC,
    now_epoch: float | None = None,
) -> dict:
    """
    Query Ringserver's built-in HTTP monitoring port and return:
    `{"reachable": bool, "server_id": str, "live_count": int, "stations": {"NET.STA": {...}}}`

    Distinguishes actively streaming sensors (`is_live=True`, latest packet within
    `live_max_age_sec`) from powered-off sensors whose historical packets are still
    retained in the multi-day ring buffer (`is_live=False`).
    """
    if not ringserver_http_url:
        return {"reachable": False, "server_id": "", "live_count": 0, "stations": {}}

    base = ringserver_http_url.rstrip("/")
    id_text = _http_get_text(f"{base}/id", timeout=timeout)
    if id_text is None:
        return {"reachable": False, "server_id": "", "live_count": 0, "stations": {}}

    now_ts = time.time() if now_epoch is None else now_epoch
    server_id = id_text.splitlines()[0].strip() if id_text.strip() else "RingServer"
    stations: dict[str, dict] = {}

    def _record_stream(sid: str, raw_strings: list[str]) -> bool:
        parsed = parse_stream_identifier(sid)
        if not parsed:
            return False
        net, sta, loc, chan = parsed
        key = f"{net}.{sta}"
        entry = stations.setdefault(key, {
            "network": net,
            "station": sta,
            "channels": [],
            "latest_utc": "",
            "latest_epoch": None,
            "age_seconds": None,
            "is_live": False,
        })
        label = f"{loc}.{chan}" if loc else chan
        if label not in entry["channels"]:
            entry["channels"].append(label)

        ts_raw, ts_ep = _extract_latest_timestamp(raw_strings)
        if ts_ep is not None and (entry["latest_epoch"] is None or ts_ep > entry["latest_epoch"]):
            entry["latest_epoch"] = ts_ep
            entry["latest_utc"] = ts_raw
        return True

    # Try JSON streams endpoint first (/streams/json), then plain-text /streams
    json_body = _http_get_text(f"{base}/streams/json", timeout=timeout)
    parsed_any = False
    if json_body:
        try:
            payload = json.loads(json_body)
            stream_list = payload.get("streams", payload) if isinstance(payload, dict) else payload
            if isinstance(stream_list, list):
                for item in stream_list:
                    if not isinstance(item, dict):
                        continue
                    sid = str(item.get("id") or item.get("streamid") or "")
                    if _record_stream(sid, _collect_strings(item)):
                        parsed_any = True
        except Exception:
            pass

    if not parsed_any:
        txt_body = _http_get_text(f"{base}/streams", timeout=timeout) or ""
        for line in txt_body.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            _record_stream(parts[0], parts[1:])

    live_count = 0
    for entry in stations.values():
        entry["channels"].sort()
        ep = entry["latest_epoch"]
        if ep is not None:
            age = max(0.0, now_ts - ep)
            entry["age_seconds"] = round(age, 1)
            entry["is_live"] = (age <= live_max_age_sec)
        if entry["is_live"]:
            live_count += 1

    return {
        "reachable": True,
        "server_id": server_id,
        "live_count": live_count,
        "stations": stations,
    }
