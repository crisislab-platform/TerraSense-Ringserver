# Production Deployment Guide

Steps to deploy `TerraSense-Ringserver` on a shared Ubuntu/Debian VM, expose it under `seedlink.terrasense.org.lk`, and manage the sensor StationXML API key.

---

## 1. Pre-Deployment Checks

Run these checks first so existing services on the VM are not affected:

```bash
# Check free disk space in /var (Ringserver pre-allocates the ring buffer on disk)
df -h / /var

# Check available memory
free -h

# Check if ports 16000, 18000, 18080, or 8080 are already in use
sudo ss -tulpn | grep -E ':(80|443|8080|8090|16000|18000|18080)\b'

# Check OS firewall status
sudo ufw status
```

- If port `8080` is already used by another service, use `--fdsnws-port 8090` in Step 2.
- Do **not** pass `--enable-ufw` on a shared server if UFW is currently inactive, as enabling it may block ports used by other services.

---

## 2. Install the Hub

Install under `/opt/TerraSense-Ringserver`:

```bash
sudo mkdir -p /opt/TerraSense-Ringserver
sudo chown "$USER:$USER" /opt/TerraSense-Ringserver

git clone https://github.com/crisislab-platform/TerraSense-Ringserver.git /opt/TerraSense-Ringserver
cd /opt/TerraSense-Ringserver

sudo bash ./scripts/install_hub.sh \
  --ring-size 6G \
  --fdsnws-port 8080 \
  --public-host seedlink.terrasense.org.lk \
  --server-id "TerraSense Seismic Network"
```

Verify both services started:

```bash
bash /opt/TerraSense-Ringserver/scripts/health_check.sh
sudo systemctl status ringserver.service terrasense-fdsnws.service --no-pager
```

---

## 3. Open Firewall Ports

Open these inbound TCP ports in your cloud/network firewall:

- `16000/tcp` - Sensor DataLink ingest
- `18000/tcp` - Client SeedLink stream
- `80/tcp` and `443/tcp` - HTTPS web portal and FDSN StationXML service (via Nginx)

If `sudo ufw status` on the VM is already `active`, allow the ports locally as well:

```bash
sudo ufw allow 16000/tcp
sudo ufw allow 18000/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
```

*(If you are not using Nginx, open `8080/tcp` or `8090/tcp` instead of `80`/`443`.)*

---

## 4. Configure Domain and HTTPS (`seedlink.terrasense.org.lk`)

### 4.1 DNS Record

Add an `A` record in the DNS panel for `terrasense.org.lk`:

- **Type:** `A`
- **Name:** `seedlink`
- **Value:** `<VM_PUBLIC_IPV4>`
- **Proxy (Cloudflare):** Set to **DNS Only (Grey Cloud)**. Orange Cloud proxy blocks TCP ports `16000` and `18000`.

Verify DNS propagation:

```bash
nslookup seedlink.terrasense.org.lk
```

### 4.2 Nginx Reverse Proxy + SSL

Create `/etc/nginx/sites-available/seedlink.terrasense.org.lk` (change `8080` if you installed with `8090`):

```nginx
server {
    listen 80;
    server_name seedlink.terrasense.org.lk;

    client_max_body_size 5m;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Enable the site and issue the TLS certificate:

```bash
sudo ln -sf /etc/nginx/sites-available/seedlink.terrasense.org.lk /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d seedlink.terrasense.org.lk
```

Bind `terrasense-fdsnws` to localhost so external HTTP traffic only enters through Nginx HTTPS:

```bash
sudo sed -i 's/^FDSNWS_HOST=.*/FDSNWS_HOST=127.0.0.1/' /etc/terrasense-hub/hub.env
sudo sed -i 's/^PUBLIC_SEEDLINK_HOST=.*/PUBLIC_SEEDLINK_HOST=seedlink.terrasense.org.lk/' /etc/terrasense-hub/hub.env
sudo systemctl restart terrasense-fdsnws.service
```

---

## 5. Firmware API Key Setup and Rotation

### 5.1 Read the Current API Key on the VM

```bash
sudo grep '^STATIONXML_API_KEY=' /etc/terrasense-hub/hub.env | cut -d'=' -f2-
```

### 5.2 Embed the Key in Sensor Firmware Releases

1. Open `https://github.com/gssamuditha/EEW-Sensor-Firmware-and-UI/settings/secrets/actions`.
2. Add or update the repository secret named `STATIONXML_API_KEY` with the value from Step 5.1.
3. Tag and push a release from the firmware repository:

```bash
git checkout Dev/Datalink-Com
git pull origin Dev/Datalink-Com
git tag v2.4.2-seedlink
git push origin v2.4.2-seedlink
```

GitHub Actions compiles the key into the ARM64 `.deb` binary and publishes it to `crisislab-platform/EEW-Sensor-Releases-SeedLink`.

### 5.3 Rotate the API Key Later

1. Generate and apply a new key on the VM:

```bash
NEW_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
echo "New key: ${NEW_KEY}"

sudo cp /etc/terrasense-hub/hub.env /etc/terrasense-hub/hub.env.bak
sudo sed -i "s|^STATIONXML_API_KEY=.*|STATIONXML_API_KEY=${NEW_KEY}|" /etc/terrasense-hub/hub.env
sudo systemctl restart terrasense-fdsnws.service
```

2. Update the `STATIONXML_API_KEY` secret in GitHub Actions with `${NEW_KEY}`.
3. Push a new version tag (for example `v2.4.3-seedlink`) so sensors update automatically via OTA.

---

## 6. Sensor Configuration and Maintenance Commands

### Point a Sensor to the Production Hub

From the sensor Web UI (**Settings -> Network -> DataLink Ringserver**):
- **Host:** `seedlink.terrasense.org.lk`
- **DataLink Port:** `16000`
- **Hub HTTP Port:** `443` *(use `8080` if running without Nginx HTTPS)*

Or via SSH on the sensor:

```bash
sudo eew-set-datalink seedlink.terrasense.org.lk 16000 --http-port 443
```

### Override or Check API Key on a Single Sensor

```bash
# Set a manual key override on one sensor without rebuilding firmware
sudo eew-set-datalink --api-key "<NEW_KEY>"

# Revert sensor back to the firmware-embedded key
sudo eew-set-datalink --clear-api-key

# View connection status and active key source
sudo eew-set-datalink --status
```

### Trigger Manual OTA Update on a Sensor

```bash
sudo /opt/eew-sensor/auto_update.sh
```

### Service Logs (On the VM)

```bash
sudo journalctl -u ringserver.service -f
sudo journalctl -u terrasense-fdsnws.service -f
```

