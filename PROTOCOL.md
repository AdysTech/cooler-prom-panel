# ChiZhu Tech 87AD:70DB "USBDISPLAY" — USB protocol definition

Panel on our AIO cooler (GrandVision family). USB 2.0 High Speed, vendor-specific class (255),
one interface, two bulk endpoints: OUT `0x01` / IN `0x81`, both 512-byte max packet.
There is no control-level protocol — the whole display is driven by frames written to the bulk OUT endpoint.

Source: reverse-engineered implementation in the open-source
`linux-thermalright-lcd-control` project (Apache-2.0, © 2025 Rejeb Ben Rejeb), files
`src/thermalright_lcd_control/device_controller/display/usb_devices.py`
(`ChiZhuDisplayDevice`, lines 158–277) and `image_encoder.py`.
**Status: VERIFIED on our unit (2026-11-22).**
- **Native resolution 854×480 JPEG (cmd 2)** — confirmed by the panel's own handshake answer
  (`PM=11 SUB=5 → FBL=224`, firmware string `SSCR-V1`; see "Screen-class handshake" below) and by
  a full-screen 854×480 test frame (user-verified, upright, no `--rotate` needed).
- 480×480 and 640×480 frames are also accepted but **scaled** to the 854×480 panel — use only
  for other unit classes. The 320 RGB565 variant is not used by our unit.
- The 16 KiB chunking, ZLP rule, magic, and `mode=2` all work as specified.
- Device access needs a **udev rule** on the host (added 2026-11-22) — plain users got EACCES on
  `open(O_RDWR)` of the usbdev node before that.
- **In containers**, docker's default device filter blocks the usbfs node: grant it via
  `--device /dev/bus/usb/<bus>/<dev>` or compose `device_cgroup_rules: ['c 189:* rwm']`
  (verified 2026-11-22; an unprivileged container got `LIBUSB_ERROR_IO` on open without it).

## Panel variants (same VID:PID!)

The vendor ships one USB ID for several panel sizes; the payload encoding depends on the variant:

| Variant | Size  | Encoding              | cmd field | payload size (fixed) |
|---------|-------|-----------------------|-----------|----------------------|
| 854     | 854×480 | JPEG (q≈85)           | `2` | variable ← **our unit (native)** |
| 480     | 480×480 | JPEG (q≈85)           | `2` | variable             |
| 640     | 640×480 | JPEG (q≈85)           | `2` | variable             |
| 320     | 320×320 | RGB565 big-endian, row-major | `3` | 320·320·2 = 204 800 B |

## Frame format

One frame = **64-byte header + payload**, written as one logical message over bulk OUT.

| Offset | Size | Field | Value |
|--------|------|-------|-------|
| 0x00   | 4    | magic | `12 34 56 78` |
| 0x04   | 4    | cmd   | LE u32 — `3` = RGB565 raw, `2` = JPEG |
| 0x08   | 4    | width | LE u32 |
| 0x0C   | 4    | height| LE u32 |
| 0x10   | 40   | reserved | zero |
| 0x38   | 4    | mode  | LE u32 = `2` |
| 0x3C   | 4    | payload_len | LE u32, bytes following the header |

All other bytes of the 64-byte header are zero. Header builder (reference, verbatim semantics):

```python
hdr = bytearray(64)
hdr[0:4]  = bytes.fromhex("12345678")
hdr[4:8]  = cmd.to_bytes(4, "little")
hdr[8:12] = width.to_bytes(4, "little")
hdr[12:16]= height.to_bytes(4, "little")
hdr[0x38:0x3C] = (2).to_bytes(4, "little")
hdr[0x3C:0x40] = payload_len.to_bytes(4, "little")
```

## Transfer rules

1. Split the whole frame (header+payload) into **16 KiB bulk writes** — a single transfer larger than that has been observed to reset the device.
2. If the total frame byte count is a multiple of 512, follow with a **zero-length packet** on OUT (commit marker). (Not a multiple of 512 → no ZLP.)
3. **EOS** (stream end / stop): send the 64-byte header with `payload_len = 0`, then a ZLP, then wait ~2 s.
4. After claiming the interface, wait ~2 s (quiet window) before the first frame.
5. No ACK reading is required on this protocol (unlike the LY-family transports in the same reference).

## Payload encodings

**RGB565 (cmd 3)** — big-endian, row-major, no rotation/flip. Per pixel:
`v = ((r>>3) << 11) | ((g>>2) << 5) | (b>>3)`, stored high-byte-first.

**JPEG (cmd 2)** — standard JPEG, quality ~85.

## Python reference (minimal, pyusb)

```python
import usb.core, usb.util, time

def make_header(cmd, w, h, payload_len):
    hdr = bytearray(64)
    hdr[0:4]  = bytes.fromhex("12345678")
    hdr[4:8]  = cmd.to_bytes(4, "little")
    hdr[8:12] = w.to_bytes(4, "little")
    hdr[12:16]= h.to_bytes(4, "little")
    hdr[0x38:0x3C] = (2).to_bytes(4, "little")
    hdr[0x3C:0x40] = payload_len.to_bytes(4, "little")
    return bytes(hdr)

def send_frame(dev, ep_out, frame):
    for off in range(0, len(frame), 16 * 1024):
        dev.write(ep_out, frame[off:off + 16 * 1024], timeout=5000)
    if len(frame) % 512 == 0:
        dev.write(ep_out, b"", timeout=1000)

dev = usb.core.find(idVendor=0x87ad, idProduct=0x70db)
cfg = dev.get_active_configuration()
ifc = [i for i in cfg if i.bInterfaceClass == 255][0]
ep_out = [e for e in ifc
          if usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT
          and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK][0].bEndpointAddress
usb.util.claim_interface(dev, ifc.bInterfaceNumber)
time.sleep(2.0)
send_frame(dev, ep_out, make_header(3, 320, 320, len(payload)) + payload)
```

## Screen-class handshake (read-only probe)

The panel answers a 64-byte init packet on the bulk endpoints, reporting its own screen class.
This is how we confirmed 854×480 on our unit (2026-11-22) — run `probe_screen.py` after any
replug to re-confirm:

```
init  (OUT): 12 34 56 78 | 52×0x00 | 0x01 @byte 56 | 7×0x00        (64 B)
resp  (IN) : 12 34 56 78 | "SSCR-V1" | … | PM @resp[24] | SUB @resp[36]
```

Parsing (tables from the reference `device_probe.py`): `PM=11` → FBL 224 → **854×480, JPEG**;
`PM=32` would mean RGB565-BE; PM 12/13/15/16/17 are other FBL-224 sibling sizes (800×480,
960×320, 640×172, 960×540). Firmware string on our unit: `SSCR-V1`.

## Settled (M1–M2, 2026-11-22)

- Panel variant: **854×480 JPEG** (handshake + full-screen test frame, user-verified).
- Orientation: upright as-is, no pre-rotation (`rotation: 0`).
- `mode = 2` accepted by our firmware revision.
- Refresh: a new frame replaces the previous one immediately; **on interface release the panel
  reverts to its default image** — the service must hold the claim and keep the stream going, so the
  long-running `main.py` form (consumer re-sends the last frame every `feed_s`) is correct and
  `--once` is visually unreliable on this hardware.
- **Flicker / decode flash (settled 2026-11-23):** the panel wants a *continuous* frame stream —
  starve it (skip unchanged frames) and the next frame flashes to its boot image ~2s instead of
  ~1s; and a big *layout* change (e.g. 6→4 cells) costs a ~1s decode-clear even when fed
  continuously. Two levers address it: (a) **never dedup/skip sends** — keep re-sending the last
  rendered frame on a tight cadence (skipping was tried and made things *worse*); (b) `grid: {cols,
  rows}` in config fixes the cell layout for *every* set, and a set with fewer panels pads the
  trailing cells blank (`render.py` iterates all `cols*rows`, skipping past `len(specs)`), so a set
  flip is a same-size, same-grid in-place update rather than a layout change — that removes the
  decode-clear. (Fallback if any flash remains: smaller `variant` → faster decode, e.g. jpeg_640.)
- **The recurring ~2s OEM-logo flash (root cause found + user-verified GONE, 2026-11-23):** the
  panel reverts to its boot logo ~2–3s after the *last* frame (the reference
  `thermalright-trcc-linux` documents this and runs a ~150ms keepalive for it). The recurring drop
  was a **frame-stream gap, NOT static content** — an early "byte-identical idle frames" hypothesis
  was wrong. Real cause: the old single-threaded loop ran the data refresh *inside* the send loop,
  and the HOST set's Mimir refresh took ~5.25s — past the panel's ~2–3s window — so it dropped to
  the logo mid-refresh. **Fix (the one that worked): split producer/consumer.** A background
  producer thread owns config hot-reload, set-rolling, Mimir and render, and publishes the latest
  frame; the main-thread consumer is the *sole* owner of the USB panel and re-sends that latest
  frame every `feed_s` **without ever blocking on the network**, so the stream stays continuous no
  matter how slow Mimir is. `usbdpanel.send()` also now checks every `dev.write()` for a short
  write (a partial frame looks exactly like a dead screen). Cadences are now independent: `feed_s`
  = stream keepalive (lower it if the logo ever returns), `refresh_s` = data refresh (Mimir load).
  A pulsing "live" dot in `render.py` keeps consecutive frames byte-different, but that alone did
  not fix the logo.
- **No brightness command in the protocol.** The reference app's "brightness" controls the cooler's
  LED zones (a different device), not the LCD. The panel is a **backlit LCD with a fixed
  backlight**, so screen dimming is done in software: `panel.brightness` (0.1..1.0) in
  `config.yaml` scales pixel luminance before encoding.
