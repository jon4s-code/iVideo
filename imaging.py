"""Procesado de imagen puro (sin GUI): recorte, reescalado y ajustes."""
from __future__ import annotations

import cv2
import numpy as np
from PIL import Image, ImageEnhance, ImageFilter

DEFAULT_ADJ = dict(brightness=1.0, contrast=1.0, saturation=1.0,
                   sharpness=1.0, temperature=0.0, vignette=0.0)

PRESETS = {
    "Original": {},
    "Vívido": dict(contrast=1.12, saturation=1.35, sharpness=1.25),
    "Cine": dict(contrast=1.15, saturation=0.88, temperature=-0.15, vignette=0.35),
    "Cálido": dict(temperature=0.35, saturation=1.1),
    "Frío": dict(temperature=-0.35, saturation=1.05),
    "Blanco y negro": dict(saturation=0.0, contrast=1.15),
    "Suave": dict(brightness=1.05, contrast=0.92, saturation=0.95),
}


def crop_box(src_w, src_h, aspect, zoom, cx, cy):
    """Caja (l, t, r, b) en píxeles de origen con la proporción dada, zoom >= 1 y centro (cx, cy)."""
    if src_w / src_h > aspect:
        base_h, base_w = src_h, aspect * src_h
    else:
        base_w, base_h = src_w, src_w / aspect
    zoom = max(1.0, zoom)
    w, h = base_w / zoom, base_h / zoom
    left = min(max(cx - w / 2, 0), src_w - w)
    top = min(max(cy - h / 2, 0), src_h - h)
    return left, top, left + w, top + h


def _is_default(adj):
    return all(abs(adj.get(k, v) - v) < 1e-3 for k, v in DEFAULT_ADJ.items())


def _vignette(arr: np.ndarray, strength: float):
    h, w = arr.shape[:2]
    sh, sw = max(8, h // 8), max(8, w // 8)
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    x = (xx / (sw - 1)) * 2 - 1
    y = (yy / (sh - 1)) * 2 - 1
    r = np.sqrt(x * x + y * y) / np.sqrt(2.0)
    small = 1.0 - strength * np.clip((r - 0.3) / 0.7, 0, 1) ** 2
    mask = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    step = 256  # por bloques para no disparar la RAM en 4K
    for y0 in range(0, h, step):
        blk = arr[y0:y0 + step].astype(np.float32)
        blk *= mask[y0:y0 + step, :, None]
        arr[y0:y0 + step] = np.clip(blk, 0, 255).astype(np.uint8)


def apply_adjustments(img: Image.Image, adj: dict) -> Image.Image:
    if _is_default(adj):
        return img
    if abs(adj["brightness"] - 1) > 1e-3:
        img = ImageEnhance.Brightness(img).enhance(adj["brightness"])
    if abs(adj["contrast"] - 1) > 1e-3:
        img = ImageEnhance.Contrast(img).enhance(adj["contrast"])
    if abs(adj["saturation"] - 1) > 1e-3:
        img = ImageEnhance.Color(img).enhance(adj["saturation"])
    if abs(adj["sharpness"] - 1) > 1e-3:
        img = ImageEnhance.Sharpness(img).enhance(adj["sharpness"])
    t = adj["temperature"]
    if abs(t) > 1e-3:
        r, g, b = img.split()
        r = r.point([min(255, int(i * (1 + 0.20 * t))) for i in range(256)])
        b = b.point([min(255, int(i * (1 - 0.20 * t))) for i in range(256)])
        img = Image.merge("RGB", (r, g, b))
    if adj["vignette"] > 1e-3:
        arr = np.array(img)
        _vignette(arr, adj["vignette"])
        img = Image.fromarray(arr)
    return img


def render_final(src: Image.Image, box, out_size, adj: dict) -> Image.Image:
    """Recorta con la caja, reescala con Lanczos al tamaño de salida y aplica ajustes."""
    l, t, r, b = box
    if out_size is None:
        out_size = (max(1, round(r - l)), max(1, round(b - t)))
    out = src.resize(out_size, Image.LANCZOS, box=(l, t, r, b))
    if out_size[0] / max(1.0, (r - l)) > 1.05:  # se amplió: recupera algo de nitidez
        out = out.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))
    return apply_adjustments(out, adj)