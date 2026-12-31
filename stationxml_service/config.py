"""
config.py — Typed runtime configuration for the TerraSense FDSN StationXML Service.
"""

from dataclasses import dataclass
import os


@dataclass
class HubSettings:
    host: str = "0.0.0.0"
    port: int = 8080
    storage_dir: str = "./data/stationxml"
    api_key: str = ""
    admin_key: str = ""
    public_seedlink_host: str = "seedlink.terrasense.org.lk"
    public_seedlink_port: int = 18000
    ringserver_http_url: str = "http://127.0.0.1:18080"
    fdsn_source: str = "TerraSense Seismic Network"
    fdsn_sender: str = "CrisisLab-TerraSense"

    @classmethod
    def from_env(cls) -> "HubSettings":
        return cls(
            host=os.environ.get("FDSNWS_HOST", "0.0.0.0"),
            port=int(os.environ.get("FDSNWS_PORT", "8080")),
            storage_dir=os.environ.get("STATIONXML_STORAGE_DIR", "./data/stationxml"),
            api_key=os.environ.get("STATIONXML_API_KEY", "").strip(),
            admin_key=os.environ.get("STATIONXML_ADMIN_KEY", "").strip(),
            public_seedlink_host=os.environ.get("PUBLIC_SEEDLINK_HOST", "seedlink.terrasense.org.lk").strip(),
            public_seedlink_port=int(os.environ.get("PUBLIC_SEEDLINK_PORT", "18000")),
            ringserver_http_url=os.environ.get("RINGSERVER_HTTP_URL", "http://127.0.0.1:18080").strip().rstrip("/"),
            fdsn_source=os.environ.get("FDSN_SOURCE", "TerraSense Seismic Network").strip(),
            fdsn_sender=os.environ.get("FDSN_SENDER", "CrisisLab-TerraSense").strip(),
        )

