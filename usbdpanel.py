"""USB panel driver for the ChiZhu 87AD:70DB (protocol: PROTOCOL.md, verified in M1).

Panel class for the long-running service: lazy open, chunked send, EOS on close,
safe to re-open after a dropped interface (replug handling lives in main.py).
"""
import io
import struct
import time

import usb.core
import usb.util

VID, PID = 0x87AD, 0x70DB
MAGIC = bytes.fromhex("12345678")
BULK_CHUNK = 16 * 1024  # a single larger transfer has been observed to reset the device

VARIANTS = {
    "jpeg_854": dict(w=854, h=480, cmd=2),   # native for 87AD:70DB (handshake: PM=11/FBL=224)
    "jpeg_480": dict(w=480, h=480, cmd=2),
    "jpeg_640": dict(w=640, h=480, cmd=2),
    "rgb565_320": dict(w=320, h=320, cmd=3),
}


class PanelError(Exception):
    pass


def make_header(cmd: int, w: int, h: int, payload_len: int) -> bytes:
    hdr = bytearray(64)
    hdr[0:4] = MAGIC
    hdr[4:8] = struct.pack("<I", cmd)
    hdr[8:12] = struct.pack("<I", w)
    hdr[12:16] = struct.pack("<I", h)
    hdr[0x38:0x3C] = struct.pack("<I", 2)  # mode
    hdr[0x3C:0x40] = struct.pack("<I", payload_len)
    return bytes(hdr)


def encode(img, name: str, quality: int = 85) -> bytes:
    """Pillow RGB image -> device payload bytes for the named variant."""
    v = VARIANTS[name]
    if v["cmd"] == 2:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality)
        return buf.getvalue()
    rgb = img.tobytes()
    out = bytearray(len(rgb))
    o = 0
    for i in range(0, len(rgb), 3):
        r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
        val = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
        out[o] = val >> 8
        out[o + 1] = val & 0xFF
        o += 2
    return bytes(out)


class Panel:
    def __init__(self, name: str = "jpeg_480"):
        if name not in VARIANTS:
            raise PanelError(f"unknown panel variant {name!r}")
        self.v = VARIANTS[name]
        self.dev = None
        self.ifnum = None
        self.ep_out = None

    def open(self):
        if self.dev is not None:
            return
        dev = usb.core.find(idVendor=VID, idProduct=PID)
        if dev is None:
            raise PanelError(f"device {VID:04x}:{PID:04x} not found (plugged in?)")
        try:
            for intf in dev.get_active_configuration():
                if dev.is_kernel_driver_active(intf.bInterfaceNumber):
                    dev.detach_kernel_driver(intf.bInterfaceNumber)
        except (NotImplementedError, usb.core.USBError):
            pass
        for intf in dev.get_active_configuration():
            if intf.bInterfaceClass != 255:
                continue
            for ep in intf:
                if (usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_OUT
                        and usb.util.endpoint_type(ep.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK):
                    self.dev, self.ifnum, self.ep_out = dev, intf.bInterfaceNumber, ep.bEndpointAddress
                    break
            if self.ep_out is not None:
                break
        if self.ep_out is None:
            raise PanelError("no vendor-specific bulk OUT endpoint")
        usb.util.claim_interface(self.dev, self.ifnum)
        time.sleep(2.0)  # quiet window after claim

    def send(self, payload: bytes):
        if self.dev is None:
            raise PanelError("panel not open")
        frame = make_header(self.v["cmd"], self.v["w"], self.v["h"], len(payload)) + payload
        for off in range(0, len(frame), BULK_CHUNK):
            chunk = frame[off:off + BULK_CHUNK]
            n = self.dev.write(self.ep_out, chunk, timeout=5000)
            if n is not None and n < len(chunk):
                # SHORT write: the panel got only part of this frame — indistinguishable from a
                # dead screen from the outside. Used to be silently ignored; surface it now.
                raise PanelError(f"short write at {off}/{len(frame)}: wrote {n} of {len(chunk)}")
        if len(frame) % 512 == 0:
            self.dev.write(self.ep_out, b"", timeout=1000)  # ZLP commit marker

    def close(self, eos: bool = True):
        if self.dev is None:
            return
        dev, ifnum, ep = self.dev, self.ifnum, self.ep_out
        self.dev = self.ifnum = self.ep_out = None
        if eos:
            try:
                dev.write(ep, make_header(self.v["cmd"], self.v["w"], self.v["h"], 0), timeout=1000)
                dev.write(ep, b"", timeout=1000)
            except usb.core.USBError:
                pass
            time.sleep(2.0)
        try:
            usb.util.release_interface(dev, ifnum)
        except usb.core.USBError:
            pass
