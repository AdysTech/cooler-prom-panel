#!/usr/bin/env python3
"""Probe the panel's own screen class via the TRCC/USBLCDNew bulk handshake.

Read-only: sends the 64-byte init packet (magic + mode byte 1 at [56]), reads
1024 B on the bulk IN endpoint, prints the raw response and the parsed
PM/SUB/FBL + resolution. Tables and constants come from the reference
implementation (linux-thermalright-lcd-control, Apache-2.0, device_probe.py).

  .venv/bin/python probe_screen.py
"""
import sys

import usb.core
import usb.util

VID, PID = 0x87AD, 0x70DB

# TRCC wire constants (reference: device_probe.py)
BULK_HANDSHAKE = (bytes([0x12, 0x34, 0x56, 0x78]) + bytes(52) + b"\x01" + bytes(7))

_FBL_SCREENS = {
    36: (240, 240, False, False), 37: (240, 240, False, False),
    50: (320, 240, False, False), 51: (320, 240, False, False),
    52: (320, 240, False, False), 53: (320, 240, False, False),
    54: (360, 360, True, False), 58: (320, 240, False, False),
    64: (640, 480, False, False), 72: (480, 480, False, False),
    100: (320, 320, False, True), 101: (320, 320, False, True),
    102: (320, 320, False, True), 114: (1600, 720, True, False),
    128: (1280, 480, True, False), 129: (480, 480, False, False),
    192: (1920, 462, True, False), 224: (854, 480, True, False),
}
_PM_TO_FBL_OVERRIDES = {
    5: 50, 7: 64, 9: 224, 10: 224, 11: 224, 12: 224, 13: 224, 14: 64,
    15: 224, 16: 224, 17: 224, 32: 100, 50: 50, 63: 114, 64: 114,
    65: 192, 66: 192, 68: 192, 69: 192,
}
_FBL_224_BY_PM = {
    10: (960, 540), 12: (800, 480), 13: (960, 320),
    15: (640, 172), 16: (960, 540), 17: (960, 320),
}
_FBL_192_BY_PM = {68: (1280, 480), 69: (1920, 440)}
_PM_SUB_TO_FBL = {(1, 48): 114, (1, 49): 192}
_BULK_KNOWN_PMS = frozenset({5, 7, 9, 10, 11, 12, 13, 14, 15, 16, 17, 32, 50, 63, 64, 65, 66, 68, 69})


def screen_for(fbl, pm=0):
    base = _FBL_SCREENS.get(fbl)
    if base is None:
        return None
    w, h, jpeg, be = base
    if fbl == 224:
        w, h = _FBL_224_BY_PM.get(pm, (854, 480))
    elif fbl == 192:
        w, h = _FBL_192_BY_PM.get(pm, (1920, 462))
    return w, h, jpeg, be


def main():
    dev = usb.core.find(idVendor=VID, idProduct=PID)
    if dev is None:
        sys.exit(f"device {VID:04x}:{PID:04x} not found (plugged in?)")
    cfg = dev.get_active_configuration()
    try:
        for intf in cfg:
            if dev.is_kernel_driver_active(intf.bInterfaceNumber):
                dev.detach_kernel_driver(intf.bInterfaceNumber)
    except (NotImplementedError, usb.core.USBError):
        pass
    ep_in = ep_out = ifnum = None
    for intf in cfg:
        if intf.bInterfaceClass != 255:
            continue
        for ep in intf:
            if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN:
                ep_in = ep.bEndpointAddress
            else:
                ep_out = ep.bEndpointAddress
        if ep_in and ep_out:
            ifnum = intf.bInterfaceNumber
            break
    if not (ep_in and ep_out):
        sys.exit("no vendor bulk IN/OUT endpoint pair found")

    usb.util.claim_interface(dev, ifnum)
    try:
        print(f"handshake: {BULK_HANDSHAKE.hex()}")
        dev.write(ep_out, BULK_HANDSHAKE, timeout=2000)
        resp = bytes(dev.read(ep_in, 1024, timeout=2000))
    finally:
        usb.util.release_interface(dev, ifnum)

    print(f"response ({len(resp)} B): " + " ".join(f"{b:02x}" for b in resp[:48]) + " ...")
    if len(resp) < 41:
        sys.exit("response too short — panel did not answer the probe")
    pm, sub = resp[24], resp[36]
    fbl = _PM_SUB_TO_FBL.get((pm, sub), _PM_TO_FBL_OVERRIDES.get(pm, pm)) \
        if pm in _BULK_KNOWN_PMS or (pm == 1 and sub in (48, 49)) else 72
    scr = screen_for(fbl, pm)
    enc = "RGB565-BE" if pm == 32 else "JPEG"
    print(f"PM={pm} SUB={sub} FBL={fbl}  ->  {scr[0]}x{scr[1]}  {enc}" if scr
          else f"PM={pm} SUB={sub} FBL={fbl}  ->  UNKNOWN screen code")
    print(f"ep_in={ep_in:#04x} ep_out={ep_out:#04x} iface={ifnum}")


if __name__ == "__main__":
    main()
