"""Motor de vídeo optimizado con Seek Instantáneo (Fast-Scrub) y decodificación asíncrona."""
from __future__ import annotations

import threading
import time
import cv2


def read_exact_frame(path: str, index: int, preroll: int = 16):
    """Lee el frame `index` a resolución nativa (para capturas). Devuelve BGR o None."""
    cap = cv2.VideoCapture(path)
    try:
        if not cap.isOpened():
            return None
        start = max(0, index - preroll)
        if start:
            cap.set(cv2.CAP_PROP_POS_FRAMES, start)
        pos = start
        while pos < index:
            if not cap.grab():
                return None
            pos += 1
        ok, frame = cap.read()
        return frame if ok else None
    finally:
        cap.release()


class VideoEngine:
    PREROLL = 8                # Reducido de 24 a 8 para respuesta 3x más rápida en pasos cortos
    FORWARD_SKIP_LIMIT = 35    # Reducido de 120 a 35: evita decodificar decenas de frames 4K en vano

    def __init__(self):
        self._cond = threading.Condition()
        self._out_lock = threading.Lock()
        self._thread = None
        self._cap = None

        self._stop = False
        self._playing = False
        self._seek = None
        self._fast_seek = False
        self._speed = 1.0
        self._reanchor = False
        self._target = (960, 540)

        self._pos = 0
        self._t0 = 0.0
        self._i0 = 0
        self._last_raw = None

        self._current = 0
        self._latest = None
        self._version = 0

        self.path = None
        self.fps = 30.0
        self.total_frames = 0
        self.width = 0
        self.height = 0
        self.codec = ""
        self.loaded = False

    def load(self, path: str):
        self._shutdown_worker()
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            raise ValueError("No se pudo abrir el vídeo (¿falta el códec?).")
        # Optimizar búfer interno de OpenCV para no acumular frames viejos
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 2)
        ok, first = cap.read()
        if not ok or first is None:
            cap.release()
            raise ValueError(
                "No se pudo decodificar el vídeo. Si viene de la web prueba el modo "
                "'Compatible (H.264)' al descargar: OpenCV no siempre lee AV1/VP9."
            )
        fourcc = int(cap.get(cv2.CAP_PROP_FOURCC))
        self.codec = "".join(chr((fourcc >> 8 * i) & 0xFF) for i in range(4)).strip()
        self.fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
        self.height, self.width = first.shape[:2]
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

        self._cap = cap
        self.path = path
        self._pos = 0
        self._current = 0
        self._last_raw = first
        self._latest = None
        self._playing = False
        self._stop = False
        self._seek = 0
        self._fast_seek = True
        self._reanchor = False
        self.loaded = True

        self._thread = threading.Thread(target=self._run, name="video-decoder", daemon=True)
        self._thread.start()

    def _shutdown_worker(self):
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        if self._cap:
            self._cap.release()
            self._cap = None
        self.loaded = False

    def close(self):
        self._shutdown_worker()

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def current_index(self) -> int:
        return self._current

    def set_target_size(self, w: int, h: int):
        w, h = max(64, int(w)), max(64, int(h))
        if abs(w - self._target[0]) < 4 and abs(h - self._target[1]) < 4:
            return
        self._target = (w, h)
        if self.loaded and not self._playing and self._last_raw is not None:
            self._publish(self._current, self._last_raw, fast=True)

    def seek(self, index: int, fast: bool = True):
        """Si fast=True, salta directo al frame sin preroll pesado (respuesta instantánea)."""
        if not self.loaded:
            return
        index = max(0, min(int(index), self.total_frames - 1))
        with self._cond:
            self._seek = index
            self._fast_seek = fast
            self._cond.notify_all()

    def step(self, delta: int):
        if not self.loaded:
            return
        self._playing = False
        base = self._seek if self._seek is not None else self._current
        self.seek(base + delta, fast=False)

    def play(self):
        if not self.loaded:
            return
        if self._current >= self.total_frames - 1:
            self.seek(0, fast=True)
        with self._cond:
            self._playing = True
            self._reanchor = True
            self._cond.notify_all()

    def pause(self):
        with self._cond:
            self._playing = False
            self._cond.notify_all()

    def toggle(self):
        self.pause() if self._playing else self.play()

    def set_speed(self, speed: float):
        with self._cond:
            self._speed = max(0.05, float(speed))
            self._reanchor = True
            self._cond.notify_all()

    def get_latest(self, last_version: int):
        with self._out_lock:
            if self._latest is None or self._version == last_version:
                return None
            idx, rgb = self._latest
            return self._version, idx, rgb

    def capture_full(self, index: int, out_path: str) -> bool:
        frame = read_exact_frame(self.path, index)
        if frame is None:
            return False
        return bool(cv2.imwrite(out_path, frame, [cv2.IMWRITE_PNG_COMPRESSION, 3]))

    def _run(self):
        while True:
            do_anchor = False
            with self._cond:
                while not (self._stop or self._seek is not None or self._playing):
                    self._cond.wait()
                if self._stop:
                    return
                seek, self._seek = self._seek, None
                fast_mode = self._fast_seek
                playing = self._playing
                rate = max(0.01, self.fps * self._speed)
                if seek is None and playing and self._reanchor:
                    self._reanchor = False
                    do_anchor = True

            if seek is not None:
                self._handle_seek(seek, fast=fast_mode)
                continue
            if not playing:
                continue

            if do_anchor:
                self._t0 = time.monotonic()
                self._i0 = self._current
            now = time.monotonic()
            due = self._t0 + (self._pos - self._i0) / rate
            if now < due:
                with self._cond:
                    if not (self._stop or self._seek is not None) and self._playing:
                        self._cond.wait(timeout=due - now)
                continue

            target = max(self._pos, self._i0 + int((now - self._t0) * rate))
            if target >= self.total_frames:
                self._finish()
                continue
            frame = self._decode_at(target, fast=True)
            if frame is None:
                self._finish()
                continue
            self._publish(target, frame, fast=True)

    def _finish(self):
        with self._cond:
            self._playing = False

    def _handle_seek(self, idx: int, fast: bool = True):
        idx = max(0, min(idx, self.total_frames - 1))
        if idx == self._current and self._last_raw is not None:
            frame = self._last_raw
        else:
            frame = self._decode_at(idx, fast=fast)
            if frame is None and idx > 0:
                self.total_frames = idx
                idx -= 1
                frame = self._decode_at(idx, fast=fast)
        if frame is not None:
            self._publish(idx, frame, fast=fast)
            self._reanchor = True

    def _decode_at(self, idx: int, fast: bool = False):
        cap = self._cap
        if fast:
            # Salto directo instantáneo para clic o barra de progreso
            if idx != self._pos:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                self._pos = idx
            ok, frame = cap.read()
            self._pos += 1
            return frame if ok else None

        # Salto de precisión para avance frame por frame
        if idx < self._pos or idx - self._pos > self.FORWARD_SKIP_LIMIT:
            start = max(0, idx - self.PREROLL)
            cap.set(cv2.CAP_PROP_POS_FRAMES, start)
            self._pos = start
        while self._pos < idx:
            if not cap.grab():
                return None
            self._pos += 1
        if not cap.grab():
            return None
        ok, frame = cap.retrieve()
        self._pos += 1
        return frame if ok else None

    def _publish(self, idx: int, bgr, fast: bool):
        self._last_raw = bgr
        self._current = idx
        h, w = bgr.shape[:2]
        tw, th = self._target
        scale = min(tw / w, th / h)
        nw, nh = max(2, int(w * scale)), max(2, int(h * scale))
        interp = cv2.INTER_LINEAR if (fast or scale > 1) else cv2.INTER_AREA
        small = cv2.resize(bgr, (nw, nh), interpolation=interp)
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        with self._out_lock:
            self._version += 1
            self._latest = (idx, rgb)