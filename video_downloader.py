"""Descargador con yt-dlp: máxima calidad disponible, progreso y cancelación."""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Callable, Optional

from yt_dlp import YoutubeDL


class DescargaCancelada(Exception):
    """La descarga fue cancelada por el usuario."""


QUALITIES = {
    "Máxima (4K/8K)": None,
    "2160p (4K)": 2160,
    "1440p (2K)": 1440,
    "1080p": 1080,
    "720p": 720,
}


def _format_string(max_height: Optional[int]) -> str:
    """Selecciona vídeo y audio por separado y permite fusionarlos sin recodificar."""
    height_filter = (
        f"[height<=?{int(max_height)}]"
        if max_height is not None
        else ""
    )

    # Primero: mejor vídeo + mejor audio.
    # Alternativa: mejor formato combinado, si no hay pistas separadas.
    return (
        f"bestvideo{height_filter}+bestaudio/"
        f"best{height_filter}"
    )


def _get_output_path(
    ydl: YoutubeDL,
    info: dict,
    output_dir: Path,
) -> Path:
    """Localiza el archivo final después de la fusión de pistas."""
    prepared = Path(ydl.prepare_filename(info))
    base = prepared.with_suffix("")
    video_id = str(info.get("id", ""))

    candidates = [
        base.with_suffix(".mkv"),
        base.with_suffix(".mp4"),
        base.with_suffix(".webm"),
        base.with_suffix(".mov"),
    ]

    for key in ("filepath", "_filename"):
        value = info.get(key)
        if value:
            candidates.append(Path(value))

    # Priorizar los candidatos que realmente existen en disco.
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()

    # Alternativa por si yt-dlp cambió el nombre/extensión tras la fusión.
    matches = [
        p for p in output_dir.iterdir()
        if p.is_file()
        and video_id
        and f"[{video_id}]" in p.name
        and p.suffix.lower() in {".mkv", ".mp4", ".webm", ".mov"}
    ]

    if matches:
        return max(matches, key=lambda p: p.stat().st_mtime).resolve()

    raise FileNotFoundError(
        "La descarga terminó, pero no se encontró el archivo final. "
        "Comprueba los mensajes de FFmpeg y yt-dlp."
    )


def descargar_video_web(
    url: str,
    output_dir: str = "downloads",
    max_height: Optional[int] = None,
    compat_h264: bool = False,
    progress_cb: Optional[Callable[[dict], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """
    Descarga el mejor vídeo disponible hasta la altura elegida.

    max_height=None significa sin límite de altura.
    No recodifica el vídeo ni el audio.
    Devuelve la ruta absoluta del archivo final.
    """
    url = (url or "").strip()
    if not url:
        raise ValueError("Introduce una URL.")

    if shutil.which("ffmpeg") is None:
        raise RuntimeError(
            "FFmpeg no está en el PATH. Es necesario para fusionar vídeo y audio."
        )

    if cancel_event is not None and cancel_event.is_set():
        raise DescargaCancelada()

    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    # Resolución > FPS > rango dinámico > bitrate > protocolo > códec.
    # El bitrate tiene prioridad sobre el códec: así evitamos elegir AV1
    # solo por su preferencia de códec si existe otra pista de mayor bitrate.
    format_sort = [
        "res",
        "fps",
        "hdr:12",
        "vbr",
        "proto",
        "vcodec",
        "abr",
        "acodec",
    ]

    # H.264 solo es una preferencia de compatibilidad secundaria.
    # No se limita la selección a H.264 porque eso podría bajar de 4K a 1080p.
    if compat_h264:
        format_sort = [
            "res",
            "fps",
            "hdr:12",
            "vbr",
            "proto",
            "vcodec:h264",
            "abr",
            "acodec",
        ]

    def progress_hook(data: dict) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DescargaCancelada()

        if not progress_cb:
            return

        status = data.get("status")

        if status == "downloading":
            total = (
                data.get("total_bytes")
                or data.get("total_bytes_estimate")
                or 0
            )
            downloaded = data.get("downloaded_bytes") or 0

            progress_cb({
                "stage": "downloading",
                "percent": min(downloaded / total, 1.0) if total else 0.0,
                "speed": data.get("speed") or 0,
                "eta": data.get("eta"),
                "filename": data.get("filename"),
            })

        elif status == "finished":
            progress_cb({
                "stage": "processing",
                "percent": 1.0,
                "speed": 0,
                "eta": None,
            })

    options = {
        "format": _format_string(max_height),
        "format_sort": format_sort,
        "format_sort_force": True,

        "outtmpl": str(
            destination / "%(title).150B [%(id)s].%(ext)s"
        ),

        # MKV admite VP9, AV1 y distintas pistas de audio.
        # El remuxado/fusión no recodifica las pistas.
        "merge_output_format": "mkv",

        "noplaylist": True,
        "windowsfilenames": True,
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,

        "retries": 10,
        "fragment_retries": 10,
        "file_access_retries": 5,
        "extractor_retries": 5,
        "concurrent_fragment_downloads": 4,

        "progress_hooks": [progress_hook],
    }

    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)

            if cancel_event is not None and cancel_event.is_set():
                raise DescargaCancelada()

            if not info:
                raise RuntimeError("yt-dlp no devolvió información del vídeo.")

            final_path = _get_output_path(ydl, info, destination)

        if progress_cb:
            progress_cb({
                "stage": "complete",
                "percent": 1.0,
                "speed": 0,
                "eta": None,
                "filepath": str(final_path),
            })

        return str(final_path)

    except DescargaCancelada:
        raise

    except Exception as exc:
        if cancel_event is not None and cancel_event.is_set():
            raise DescargaCancelada() from exc
        raise