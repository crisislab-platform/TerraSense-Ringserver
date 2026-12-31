"""
controller.py — Framework-Agnostic Request Controller for TerraSense FDSN Hub
=============================================================================
Encapsulates all FDSN StationWS v1.1 protocol rules, API-key authentication,
WADL service discovery XML, and portal rendering in pure Python 3 standard
library code. Shared identically by both the FastAPI ASGI app (`app.py`) and
the zero-dependency HTTP server (`stdlib_server.py`).
"""

from __future__ import annotations

import hmac
import json

from .config import HubSettings
from .portal import render_portal_html
from .ringserver_probe import probe_ringserver_streams
from .xml_store import StationXMLStore, StationXMLValidationError

FDSNWS_VERSION = "1.1.0"


def build_wadl(base_url: str) -> str:
    """Return a valid FDSN StationWS 1.1 WADL document required by ObsPy Client()."""
    service_base = f"{base_url.rstrip('/')}/fdsnws/station/1"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<application xmlns="http://wadl.dev.java.net/2009/02">
  <resources base="{service_base}">
    <resource path="query">
      <method name="GET">
        <request>
          <param name="starttime" style="query" type="xs:dateTime"/>
          <param name="endtime" style="query" type="xs:dateTime"/>
          <param name="network" style="query" type="xs:string"/>
          <param name="station" style="query" type="xs:string"/>
          <param name="location" style="query" type="xs:string"/>
          <param name="channel" style="query" type="xs:string"/>
          <param name="minlatitude" style="query" type="xs:double"/>
          <param name="maxlatitude" style="query" type="xs:double"/>
          <param name="minlongitude" style="query" type="xs:double"/>
          <param name="maxlongitude" style="query" type="xs:double"/>
          <param name="level" style="query" type="xs:string" default="station"/>
          <param name="format" style="query" type="xs:string" default="xml"/>
          <param name="nodata" style="query" type="xs:int" default="204"/>
        </request>
        <response status="200 204 400 404 500">
          <representation mediaType="application/xml"/>
          <representation mediaType="text/plain"/>
        </response>
      </method>
    </resource>
    <resource path="version">
      <method name="GET">
        <response status="200">
          <representation mediaType="text/plain"/>
        </response>
      </method>
    </resource>
  </resources>
</application>
"""


def _json_resp(status: int, obj: dict) -> tuple[int, str, bytes, dict]:
    return (
        status,
        "application/json; charset=utf-8",
        json.dumps(obj).encode("utf-8"),
        {},
    )


def _opt_float(val: str | float | None, field_name: str) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError) as e:
        raise StationXMLValidationError(f"Invalid numeric value for {field_name}: {val!r}") from e


class HubController:
    """Core business & FDSN protocol handler."""

    def __init__(self, settings: HubSettings | None = None):
        self.cfg = settings or HubSettings.from_env()
        self.store = StationXMLStore(
            storage_dir=self.cfg.storage_dir,
            source=self.cfg.fdsn_source,
            sender=self.cfg.fdsn_sender,
        )

    def check_api_key(self, provided_key: str) -> bool:
        if not self.cfg.api_key:
            return True
        if not provided_key:
            return False
        return hmac.compare_digest(provided_key.strip(), self.cfg.api_key)

    def check_admin_key(self, provided_key: str) -> tuple[bool, int, str]:
        """
        Separate server-only authorization for destructive DELETE calls so the
        sensor enrolment/upload key embedded in firmware `.deb` packages cannot
        delete stations.
        """
        if not self.cfg.admin_key:
            return (
                False,
                403,
                "Station deletion requires STATIONXML_ADMIN_KEY on the server",
            )
        if not provided_key or not hmac.compare_digest(provided_key.strip(), self.cfg.admin_key):
            return (False, 401, "Invalid or missing admin X-API-Key header")
        return (True, 200, "")

    def handle_healthz(self) -> tuple[int, str, bytes, dict]:
        stations = self.store.list_stations()
        ring = probe_ringserver_streams(self.cfg.ringserver_http_url)
        return _json_resp(200, {
            "status": "ok",
            "fdsnws_version": FDSNWS_VERSION,
            "registered_stations": len(stations),
            "ringserver_reachable": ring["reachable"],
            "active_stream_stations": ring.get("live_count", 0),
            "buffered_stream_stations": len(ring["stations"]),
        })

    def handle_portal(self, base_url: str) -> tuple[int, str, bytes, dict]:
        stations = self.store.list_stations()
        ring = probe_ringserver_streams(self.cfg.ringserver_http_url)
        doc = render_portal_html(
            stations_meta=stations,
            ring_status=ring,
            seedlink_host=self.cfg.public_seedlink_host,
            seedlink_port=self.cfg.public_seedlink_port,
            fdsnws_base_url=base_url,
        )
        return (200, "text/html; charset=utf-8", doc.encode("utf-8"), {})

    def handle_upload_stationxml(self, body: bytes, api_key: str) -> tuple[int, str, bytes, dict]:
        if not self.check_api_key(api_key):
            return _json_resp(401, {"detail": "Invalid or missing X-API-Key header"})
        try:
            stored = self.store.upsert_stationxml(body)
        except StationXMLValidationError as e:
            return _json_resp(400, {"detail": str(e)})

        return _json_resp(200, {
            "status": "ok",
            "stored_count": len(stored),
            "stations": [
                {
                    "network": m["network"],
                    "station": m["station"],
                    "channels": [c["code"] for c in m.get("channels", [])],
                    "updated_at": m["updated_at"],
                }
                for m in stored
            ],
        })

    def handle_delete_stationxml(self, network: str, station: str,
                                 api_key: str) -> tuple[int, str, bytes, dict]:
        allowed, code, reason = self.check_admin_key(api_key)
        if not allowed:
            return _json_resp(code, {"detail": reason})
        if not self.store.delete_station(network, station):
            return _json_resp(404, {"detail": f"Station {network}.{station} not found"})
        return _json_resp(200, {
            "status": "deleted",
            "network": network.upper(),
            "station": station.upper(),
        })

    def handle_list_stations(self) -> tuple[int, str, bytes, dict]:
        stations = self.store.list_stations()
        ring = probe_ringserver_streams(self.cfg.ringserver_http_url)
        live_map = ring.get("stations", {})
        result = []
        for m in stations:
            key = f"{m['network']}.{m['station']}"
            live_info = live_map.get(key)
            result.append({
                **m,
                "streaming_live": bool(live_info and live_info.get("is_live")),
                "buffered_in_ring": bool(live_info),
                "latest_packet_utc": live_info.get("latest_utc", "") if live_info else "",
                "age_seconds": live_info.get("age_seconds") if live_info else None,
                "live_channels": live_info.get("channels", []) if live_info else [],
            })
        return _json_resp(200, {
            "count": len(result),
            "ringserver_reachable": ring["reachable"],
            "stations": result,
        })

    @staticmethod
    def handle_fdsnws_version() -> tuple[int, str, bytes, dict]:
        return (200, "text/plain; charset=utf-8", FDSNWS_VERSION.encode("utf-8"), {})

    @staticmethod
    def handle_fdsnws_wadl(base_url: str) -> tuple[int, str, bytes, dict]:
        return (200, "application/xml", build_wadl(base_url).encode("utf-8"), {})

    def handle_fdsnws_query(self, params: dict) -> tuple[int, str, bytes, dict]:
        def _pick(full: str, short: str = "") -> str | None:
            v = params.get(full)
            if v is None and short:
                v = params.get(short)
            return str(v) if v is not None else None

        raw_nodata = params.get("nodata", 204)
        try:
            nodata = int(raw_nodata)
        except (TypeError, ValueError):
            nodata = -1
        if nodata not in (204, 404):
            return (400, "text/plain; charset=utf-8", b"Error 400: nodata must be 204 or 404\n", {})

        eff_net = _pick("network", "net")
        eff_sta = _pick("station", "sta")
        eff_loc = _pick("location", "loc")
        eff_cha = _pick("channel", "cha")
        eff_start = _pick("starttime", "start")
        eff_end = _pick("endtime", "end")
        level = str(params.get("level", "station"))
        fmt = str(params.get("format", "xml"))

        try:
            payload = self.store.query(
                network=eff_net,
                station=eff_sta,
                location=eff_loc,
                channel=eff_cha,
                level=level,
                fmt=fmt,
                minlatitude=_opt_float(_pick("minlatitude", "minlat"), "minlatitude"),
                maxlatitude=_opt_float(_pick("maxlatitude", "maxlat"), "maxlatitude"),
                minlongitude=_opt_float(_pick("minlongitude", "minlon"), "minlongitude"),
                maxlongitude=_opt_float(_pick("maxlongitude", "maxlon"), "maxlongitude"),
                starttime=eff_start,
                endtime=eff_end,
            )
        except StationXMLValidationError as e:
            return (400, "text/plain; charset=utf-8", f"Error 400: {e}\n".encode("utf-8"), {})

        if payload is None:
            if nodata == 404:
                return (404, "text/plain; charset=utf-8", b"No matching station metadata found.\n", {})
            return (204, "text/plain; charset=utf-8", b"", {})

        if fmt.strip().lower() == "text":
            return (200, "text/plain; charset=utf-8", payload, {})

        fname = (
            f"{eff_sta.upper()}_response.xml"
            if eff_sta and "," not in eff_sta and "*" not in eff_sta and "?" not in eff_sta
            else "TerraSense_stations.xml"
        )
        return (
            200,
            "application/xml",
            payload,
            {"Content-Disposition": f'inline; filename="{fname}"'},
        )

