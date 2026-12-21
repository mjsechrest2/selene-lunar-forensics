#!/usr/bin/env python3
"""
SELENE — 8GB-Safe LROC WMS Bounding-Box Tile Streamer.

Streams high-resolution lunar imagery tiles from NASA/GSFC/ASU/IM LROC WMS
endpoints with retry/exponential backoff, captures exact spatial resolution and
optional sun-incidence metadata, runs a caller-supplied extraction callback on
each tile array, and deletes the temporary tile file immediately after
extraction so local disk usage stays bounded.
"""

from __future__ import annotations

import io
import math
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
DEFAULT_UA = (
    "Mozilla/5.0 (compatible; Google-Agent; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
)


@dataclass
class TileMetadata:
    layer: str
    bbox: tuple[float, float, float, float]  # (min_lon, min_lat, max_lon, max_lat)
    width_px: int
    height_px: int
    resolution_m_px: float
    sun_incidence_deg: float | None
    wms_url: str
    fetched_bytes: int
    temp_deleted: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_resolution_m_px(
    bbox: tuple[float, float, float, float], width_px: int, height_px: int
) -> float:
    """Estimate ground sample distance (m/px) on a spherical Moon."""
    min_lon, min_lat, max_lon, max_lat = bbox
    mid_lat_rad = math.radians((min_lat + max_lat) / 2.0)
    dx_m = math.radians(abs(max_lon - min_lon)) * LUNAR_RADIUS_M * max(math.cos(mid_lat_rad), 1e-4)
    dy_m = math.radians(abs(max_lat - min_lat)) * LUNAR_RADIUS_M
    return round(max(dx_m / max(width_px, 1), dy_m / max(height_px, 1)), 3)


def generate_bbox_grid(
    min_lon: float,
    min_lat: float,
    max_lon: float,
    max_lat: float,
    step_deg: float,
) -> list[tuple[float, float, float, float]]:
    """Generate non-overlapping bounding-box tiles across a region of interest."""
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


def fetch_bytes_with_retry(
    url: str,
    timeout_s: float = 20.0,
    max_retries: int = 3,
    backoff_base_s: float = 1.5,
    user_agent: str = DEFAULT_UA,
) -> bytes:
    """Fetch URL bytes with exponential backoff on transient HTTP/network failures."""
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
    """
    Stream a single WMS tile to a temporary file, decode to normalized [0, 1]
    grayscale numpy array, invoke `extractor(arr, meta)`, and ALWAYS delete the
    temporary file immediately after extraction (8GB drive discipline).
    """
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
