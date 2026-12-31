"""
xml_store.py — FDSN StationXML v1.2 Validator, Disk Store & Query Engine
========================================================================
Stores one canonical StationXML file per `<NETWORK>.<STATION>` on disk and
serves standards-compliant FDSN Station Web Service v1.1 (`fdsnws-station`)
queries in both `xml` and pipe-delimited `text` formats.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import fnmatch
import json
import os
import re
import threading
import xml.etree.ElementTree as ET

FDSN_NS = "http://www.fdsn.org/xml/station/1"
Q_NS = f"{{{FDSN_NS}}}"
ET.register_namespace("", FDSN_NS)

MAX_XML_BYTES = 5 * 1024 * 1024  # 5 MiB safety cap per upload
_CODE_RE = re.compile(r"^[A-Z0-9]{1,8}$")
VALID_LEVELS = ("network", "station", "channel", "response")
VALID_FORMATS = ("xml", "text")


class StationXMLValidationError(ValueError):
    """Raised when an uploaded StationXML document is malformed or invalid."""


def _q(tag: str) -> str:
    return f"{Q_NS}{tag}"


def _local_name(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _normalize_namespace(elem: ET.Element) -> None:
    """Ensure all tags live in the FDSN StationXML v1 namespace."""
    for node in elem.iter():
        node.tag = _q(_local_name(node.tag))


def _child_text(parent: ET.Element | None, tag: str, default: str = "") -> str:
    if parent is None:
        return default
    el = parent.find(_q(tag))
    if el is None or el.text is None:
        return default
    return el.text.strip()


def _child_float(parent: ET.Element | None, tag: str, default: float = 0.0) -> float:
    txt = _child_text(parent, tag, "")
    if not txt:
        return default
    try:
        return float(txt)
    except ValueError:
        return default


def _parse_iso_utc(val: str) -> datetime | None:
    if not val:
        return None
    cleaned = val.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def fdsn_wildcard_match(value: str, pattern_csv: str | None, empty_token: str = "") -> bool:
    """
    Match an FDSN identifier against a comma-separated pattern list supporting
    `*` and `?` wildcards (and `--` for empty location codes per FDSN spec).
    """
    if not pattern_csv:
        return True
    val_u = value.strip().upper()
    for raw_pat in pattern_csv.split(","):
        pat = raw_pat.strip().upper()
        if not pat:
            continue
        if empty_token and pat == empty_token and val_u == "":
            return True
        if fnmatch.fnmatchcase(val_u, pat):
            return True
    return False


class StationXMLStore:
    """Thread-safe file-backed repository of per-station FDSN StationXML files."""

    def __init__(self, storage_dir: str, source: str = "TerraSense Seismic Network",
                 sender: str = "CrisisLab-TerraSense"):
        self.storage_dir = os.path.abspath(storage_dir)
        self.source = source
        self.sender = sender
        self._lock = threading.RLock()
        os.makedirs(self.storage_dir, exist_ok=True)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _xml_path(self, net: str, sta: str) -> str:
        return os.path.join(self.storage_dir, f"{net.upper()}.{sta.upper()}.xml")

    def _meta_path(self, net: str, sta: str) -> str:
        return os.path.join(self.storage_dir, f"{net.upper()}.{sta.upper()}.meta.json")

    @staticmethod
    def _atomic_write_bytes(path: str, data: bytes) -> None:
        tmp = f"{path}.tmp.{os.getpid()}"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)

    @staticmethod
    def _extract_station_meta(net_el: ET.Element, sta_el: ET.Element, updated_iso: str) -> dict:
        net_code = net_el.attrib.get("code", "").strip().upper()
        sta_code = sta_el.attrib.get("code", "").strip().upper()
        lat = _child_float(sta_el, "Latitude", 0.0)
        lon = _child_float(sta_el, "Longitude", 0.0)
        elev = _child_float(sta_el, "Elevation", 0.0)
        site_el = sta_el.find(_q("Site"))
        site_name = _child_text(site_el, "Name", sta_code)

        channels = []
        for ch_el in sta_el.findall(_q("Channel")):
            ch_code = ch_el.attrib.get("code", "").strip().upper()
            loc_code = ch_el.attrib.get("locationCode", "").strip()
            srate = _child_float(ch_el, "SampleRate", 0.0)
            sensor_el = ch_el.find(_q("Sensor"))
            sensor_desc = _child_text(sensor_el, "Description", "")
            resp_el = ch_el.find(_q("Response"))
            inst_sens = resp_el.find(_q("InstrumentSensitivity")) if resp_el is not None else None
            scale = _child_text(inst_sens, "Value", "")
            scale_freq = _child_text(inst_sens, "Frequency", "")
            in_units_el = inst_sens.find(_q("InputUnits")) if inst_sens is not None else None
            scale_units = _child_text(in_units_el, "Name", "")

            channels.append({
                "code": ch_code,
                "location": loc_code,
                "sample_rate": srate,
                "latitude": _child_float(ch_el, "Latitude", lat),
                "longitude": _child_float(ch_el, "Longitude", lon),
                "elevation": _child_float(ch_el, "Elevation", elev),
                "depth": _child_float(ch_el, "Depth", 0.0),
                "azimuth": _child_float(ch_el, "Azimuth", 0.0),
                "dip": _child_float(ch_el, "Dip", 0.0),
                "sensor_description": sensor_desc,
                "scale": scale,
                "scale_freq": scale_freq,
                "scale_units": scale_units,
                "start_date": ch_el.attrib.get("startDate", ""),
                "end_date": ch_el.attrib.get("endDate", ""),
            })

        return {
            "network": net_code,
            "station": sta_code,
            "network_description": _child_text(net_el, "Description", "EEW Sensor Network"),
            "network_start_date": net_el.attrib.get("startDate", ""),
            "network_end_date": net_el.attrib.get("endDate", ""),
            "latitude": lat,
            "longitude": lon,
            "elevation": elev,
            "site_name": site_name,
            "start_date": sta_el.attrib.get("startDate", ""),
            "end_date": sta_el.attrib.get("endDate", ""),
            "channels": channels,
            "updated_at": updated_iso,
        }

    # ------------------------------------------------------------------
    # Write / Delete Operations
    # ------------------------------------------------------------------

    def upsert_stationxml(self, xml_bytes: bytes) -> list[dict]:
        """
        Validate an uploaded FDSN StationXML payload and persist each `<Station>`
        inside it as a canonical single-station XML + metadata index.
        Returns a list of station summary dicts that were stored.
        """
        if not xml_bytes or not xml_bytes.strip():
            raise StationXMLValidationError("Empty StationXML payload")
        if len(xml_bytes) > MAX_XML_BYTES:
            raise StationXMLValidationError(f"StationXML exceeds {MAX_XML_BYTES} bytes limit")

        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError as e:
            raise StationXMLValidationError(f"Malformed XML: {e}") from e

        if _local_name(root.tag) != "FDSNStationXML":
            raise StationXMLValidationError(
                f"Root element must be <FDSNStationXML>, got <{_local_name(root.tag)}>"
            )

        _normalize_namespace(root)
        schema_ver = root.attrib.get("schemaVersion", "1.2")
        src_text = _child_text(root, "Source", self.source)
        sender_text = _child_text(root, "Sender", self.sender)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        stored = []
        networks = root.findall(_q("Network"))
        if not networks:
            raise StationXMLValidationError("StationXML contains no <Network> element")

        with self._lock:
            for net_el in networks:
                net_code = net_el.attrib.get("code", "").strip().upper()
                if not _CODE_RE.match(net_code):
                    raise StationXMLValidationError(f"Invalid FDSN Network code: {net_code!r}")
                stations = net_el.findall(_q("Station"))
                if not stations:
                    raise StationXMLValidationError(f"Network {net_code} contains no <Station> element")

                for sta_el in stations:
                    sta_code = sta_el.attrib.get("code", "").strip().upper()
                    if not _CODE_RE.match(sta_code):
                        raise StationXMLValidationError(f"Invalid FDSN Station code: {sta_code!r}")
                    if sta_code == "UNKNW":
                        raise StationXMLValidationError("Station code 'UNKNW' is an unconfigured placeholder")

                    lat_el = sta_el.find(_q("Latitude"))
                    lon_el = sta_el.find(_q("Longitude"))
                    if lat_el is None or lon_el is None:
                        raise StationXMLValidationError(
                            f"Station {net_code}.{sta_code} is missing <Latitude> or <Longitude>"
                        )
                    lat = _child_float(sta_el, "Latitude", 999.0)
                    lon = _child_float(sta_el, "Longitude", 999.0)
                    if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
                        raise StationXMLValidationError(
                            f"Station {net_code}.{sta_code} has out-of-range coordinates ({lat}, {lon})"
                        )

                    # Build canonical single-station FDSNStationXML document
                    doc = ET.Element(_q("FDSNStationXML"), {"schemaVersion": schema_ver})
                    ET.SubElement(doc, _q("Source")).text = src_text
                    ET.SubElement(doc, _q("Sender")).text = sender_text
                    ET.SubElement(doc, _q("Created")).text = now_iso

                    net_copy = ET.SubElement(doc, _q("Network"), dict(net_el.attrib))
                    net_copy.attrib["code"] = net_code
                    desc_txt = _child_text(net_el, "Description", "")
                    if desc_txt:
                        ET.SubElement(net_copy, _q("Description")).text = desc_txt

                    sta_copy = copy.deepcopy(sta_el)
                    sta_copy.attrib["code"] = sta_code
                    net_copy.append(sta_copy)

                    ET.indent(doc, space="  ")
                    canonical_bytes = (
                        b"<?xml version='1.0' encoding='UTF-8'?>\n"
                        + ET.tostring(doc, encoding="utf-8", xml_declaration=False)
                        + b"\n"
                    )

                    meta = self._extract_station_meta(net_el, sta_copy, now_iso)
                    xml_path = self._xml_path(net_code, sta_code)
                    if os.path.isfile(xml_path):
                        try:
                            with open(xml_path, "rb") as prev_f:
                                prev_bytes = prev_f.read()
                            if prev_bytes and prev_bytes != canonical_bytes:
                                self._atomic_write_bytes(f"{xml_path}.prev", prev_bytes)
                        except OSError:
                            pass
                    self._atomic_write_bytes(xml_path, canonical_bytes)
                    self._atomic_write_bytes(
                        self._meta_path(net_code, sta_code),
                        json.dumps(meta, indent=2).encode("utf-8"),
                    )
                    stored.append(meta)

        return stored

    def delete_station(self, network: str, station: str) -> bool:
        net = network.strip().upper()
        sta = station.strip().upper()
        removed = False
        xml_p = self._xml_path(net, sta)
        with self._lock:
            for p in (xml_p, f"{xml_p}.prev", self._meta_path(net, sta)):
                if os.path.isfile(p):
                    os.remove(p)
                    removed = True
        return removed

    # ------------------------------------------------------------------
    # Read / Query Operations
    # ------------------------------------------------------------------

    def list_stations(self) -> list[dict]:
        """Return sorted metadata dicts for all registered stations."""
        items = []
        with self._lock:
            try:
                names = sorted(os.listdir(self.storage_dir))
            except OSError:
                return []
            for fname in names:
                if not fname.endswith(".meta.json"):
                    continue
                fpath = os.path.join(self.storage_dir, fname)
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        items.append(json.load(f))
                except Exception:
                    continue
        items.sort(key=lambda m: (m.get("network", ""), m.get("station", "")))
        return items

    def get_single_station_xml(self, network: str, station: str) -> bytes | None:
        p = self._xml_path(network, station)
        if not os.path.isfile(p):
            return None
        with self._lock:
            with open(p, "rb") as f:
                return f.read()

    def query(
        self,
        network: str | None = None,
        station: str | None = None,
        location: str | None = None,
        channel: str | None = None,
        level: str = "station",
        fmt: str = "xml",
        minlatitude: float | None = None,
        maxlatitude: float | None = None,
        minlongitude: float | None = None,
        maxlongitude: float | None = None,
        starttime: str | None = None,
        endtime: str | None = None,
    ) -> bytes | None:
        """
        Execute an FDSN StationWS 1.1 query and return UTF-8 bytes (`xml` or `text`),
        or `None` when zero stations/channels match (caller returns 204 or 404).
        """
        lvl = (level or "station").strip().lower()
        out_fmt = (fmt or "xml").strip().lower()
        if lvl not in VALID_LEVELS:
            raise StationXMLValidationError(f"Invalid level {level!r}; must be one of {VALID_LEVELS}")
        if out_fmt not in VALID_FORMATS:
            raise StationXMLValidationError(f"Invalid format {fmt!r}; must be one of {VALID_FORMATS}")
        if out_fmt == "text" and lvl == "response":
            raise StationXMLValidationError("format=text is not supported for level=response per FDSN spec")

        q_start = _parse_iso_utc(starttime) if starttime else None
        q_end = _parse_iso_utc(endtime) if endtime else None
        if starttime and q_start is None:
            raise StationXMLValidationError(f"Invalid starttime ISO-8601 value: {starttime!r}")
        if endtime and q_end is None:
            raise StationXMLValidationError(f"Invalid endtime ISO-8601 value: {endtime!r}")

        all_meta = self.list_stations()
        matched_stations: list[tuple[dict, list[dict]]] = []

        for meta in all_meta:
            net_code = meta.get("network", "")
            sta_code = meta.get("station", "")
            if not fdsn_wildcard_match(net_code, network):
                continue
            if not fdsn_wildcard_match(sta_code, station):
                continue

            lat = float(meta.get("latitude", 0.0))
            lon = float(meta.get("longitude", 0.0))
            if minlatitude is not None and lat < minlatitude:
                continue
            if maxlatitude is not None and lat > maxlatitude:
                continue
            if minlongitude is not None and lon < minlongitude:
                continue
            if maxlongitude is not None and lon > maxlongitude:
                continue

            sta_start = _parse_iso_utc(meta.get("start_date", ""))
            sta_end = _parse_iso_utc(meta.get("end_date", ""))
            if q_start and sta_end and sta_end < q_start:
                continue
            if q_end and sta_start and sta_start > q_end:
                continue

            # Filter channels when location/channel filters are specified or level >= channel
            ch_matches = []
            for ch in meta.get("channels", []):
                if not fdsn_wildcard_match(ch.get("location", ""), location, empty_token="--"):
                    continue
                if not fdsn_wildcard_match(ch.get("code", ""), channel):
                    continue
                ch_matches.append(ch)

            if (location or channel) and not ch_matches:
                continue
            if lvl in ("channel", "response") and not ch_matches:
                continue

            matched_stations.append((meta, ch_matches))

        if not matched_stations:
            return None

        if out_fmt == "text":
            return self._render_text(matched_stations, lvl)
        return self._render_merged_xml(matched_stations, lvl, location, channel)

    def _render_text(self, matched: list[tuple[dict, list[dict]]], lvl: str) -> bytes:
        lines: list[str] = []
        if lvl == "network":
            lines.append("#Network | Description | StartTime | EndTime | TotalStations")
            by_net: dict[str, dict] = {}
            for meta, _ in matched:
                nc = meta["network"]
                if nc not in by_net:
                    by_net[nc] = {
                        "desc": meta.get("network_description", "EEW Sensor Network"),
                        "start": meta.get("network_start_date", ""),
                        "end": meta.get("network_end_date", ""),
                        "count": 0,
                    }
                by_net[nc]["count"] += 1
            for nc, info in sorted(by_net.items()):
                lines.append(f"{nc}|{info['desc']}|{info['start']}|{info['end']}|{info['count']}")
        elif lvl == "station":
            lines.append("#Network | Station | Latitude | Longitude | Elevation | SiteName | StartTime | EndTime")
            for meta, _ in matched:
                lines.append(
                    f"{meta['network']}|{meta['station']}|{meta['latitude']:.6f}|"
                    f"{meta['longitude']:.6f}|{meta['elevation']:.1f}|{meta.get('site_name', '')}|"
                    f"{meta.get('start_date', '')}|{meta.get('end_date', '')}"
                )
        else:  # channel
            lines.append(
                "#Network | Station | Location | Channel | Latitude | Longitude | Elevation | "
                "Depth | Azimuth | Dip | SensorDescription | Scale | ScaleFreq | ScaleUnits | "
                "SampleRate | StartTime | EndTime"
            )
            for meta, ch_list in matched:
                for ch in ch_list:
                    lines.append(
                        f"{meta['network']}|{meta['station']}|{ch.get('location', '')}|{ch['code']}|"
                        f"{ch.get('latitude', 0.0):.6f}|{ch.get('longitude', 0.0):.6f}|"
                        f"{ch.get('elevation', 0.0):.1f}|{ch.get('depth', 0.0):.1f}|"
                        f"{ch.get('azimuth', 0.0):.1f}|{ch.get('dip', 0.0):.1f}|"
                        f"{ch.get('sensor_description', '')}|{ch.get('scale', '')}|"
                        f"{ch.get('scale_freq', '')}|{ch.get('scale_units', '')}|"
                        f"{ch.get('sample_rate', 0.0):g}|{ch.get('start_date', '')}|{ch.get('end_date', '')}"
                    )
        return ("\n".join(lines) + "\n").encode("utf-8")

    def _render_merged_xml(
        self,
        matched: list[tuple[dict, list[dict]]],
        lvl: str,
        location: str | None,
        channel: str | None,
    ) -> bytes:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        doc = ET.Element(_q("FDSNStationXML"), {"schemaVersion": "1.2"})
        ET.SubElement(doc, _q("Source")).text = self.source
        ET.SubElement(doc, _q("Sender")).text = self.sender
        ET.SubElement(doc, _q("Created")).text = now_iso

        net_elements: dict[str, ET.Element] = {}

        with self._lock:
            for meta, _ in matched:
                nc = meta["network"]
                sc = meta["station"]
                raw_xml = self.get_single_station_xml(nc, sc)
                if not raw_xml:
                    continue
                s_root = ET.fromstring(raw_xml)
                _normalize_namespace(s_root)
                s_net = s_root.find(_q("Network"))
                if s_net is None:
                    continue

                if nc not in net_elements:
                    net_el = ET.SubElement(doc, _q("Network"), dict(s_net.attrib))
                    desc_txt = _child_text(s_net, "Description", "")
                    if desc_txt:
                        ET.SubElement(net_el, _q("Description")).text = desc_txt
                    net_elements[nc] = net_el

                if lvl == "network":
                    continue

                s_sta = s_net.find(_q("Station"))
                if s_sta is None:
                    continue
                sta_copy = copy.deepcopy(s_sta)

                # Prune or filter <Channel> children according to `lvl` and channel selectors
                for ch_el in list(sta_copy.findall(_q("Channel"))):
                    if lvl == "station":
                        sta_copy.remove(ch_el)
                        continue
                    ch_code = ch_el.attrib.get("code", "")
                    loc_code = ch_el.attrib.get("locationCode", "")
                    if not fdsn_wildcard_match(loc_code, location, empty_token="--") or not fdsn_wildcard_match(ch_code, channel):
                        sta_copy.remove(ch_el)
                        continue
                    if lvl == "channel":
                        resp_el = ch_el.find(_q("Response"))
                        if resp_el is not None:
                            ch_el.remove(resp_el)

                net_elements[nc].append(sta_copy)

        ET.indent(doc, space="  ")
        return (
            b"<?xml version='1.0' encoding='UTF-8'?>\n"
            + ET.tostring(doc, encoding="utf-8", xml_declaration=False)
            + b"\n"
        )

