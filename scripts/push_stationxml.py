#!/usr/bin/env python3
"""
push_stationxml.py — Upload an FDSN StationXML file to the TerraSense Hub.

Can upload either:
  1. A local StationXML file (--file CVGSA_response.xml), OR
  2. Pull directly from a live EEW Sensor's HTTP endpoint (--from-sensor http://192.168.8.107)
     and push it straight to the Hub!

Uses only the Python 3 standard library (urllib) so it runs anywhere without pip packages.

Examples:
  python3 scripts/push_stationxml.py --from-sensor http://192.168.8.107 --hub http://127.0.0.1:8080 --api-key <KEY>
  python3 scripts/push_stationxml.py --file CVGSA_response.xml --hub http://192.168.8.100:8080 --api-key <KEY>
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def _read_hub_api_key_default() -> str:
    """Read STATIONXML_API_KEY from env or /etc/terrasense-hub/hub.env if available."""
    if os.environ.get("STATIONXML_API_KEY"):
        return os.environ["STATIONXML_API_KEY"]
    env_path = "/etc/terrasense-hub/hub.env"
    if os.path.isfile(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("STATIONXML_API_KEY="):
                        return line.split("=", 1)[1].strip()
        except OSError:
            pass
    return ""


def fetch_from_sensor(sensor_base_url: str, timeout: float = 10.0) -> bytes:
    url = sensor_base_url.rstrip("/")
    if not url.endswith("/api/metadata/stationxml"):
        url = f"{url}/api/metadata/stationxml"
    print(f"[+] Downloading StationXML from sensor: {url}")
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def push_to_hub(hub_base_url: str, xml_bytes: bytes, api_key: str = "", timeout: float = 10.0) -> dict:
    url = hub_base_url.rstrip("/") + "/api/v1/stationxml"
    headers = {"Content-Type": "application/xml; charset=utf-8"}
    if api_key:
        headers["X-API-Key"] = api_key
    req = urllib.request.Request(url, data=xml_bytes, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        return json.loads(body)


def main() -> None:
    p = argparse.ArgumentParser(description="Upload FDSN StationXML to TerraSense Hub")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--file", help="Path to local FDSN StationXML file (e.g. CVGSA_response.xml)")
    src.add_argument("--from-sensor", help="Base URL of an EEW Sensor (e.g. http://192.168.8.107)")
    p.add_argument("--hub", default="http://127.0.0.1:8080", help="TerraSense Hub URL (default: http://127.0.0.1:8080)")
    p.add_argument("--api-key", default=_read_hub_api_key_default(), help="Hub X-API-Key (reads /etc/terrasense-hub/hub.env if local)")
    args = p.parse_args()

    try:
        if args.file:
            with open(args.file, "rb") as f:
                xml_bytes = f.read()
        else:
            xml_bytes = fetch_from_sensor(args.from_sensor)

        result = push_to_hub(args.hub, xml_bytes, api_key=args.api_key)
        print("[+] StationXML registered on Hub successfully:")
        print("   ", json.dumps(result, indent=2))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        print(f"[!] HTTP {e.code} error from Hub: {detail}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"[!] Failed: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

