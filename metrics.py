"""Data source: run each panel's PromQL against the configured Mimir endpoint.

Generic on purpose — ALL metric knowledge (query, format, thresholds) lives in the panels of
config.yaml; nothing box-specific here. Stdlib only.

A panel is either an INSTANT query (value = first series value) or, when given a `history`
context ({span_s, agg, sparkline}), a TIME SERIES over the window: value = the aggregate
(last/first/min/max/avg) and the points are returned as `series` for a background sparkline.

Semantics:
  value  = instant first series value, OR the aggregate of the series (see `history`)
  total  = optional second (instant) query; bar = value/total, foot = "OF <fmt(total)><unit>"
  warn/crit compare against (value/total*100) when total is set, else against the
             displayed value (so `fmt: pct` panels take % thresholds)
  a query failure only dims that one panel ("--"); the rest stay live
"""
import base64
import json
import os
import time
import urllib.parse
import urllib.request

GiB = 2 ** 30

FMT = {
    "raw": lambda v: f"{v:.0f}",
    "dec1": lambda v: f"{v:.1f}",
    "pct": lambda v: f"{v * 100:.0f}",
    "gib": lambda v: f"{v / GiB:.1f}",
    "gib0": lambda v: f"{v / GiB:.0f}",
}

# Aggregations for the main number when a panel is a time series (history: agg).
AGG = {
    "last": lambda pts: pts[-1][1] if pts else None,
    "first": lambda pts: pts[0][1] if pts else None,
    "min": lambda pts: min(v for _, v in pts) if pts else None,
    "max": lambda pts: max(v for _, v in pts) if pts else None,
    "avg": lambda pts: (sum(v for _, v in pts) / len(pts)) if pts else None,
}


def span_to_s(span) -> int:
    """'1h' | '30m' | '90s' | '2d' (or int seconds) -> seconds, >= 1."""
    if isinstance(span, (int, float)):
        return max(1, int(span))
    s = str(span).strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    try:
        return max(1, int(float(s[:-1]) * units[s[-1]]))
    except (ValueError, KeyError, IndexError):
        raise MetricsError(f"bad span {span!r} (want e.g. '90s', '30m', '1h')")


class MetricsError(Exception):
    pass


def endpoint(cfg: dict) -> dict:
    """mimir block + env overrides (COOLER_PROM_METRICS_URL/ORGID) -> client settings."""
    m = dict(cfg.get("mimir") or {})
    m["url"] = os.environ.get("COOLER_PROM_METRICS_URL", m.get("url", "http://prometheus:9090"))
    m["orgid"] = os.environ.get("COOLER_PROM_METRICS_ORGID", m.get("orgid", ""))
    ba = m.get("basic_auth") or {}
    m["basic_auth"] = (ba.get("username") or "", ba.get("password") or "")
    return m


def query(m: dict, expr: str, timeout: float = 5.0) -> list:
    url = m["url"].rstrip("/") + "/api/v1/query?query=" + urllib.parse.quote(expr)
    req = urllib.request.Request(url, headers={"X-Scope-OrgID": m.get("orgid", "")})
    if m.get("basic_auth"):
        cred = base64.b64encode(f"{m['basic_auth'][0]}:{m['basic_auth'][1]}".encode()).decode()
        req.add_header("Authorization", "Basic " + cred)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.load(r)
    except Exception as e:
        raise MetricsError(f"query failed: {e}") from e
    if body.get("status") != "success":
        raise MetricsError(f"bad status: {body.get('error', body)}")
    return body["data"]["result"]


def query_range(m: dict, expr: str, span_s: int, timeout: float = 6.0, max_points: int = 90) -> list:
    """First series of `expr` over [now-span_s, now] as [[ts, value], ...], bounded to ~max_points.

    step is chosen so the point count stays small for any span — a wall-panel sparkline only
    needs ~90 samples across a few hundred px, so a long window is still one cheap query.
    """
    end = int(time.time())
    start = end - span_s
    step = max(15, span_s // max_points)
    url = (m["url"].rstrip("/") + "/api/v1/query_range?query=" + urllib.parse.quote(expr)
           + f"&start={start}&end={end}&step={step}")
    req = urllib.request.Request(url, headers={"X-Scope-OrgID": m.get("orgid", "")})
    if m.get("basic_auth"):
        cred = base64.b64encode(f"{m['basic_auth'][0]}:{m['basic_auth'][1]}".encode()).decode()
        req.add_header("Authorization", "Basic " + cred)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.load(r)
    except Exception as e:
        raise MetricsError(f"range query failed: {e}") from e
    if body.get("status") != "success":
        raise MetricsError(f"bad status: {body.get('error', body)}")
    res = body["data"]["result"]
    return [[float(ts), float(v)] for ts, v in res[0]["values"]] if res else []


def _num(m: dict, expr: str) -> float | None:
    if not expr:
        return None
    r = query(m, expr)
    return float(r[0]["value"][1]) if r else None


def _level(panel: dict, v: float, total: float | None) -> str:
    ref = (v / total * 100.0) if total else (v * 100.0 if panel.get("fmt") == "pct" else v)
    if panel.get("crit") is not None and ref >= float(panel["crit"]):
        return "crit"
    if panel.get("warn") is not None and ref >= float(panel["warn"]):
        return "warn"
    return "ok"


def panel_spec(m: dict, panel: dict, history: dict | None = None) -> dict:
    """Resolve one panel to a display spec {value, foot, bar, level, series}.

    With `history` ({span_s, agg, sparkline}) the query is a time series: the main number is the
    aggregate of the window and (unless sparkline is off) `series` carries the points for a
    background sparkline. Without it, a plain instant query (no series) — the legacy behavior.
    `total` is always an instant query (a capacity) and drives the bar. On any failure a dim "--".
    """
    try:
        series = None
        if history:
            pts = query_range(m, panel.get("query"), int(history.get("span_s", 3600)))
            if not pts:
                raise MetricsError("empty series")
            v = AGG.get(history.get("agg", "last"), AGG["last"])(pts)
            if v is None:
                raise MetricsError("empty series")
            if history.get("sparkline", True):
                series = pts
        else:
            v = _num(m, panel.get("query"))
            if v is None:
                raise MetricsError("empty result")
        total = _num(m, panel.get("total"))
        fmt = FMT.get(panel.get("fmt", "raw"), FMT["raw"])
        unit = panel.get("unit", "")
        foot = f"OF {fmt(total)}{unit}" if total else unit
        bar = min(1.0, max(0.0, v / total)) if total else (v if panel.get("fmt") == "pct" else None)
        return dict(value=fmt(v), foot=foot, bar=bar, level=_level(panel, v, total), series=series)
    except MetricsError:
        return dict(value="--", foot=panel.get("unit", ""), bar=None, level="dim", series=None)
