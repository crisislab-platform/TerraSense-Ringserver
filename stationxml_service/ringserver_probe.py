"""
ringserver_probe.py — Non-blocking live stream monitor for EarthScope Ringserver
================================================================================
Reads Ringserver's local HTTP status endpoints (/id and /streams) to enrich the
TerraSense Web Portal with live waveform streaming indicators per station.

Completely optional: if Ringserver is offline or unreachable (e.g. during local
development or unit testing), all functions return empty status gracefully.
"""

from __future__ import annotations

import re
import urllib.request
import json

# Matches either:
#   - Ringserver v4 FDSN Source ID: FDSN:CL_CVGSA_00_E_N_Z/MSEED
#   - Legacy Ringserver v3 ID:      CL_CVGSA_00_ENZ/MSEED
_FDSN_STREAM_RE = re.compile(
    r"^(?:FDSN:)?([A-Z0-9]{1,8})_([A-Z0-9]{1,8})_([A-Z0-9\-]{0,4})_([A-Z0-9_]+)(?:/[A-Z0-9]+)?$",
    re.IGNORECASE,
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


def _http_get_text(url: str, timeout: float = 1.5) -> str | None:
    try:
        req = urllib.request.Request(url, method="GET")
        # Bypass any system HTTP_PROXY when probing local Ringserver
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def probe_ringserver_streams(ringserver_http_url: str, timeout: float = 1.5) -> dict:
    """
    Query Ringserver's built-in HTTP monitoring port and return:
    `{"reachable": bool, "server_id": str, "stations": {"NET.STA": {...}}}`
    """
    if not ringserver_http_url:
        return {"reachable": False, "server_id": "", "stations": {}}

    base = ringserver_http_url.rstrip("/")
    id_text = _http_get_text(f"{base}/id", timeout=timeout)
    if id_text is None:
        return {"reachable": False, "server_id": "", "stations": {}}

    server_id = id_text.splitlines()[0].strip() if id_text.strip() else "RingServer"
    stations: dict[str, dict] = {}

    # Try JSON streams endpoint first (/streams/json or JSON response), then plain-text /streams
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
                    parsed = parse_stream_identifier(sid)
                    if not parsed:
                        continue
                    parsed_any = True
                    net, sta, loc, chan = parsed
                    key = f"{net}.{sta}"
                    entry = stations.setdefault(key, {
                        "network": net,
                        "station": sta,
                        "channels": [],
                        "latest_utc": "",
                    })
                    label = f"{loc}.{chan}" if loc else chan
                    if label not in entry["channels"]:
                        entry["channels"].append(label)
                    latest = str(item.get("end") or item.get("latest") or "")
                    if latest and latest > entry["latest_utc"]:
                        entry["latest_utc"] = latest
        except Exception:
            pass

    if not parsed_any:
        txt_body = _http_get_text(f"{base}/streams", timeout=timeout) or ""
        for line in txt_body.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            parsed = parse_stream_identifier(parts[0])
            if not parsed:
                continue
            net, sta, loc, chan = parsed
            key = f"{net}.{sta}"
            entry = stations.setdefault(key, {
                "network": net,
                "station": sta,
                "channels": [],
                "latest_utc": "",
            })
            label = f"{loc}.{chan}" if loc else chan
            if label not in entry["channels"]:
                entry["channels"].append(label)
            if len(parts) >= 3:
                entry["latest_utc"] = parts[-1]

    for entry in stations.values():
        entry["channels"].sort()

    return {
        "reachable": True,
        "server_id": server_id,
        "stations": stations,
    }
