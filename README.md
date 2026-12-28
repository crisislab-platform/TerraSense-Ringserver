# TerraSense-Ringserver — Central SeedLink & FDSN StationXML Hub

Central seismic data collection and distribution hub for **CrisisLab / TerraSense EEW Sensors**.  
Designed to run identically on a **Raspberry Pi 4** (for local lab testing) or an **Ubuntu Cloud VM** (for multi-site production deployment behind a public IP / DNS domain such as `seedlink.terrasense.org.lk`).

---

## System Architecture

```mermaid
flowchart LR
    subgraph SENSORS["Field EEW Sensors (Behind Any Wi-Fi / 4G NAT)"]
        S1["Sensor CL.CVGSA"]
        S2["Sensor CL.CP0IZ"]
    end

    subgraph HUB["TerraSense-Ringserver Hub (Pi 4 or Cloud VM)"]
        RS["EarthScope Ringserver v4 — DataLink :16000 | SeedLink :18000 | Multi-Day Ring Buffer"]
        WS["TerraSense FDSN StationWS v1.1 — HTTP :8080 (/fdsnws/station/1/query & Web Portal)"]
        RS -.->|"Live stream status (:18080)"| WS
    end

    subgraph CLIENTS["Partners & Seismic Software (No VPN Needed)"]
        SC["SeisComP (seedlink chain + import_inv)"]
        OB["Python ObsPy (fdsn.Client + EasySeedLinkClient)"]
        SW["USGS Swarm / slinktool"]
    end

    S1 ==>|"1. Outbound Waveforms (TCP :16000)"| RS
    S2 ==>|"1. Outbound Waveforms (TCP :16000)"| RS
    S1 ==>|"2. StationXML Push (HTTP :8080)"| WS
    S2 ==>|"2. StationXML Push (HTTP :8080)"| WS

    RS ==>|"Standard SeedLink (:18000)"| SC
    RS ==>|"Standard SeedLink (:18000)"| OB
    RS ==>|"Standard SeedLink (:18000)"| SW
    WS ==>|"FDSN StationXML v1.2 (:8080)"| SC
    WS ==>|"FDSN StationXML v1.2 (:8080)"| OB
```

---

## Repository Structure

```text
TerraSense-Ringserver/
├── config/
│   ├── ring.conf.template        # EarthScope Ringserver v4 config template
│   └── hub.env.example           # Environment template for the FDSN StationXML service
├── stationxml_service/           # Modular FastAPI FDSN StationWS v1.1 & Web Portal
│   ├── config.py                 # Environment settings loader
│   ├── xml_store.py              # StationXML v1.2 validator, storage & FDSN query/merge engine
│   ├── ringserver_probe.py       # Non-blocking Ringserver live stream health probe
│   ├── portal.py                 # Clean HTML status & XML download portal
│   ├── app.py                    # FastAPI routes (/fdsnws/station/1/*, /api/v1/stationxml, /)
│   └── requirements.txt          # Python dependencies
├── systemd/
│   ├── ringserver.service        # Auto-start systemd unit for EarthScope Ringserver
│   └── terrasense-fdsnws.service # Auto-start systemd unit for FDSN StationXML service
├── scripts/
│   ├── install_hub.sh            # One-command installer for Raspberry Pi OS & Ubuntu
│   ├── health_check.sh           # CLI service & live stream diagnostic check
│   └── push_stationxml.py        # Helper CLI to upload XML from a file or directly from a sensor
└── tests/
    └── test_fdsnws_service.py    # End-to-end test suite (including ObsPy FDSN Client verification)
```

---

## Quick Start: Manual Install & Test on Raspberry Pi 4 (or Cloud VM)

### 1. Clone & Run the One-Command Installer
*(Note: If you currently have an older manual `ringserver` process running in a terminal on port `16000`/`18000`, stop it with `Ctrl+C` first so the new `systemd` service can bind those ports cleanly.)*

```bash
git clone https://github.com/crisislab-platform/TerraSense-Ringserver.git
cd TerraSense-Ringserver

# On a Pi 4 SD card (1 GB ring buffer holds ~7 days for 1 sensor / ~3.5 days for 2 sensors):
sudo ./scripts/install_hub.sh --ring-size 1G

# (For a Production Cloud VM with 10+ sensors and >= 3-7 day retention):
# sudo ./scripts/install_hub.sh --ring-size 6G --public-host seedlink.terrasense.org.lk --enable-ufw
```

At the end of installation, `install_hub.sh` prints:
* Your **DataLink Ingest Address** (`<HUB_IP>:16000`)
* Your **SeedLink Output Address** (`<HUB_IP>:18000`)
* Your **Web Portal & FDSN URL** (`http://<HUB_IP>:8080/`)
* Your generated **Sensor Upload API Key** (`X-API-Key`, also saved in `/etc/terrasense-hub/hub.env`)

---

### 2. Point Your EEW Sensor (`v2.3.0-seedlink`+) to the Hub
In the Sensor Web UI (**Settings → Network → DataLink Ringserver Push**) or via SSH on the sensor:
```bash
sudo eew-set-datalink <HUB_IP> 16000 --backfill-hours 12
```

---

### 3. Register the Sensor's StationXML on the Hub
Until automatic firmware push (Step 2) is flashed to the sensor, you can pull the real `StationXML` straight from your sensor on the LAN and upload it into the Hub in **one command** from the Pi 4:

```bash
python3 scripts/push_stationxml.py --from-sensor http://<SENSOR_IP> --hub http://127.0.0.1:8080
```
*(When run on the Hub itself, `push_stationxml.py` automatically reads the `X-API-Key` from `/etc/terrasense-hub/hub.env`. From another machine, pass `--api-key <YOUR_KEY>`.)*

---

### 4. Verify Everything Is Working

1. **Run the CLI health check on the Pi 4:**
   ```bash
   ./scripts/health_check.sh
   ```
2. **Open the Web Portal in your browser:**
   * Visit **`http://<HUB_IP>:8080/`**
   * You will see your station (`CL.CVGSA`) marked **`STREAMING LIVE`**, its GPS coordinates, channels (`ENZ, ENN, ENE`), a **Download XML** button, and a **Download All Stations XML** button!
3. **Test Standard FDSN Queries (ObsPy & SeisComP compatible):**
   ```bash
   # FDSN text summary of all stations
   curl "http://<HUB_IP>:8080/fdsnws/station/1/query?level=station&format=text"

   # Combined FDSN StationXML v1.2 with full instrument responses for SeisComP
   curl -fLo CL_inventory.xml "http://<HUB_IP>:8080/fdsnws/station/1/query?network=CL&level=response"
   ```
4. **Test From Python With Official ObsPy FDSN + SeedLink Clients:**
   ```python
   from obspy.clients.fdsn import Client
   from obspy.clients.seedlink.easyseedlink import create_client

   # Auto-discovers /fdsnws/station/1/application.wadl and downloads StationXML
   fdsn = Client("http://<HUB_IP>:8080")
   inv = fdsn.get_stations(network="CL", level="response")
   print(inv)

   # Stream live waveforms from Ringserver SeedLink (:18000)
   sl = create_client("<HUB_IP>:18000", lambda tr: print(tr))
   sl.select_stream("CL", "CVGSA", "EN?")
   sl.run()
   ```

---

## Ring Buffer Sizing Reference (`--ring-size`)

`RingServer v4` uses `632 bytes` per 512-byte miniSEED packet (`~146 MB / day` per 3-channel 100 SPS sensor):

| Fleet Size | For >= 3 Days Retention | For ~7 Days Retention |
|---|---|---|
| **1–2 Sensors** (Pi 4 Test) | `1G` | `2G` |
| **10 Sensors** | `5G`–`6G` | `10G` |
| **25 Sensors** | `12G` | `25G` |

---

## Useful Service Commands

```bash
# Check status
sudo systemctl status ringserver terrasense-fdsnws

# Tail live logs
sudo journalctl -u ringserver -u terrasense-fdsnws -f

# Run automated test suite
.venv/bin/python tests/test_fdsnws_service.py
```
