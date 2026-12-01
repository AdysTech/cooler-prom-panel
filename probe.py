#!/usr/bin/env python3
"""M1 probe — push a distinctive test frame to the ChiZhu 87AD:70DB panel.

Run from this folder (venv already has pyusb + Pillow):

  .venv/bin/python probe.py 320          # red    320x320  RGB565 test frame
  .venv/bin/python probe.py 480          # blue   480x480  JPEG  test frame
  .venv/bin/python probe.py 640          # green  640x480  JPEG  test frame
  .venv/bin/python probe.py 854          # green  854x480  JPEG  test frame

Options:
  --rotate N     0|90|180|270 pre-rotation (0 = as-is)
  --once         send one frame, EOS, exit (default: redraw every 1 s until Ctrl-C)
  --hold SECS    redraw until SECS elapse, then EOS, exit
  --dry-run      build the frame, print header hex + sizes, do NOT touch the device

The script sends until Ctrl-C (or --once/--hold) so the panel holds the image
while you watch it. On exit it sends EOS (payload_len=0 + ZLP) and releases
the interface. Protocol: see PROTOCOL.md next to this file.
"""

import argparse
import io
import struct
import sys
import time

VID, PID = 0x87AD, 0x70DB
MAGIC = bytes.fromhex("12345678")
BULK_CHUNK = 16 * 1024  # a single larger transfer can reset the device

VARIANTS = {
    "320": dict(w=320, h=320, enc="rgb565", bg=(216, 30, 30),  label="320"),
    "480": dict(w=480, h=480, enc="jpeg",   bg=(30, 64, 216),  label="480"),
    "640": dict(w=640, h=480, enc="jpeg",   bg=(30, 168, 30),  label="640"),
    "854": dict(w=854, h=480, enc="jpeg",   bg=(30, 168, 30),  label="854"),
}

# 5x7 pixel font, digits only (enough for the test labels)
FONT = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["01110", "10001", "00001", "00110", "00001", "10001", "01110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "10000", "10000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
}


def build_rgb(variant: dict) -> bytes:
    """Test frame as raw RGB triplets: bg fill, black border, big label centered."""
    w, h, bg, label = variant["w"], variant["h"], variant["bg"], variant["label"]
    px = bytearray(bytes(bg) * (w * h))

    def setpx(x, y, color):
        if 0 <= x < w and 0 <= y < h:
            i = (y * w + x) * 3
            px[i:i + 3] = bytes(color)

    border = max(6, min(w, h) // 40)
    for x in range(w):
        for y in range(h):
            if x < border or x >= w - border or y < border or y >= h - border:
                setpx(x, y, (0, 0, 0))

    scale = max(8, min(w, h) // 28)
    text_w = len(label) * 6 * scale - scale
    x0 = (w - text_w) // 2
    y0 = (h - 7 * scale) // 2
    for ci, ch in enumerate(label):
        rows = FONT[ch]
        for ry, row in enumerate(rows):
            for rx, bit in enumerate(row):
                if bit == "1":
                    for sy in range(scale):
                        for sx in range(scale):
                            setpx(x0 + ci * 6 * scale + rx * scale + sx,
                                  y0 + ry * scale + sy, (255, 255, 255))
    return bytes(px)


def encode(variant: dict, rgb: bytes, rotate: int) -> bytes:
    from PIL import Image
    img = Image.frombytes("RGB", (variant["w"], variant["h"]), rgb)
    if rotate:
        img = img.rotate(rotate, expand=True)
    if variant["enc"] == "rgb565":
        # big-endian row-major 565: high byte first — matches PROTOCOL.md
        out = bytearray(len(rgb))
        o = 0
        for i in range(0, len(rgb), 3):
            r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
            v = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
            out[o] = v >> 8
            out[o + 1] = v & 0xFF
            o += 2
        return bytes(out[:o])
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def make_header(cmd: int, w: int, h: int, payload_len: int) -> bytes:
    hdr = bytearray(64)
    hdr[0:4] = MAGIC
    hdr[4:8] = struct.pack("<I", cmd)
    hdr[8:12] = struct.pack("<I", w)
    hdr[12:16] = struct.pack("<I", h)
    hdr[0x38:0x3C] = struct.pack("<I", 2)  # mode
    hdr[0x3C:0x40] = struct.pack("<I", payload_len)
    return bytes(hdr)


def open_device():
    import usb.core
    import usb.util
    dev = usb.core.find(idVendor=VID, idProduct=PID)
    if dev is None:
        sys.exit(f"[probe] device {VID:04x}:{PID:04x} not found (plugged in?)")
    cfg = dev.get_active_configuration()
    try:
        for intf in cfg:
            if dev.is_kernel_driver_active(intf.bInterfaceNumber):
                dev.detach_kernel_driver(intf.bInterfaceNumber)
    except (NotImplementedError, usb.core.USBError):
        pass
    ifnum = ep_out = None
    for intf in cfg:
        if intf.bInterfaceClass != 255:
            continue
        for ep in intf:
            if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_OUT \
                    and usb.util.endpoint_type(ep.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK:
                ifnum, ep_out = intf.bInterfaceNumber, ep.bEndpointAddress
                break
        if ep_out:
            break
    if ep_out is None:
        sys.exit("[probe] no vendor-specific bulk OUT endpoint found")
    usb.util.claim_interface(dev, ifnum)
    time.sleep(2.0)  # quiet window after claim
    return dev, ifnum, ep_out


def send_frame(dev, ep_out, frame: bytes, timeout_ms: int = 5000):
    for off in range(0, len(frame), BULK_CHUNK):
        dev.write(ep_out, frame[off:off + BULK_CHUNK], timeout=timeout_ms)
    if len(frame) % 512 == 0:
        dev.write(ep_out, b"", timeout=1000)  # ZLP commit marker


def close_device(dev, ifnum, ep_out, cmd: int, w: int, h: int):
    import usb.core
    import usb.util
    try:
        dev.write(ep_out, make_header(cmd, w, h, 0), timeout=1000)  # EOS
        dev.write(ep_out, b"", timeout=1000)
    except usb.core.USBError:
        pass
    time.sleep(2.0)
    try:
        usb.util.release_interface(dev, ifnum)
    except usb.core.USBError:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("variant", choices=sorted(VARIANTS))
    ap.add_argument("--rotate", type=int, default=0, choices=(0, 90, 180, 270))
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--hold", type=float, default=0.0, metavar="SECS")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    v = VARIANTS[args.variant]
    cmd = 3 if v["enc"] == "rgb565" else 2
    rgb = build_rgb(v)
    payload = encode(v, rgb, args.rotate)
    frame = make_header(cmd, v["w"], v["h"], len(payload)) + payload

    print(f"[probe] variant={args.variant} {v['w']}x{v['h']} enc={v['enc']} "
          f"payload={len(payload)}B frame={len(frame)}B (zlp={'yes' if len(frame) % 512 == 0 else 'no'})")
    print("[probe] header: " + " ".join(f"{b:02x}" for b in frame[:16]) + " ...")

    if args.dry_run:
        return
    if args.hold <= 0 and not args.once:
        print("[probe] sending every 1 s — watch the panel, Ctrl-C to stop")

    dev, ifnum, ep_out = open_device()
    n = 0
    try:
        deadline = time.monotonic() + args.hold if args.hold > 0 else None
        while True:
            send_frame(dev, ep_out, frame)
            n += 1
            print(f"[probe] sent frame {n}", flush=True)
            if args.once:
                break
            if deadline and time.monotonic() >= deadline:
                break
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\n[probe] Ctrl-C — stopping")
    except Exception as e:
        print(f"[probe] USB error: {e}")
    finally:
        close_device(dev, ifnum, ep_out, cmd, v["w"], v["h"])
        print(f"[probe] done ({n} frames sent)")


if __name__ == "__main__":
    main()
