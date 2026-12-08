# cooler-prom-panel

A self-contained Python service that turns **any Prometheus / Mimir (PromQL) query** into a live
grid on the LCD panel of a [Thermalright Peerless Assassin 120 Vision MAX](https://www.amazon.ca/dp/B0GGQHF293)
CPU cooler — an 854×480 panel whose USB device ID is `87AD:70DB` (it reports as the "ChiZhu" vendor
in `lsusb`). It is a "query → number → grid → USB frame" display: the code holds no knowledge of
what data it shows and no knowledge of what machine it is plugged into — all of that lives in one
hot-reloaded `config.yaml`.

## The key idea — we *pull*, we don't *collect*

This is the thing that makes cooler-prom-panel different from the cooler-panel reference projects it
was built around. Those reference tools are **system-stat collectors tied to local hardware sensors**:
they read `nvidia-ml`, `/proc/stat`, and the cooler's own fan/temperature registers *on the box
they run on* and push those values to the panel — and many of them also *drive* the cooler (fan
speeds, LED zones). The panel content is therefore welded to the local machine: change the machine
and the panel changes with it, and you cannot show anything the local sensors can't measure.

cooler-prom-panel does the opposite. It **collects nothing from the local system** — the container
has no `nvml`, no `/proc` scraping, no local exporter, and has no idea whether it is on a GPU box, a
Pi, or a VM (the display is just a USB panel afterall and is usually dettachable after all!). Instead it **pulls arbitrary PromQL** from a Prometheus/Mimir endpoint and renders
whatever those queries return. The data source is a config field (`mimir.url` + each panel's `query`),
not the hardware. That means the panel can show **anything that is in the TSDB** — GPU temp/VRAM/util,
host CPU/RAM/disk, container and Kubernetes metrics, network counters, a business gauge, a random
counter from any exporter — with zero code changes. The cooler is just the screen it happens to be
bolted to; the numbers on it have no necessary relationship to the cooler's own thermal state.

| | reference repos (`linux-thermalright-lcd-control`, `thermalright-trcc-linux`) | **cooler-prom-panel** |
|---|---|---|
| Where the numbers come from | read local sensors (`nvml`, `/proc`, cooler registers) on the box it runs on | **pull PromQL from Prometheus/Mimir** (any endpoint, any org, any metric) |
| What it can display | whatever the local hardware exposes | **anything in the TSDB** — decoupled from local hardware entirely |
| Does it control the cooler | often yes (fans, LEDs via a second interface) | **no — display only**, no fan/LED commands |
| Portable | tied to the specific cooler + local metrics | point `mimir.url` + panel `query`s anywhere and it works |
| Role of the panel | a sensor readout of the same machine | a generic **remote data display** that lives to be pointed at anything |

So in principle the panel is just "a dumb 854×480 monitor for a PromQL dashboard." Showing GPU stats
is a *choice* in `config.yaml`, not a property of the code.
<img width="1210" height="911" alt="image" src="https://github.com/user-attachments/assets/406226f9-79ef-46df-9fca-9a1c44d8b4f2" />

## How it works

The data path is `config.yaml → metrics.py → render.py → usbdpanel.py → USB`. Two threads keep the
hardware fact — the panel **reverts to its OEM boot logo whenever the frame stream gaps** — from ever
biting:

- **Producer (background thread, `main.py` `_producer`)** — owns config hot-reload, the rolling-set
  state machine, all endpoint queries, and rendering. It may block on the network as long as it
  likes; it publishes each finished frame to a lock-protected cell and **never touches the USB device**.
- **Consumer (main thread)** — the *sole* owner of the panel. It re-sends the latest frame every
  `feed_s` (default 0.4 s) **without ever querying the endpoint**, so the frame stream stays
  continuous no matter how slow the data refresh is. This is what killed the recurring logo flash.

The two cadences are deliberately independent: `feed_s` = stream keepalive (USB), `refresh_s` = data
refresh (endpoint load). A failed panel query dims that one cell to `--` while the rest stay live; if
the whole endpoint is down the last good values are held (dimmed) with a `LINK LOST` badge rather
than a blank screen.

The USB framing (64-byte header + JPEG/RGB565 payload, 16 KiB bulk chunks, ZLP, EOS, the ~2 s quiet
window, and the "revert on release" behavior) is fully specified in **`PROTOCOL.md`** — read that
before changing any frame format.

## Files

```
cooler-prom-panel/
  README.md        # this file — entry point
  LICENSE          # MIT
  PROTOCOL.md      # ChiZhu 87AD:70DB USB protocol: frame format, transfer rules, handshake, verified facts
  config.yaml        # SAMPLE config (committed) — bind-mount your own over it to point at your TSDB
  main.py          # producer/consumer loop, config hot-reload, fault isolation, SIGTERM->EOS
  metrics.py       # generic query runner (stdlib only): instant + range/series, endpoint+orgid, per-panel spec
  render.py        # fixed grid from precomputed specs, 5x7 bitmap font, level colors, bars, live dot
  usbdpanel.py     # USB driver: open/claim, 16 KiB chunked send + short-write check, ZLP, EOS
  probe.py         # test-frame pusher (bring-up sizes 320/480/640/854)
  probe_screen.py  # read-only handshake probe -> PM/SUB/FBL -> resolution (this unit: 854x480)
  Dockerfile       # python:3.12-slim + debs-by-urllib (no apt) + pyusb/pillow/pyyaml
  .github/workflows/docker-image.yml   # CI: build & push the image to GHCR
```

## Configuration (`config.yaml`)

Everything box-specific lives here, and it is **hot-reloaded on save** — edit and the panel picks it
up on the next cycle with no restart and no rebuild. Invalid edits are rejected and the previous
config keeps running (logged). The repo ships a **sample `config.yaml`** (placeholder endpoint/orgid/
UUIDs); for a real deployment you bind-mount your own `config.yaml` over `/app/config.yaml` — the image
doesn't bundle a config — which is how the running instance points at its own TSDB.

```yaml
panel:
  variant: jpeg_854     # jpeg_854 (native 854x480) | jpeg_480 | jpeg_640 | rgb565_320
  rotation: 0           # 0|90|180|270 — rotate the finished frame before sending
  brightness: 0.5       # 0.1..1.0 — the panel is a fixed-backlit LCD, so dimming = scaled pixel luminance

grid:
  cols: 2               # cells across — FIXED for every set
  rows: 3               # cells down (2x3 = 6). A set with fewer panels pads trailing cells blank,
                        # so a set flip is a same-size in-place update, not a decode-flash.

feed_s: 0.4             # continuous SEND cadence (panel stream keepalive) — lower if the logo ever returns
refresh_s: 3            # DATA-refresh cadence — how often to query the endpoint + re-render
hold_s: 15              # seconds per set before rolling to the next (with 1 set: no rolling)

mimir:                  # any Prometheus-compatible endpoint (Prometheus, Mimir, Thanos, Cortex, ...)
  url: http://prometheus.example.com:9090   # <-- YOUR endpoint
  orgid: my-org         # <-- sent as X-Scope-OrgID (omit if your TSDB is single-tenant)
  # basic_auth: {username: x, password: y}   # optional
  # env overrides for testing: COOLER_PROM_METRICS_URL, COOLER_PROM_METRICS_ORGID

history:                # Grafana-singlestat style (optional — omit for pure instant numbers)
  span: 1h              # default lookback window; a panel's query becomes a TIME SERIES over this
  agg: last             # which point is the big number: last | first | min | max | avg
  sparkline: true       # draw the series as a dim filled background behind the number
  # per-panel overrides on any panel:   span: 10m   agg: max   sparkline: false

sets:                   # rolling pages — the panel shows each, in turn, for hold_s
  - name: GPU
    panels:
      - label: GPU0 TEMP
        query: 'nvidia_smi_temperature_gpu{uuid="YOUR-GPU-UUID-0"}'   # any PromQL, any metric
        fmt: raw            # raw | dec1 | pct (0..1 -> %) | gib | gib0
        unit: "°C"
        warn: 70            # compared vs (value/total*100) when total is set, else vs the value
        crit: 85
      - label: GPU0 VRAM
        query: 'nvidia_smi_memory_used_bytes{uuid="YOUR-GPU-UUID-0"}'
        total: 'nvidia_smi_memory_total_bytes{uuid="YOUR-GPU-UUID-0"}'   # optional 2nd query -> bar + "OF <total><unit>" foot
        fmt: gib
        unit: GiB
  # ...more sets. The sample ships GPU and HOST sets; add FANS or anything else you have.

theme:
  bg: "12161b"  fg: "e8f0f5"  dim: "6e7a85"  ok: "3ddc84"  warn: "ffb020"  crit: "ff4d4f"
```

The only hard requirement is `sets:` — a non-empty list of `{name, panels}`, each panel having a
`query`, with each set's panel count within the grid's `cols*rows`. That is the entire contract; the
rest is presentation.

Two ways to feed a number to a panel:

- **Instant (default, no `span`)** — one point.
- **Time series (`history:` block, or a per-panel `span:`)** — the panel's `query` is run over a
  lookback window (`query_range`), the **big number is an aggregate** of that window
  (`agg`: last/first/min/max/avg), and the series is drawn as a **dim filled background sparkline**
  behind it, tinted to the panel's level color — the Grafana *singlestat with history* look. The
  `total`/bar is always an instant value (a capacity), so the bar still tracks the current fill.
  Step is auto-chosen so the series stays ~90 points regardless of window, keeping each query cheap.

## Run / deploy

The image is built by CI and published to GitHub Container Registry. Pull it and point it at your
Prometheus/Mimir endpoint:

```bash
# 1. point the sample config at your own TSDB (the repo ships config.yaml as the sample)
$EDITOR config.yaml        # set mimir.url, orgid, and your panels

# 2. run it — the panel must be plugged in; the container needs its USB device
docker run --rm -it \
  --name cooler-prom-panel \
  --device /dev/bus/usb/002/003 \
  -v "$PWD/config.yaml":/app/config.yaml:ro \
  ghcr.io/adystech/cooler-prom-panel:latest
```

> **USB device access.** This is a raw-USB display, not a network service. The container must be
> handed the panel's USB node (usbfs major `189`) that a default container `/dev` lacks. In docker
> compose that is `devices: /dev/bus/usb/002/003` + `device_cgroup_rules: "c 189:* rwm"`; in raw
> `docker run` it is `--device /dev/bus/usb/002/003`. If the panel replugs at a different bus/dev,
> find it with `lsusb | grep 87ad` and update the path.

To run it as a long-lived service (docker compose):

```yaml
services:
  cooler-prom-panel:
    image: ghcr.io/adystech/cooler-prom-panel:latest
    restart: unless-stopped
    volumes:
      - ./config.yaml:/app/config.yaml:ro
    devices:
      - /dev/bus/usb/002/003:/dev/bus/usb/002/003
    device_cgroup_rules:
      - "c 189:* rwm"
    deploy:
      resources:
        limits:
          memory: 256m
```

**Hot-reload caveat (network shares):** if you mount `config.yaml` from a network share (NFS/SMB), a
long-running container can keep serving a *stale* copy — both the mtime *and* the content stay old
for minutes, so the mtime hot-reload never fires. If an edit to `config.yaml` isn't reflected on the
panel, it is almost always this, not the code: restart the container to force a fresh read.

## Probing the panel — first-time setup & diagnosis

Two small host-side dev scripts help you bring up a new panel and diagnose problems. They are **not**
part of the service image (the `Dockerfile` bundles only `main.py metrics.py render.py usbdpanel.py`);
run them from a checkout on the machine the panel is plugged into, with read/write access to the USB
node (a `189:*` udev rule, or the same `--device`/`device_cgroup_rules` the container uses).
`probe_screen.py` needs only `pyusb`; `probe.py` also needs `Pillow`.

```bash
pip install pyusb pillow        # or: python3 -m venv .venv && .venv/bin/pip install pyusb pillow
```

**1. Discover what panel you have — `probe_screen.py`** (read-only, pushes no frame)
Sends the 64-byte handshake and reads the panel's class code back (PM/SUB/FBL), reporting its native
resolution and encoding. Run this **first** so you set `panel.variant` from what the panel actually
is, not from the cooler's nameplate.

```bash
python probe_screen.py
# this repo's unit:  PM=11 SUB=.. FBL=224  ->  854x480  JPEG
```

| reported        | set `panel.variant` |
|-----------------|---------------------|
| 854×480 (JPEG)  | `jpeg_854`          |
| 640×480 (JPEG)  | `jpeg_640`          |
| 480×480 (JPEG)  | `jpeg_480`          |
| 320×320 (RGB565)| `rgb565_320`        |

**2. Confirm it displays — `probe.py`** (pushes a visible test frame)
Sends a solid-color test frame so you can *see* the panel light up, and lets you smoke-test each
resolution/encoding. It needs no `config.yaml`, so it works before you've written one.

```bash
python probe.py 854 --hold 5     # 854x480 JPEG — redraw until 5 s elapse, then EOS
python probe.py 480 --once       # 480x480 JPEG — one frame, then release
python probe.py 320 --dry-run    # 320x320 RGB565 — build + print the frame header, no device touched
```

If `probe_screen.py` reports your resolution and `probe.py <that-size>` shows it correctly, the USB
path (device access, permissions, protocol) is sound — any problem the service then hits is in
`config.yaml` or the metrics endpoint, not the panel.

## Troubleshooting

- **Panel shows the OEM boot logo while the service runs** → the frame stream is gapping. Lower
  `feed_s`; confirm the consumer is the only thing sending (`main.py` log: "producer thread up;
  consumer loop below is the panel's sole owner").
- **Panel shows the boot screen with the container stopped** → expected. The panel reverts on USB
  release; it is not a fault.
- **A panel reads `--`** → that one query failed (or returned empty) but the rest stayed live.
- **Whole grid dimmed + `LINK LOST`** → the endpoint is unreachable; last good values are being held.
- **`LIBUSB_ERROR_IO` / EACCES on open** → the container isn't getting the `usbfs` node (check the
  `devices:`/`device_cgroup_rules` and that the bus/dev path is still correct).

## Attribution

The ChiZhu `87AD:70DB` USB protocol specification used here is derived from the open-source
[`linux-thermalright-lcd-control`](https://github.com/rejeb/linux-thermalright-lcd-control)
project (Apache-2.0, © 2025 Rejeb Ben Rejeb) — its `usb_devices.py` (`ChiZhuDisplayDevice`) and
`image_encoder.py` — and cross-checked against
[`thermalright-trcc-linux`](https://github.com/Lexonight1/thermalright-trcc-linux) (the ~150 ms
keepalive and the "reverts to logo after the last frame" behavior).
