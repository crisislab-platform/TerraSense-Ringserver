"""
portal.py — Clean HTML Web Portal for StationXML Downloads & Client Onboarding
==============================================================================
Renders a zero-JS-dependency web dashboard showing registered sensors, live
Ringserver stream status, one-click StationXML downloads, and ready-to-copy
SeisComP / ObsPy / slinktool connection commands.
"""

from __future__ import annotations

import html


def _format_age(age_seconds: float | None) -> str:
    if age_seconds is None:
        return ""
    sec = int(max(0, round(age_seconds)))
    if sec < 60:
        return f"{sec}s ago"
    if sec < 3600:
        return f"{sec // 60}m {sec % 60:02d}s ago"
    if sec < 86400:
        hrs = sec // 3600
        mins = (sec % 3600) // 60
        return f"{hrs}h {mins:02d}m ago"
    days = sec // 86400
    hrs = (sec % 86400) // 3600
    return f"{days}d {hrs}h ago"


def render_portal_html(
    stations_meta: list[dict],
    ring_status: dict,
    seedlink_host: str,
    seedlink_port: int,
    fdsnws_base_url: str,
) -> str:
    live_map: dict[str, dict] = ring_status.get("stations", {})
    ring_up: bool = bool(ring_status.get("reachable", False))
    server_id: str = ring_status.get("server_id") or "EarthScope Ringserver"
    live_count: int = sum(1 for v in live_map.values() if v.get("is_live"))

    # Combine stations that have StationXML registered with any ring-buffered streams
    meta_by_key = {f"{m['network']}.{m['station']}": m for m in stations_meta}
    all_keys = sorted(set(meta_by_key.keys()) | set(live_map.keys()))

    rows_html: list[str] = []
    for key in all_keys:
        m = meta_by_key.get(key)
        live = live_map.get(key)
        net, sta = key.split(".", 1)

        if live and live.get("is_live"):
            age_txt = _format_age(live.get("age_seconds"))
            sub_txt = f"<div class='sub'>Last packet: {html.escape(age_txt)}</div>" if age_txt else ""
            badge = f'<span class="badge badge-ok">STREAMING LIVE</span>{sub_txt}'
        elif live:
            age_txt = _format_age(live.get("age_seconds"))
            sub_txt = (
                f"<div class='sub'>Buffered (last data {html.escape(age_txt)})</div>"
                if age_txt
                else "<div class='sub'>Buffered in ring</div>"
            )
            badge = f'<span class="badge badge-warn">OFFLINE</span>{sub_txt}'
        elif ring_up:
            badge = '<span class="badge badge-idle">XML REGISTERED</span><div class="sub">No waveform packets yet</div>'
        else:
            badge = '<span class="badge badge-neutral">REGISTERED</span>'

        if m:
            coords = f"{m['latitude']:.5f}, {m['longitude']:.5f} ({m['elevation']:.1f} m)"
            chans = ", ".join(ch["code"] for ch in m.get("channels", [])) or "—"
            site = html.escape(m.get("site_name", sta))
            updated = html.escape(m.get("updated_at", "—"))
            dl_url = (
                f"/fdsnws/station/1/query?network={html.escape(net)}"
                f"&station={html.escape(sta)}&level=response"
            )
            dl_btn = f'<a class="btn btn-sm" href="{dl_url}" download="{html.escape(sta)}_response.xml">Download XML</a>'
        else:
            coords = "<em>StationXML not uploaded yet</em>"
            chans = html.escape(", ".join(live.get("channels", []))) if live else "—"
            site = f"{html.escape(sta)} (Live Waveform Stream)"
            updated = "—"
            dl_btn = '<span class="muted">Pending XML push</span>'

        rows_html.append(
            f"<tr>"
            f"<td><strong>{html.escape(key)}</strong><div class='sub'>{site}</div></td>"
            f"<td>{badge}</td>"
            f"<td class='mono'>{coords}</td>"
            f"<td class='mono'>{chans}</td>"
            f"<td class='mono'>{updated}</td>"
            f"<td>{dl_btn}</td>"
            f"</tr>"
        )

    table_body = (
        "\n".join(rows_html)
        if rows_html
        else '<tr><td colspan="6" class="empty">No stations registered yet. Sensors will appear here automatically once they push StationXML or stream via DataLink.</td></tr>'
    )

    ring_pill = (
        f'<span class="badge badge-ok">RINGSERVER ONLINE ({html.escape(server_id)})</span>'
        if ring_up
        else '<span class="badge badge-warn">RINGSERVER STATUS UNREACHABLE</span>'
    )

    esc_sl_host = html.escape(seedlink_host)
    esc_base = html.escape(fdsnws_base_url.rstrip("/"))
    sample_sta = all_keys[0].split(".", 1)[1] if all_keys else "CVGSA"
    sample_net = all_keys[0].split(".", 1)[0] if all_keys else "CL"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>TerraSense Seismic Hub — SeedLink &amp; FDSN StationXML</title>
  <style>
    :root {{
      --bg: #0f172a; --card: #1e293b; --border: #334155; --text: #f1f5f9;
      --muted: #94a3b8; --accent: #38bdf8; --ok: #10b981; --warn: #f59e0b;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg); color: var(--text); line-height: 1.5; padding: 2rem 1rem;
    }}
    .container {{ max-width: 1120px; margin: 0 auto; }}
    header {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
      gap: 1rem; margin-bottom: 1.5rem; padding-bottom: 1rem; border-bottom: 1px solid var(--border);
    }}
    h1 {{ margin: 0; font-size: 1.45rem; letter-spacing: 0.01em; }}
    .sub {{ font-size: 0.8rem; color: var(--muted); }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 1rem; margin-bottom: 1.5rem; }}
    .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 1.1rem 1.25rem; }}
    .card-label {{ font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); font-weight: 700; }}
    .card-val {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 1.05rem; font-weight: 700; color: var(--accent); margin: 0.35rem 0; word-break: break-all; }}
    .btn {{
      display: inline-block; background: #0284c7; color: #fff; text-decoration: none;
      padding: 0.5rem 0.95rem; border-radius: 6px; font-size: 0.84rem; font-weight: 600;
    }}
    .btn:hover {{ background: #0369a1; }}
    .btn-sm {{ padding: 0.3rem 0.65rem; font-size: 0.78rem; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
    th, td {{ text-align: left; padding: 0.75rem 0.85rem; border-bottom: 1px solid var(--border); }}
    th {{ font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.07em; color: var(--muted); }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 0.82rem; }}
    .badge {{ display: inline-block; padding: 0.18rem 0.55rem; border-radius: 999px; font-size: 0.7rem; font-weight: 700; letter-spacing: 0.04em; }}
    .badge-ok {{ background: rgba(16,185,129,0.16); color: #34d399; }}
    .badge-idle {{ background: rgba(56,189,248,0.16); color: #7dd3fc; }}
    .badge-warn {{ background: rgba(245,158,11,0.16); color: #fbbf24; }}
    .badge-neutral {{ background: rgba(148,163,184,0.16); color: #cbd5e1; }}
    .empty {{ text-align: center; color: var(--muted); padding: 2rem; }}
    .muted {{ color: var(--muted); font-size: 0.8rem; }}
    pre {{
      background: #020617; border: 1px solid var(--border); border-radius: 8px;
      padding: 0.9rem; overflow-x: auto; font-size: 0.79rem; color: #a7f3d0; margin: 0.5rem 0 0;
    }}
    h2 {{ font-size: 1.05rem; margin: 0 0 0.85rem; }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>TerraSense Seismic Distribution Hub</h1>
        <div class="sub">Real-Time SeedLink Waveform Relay &amp; FDSN StationXML v1.2 Metadata Service</div>
      </div>
      <div>{ring_pill}</div>
    </header>

    <div class="grid">
      <div class="card">
        <div class="card-label">SeedLink Waveform Server (Read-Only)</div>
        <div class="card-val">{esc_sl_host}:{seedlink_port}</div>
        <div class="sub">Compatible with SeisComP, ObsPy, slinktool &amp; USGS Swarm</div>
      </div>
      <div class="card">
        <div class="card-label">FDSN Station Web Service (v1.1)</div>
        <div class="card-val">{esc_base}/fdsnws/station/1/query</div>
        <div class="sub">Registered Stations: <strong>{len(stations_meta)}</strong> | Live Streams: <strong>{live_count}</strong></div>
      </div>
      <div class="card">
        <div class="card-label">Full Network Inventory (SeisComP / ObsPy)</div>
        <div style="margin-top:0.55rem;">
          <a class="btn" href="/fdsnws/station/1/query?level=response" download="TerraSense_all_stations.xml">
            Download All Stations XML
          </a>
        </div>
        <div class="sub" style="margin-top:0.45rem;">Single combined FDSN StationXML v1.2 with responses</div>
      </div>
    </div>

    <div class="card" style="margin-bottom: 1.5rem; overflow-x: auto;">
      <h2>Active &amp; Registered Stations</h2>
      <table>
        <thead>
          <tr>
            <th>Station</th>
            <th>Status</th>
            <th>Coordinates (Lat, Lon, Elev)</th>
            <th>Channels</th>
            <th>XML Updated (UTC)</th>
            <th>Instrument Response</th>
          </tr>
        </thead>
        <tbody>
          {table_body}
        </tbody>
      </table>
    </div>

    <div class="grid">
      <div class="card">
        <h2>Connect with Python (ObsPy FDSN + SeedLink)</h2>
        <pre>from obspy.clients.fdsn import Client
from obspy.clients.seedlink.easyseedlink import create_client

# 1. Fetch StationXML instrument response automatically
fdsn = Client("{esc_base}")
inv = fdsn.get_stations(network="{sample_net}", station="{sample_sta}", level="response")

# 2. Stream live waveforms from SeedLink
sl = create_client("{esc_sl_host}:{seedlink_port}", lambda tr: print(tr))
sl.select_stream("{sample_net}", "{sample_sta}", "EN?")
sl.run()</pre>
      </div>
      <div class="card">
        <h2>Import into SeisComP</h2>
        <pre># 1. Download combined FDSN StationXML for all stations
curl -fLo terrasense_inv.xml "{esc_base}/fdsnws/station/1/query?level=response"

# 2. Import inventory into SeisComP
seiscomp exec import_inv fdsnxml terrasense_inv.xml
seiscomp update-config inventory

# 3. Point SeisComP seedlink chain binding to:
#    Host: {esc_sl_host}   Port: {seedlink_port}</pre>
      </div>
    </div>
  </div>
</body>
</html>
"""

