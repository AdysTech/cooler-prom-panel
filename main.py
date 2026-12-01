"""cooler-prom-panel — main loop: config-driven queries -> grid -> USB panel (see PROTOCOL.md).

Everything box-specific (queries, thresholds, layout, brightness) is in config.yaml and is
HOT-RELOADED when the file's mtime changes — no container restart, no image rebuild.
Never crash-loops: panel missing -> rescan each cycle; send fail -> reopen; a query
failure only dims that one panel ("--"). SIGINT/SIGTERM -> EOS + release + exit.
"""
import argparse
import os
import signal
import sys
import threading
import time
from PIL import ImageEnhance

import metrics
import render
import usbdpanel
import yaml

stop = False


def log(msg: str):
    print(f"[panel {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _sig(signum, _frame):
    global stop
    stop = True
    log(f"signal {signum}, shutting down")


def load_cfg(path: str) -> dict:
    with open(path) as f:
        cfg = yaml.safe_load(f) or {}
    sets = cfg.get("sets")
    if not isinstance(sets, list) or not sets:
        sys.exit("config: needs `sets:` (list of {name, panels})")
    grid = cfg.get("grid") or {}
    try:
        cols, rows = max(1, int(grid.get("cols", 2))), max(1, int(grid.get("rows", 3)))
    except (TypeError, ValueError):
        sys.exit(f"config: grid needs integer cols/rows, got {grid!r}")
    cells = cols * rows
    for s in sets:
        n = len(s.get("panels") or [])
        if not 1 <= n <= cells:
            sys.exit(f"config: set {s.get('name')!r} needs 1..{cells} panels (grid {cols}x{rows}), got {n}")
        for p in s["panels"]:
            if not p.get("query"):
                sys.exit(f"config: panel {p.get('label')!r} needs a `query` (promql)")
    b = float((cfg.get("panel") or {}).get("brightness", 1.0))
    if not 0.1 <= b <= 1.0:
        sys.exit(f"config: panel.brightness must be in 0.1..1.0, got {b}")
    return cfg


def _history(cfg: dict, panel: dict):
    """Time-series settings for one panel: the global `history:` block + per-panel overrides.
    Returns {span_s, agg, sparkline}, or None if the panel has no `span` (plain instant query)."""
    g = cfg.get("history") or {}
    span = panel.get("span", g.get("span"))
    if not span:
        return None
    return {
        "span_s": metrics.span_to_s(span),
        "agg": panel.get("agg", g.get("agg", "last")),
        "sparkline": panel.get("sparkline", g.get("sparkline", True)),
    }


def _tag(path: str):
    st = os.stat(path)
    return (st.st_mtime_ns, st.st_size)


def make_frame(cfg: dict, specs: list, title: str, offline: bool, tick: int = 0) -> bytes:
    pb = cfg.get("panel") or {}
    variant = pb.get("variant", "jpeg_854")
    img = render.build(cfg, specs, offline=offline,
                       title=title if len((cfg.get("sets") or [])) > 1 else None, tick=tick)
    b = float(pb.get("brightness", 1.0))
    if b < 1.0:  # panel is a backlit LCD w/ fixed backlight -> dim = scale pixel luminance
        img = ImageEnhance.Brightness(img.convert("RGB")).enhance(b)
    img = img.rotate(int(pb.get("rotation", 0)) % 360, expand=True)
    return usbdpanel.encode(img, variant)


class _Cell:
    """Thread-safe handoff between the producer (Mimir->render) and the consumer (USB send).
    Holds only the latest rendered frame + the variant it was encoded for."""

    def __init__(self):
        self._lock = threading.Lock()
        self._payload = None
        self._variant = None

    def put(self, payload: bytes, variant: str):
        with self._lock:
            self._payload = payload
            self._variant = variant

    def get(self):
        with self._lock:
            return self._payload, self._variant


def _producer(cell: _Cell, cfg_path: str, offline: bool):
    """Background thread: hot-reload + set-rolling + Mimir queries + render.

    Owns ALL config/query state and publishes each rendered frame to `cell`.
    It never touches the USB panel — the consumer (main thread) is the sole
    owner of it, so there is no open/send/close race across threads.

    Because the Mimir queries (and the render) happen HERE, off the send loop,
    the consumer can keep re-sending the last frame on a tight cadence and the
    panel's frame stream never gaps — which is exactly what keeps the SSCR-V1
    panel from reverting to its OEM logo while a slow refresh is in flight.
    """
    cfg = load_cfg(cfg_path)
    tag = _tag(cfg_path)
    sets = cfg["sets"]
    m = metrics.endpoint(cfg)
    variant = (cfg.get("panel") or {}).get("variant", "jpeg_854")
    refresh = float(cfg.get("refresh_s", 3))
    hold = float(cfg.get("hold_s", 30))
    si = 0
    deadline = time.monotonic() + hold
    next_refresh = 0.0
    need_render = True
    last_good = None  # last live specs — keep showing them (dimmed) if data drops

    while not stop:
        # --- hot-reload (mtime+size); an invalid edit keeps the previous config ---
        try:
            t2 = _tag(cfg_path)
            if t2 != tag:
                new = load_cfg(cfg_path)
                tag = t2
                cfg = new
                sets = cfg["sets"]
                m = metrics.endpoint(cfg)
                variant = (cfg.get("panel") or {}).get("variant", "jpeg_854")
                refresh = float(cfg.get("refresh_s", 3))
                hold = float(cfg.get("hold_s", 30))
                if si >= len(sets):
                    si = 0
                need_render = True
                log(f"config reloaded: sets={[s.get('name') for s in sets]} variant={variant}")
        except OSError:
            pass
        except SystemExit as e:
            log(f"config change rejected, keeping previous: {e}")

        # --- rolling sets ---
        now = time.monotonic()
        if len(sets) > 1 and now >= deadline:
            si = (si + 1) % len(sets)
            deadline = now + hold
            need_render = True
            log(f"set -> {sets[si].get('name')}")
        s = sets[si]

        # --- refresh: query Mimir + render, every `refresh` s (may block on Mimir — that's fine) ---
        if need_render or now >= next_refresh:
            try:
                if offline:
                    specs = [dict(label=p.get("label", ""), value="--", foot=p.get("unit", ""), bar=None, level="dim")
                             for p in s["panels"]]
                    off = True
                else:
                    specs = []
                    ok = 0
                    for p in s["panels"]:
                        spec = dict(label=p.get("label", ""))
                        spec.update(metrics.panel_spec(m, p, _history(cfg, p)))
                        if spec["level"] != "dim":
                            ok += 1
                        specs.append(spec)
                    off = ok == 0
                    if not off:
                        last_good = specs
                if off:
                    if last_good is not None:
                        log("metrics unreachable — holding last good values (LINK LOST)")
                        specs = [dict(sp, level="dim") for sp in last_good]  # stale: dim, keep numbers
                tick = int(time.time())  # ~1s parity drives the gentle "live" dot
                payload = make_frame(cfg, specs, s.get("name") or "", off, tick=tick)
                cell.put(payload, variant)
                need_render = False
                next_refresh = time.monotonic() + refresh
                log(f"refresh: set={s.get('name')} {len(payload)} B {'[OFFLINE badge]' if off else ''}")
            except Exception as e:
                log(f"refresh error: {e}; retrying")
                next_refresh = time.monotonic() + 1.0
                if need_render:
                    time.sleep(1.0)
        else:
            time.sleep(0.1)


def main() -> int:
    global stop
    ap = argparse.ArgumentParser(description="ChiZhu 87AD:70DB panel: live PromQL -> grid -> USB.")
    ap.add_argument("--config", default=None, help="path to config.yaml (default: <script dir>/config.yaml)")
    ap.add_argument("--once", action="store_true", help="send one frame and exit (no hold/release — panel reverts)")
    ap.add_argument("--offline", action="store_true", help="draw '--' without querying (protocol test)")
    args = ap.parse_args()
    cfg_path = args.config or os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml")

    if not os.path.exists(cfg_path):
        sys.exit(f"no config at {cfg_path}.\n"
                 f"  cp config.example.yaml config.yaml   # then set mimir.url/orgid + your panels\n"
                 f"  # or pass an explicit path:  python main.py --config /path/to/config.yaml")

    cfg = load_cfg(cfg_path)   # validate up-front: sys.exit in the MAIN thread (a bad config in a
                               # daemon thread would only kill that thread, not the process)
    sets = cfg["sets"]
    feed = float(cfg.get("feed_s", 0.4))   # consumer keepalive cadence — re-send the last frame
    cell = _Cell()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    log(f"config={cfg_path} sets={[s.get('name') for s in sets]} feed_s={feed}")
    threading.Thread(target=_producer, args=(cell, cfg_path, args.offline), daemon=True).start()
    log("producer (Mimir->render) thread up; consumer loop below is the panel's sole owner")
    # --- consumer: the SOLE owner of the USB panel; re-sends the latest frame every `feed` s ---
    # It never queries Mimir (the producer thread does), so the panel's frame stream stays
    # continuous and the SSCR-V1 firmware never sees a >~2-3 s gap that would drop it to logo.
    panel = None
    cur_variant = None
    try:
        while not stop:
            payload, variant = cell.get()

            # Reconcile the driver to the variant the current frame was encoded for (a config
            # edit may have changed it); creating a new Panel drops the old one's claim first.
            if variant is not None and variant != cur_variant:
                try:
                    if panel is not None:
                        panel.close(eos=False)
                    panel = usbdpanel.Panel(variant)
                    cur_variant = variant
                    log(f"panel ready: variant={variant}")
                except Exception as e:
                    log(f"panel init failed (variant={variant!r}): {e}")
                    panel, cur_variant = None, None
                    time.sleep(1.0)
                    continue

            if payload is None:   # producer hasn't produced the first frame yet
                time.sleep(0.05)
                continue

            try:
                panel.open()      # no-op while already claimed; re-finds the device after replug
                panel.send(payload)
            except Exception as e:
                log(f"send error: {e}")
                if panel is not None:
                    panel.close(eos=False)   # drop the claim; the next cycle re-opens / re-finds
            if args.once:
                return 0
            time.sleep(feed)
    finally:
        try:
            if panel is not None:
                panel.close()
                log("EOS sent, panel released (panel now shows its boot screen — normal)")
        except Exception as e:
            log(f"close error (ignoring): {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
