#!/usr/bin/env python3
"""
SELENE — 8GB-Safe LROC WMS & PDS ODE NAC Streaming Pipeline (v1.3.0).

Supports:
1. LROC WMS tile streaming (`wms.im-ldi.com/lroc`) with retry/backoff and
   guaranteed immediate temp-tile deletion.
2. Live PDS ODE REST API (`oderest.rsl.wustl.edu/live2`, `PT=CDRNAC4`)
   metadata discovery returning exact calibrated 0.4–2.0 m/px LROC NAC product
   IDs, solar incidence angles, emission angles, map resolution (m/px), UTC
   observation dates, and product/label URLs.
3. Honest binary fetch status reporting (e.g., HTTP 403 CloudFront/WAF block on
   direct `.IMG`/`.tif` downloads) without fabricating imagery or detections.
"""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image

LUNAR_RADIUS_M = 1_737_400.0
DEFAULT_WMS_URL = "https://wms.im-ldi.com/lroc"
DEFAULT_ODE_URL = "https://oderest.rsl.wustl.edu/live2/"
DEFAULT_UA = (
    "Mozilla/5.0 (compatible; Google-Agent; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
)


@dataclass
class TileMetadata:
    layer: str
    bbox: tuple[float, float, float, float]
    width_px: int
    height_px: int
    resolution_m_px: float
    sun_incidence_deg: float | None
    wms_url: str
    fetched_bytes: int
    temp_deleted: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class NACProduct:
    product_id: str
    map_resolution_m_px: float | None
    incidence_angle_deg: float | None
    emission_angle_deg: float | None
    phase_angle_deg: float | None
    utc_start_time: str | None
    img_url: str | None
    label_url: str | None
    external_url: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_resolution_m_px(
    bbox: tuple[float, float, float, float], width_px: int, height_px: int
) -> float:
    min_lon, min_lat, max_lon, max_lat = bbox
    mid_lat_rad = math.radians((min_lat + max_lat) / 2.0)
    dx_m = math.radians(abs(max_lon - min_lon)) * LUNAR_RADIUS_M * max(math.cos(mid_lat_rad), 1e-4)
    dy_m = math.radians(abs(max_lat - min_lat)) * LUNAR_RADIUS_M
    return round(max(dx_m / max(width_px, 1), dy_m / max(height_px, 1)), 3)


def generate_bbox_grid(
    min_lon: float, min_lat: float, max_lon: float, max_lat: float, step_deg: float
) -> list[tuple[float, float, float, float]]:
    boxes: list[tuple[float, float, float, float]] = []
    lat = min_lat
    while lat < max_lat - 1e-9:
        next_lat = min(lat + step_deg, max_lat)
        lon = min_lon
        while lon < max_lon - 1e-9:
            next_lon = min(lon + step_deg, max_lon)
            boxes.append((round(lon, 6), round(lat, 6), round(next_lon, 6), round(next_lat, 6)))
            lon = next_lon
        lat = next_lat
    return boxes


def build_wms_getmap_url(
    layer: str,
    bbox: tuple[float, float, float, float],
    width_px: int = 512,
    height_px: int = 512,
    wms_base: str = DEFAULT_WMS_URL,
    img_format: str = "image/png",
) -> str:
    params = {
        "SERVICE": "WMS",
        "VERSION": "1.1.1",
        "REQUEST": "GetMap",
        "LAYERS": layer,
        "STYLES": "",
        "SRS": "EPSG:4326",
        "BBOX": ",".join(f"{v:.6f}" for v in bbox),
        "WIDTH": str(width_px),
        "HEIGHT": str(height_px),
        "FORMAT": img_format,
    }
    return f"{wms_base}?{urllib.parse.urlencode(params)}"


def build_ode_nac_query_url(
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
    product_type: str = "CDRNAC4",
    limit: int = 10,
    ode_base: str = DEFAULT_ODE_URL,
) -> str:
    params = {
        "query": "product",
        "results": "cmf",
        "output": "JSON",
        "pt": product_type,
        "target": "moon",
        "ihid": "LRO",
        "iid": "LROC",
        "minlat": f"{min_lat:.4f}",
        "maxlat": f"{max_lat:.4f}",
        "westernlon": f"{min_lon % 360.0:.4f}",
        "easternlon": f"{max_lon % 360.0:.4f}",
        "limit": str(limit),
    }
    return f"{ode_base}?{urllib.parse.urlencode(params)}"


def _to_float(v: Any) -> float | None:
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def parse_ode_nac_response(payload: dict[str, Any]) -> list[NACProduct]:
    """Parse PDS ODE REST JSON payload into typed NACProduct records."""
    res = payload.get("ODEResults", {})
    prods = res.get("Products")
    if not isinstance(prods, dict):
        return []
    plist = prods.get("Product", [])
    if isinstance(plist, dict):
        plist = [plist]

    out: list[NACProduct] = []
    for pr in plist:
        img_url = None
        pid = None
        pfiles = pr.get("Product_files", {})
        if isinstance(pfiles, dict):
            flist = pfiles.get("Product_file", [])
            if isinstance(flist, dict):
                flist = [flist]
            for f in flist:
                fname = (f.get("FileName") or "")
                if fname.upper().endswith(".IMG"):
                    img_url = f.get("URL")
                    pid = fname.rsplit(".", 1)[0]
                    break
        ext_url = pr.get("External_url")
        if not pid and isinstance(ext_url, str) and "/" in ext_url:
            pid = ext_url.rstrip("/").split("/")[-1]

        out.append(
            NACProduct(
                product_id=pid or "UNKNOWN",
                map_resolution_m_px=_to_float(pr.get("Map_resolution")),
                incidence_angle_deg=_to_float(pr.get("Incidence_angle")),
                emission_angle_deg=_to_float(pr.get("Emission_angle")),
                phase_angle_deg=_to_float(pr.get("Phase_angle")),
                utc_start_time=pr.get("UTC_start_time"),
                img_url=img_url,
                label_url=pr.get("LabelURL"),
                external_url=ext_url,
            )
        )
    return out


def fetch_bytes_with_retry(
    url: str,
    timeout_s: float = 20.0,
    max_retries: int = 3,
    backoff_base_s: float = 1.5,
    user_agent: str = DEFAULT_UA,
) -> bytes:
    last_err: Exception | None = None
    for attempt in range(max_retries):
        req = urllib.request.Request(url, headers={"User-Agent": user_agent})
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return resp.read()
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            last_err = exc
            if attempt < max_retries - 1:
                time.sleep(backoff_base_s * (2 ** attempt))
    raise RuntimeError(f"Failed after {max_retries} attempts for {url}: {last_err}")


def query_ode_nac_products(
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
    limit: int = 10,
    fetcher: Callable[[str], bytes] | None = None,
) -> list[NACProduct]:
    url = build_ode_nac_query_url(min_lat, max_lat, min_lon, max_lon, limit=limit)
    if fetcher is not None:
        raw = fetcher(url)
    else:
        proc = subprocess.run(
            ["curl", "-s", "-L", "-A", DEFAULT_UA, "--max-time", "20", "--retry", "2", url],
            capture_output=True,
            check=True,
        )
        raw = proc.stdout
    return parse_ode_nac_response(json.loads(raw.decode("utf-8")))


def probe_http_status(url: str, timeout_s: int = 10) -> int:
    """Return final HTTP status code for a HEAD request (0 on timeout/network failure)."""
    proc = subprocess.run(
        ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-I", "-L", "-A", DEFAULT_UA, "--max-time", str(timeout_s), url],
        capture_output=True,
        text=True,
    )
    try:
        return int(proc.stdout.strip() or "0")
    except ValueError:
        return 0


def stream_and_process_tile(
    layer: str,
    bbox: tuple[float, float, float, float],
    extractor: Callable[[np.ndarray, TileMetadata], Any],
    width_px: int = 512,
    height_px: int = 512,
    sun_incidence_deg: float | None = None,
    wms_base: str = DEFAULT_WMS_URL,
    fetcher: Callable[[str], bytes] | None = None,
    temp_dir: Path | None = None,
) -> tuple[Any, TileMetadata]:
    url = build_wms_getmap_url(layer, bbox, width_px=width_px, height_px=height_px, wms_base=wms_base)
    raw = fetcher(url) if fetcher is not None else fetch_bytes_with_retry(url)
    res_m_px = estimate_resolution_m_px(bbox, width_px, height_px)

    tmp_path: Path | None = None
    deleted = False
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", dir=temp_dir, delete=False) as tf:
            tf.write(raw)
            tmp_path = Path(tf.name)
        with Image.open(tmp_path) as im:
            arr = np.asarray(im.convert("L"), dtype=np.float32) / 255.0
        meta = TileMetadata(
            layer=layer,
            bbox=bbox,
            width_px=int(arr.shape[1]),
            height_px=int(arr.shape[0]),
            resolution_m_px=res_m_px,
            sun_incidence_deg=sun_incidence_deg,
            wms_url=url,
            fetched_bytes=len(raw),
            temp_deleted=True,
        )
        result = extractor(arr, meta)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()
            deleted = not tmp_path.exists()

    meta.temp_deleted = deleted
    return result, meta
