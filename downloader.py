"""Descarga de vídeos con yt-dlp: máxima calidad real (4K/8K/HDR), progreso y cancelación."""
from __future__ import annotations

import os
import shutil
import threading
from typing import Callable, Optional

from yt_dlp import YoutubeDL


class DescargaCancelada(Exception):
    pass


QUALITIES = {
    "Máxima (4K/8K)": None,
    "2160p (4K)": 2160,
    "1440p (2K)": 1440,
    "1080p": 1080,
    "720p": 720,
}


def _format_string(max_height: Optional[int], force_h264: bool) -> str:
    h = f"[height<={max_height}]" if max_height else ""
    if force_h264:
        # Nota: H.264 (avc1) en YouTube está limitado a 1080p máximo.
        # Si se pide máxima calidad, primero intentamos la altura máxima real y luego avc1.
        return f"bv*[vcodec^=avc1]{h}+ba[ext=m4a]/bv*{h}+ba/b{h}"
    # Selección pura sin restricción de códec: permite traer 4K/8K en VP9 o AV1 con el mayor bitrate
    return f"bv*{h}+ba/b{h}"


def descargar_video_web(
    url: str,
    output_dir: str = "downloads",
    max_height: Optional[int] = None,
    compat_h264: bool = False,
    progress_cb: Optional[Callable[[dict], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("FFmpeg no está en el PATH (hace falta para unir vídeo y audio).")
    os.makedirs(output_dir, exist_ok=True)

    def hook(d):
        if cancel_event is not None and cancel_event.is_set():
            raise DescargaCancelada()
        if not progress_cb:
            return
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            progress_cb({
                "stage": "downloading",
                "percent": (done / total) if total else 0.0,
                "speed": d.get("speed") or 0,
                "eta": d.get("eta"),
            })
        elif d["status"] == "finished":
            progress_cb({"stage": "processing", "percent": 1.0, "speed": 0, "eta": None})

    # Orden de prioridad estricto:
    # 1. Mayor resolución (4K > 2K > 1080p)
    # 2. Mayor framerate (60fps > 30fps)
    # 3. Mayor bitrate de video y audio (vbr, abr) para evitar pixelado por compresión
    format_sort = ["res", "fps", "vbr", "abr"]
    if compat_h264:
        # Si el usuario marca compatibilidad, prefiere H.264 solo a igual resolución
        format_sort.append("vcodec:h264")

    opts = {
        "format": _format_string(max_height, compat_h264),
        "format_sort": format_sort,
        "outtmpl": os.path.join(output_dir, "%(title).150B [%(id)s].%(ext)s"),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "windowsfilenames": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 5,
        "fragment_retries": 5,
        "concurrent_fragment_downloads": 4,
        "progress_hooks": [hook],
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        try:
            path = info["requested_downloads"][0]["filepath"]
        except (KeyError, IndexError, TypeError):
            base, _ = os.path.splitext(ydl.prepare_filename(info))
            path = base + ".mp4"
    return os.path.abspath(path)