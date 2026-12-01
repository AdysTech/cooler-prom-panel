# cooler-prom-panel — ChiZhu AIO cooler panel: live PromQL -> grid -> USB (protocol: PROTOCOL.md)
# Build:  docker build -t cooler-prom-panel .   (CI pushes to ghcr.io/adystech/cooler-prom-panel)
# Runs via docker compose or a systemd unit; config.yaml is bind-mounted read-only (README "Run / deploy").
FROM python:3.12-slim
# apt is broken in this network (apt's own resolver clashes with AdGuard — containers only;
# host apt is fine). Fetch the exact debs directly and dpkg -i (verified 2026-11-22).
# libudev1 is libusb-1.0-0's only runtime dependency.
RUN python3 -c "import urllib.request as u; u.urlretrieve('http://deb.debian.org/debian/pool/main/libu/libusb-1.0/libusb-1.0-0_1.0.28-1_amd64.deb', '/tmp/libusb.deb'); u.urlretrieve('http://deb.debian.org/debian/pool/main/s/systemd/libudev1_257.13-1~deb13u1_amd64.deb', '/tmp/libudev.deb')" \
    && dpkg -i /tmp/libudev.deb /tmp/libusb.deb \
    && rm -f /tmp/libudev.deb /tmp/libusb.deb
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
WORKDIR /app
COPY usbdpanel.py metrics.py render.py main.py /app/
# config.yaml is bind-mounted read-only at runtime (README "Run / deploy")
CMD ["python", "main.py"]
