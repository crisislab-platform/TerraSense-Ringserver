# TerraSense Ringserver

Central waveform and station metadata hub for the TerraSense / CrisisLab seismic network.

This repository packages two services that run side by side:

1. **EarthScope Ringserver v4** - accepts outbound miniSEED packets from field sensors over DataLink (`TCP 16000`) and serves real-time plus buffered streams to clients over SeedLink (`TCP 18000`).
2. **FDSN StationXML Service & Web Portal** - receives automatic StationXML v1.2 uploads from field sensors and serves them publicly through the standard FDSN Station Web Service API (`/fdsnws/station/1/query`) and a browser download page.

For production server setup, Nginx HTTPS configuration, and API key rotation, see [DEPLOYMENT.md](DEPLOYMENT.md).

## Architecture

Field sensors installed behind home routers or 4G networks push data outbound to this hub. External users connect only to the hub and do not need direct network or VPN access to the sensors.

```mermaid
flowchart LR
    Sensors["Field EEW Sensors"] -- "DataLink (TCP 16000)" --> Ring["EarthScope Ringserver v4"]
    Sensors -- "POST /api/v1/stationxml" --> FDSN["FDSN StationXML Service"]
    Ring -. "Stream status (127.0.0.1:18080)" .-> FDSN
    Ring -- "SeedLink (TCP 18000)" --> Clients["SeisComP / ObsPy / Swarm"]
    FDSN -- "GET /fdsnws/station/1/query" --> Clients
```

### Default Ports

| Port | Protocol | Access | Purpose |
| :--- | :--- | :--- | :--- |
| `16000` | TCP | Public inbound | Sensor DataLink waveform ingest |
| `18000` | TCP | Public inbound | Client SeedLink waveform streaming (read-only) |
| `8080` | TCP | Public or behind Nginx | FDSN StationXML service and web portal |
| `18080` | TCP | Localhost only | Internal Ringserver status endpoint |

## Repository Layout

- `config/ring.conf.template` - Ringserver v4 configuration template
- `config/hub.env.example` - Environment variables for the StationXML service
- `stationxml_service/` - FastAPI FDSN StationWS v1.1 implementation and web portal
- `systemd/` - Systemd unit files (`ringserver.service`, `terrasense-fdsnws.service`)
- `scripts/install_hub.sh` - Automated build and service installer (Ubuntu / Debian)
- `scripts/health_check.sh` - Service and active stream check
- `scripts/push_stationxml.py` - CLI utility for manual StationXML uploads
- `tests/test_fdsnws_service.py` - Automated unit and ObsPy integration tests

## Quick Start (Local or Lab Test)

Clone the repository and run the installer on Ubuntu or Raspberry Pi OS:

```bash
git clone https://github.com/crisislab-platform/TerraSense-Ringserver.git
cd TerraSense-Ringserver
sudo bash ./scripts/install_hub.sh --ring-size 1G
```

Check that both services are active:

```bash
bash ./scripts/health_check.sh
```

Point a sensor (`v2.4.x-seedlink` or newer) to the hub from the sensor Web UI (**Settings -> Network -> DataLink Ringserver**) or via SSH on the sensor:

```bash
sudo eew-set-datalink <HUB_IP> 16000 --http-port 8080 --api-key "<STATIONXML_API_KEY>"
```

Once connected, the sensor pushes both live waveforms (with up to 12 hours of local SD archive backfill) and its FDSN StationXML response file automatically.

## Accessing Data as a Client

### Web Portal

Open `http://<HUB_HOST>:8080/` (or `https://seedlink.terrasense.org.lk/` in production) to view active stations and download individual or combined StationXML files.

### FDSN StationXML Queries

```bash
# Text summary of registered stations
curl "http://<HUB_HOST>:8080/fdsnws/station/1/query?level=station&format=text"

# Download full network StationXML with instrument responses
curl -fLo CL_inventory.xml "http://<HUB_HOST>:8080/fdsnws/station/1/query?network=CL&level=response"
```

### SeisComP Inventory Import

```bash
seiscomp exec import_inv fdsnxml CL_inventory.xml
seiscomp update-config inventory
```

### Python (ObsPy)

```python
from obspy.clients.fdsn import Client
from obspy.clients.seedlink.easyseedlink import EasySeedLinkClient

fdsn = Client("http://<HUB_HOST>:8080")
inv = fdsn.get_stations(network="CL", level="response")
print(inv)

sl = EasySeedLinkClient("<HUB_HOST>:18000", autoconnect=False)
sl.conn.timeout = 20
sl.on_data = lambda tr: print(tr)
sl.connect()
sl.select_stream("CL", "*", "EN?")
sl.run()
```

## Ring Buffer Sizing

Ringserver v4 uses 632 bytes per 512-byte miniSEED record (roughly 146 MB per day for one 3-channel, 100 Hz sensor).

| Sensors | 3-4 Days Buffer | 7 Days Buffer |
| :--- | :--- | :--- |
| 1-2 sensors | `1G` | `2G` |
| 10 sensors | `6G` | `10G` |
| 25 sensors | `12G` | `25G` |

## Running Tests

```bash
.venv/bin/python tests/test_fdsnws_service.py
```
