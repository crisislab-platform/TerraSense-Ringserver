"""
stdlib_server.py — Zero-Dependency Standard-Library HTTP Server for TerraSense Hub
==================================================================================
Exposes the exact same `HubController` endpoints as `app.py` (FastAPI) using only
Python's built-in `http.server.ThreadingHTTPServer`. Useful for lightweight or
offline environments and standalone testing without external packages.

Run:
  python3 -m stationxml_service.stdlib_server
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.parse

from .config import HubSettings
from .controller import HubController, _json_resp
from .xml_store import MAX_XML_BYTES


def make_stdlib_server(settings: HubSettings | None = None) -> ThreadingHTTPServer:
    cfg = settings or HubSettings.from_env()
    ctrl = HubController(cfg)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _base_url(self) -> str:
            host_hdr = self.headers.get("Host") or f"{cfg.host}:{self.server.server_port}"
            return f"http://{host_hdr}"

        def _send(self, result: tuple[int, str, bytes, dict]) -> None:
            status, ctype, body, extra = result
            self.send_response(status)
            if status != 204:
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if status != 204 and body:
                self.wfile.write(body)

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            q = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query, keep_blank_values=True).items()}

            if path == "/":
                return self._send(ctrl.handle_portal(self._base_url()))
            if path == "/healthz":
                return self._send(ctrl.handle_healthz())
            if path == "/api/v1/stations":
                return self._send(ctrl.handle_list_stations())
            if path == "/fdsnws/station/1/version":
                return self._send(ctrl.handle_fdsnws_version())
            if path == "/fdsnws/station/1/application.wadl":
                return self._send(ctrl.handle_fdsnws_wadl(self._base_url()))
            if path == "/fdsnws/station/1/query":
                return self._send(ctrl.handle_fdsnws_query(q))

            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/")
            if path == "/api/v1/stationxml":
                api_key = self.headers.get("X-API-Key", "")
                if not ctrl.check_api_key(api_key):
                    return self._send(_json_resp(401, {"detail": "Invalid or missing X-API-Key header"}))
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    return self._send(_json_resp(400, {"detail": "Invalid Content-Length header"}))
                if length < 0 or length > MAX_XML_BYTES:
                    return self._send(
                        _json_resp(413, {"detail": f"StationXML exceeds {MAX_XML_BYTES} bytes limit"})
                    )
                body = self.rfile.read(length) if length > 0 else b""
                return self._send(ctrl.handle_upload_stationxml(body, api_key))
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self):
            parsed = urllib.parse.urlsplit(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 5 and parts[:3] == ["api", "v1", "stationxml"]:
                api_key = self.headers.get("X-API-Key", "")
                return self._send(ctrl.handle_delete_stationxml(parts[3], parts[4], api_key))
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer((cfg.host, cfg.port), Handler)
    srv.controller = ctrl
    return srv


if __name__ == "__main__":
    cfg = HubSettings.from_env()
    server = make_stdlib_server(cfg)
    print(f"TerraSense FDSN StationXML Service listening on http://{cfg.host}:{server.server_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()

