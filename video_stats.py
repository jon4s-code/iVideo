"""Muestra estadísticas objetivas de uno o varios vídeos con FFprobe."""

from __future__ import annotations

import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path


def numero(valor):
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def fps_de(valor):
    try:
        resultado = float(Fraction(str(valor)))
        return f"{resultado:.3f}".rstrip("0").rstrip(".")
    except (ValueError, ZeroDivisionError, TypeError):
        return "desconocido"


def analizar_video(path: str) -> dict:
    archivo = Path(path).expanduser().resolve()

    if not archivo.is_file():
        raise FileNotFoundError(f"No existe: {archivo}")

    comando = [
        "ffprobe",
        "-v", "error",
        "-show_format",
        "-show_streams",
        "-of", "json",
        str(archivo),
    ]

    resultado = subprocess.run(
        comando,
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
        errors="replace",
    )

    datos = json.loads(resultado.stdout)
    formato = datos.get("format", {})
    streams = datos.get("streams", [])

    video = next(
        (s for s in streams if s.get("codec_type") == "video"),
        {},
    )
    audio = next(
        (s for s in streams if s.get("codec_type") == "audio"),
        {},
    )

    tamano_mb = archivo.stat().st_size / (1024 * 1024)
    bitrate_total = numero(formato.get("bit_rate"))
    bitrate_video = numero(video.get("bit_rate"))
    bitrate_audio = numero(audio.get("bit_rate"))

    duracion = numero(formato.get("duration"))
    if duracion is None:
        duracion = numero(video.get("duration"))

    fps = fps_de(
        video.get("avg_frame_rate")
        or video.get("r_frame_rate")
    )

    resolucion = (
        f"{video.get('width', '?')}×{video.get('height', '?')}"
    )

    return {
        "archivo": str(archivo),
        "tamaño_mb": round(tamano_mb, 2),
        "contenedor": formato.get("format_name", "desconocido"),
        "duracion_s": round(duracion, 3) if duracion is not None else None,
        "bitrate_total_mbps": (
            round(bitrate_total / 1_000_000, 3)
            if bitrate_total else None
        ),
        "resolucion": resolucion,
        "fps": fps,
        "codec_video": video.get("codec_name", "desconocido"),
        "perfil_video": video.get("profile", "desconocido"),
        "bitrate_video_mbps": (
            round(bitrate_video / 1_000_000, 3)
            if bitrate_video else None
        ),
        "pix_fmt": video.get("pix_fmt", "desconocido"),
        "color_range": video.get("color_range", "no indicado"),
        "color_space": video.get("color_space", "no indicado"),
        "color_transfer": video.get("color_transfer", "no indicado"),
        "color_primaries": video.get("color_primaries", "no indicado"),
        "codec_audio": audio.get("codec_name", "sin audio"),
        "bitrate_audio_kbps": (
            round(bitrate_audio / 1000, 1)
            if bitrate_audio else None
        ),
        "frecuencia_audio_hz": audio.get("sample_rate", "no indicada"),
        "canales_audio": audio.get("channels", "no indicado"),
    }


def imprimir_reporte(datos: dict) -> str:
    lineas = [
        "=" * 70,
        f"ARCHIVO: {datos['archivo']}",
        "=" * 70,
    ]

    for clave, valor in datos.items():
        if clave == "archivo":
            continue
        lineas.append(f"{clave}: {valor}")

    return "\n".join(lineas)


def main():
    archivos = sys.argv[1:]

    if not archivos:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        archivos = list(
            filedialog.askopenfilenames(
                title="Selecciona los vídeos que deseas comparar",
                filetypes=[
                    ("Vídeos", "*.mkv *.mp4 *.webm *.mov *.avi"),
                    ("Todos los archivos", "*.*"),
                ],
            )
        )
        root.destroy()

    if not archivos:
        print("No seleccionaste ningún vídeo.")
        return

    reportes = []

    for archivo in archivos:
        try:
            datos = analizar_video(archivo)
            reporte = imprimir_reporte(datos)
            print(reporte)
            reportes.append(reporte)

            salida = Path(archivo).with_name(
                Path(archivo).name + ".stats.txt"
            )
            salida.write_text(reporte + "\n", encoding="utf-8")
            print(f"\nInforme guardado: {salida}\n")

        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            print(f"ERROR analizando {archivo}: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()