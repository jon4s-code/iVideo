import os
import shutil
import subprocess


def exportar_clip_hd(
    video_path: str,
    start_s: float,
    end_s: float,
    output_dir: str,
    reencode: bool = False,
) -> str:
    """Recorta un fragmento del video en resolución nativa usando FFmpeg.

    - reencode=False: Instantáneo (stream copy, sin pérdida de calidad, corta en keyframes).
    - reencode=True: Frame-exacto con libx264 (CRF 17, calidad visualmente sin pérdida).
    """
    if not shutil.which("ffmpeg"):
        raise RuntimeError("FFmpeg no está instalado o no se encuentra en el PATH.")

    os.makedirs(output_dir, exist_ok=True)
    raw_name = os.path.splitext(os.path.basename(video_path))[0][:50]
    safe_stem = "".join(c for c in raw_name if c.isalnum() or c in " -_[]()").strip()
    out_path = os.path.join(output_dir, f"{safe_stem}_{start_s:.2f}s-{end_s:.2f}s_HD.mp4")

    duration = end_s - start_s
    if duration <= 0:
        raise ValueError("El tiempo final (B) debe ser mayor que el inicial (A).")

    if not reencode:
        # Corte ultra rápido sin recodificar (mantiene 100% la calidad y resolución original)
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{start_s:.3f}",
            "-i", video_path,
            "-t", f"{duration:.3f}",
            "-c", "copy",
            "-avoid_negative_ts", "make_zero",
            out_path,
        ]
    else:
        # Corte exacto al fotograma en alta calidad (ideal para loops o fondos de pantalla animados)
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{start_s:.3f}",
            "-i", video_path,
            "-t", f"{duration:.3f}",
            "-c:v", "libx264",
            "-crf", "17",
            "-preset", "fast",
            "-c:a", "aac",
            "-b:a", "192k",
            out_path,
        ]

    # Evitar que se abra una ventana negra de consola en Windows
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    res = subprocess.run(cmd, capture_output=True, text=True, creationflags=creationflags)

    if res.returncode != 0 or not os.path.isfile(out_path):
        raise RuntimeError(f"Error de FFmpeg: {res.stderr.splitlines()[-1] if res.stderr else 'Desconocido'}")

    return out_path