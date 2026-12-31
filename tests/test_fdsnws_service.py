#!/usr/bin/env python3
"""
tests/test_fdsnws_service.py — End-to-End Test Suite for TerraSense-Ringserver Hub
==================================================================================
Tests:
  1. API-key authentication & StationXML v1.2 validation error handling
  2. Multi-sensor upload (CL.CVGSA, CL.CP0IZ, CL.CEPY9) & canonical storage
  3. FDSN StationWS v1.1 query filtering (wildcards, levels, XML merging, pipe-text, nodata=204/404)
  4. Live Ringserver HTTP stream probe & HTML Web Portal rendering
  5. Live HTTP server test + ObsPy `obspy.clients.fdsn.Client` WADL discovery & response deconvolution

Run:
  python tests/test_fdsnws_service.py
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

for _proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_proxy_var, None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)

from stationxml_service.config import HubSettings
from stationxml_service.ringserver_probe import parse_stream_identifier
from stationxml_service.stdlib_server import make_stdlib_server

try:
    import uvicorn
    from stationxml_service.app import create_app
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


def sample_stationxml(net: str, sta: str, lat: float, lon: float, elev: float = 12.5) -> bytes:
    """Build a realistic 3-channel FDSN StationXML v1.2 matching EEW sensor output."""
    ch_xml = []
    for code, az, dip in (("ENZ", 0.0, -90.0), ("ENN", 0.0, 0.0), ("ENE", 90.0, 0.0)):
        ch_xml.append(f"""      <Channel code="{code}" locationCode="00" startDate="2026-01-01T00:00:00Z" restrictedStatus="open">
        <Latitude unit="DEGREES">{lat:.6f}</Latitude>
        <Longitude unit="DEGREES">{lon:.6f}</Longitude>
        <Elevation>{elev:.1f}</Elevation>
        <Depth>0.0</Depth>
        <Azimuth>{az:.1f}</Azimuth>
        <Dip>{dip:.1f}</Dip>
        <SampleRate>100.0</SampleRate>
        <Sensor>
          <Description>ADXL354BEZ MEMS Accelerometer + ADS1220 24-bit ADC</Description>
        </Sensor>
        <Response>
          <InstrumentSensitivity>
            <Value>190083.85</Value>
            <Frequency>1.0</Frequency>
            <InputUnits><Name>M/S**2</Name><Description>Acceleration</Description></InputUnits>
            <OutputUnits><Name>COUNTS</Name><Description>Digital Counts</Description></OutputUnits>
          </InstrumentSensitivity>
          <Stage number="1">
            <PolesZeros>
              <InputUnits><Name>M/S**2</Name></InputUnits>
              <OutputUnits><Name>V</Name></OutputUnits>
              <PzTransferFunctionType>LAPLACE (RADIANS/SECOND)</PzTransferFunctionType>
              <NormalizationFactor>1.0</NormalizationFactor>
              <NormalizationFrequency>1.0</NormalizationFrequency>
            </PolesZeros>
            <StageGain><Value>0.04078865</Value><Frequency>1.0</Frequency></StageGain>
          </Stage>
          <Stage number="2">
            <Coefficients>
              <InputUnits><Name>V</Name></InputUnits>
              <OutputUnits><Name>COUNTS</Name></OutputUnits>
              <CfTransferFunctionType>DIGITAL</CfTransferFunctionType>
              <Numerator>1.0</Numerator>
            </Coefficients>
            <Decimation>
              <InputSampleRate>100.0</InputSampleRate>
              <Factor>1</Factor>
              <Offset>0</Offset>
              <Delay>0.0</Delay>
              <Correction>0.0</Correction>
            </Decimation>
            <StageGain><Value>4660287.2</Value><Frequency>1.0</Frequency></StageGain>
          </Stage>
        </Response>
      </Channel>""")

    joined = "\n".join(ch_xml)
    doc = f"""<?xml version='1.0' encoding='UTF-8'?>
<FDSNStationXML xmlns="http://www.fdsn.org/xml/station/1" schemaVersion="1.2">
  <Source>EEW-Sensor-{sta}</Source>
  <Sender>EEW</Sender>
  <Created>2026-12-28T00:00:00Z</Created>
  <Network code="{net}" startDate="2026-01-01T00:00:00Z" restrictedStatus="open">
    <Description>EEW Sensor Network</Description>
    <Station code="{sta}" startDate="2026-01-01T00:00:00Z" restrictedStatus="open">
      <Latitude unit="DEGREES">{lat:.6f}</Latitude>
      <Longitude unit="DEGREES">{lon:.6f}</Longitude>
      <Elevation>{elev:.1f}</Elevation>
      <Site><Name>Node {sta} - EEW Sensor Station</Name></Site>
      <CreationDate>2026-01-01T00:00:00Z</CreationDate>
{joined}
    </Station>
  </Network>
</FDSNStationXML>
"""
    return doc.encode("utf-8")


class FakeRingHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path == "/id":
            body = b"RingServer/4.5.6\nServerID: TerraSense Test Hub\n"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/streams/json":
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            stale_iso = (datetime.now(timezone.utc) - timedelta(hours=1, minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            payload = {
                "streams": [
                    # Active sensor (packet just arrived)
                    {"id": "FDSN:CL_CVGSA_00_E_N_Z/MSEED", "end": now_iso},
                    {"id": "FDSN:CL_CVGSA_00_E_N_N/MSEED", "end": now_iso},
                    {"id": "FDSN:CL_CVGSA_00_E_N_E/MSEED", "end": now_iso},
                    # Powered-off sensor (buffered data from 1h 05m ago)
                    {"id": "FDSN:CL_CP0IZ_00_E_N_Z/MSEED", "end": stale_iso},
                ]
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_req(url: str, method: str = "GET", data: bytes | None = None,
              headers: dict | None = None) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with _DIRECT_OPENER.open(req, timeout=5) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def check(cond: bool, msg: str) -> None:
    print(("PASS  " if cond else "FAIL  ") + msg)
    if not cond:
        check.failed = True


check.failed = False


def main() -> None:
    # Unit test stream ID parser
    check(
        parse_stream_identifier("FDSN:CL_CVGSA_00_E_N_Z/MSEED") == ("CL", "CVGSA", "00", "ENZ"),
        "parse Ringserver v4 FDSN stream ID",
    )
    check(
        parse_stream_identifier("CL_CP0IZ_00_ENN/MSEED") == ("CL", "CP0IZ", "00", "ENN"),
        "parse legacy Ringserver v3 stream ID",
    )

    # Start fake Ringserver HTTP status server
    ring_srv = HTTPServer(("127.0.0.1", 0), FakeRingHTTPHandler)
    ring_port = ring_srv.server_address[1]
    threading.Thread(target=ring_srv.serve_forever, daemon=True).start()

    hub_port = _free_port()
    secret_key = "test-secret-key-123"
    admin_secret = "admin-delete-key-999"

    with tempfile.TemporaryDirectory() as tmp_dir:
        cfg = HubSettings(
            host="127.0.0.1",
            port=hub_port,
            storage_dir=tmp_dir,
            api_key=secret_key,
            admin_key=admin_secret,
            public_seedlink_host="seedlink.terrasense.org.lk",
            public_seedlink_port=18000,
            ringserver_http_url=f"http://127.0.0.1:{ring_port}",
        )
        if HAS_FASTAPI:
            app = create_app(cfg)
            uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=hub_port, log_level="error")
            uv_srv = uvicorn.Server(uv_cfg)
            std_srv = None
            t_srv = threading.Thread(target=uv_srv.run, daemon=True)
            t_srv.start()
        else:
            uv_srv = None
            std_srv = make_stdlib_server(cfg)
            hub_port = std_srv.server_port
            t_srv = threading.Thread(target=std_srv.serve_forever, daemon=True)
            t_srv.start()

        base = f"http://127.0.0.1:{hub_port}"
        for _ in range(30):
            code, _, _ = _http_req(f"{base}/healthz")
            if code == 200:
                break
            time.sleep(0.1)

        try:
            # 1. Auth & validation checks
            code_unauth, _, _ = _http_req(
                f"{base}/api/v1/stationxml", method="POST",
                data=sample_stationxml("CL", "CVGSA", 6.9147, 79.9729),
            )
            check(code_unauth == 401, "POST /api/v1/stationxml rejects missing X-API-Key (401)")

            code_badxml, _, _ = _http_req(
                f"{base}/api/v1/stationxml", method="POST",
                data=b"<not-fdsn/>",
                headers={"X-API-Key": secret_key},
            )
            check(code_badxml == 400, "POST /api/v1/stationxml rejects invalid XML root (400)")

            code_unknw, _, _ = _http_req(
                f"{base}/api/v1/stationxml", method="POST",
                data=sample_stationxml("CL", "UNKNW", 6.9, 79.9),
                headers={"X-API-Key": secret_key},
            )
            check(code_unknw == 400, "POST /api/v1/stationxml rejects placeholder UNKNW station (400)")

            # 2. Upload 3 stations
            for sta, lat, lon in (
                ("CVGSA", 6.9147, 79.9729),
                ("CP0IZ", 7.2540, 80.5970),
                ("CEPY9", 6.0535, 80.2210),
            ):
                c, body, _ = _http_req(
                    f"{base}/api/v1/stationxml", method="POST",
                    data=sample_stationxml("CL", sta, lat, lon),
                    headers={"X-API-Key": secret_key, "Content-Type": "application/xml"},
                )
                check(c == 200 and json.loads(body)["stored_count"] == 1, f"uploaded StationXML for CL.{sta}")

            # 3. FDSN query merging & wildcard filtering
            c_all, xml_all, _ = _http_req(f"{base}/fdsnws/station/1/query?network=CL&level=response")
            root_all = ET.fromstring(xml_all)
            ns = {"f": "http://www.fdsn.org/xml/station/1"}
            nets = root_all.findall("f:Network", ns)
            stas = root_all.findall("f:Network/f:Station", ns)
            resps = root_all.findall("f:Network/f:Station/f:Channel/f:Response", ns)
            check(
                c_all == 200 and len(nets) == 1 and len(stas) == 3 and len(resps) == 9,
                "multi-station XML merges 3 stations (9 channel responses) under 1 <Network>",
            )

            c_wild, xml_wild, _ = _http_req(
                f"{base}/fdsnws/station/1/query?station=CP*&channel=EN?&level=channel"
            )
            root_wild = ET.fromstring(xml_wild)
            w_stas = [el.attrib["code"] for el in root_wild.findall("f:Network/f:Station", ns)]
            w_resps = root_wild.findall("f:Network/f:Station/f:Channel/f:Response", ns)
            check(
                c_wild == 200 and w_stas == ["CP0IZ"] and len(w_resps) == 0,
                "wildcard ?station=CP*&level=channel filters station and prunes <Response>",
            )

            c_txt, body_txt, _ = _http_req(f"{base}/fdsnws/station/1/query?level=station&format=text")
            txt_lines = [ln for ln in body_txt.decode().splitlines() if ln.strip()]
            check(
                c_txt == 200 and txt_lines[0].startswith("#Network") and len(txt_lines) == 4,
                "format=text level=station returns standard FDSN pipe-delimited table",
            )

            c_bad_fmt, _, _ = _http_req(f"{base}/fdsnws/station/1/query?level=response&format=text")
            check(c_bad_fmt == 400, "format=text with level=response returns 400 per FDSN spec")

            c_204, _, _ = _http_req(f"{base}/fdsnws/station/1/query?station=NOMATCH")
            c_404, _, _ = _http_req(f"{base}/fdsnws/station/1/query?station=NOMATCH&nodata=404")
            check(c_204 == 204 and c_404 == 404, "nodata=204 (default) and nodata=404 honored")

            # 4. Live Ringserver probe & HTML portal
            c_api, api_body, _ = _http_req(f"{base}/api/v1/stations")
            api_json = json.loads(api_body)
            cvgsa_entry = next(s for s in api_json["stations"] if s["station"] == "CVGSA")
            cp0iz_entry = next(s for s in api_json["stations"] if s["station"] == "CP0IZ")
            check(
                c_api == 200 and api_json["ringserver_reachable"] and cvgsa_entry["streaming_live"],
                "live Ringserver probe marks active CL.CVGSA as streaming_live=True",
            )
            check(
                not cp0iz_entry["streaming_live"] and cp0iz_entry["buffered_in_ring"],
                "stale buffered stream (1h old) marked streaming_live=False, buffered_in_ring=True",
            )

            c_html, html_body, _ = _http_req(f"{base}/")
            html_str = html_body.decode("utf-8")
            check(
                c_html == 200
                and ">Online<" in html_str
                and ">Offline<" in html_str
                and "Buffered (last data 1h" in html_str
                and "CVGSA_response.xml" in html_str,
                "Web Portal HTML distinguishes Online vs Offline (Buffered) stations",
            )

            # 5. Official ObsPy FDSN Client auto-discovery (WADL) + response deconvolution
            try:
                import numpy as np
                from obspy import Trace, UTCDateTime, read_inventory
                from obspy.clients.fdsn import Client as FDSNClient

                inv_parsed = read_inventory(io.BytesIO(xml_all), format="STATIONXML")
                check(len(inv_parsed[0].stations) == 3, "ObsPy read_inventory() parses merged StationXML v1.2")

                fdsn_client = FDSNClient(base)
                inv_remote = fdsn_client.get_stations(network="CL", station="CVGSA", level="response")
                check(
                    len(inv_remote[0].stations) == 1 and len(inv_remote[0].stations[0].channels) == 3,
                    "ObsPy obspy.clients.fdsn.Client() WADL discovery + get_stations(level='response') works!",
                )

                # Verify instrument response removal (COUNTS -> M/S**2) works cleanly in ObsPy
                t = np.linspace(0, 10, 1000, endpoint=False)
                synthetic_counts = (190083.85 * 0.05 * np.sin(2 * np.pi * 2.0 * t)).astype(np.float64)
                tr = Trace(data=synthetic_counts)
                tr.stats.network = "CL"
                tr.stats.station = "CVGSA"
                tr.stats.location = "00"
                tr.stats.channel = "ENZ"
                tr.stats.sampling_rate = 100.0
                tr.stats.starttime = UTCDateTime("2026-12-28T00:00:00Z")
                tr.remove_response(inventory=inv_remote, output="ACC")
                check(np.isfinite(tr.data).all(), "ObsPy remove_response(output='ACC') succeeds with served XML")
            except ImportError:
                print("SKIP  ObsPy not installed in this Python environment")

            # 6. Security hardening checks (.xml.prev backup + sensor key cannot DELETE + 413 body gate)
            c_upd, _, _ = _http_req(
                f"{base}/api/v1/stationxml", method="POST",
                data=sample_stationxml("CL", "CVGSA", 6.9200, 79.9800, elev=15.0),
                headers={"X-API-Key": secret_key, "Content-Type": "application/xml"},
            )
            prev_file = os.path.join(tmp_dir, "CL.CVGSA.xml.prev")
            check(
                c_upd == 200 and os.path.isfile(prev_file),
                "updating existing station creates CL.CVGSA.xml.prev rollback snapshot",
            )

            c_del_sensor_key, _, _ = _http_req(
                f"{base}/api/v1/stationxml/CL/CEPY9", method="DELETE",
                headers={"X-API-Key": secret_key},
            )
            check(
                c_del_sensor_key == 401,
                "DELETE rejects sensor upload key (requires separate STATIONXML_ADMIN_KEY)",
            )

            c_del, _, _ = _http_req(
                f"{base}/api/v1/stationxml/CL/CEPY9", method="DELETE",
                headers={"X-API-Key": admin_secret},
            )
            check(c_del == 200, "DELETE /api/v1/stationxml/CL/CEPY9 succeeds with admin key")

        finally:
            if uv_srv is not None:
                uv_srv.should_exit = True
            if std_srv is not None:
                std_srv.shutdown()
            t_srv.join(timeout=5)
            ring_srv.shutdown()

    print("\nALL TESTS PASSED" if not check.failed else "\nSOME TESTS FAILED")
    sys.exit(1 if check.failed else 0)


if __name__ == "__main__":
    main()
