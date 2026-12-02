"""Motor de miniaturas estilo YouTube y línea de tiempo interactiva con rango [A - B]."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import threading
import tkinter as tk
from collections import OrderedDict

import customtkinter as ctk
import cv2
import numpy as np
from PIL import Image, ImageTk

import theme as T

THUMB_W = 192
THUMB_H = 108
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class ThumbnailCache:
    """Caché híbrida ultrarrápida: storyboard FFmpeg en RAM + extracción al vuelo."""

    def __init__(self, num_slots: int = 180):
        self.num_slots = max(20, int(num_slots))
        self._lock = threading.Lock()
        self._slots: dict[int, Image.Image] = {}
        self._ondemand: OrderedDict[int, Image.Image] = OrderedDict()
        self._path: str | None = None
        self._total_frames: int = 0
        self._fps: float = 30.0
        self._gen: int = 0
        self._pending_idx: int | None = None
        self._wake = threading.Event()
        self._stop = False
        self._has_ffmpeg = bool(shutil.which("ffmpeg"))

        self._ondemand_thread = threading.Thread(target=self._ondemand_worker, daemon=True, name="thumb-ondemand")
        self._ondemand_thread.start()

    def load_video(self, path: str, total_frames: int, fps: float = 30.0):
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._path = path
            self._total_frames = max(1, int(total_frames))
            self._fps = max(1.0, float(fps))
            self._slots.clear()
            self._ondemand.clear()
            self._pending_idx = None

        threading.Thread(
            target=self._build_storyboard,
            args=(gen, path, self._total_frames, self._fps),
            daemon=True,
            name="thumb-storyboard",
        ).start()

    def get(self, frame_idx: int, total_frames: int) -> Image.Image | None:
        total = max(1, total_frames)
        idx = max(0, min(int(frame_idx), total - 1))
        slot = min(self.num_slots - 1, int((idx / total) * self.num_slots))

        with self._lock:
            if idx in self._ondemand:
                self._ondemand.move_to_end(idx)
                return self._ondemand[idx]
            if slot in self._slots:
                return self._slots[slot]
            # Buscar el slot ya cargado más cercano mientras termina el storyboard
            if self._slots:
                nearest = min(self._slots.keys(), key=lambda s: abs(s - slot))
                if abs(nearest - slot) <= 3:
                    return self._slots[nearest]
            self._pending_idx = idx
            self._wake.set()
            return None

    def _fit_thumb(self, img: Image.Image) -> Image.Image:
        img.thumbnail((THUMB_W, THUMB_H), Image.Resampling.BILINEAR)
        return img

    def _extract_single_ffmpeg(self, path: str, sec: float) -> Image.Image | None:
        if not self._has_ffmpeg:
            return None
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{max(0.0, sec):.3f}",
            "-i",
            path,
            "-frames:v",
            "1",
            "-vf",
            f"scale={THUMB_W}:{THUMB_H}:force_original_aspect_ratio=decrease",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "-q:v",
            "5",
            "-",
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=2.0, creationflags=NO_WINDOW)
            if res.returncode == 0 and res.stdout:
                return Image.open(io.BytesIO(res.stdout)).convert("RGB")
        except Exception:
            pass
        return None

    def _extract_single_cv2(self, path: str, idx: int) -> Image.Image | None:
        cap = cv2.VideoCapture(path)
        try:
            if not cap.isOpened():
                return None
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, bgr = cap.read()
            if not ok or bgr is None:
                return None
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            return self._fit_thumb(Image.fromarray(rgb))
        finally:
            cap.release()

    def _ondemand_worker(self):
        while not self._stop:
            self._wake.wait(timeout=0.5)
            self._wake.clear()
            while not self._stop:
                with self._lock:
                    idx = self._pending_idx
                    self._pending_idx = None
                    path = self._path
                    fps = self._fps
                    gen = self._gen
                if idx is None or not path:
                    break
                img = self._extract_single_ffmpeg(path, idx / fps)
                if img is None:
                    img = self._extract_single_cv2(path, idx)
                if img is not None:
                    with self._lock:
                        if gen == self._gen:
                            self._ondemand[idx] = img
                            if len(self._ondemand) > 90:
                                self._ondemand.popitem(last=False)

    def _build_storyboard(self, gen: int, path: str, total_frames: int, fps: float):
        duration = total_frames / fps
        if self._has_ffmpeg and duration > 0.2:
            target_fps = min(fps, self.num_slots / duration)
            w, h = THUMB_W, THUMB_H
            cmd = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                path,
                "-vf",
                f"fps={target_fps:.5f},scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ]
            frame_bytes = w * h * 3
            proc = None
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
                slot = 0
                while slot < self.num_slots:
                    with self._lock:
                        if self._stop or gen != self._gen:
                            proc.kill()
                            return
                    raw = proc.stdout.read(frame_bytes)
                    if len(raw) < frame_bytes:
                        break
                    arr = np.frombuffer(raw, dtype=np.uint8).reshape((h, w, 3))
                    img = Image.fromarray(arr)
                    with self._lock:
                        if gen != self._gen:
                            return
                        self._slots[slot] = img
                    slot += 1
                proc.wait(timeout=1.0)
                if slot > 0:
                    return
            except Exception:
                if proc:
                    try:
                        proc.kill()
                    except Exception:
                        pass

        # Respaldo con OpenCV si FFmpeg no pudo procesar el contenedor
        cap = cv2.VideoCapture(path)
        try:
            if not cap.isOpened():
                return
            for slot in range(self.num_slots):
                with self._lock:
                    if self._stop or gen != self._gen:
                        return
                idx = int((slot / self.num_slots) * total_frames)
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok, bgr = cap.read()
                if not ok or bgr is None:
                    continue
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                img = self._fit_thumb(Image.fromarray(rgb))
                with self._lock:
                    if gen == self._gen:
                        self._slots[slot] = img
        finally:
            cap.release()

    def close(self):
        self._stop = True
        self._wake.set()


class HoverPreview(ctk.CTkFrame):
    """Tarjeta flotante estilo YouTube con miniatura en vivo, tiempo y frame."""

    def __init__(self, master, target_widget, cache: ThumbnailCache):
        super().__init__(
            master,
            fg_color="#120A1F",
            border_width=2,
            border_color="#A855F7",
            corner_radius=8,
        )
        self.target = target_widget
        self.cache = cache
        self._photo = None
        self._last_hover_args = None
        self._retry_job = None

        self.img_label = tk.Label(
            self,
            bg="#090512",
            fg=T.MUTED,
            text="Cargando vista previa…",
            font=("Segoe UI", 9),
            width=THUMB_W,
            height=THUMB_H,
            compound="center",
        )
        self.img_label.pack(padx=4, pady=(4, 2))

        self.time_label = ctk.CTkLabel(
            self,
            text="00:00.00",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#F3E8FF",
            height=18,
        )
        self.time_label.pack(padx=6, pady=(0, 4))

        self.target.bind("<Leave>", lambda _e: self.hide(), add="+")

    def hide(self):
        if self._retry_job:
            try:
                self.after_cancel(self._retry_job)
            except Exception:
                pass
            self._retry_job = None
        self._last_hover_args = None
        self.place_forget()

    def update_hover(self, event, total_frames: int, fps: float):
        if total_frames <= 0 or fps <= 0:
            self.hide()
            return

        w = max(1, self.target.winfo_width())
        pad = getattr(self.target, "PAD_X", 12)
        usable = max(1, w - 2 * pad)
        ratio = max(0.0, min(1.0, (event.x - pad) / usable))
        frame_idx = int(round(ratio * (total_frames - 1)))
        self._last_hover_args = (event.x, total_frames, fps)
        self._render_at(event.x, frame_idx, total_frames, fps)

    def _render_at(self, mouse_x: int, frame_idx: int, total_frames: int, fps: float):
        secs = frame_idx / fps
        self.time_label.configure(text=f"{T.fmt_time(secs)}  ·  #{frame_idx}")

        img = self.cache.get(frame_idx, total_frames)
        if img is not None:
            self._photo = ImageTk.PhotoImage(img)
            self.img_label.configure(image=self._photo, text="", width=img.width, height=img.height)
            box_w = img.width + 12
            box_h = img.height + 34
        else:
            self.img_label.configure(image="", text="Cargando vista previa…", width=22, height=6)
            box_w = THUMB_W + 12
            box_h = THUMB_H + 34
            if self._retry_job:
                self.after_cancel(self._retry_job)
            self._retry_job = self.after(60, self._retry_pending)

        parent_w = max(box_w + 16, self.master.winfo_width())
        rel_x = self.target.winfo_rootx() - self.master.winfo_rootx() + mouse_x - (box_w // 2)
        rel_y = self.target.winfo_rooty() - self.master.winfo_rooty() - box_h - 8

        rel_x = max(10, min(rel_x, parent_w - box_w - 10))
        rel_y = max(8, rel_y)

        self.place(x=rel_x, y=rel_y)
        self.lift()

    def _retry_pending(self):
        self._retry_job = None
        if self._last_hover_args and self.winfo_ismapped():
            mx, total, fps = self._last_hover_args
            w = max(1, self.target.winfo_width())
            pad = getattr(self.target, "PAD_X", 12)
            ratio = max(0.0, min(1.0, (mx - pad) / max(1, w - 2 * pad)))
            self._render_at(mx, int(round(ratio * (total - 1))), total, fps)


class VideoTimeline(tk.Canvas):
    """Línea de tiempo interactiva con progreso, tramo [A - B] coloreado y tiradores arrastrables."""

    PAD_X = 14
    TRACK_H = 8

    def __init__(
        self,
        master,
        on_seek=None,
        on_drag_start=None,
        on_drag_end=None,
        on_range_change=None,
        height: int = 34,
    ):
        super().__init__(master, height=height, bg=T.HEADER, highlightthickness=0, cursor="hand2")
        self.on_seek = on_seek
        self.on_drag_start = on_drag_start
        self.on_drag_end = on_drag_end
        self.on_range_change = on_range_change

        self.total_frames = 1
        self.fps = 30.0
        self.current_frame = 0
        self.mark_a_frame: int | None = None
        self.mark_b_frame: int | None = None

        self._drag_mode: str | None = None  # "playhead" | "a" | "b"
        self._hover_x: int | None = None

        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Motion>", self._on_move, add="+")
        self.bind("<Leave>", self._on_leave, add="+")

    def configure_video(self, total_frames: int, fps: float):
        self.total_frames = max(1, int(total_frames))
        self.fps = max(0.001, float(fps))
        self.current_frame = 0
        self.mark_a_frame = None
        self.mark_b_frame = None
        self._redraw()

    def set_frame(self, frame_idx: int):
        self.current_frame = max(0, min(int(frame_idx), self.total_frames - 1))
        self._redraw()

    def get(self) -> int:
        return self.current_frame

    def set_range_seconds(self, mark_a: float | None, mark_b: float | None):
        self.mark_a_frame = (
            max(0, min(int(round(mark_a * self.fps)), self.total_frames - 1)) if mark_a is not None else None
        )
        self.mark_b_frame = (
            max(0, min(int(round(mark_b * self.fps)), self.total_frames - 1)) if mark_b is not None else None
        )
        self._redraw()

    def _frame_to_x(self, frame_idx: int) -> float:
        w = max(1, self.winfo_width() - 2 * self.PAD_X)
        denom = max(1, self.total_frames - 1)
        return self.PAD_X + (max(0, min(frame_idx, denom)) / denom) * w

    def _x_to_frame(self, x: float) -> int:
        w = max(1, self.winfo_width() - 2 * self.PAD_X)
        ratio = max(0.0, min(1.0, (x - self.PAD_X) / w))
        return int(round(ratio * max(0, self.total_frames - 1)))

    def _hit_test(self, x: float) -> str:
        # Prioridad a los tiradores A y B si el usuario hace clic cerca de ellos
        if self.mark_a_frame is not None and abs(x - self._frame_to_x(self.mark_a_frame)) <= 10:
            return "a"
        if self.mark_b_frame is not None and abs(x - self._frame_to_x(self.mark_b_frame)) <= 10:
            return "b"
        return "playhead"

    def _on_move(self, event):
        self._hover_x = event.x
        mode = self._hit_test(event.x)
        self.configure(cursor="sb_h_double_arrow" if mode in ("a", "b") else "hand2")
        self._redraw()

    def _on_leave(self, _event):
        self._hover_x = None
        self._redraw()

    def _on_press(self, event):
        self._drag_mode = self._hit_test(event.x)
        if self.on_drag_start:
            self.on_drag_start(event)
        self._apply_drag(event.x)

    def _on_drag(self, event):
        if self._drag_mode:
            self._apply_drag(event.x)

    def _on_release(self, event):
        was_playhead = self._drag_mode == "playhead"
        self._drag_mode = None
        if was_playhead and self.on_drag_end:
            self.on_drag_end(event)
        self._redraw()

    def _apply_drag(self, x: float):
        frame = self._x_to_frame(x)
        if self._drag_mode == "a":
            if self.mark_b_frame is not None and frame >= self.mark_b_frame:
                frame = max(0, self.mark_b_frame - 1)
            self.mark_a_frame = frame
            self.current_frame = frame
            if self.on_range_change:
                self.on_range_change(
                    self.mark_a_frame / self.fps,
                    self.mark_b_frame / self.fps if self.mark_b_frame is not None else None,
                )
            if self.on_seek:
                self.on_seek(frame)
        elif self._drag_mode == "b":
            if self.mark_a_frame is not None and frame <= self.mark_a_frame:
                frame = min(self.total_frames - 1, self.mark_a_frame + 1)
            self.mark_b_frame = frame
            self.current_frame = frame
            if self.on_range_change:
                self.on_range_change(
                    self.mark_a_frame / self.fps if self.mark_a_frame is not None else None,
                    self.mark_b_frame / self.fps,
                )
            if self.on_seek:
                self.on_seek(frame)
        else:
            self.current_frame = frame
            if self.on_seek:
                self.on_seek(frame)
        self._redraw()

    def _redraw(self):
        self.delete("all")
        w = max(40, self.winfo_width())
        h = max(24, self.winfo_height())
        cy = h // 2 + 2
        y1 = cy - self.TRACK_H // 2
        y2 = cy + self.TRACK_H // 2
        x_start = self.PAD_X
        x_end = w - self.PAD_X

        # 1. Pista base
        self.create_rectangle(x_start, y1, x_end, y2, fill="#2A1D3D", outline="")

        # 2. Progreso reproducido (morado)
        cur_x = self._frame_to_x(self.current_frame)
        if cur_x > x_start:
            self.create_rectangle(x_start, y1, cur_x, y2, fill="#7E22CE", outline="")

        # 3. Tramo seleccionado [A - B] en verde esmeralda brillante
        ax = self._frame_to_x(self.mark_a_frame) if self.mark_a_frame is not None else None
        bx = self._frame_to_x(self.mark_b_frame) if self.mark_b_frame is not None else None

        if ax is not None and bx is not None and bx >= ax:
            # Banda superior suave + barra principal resaltada
            self.create_rectangle(ax, y1 - 3, bx, y2 + 3, fill="#064E3B", outline="#10B981", width=1)
            self.create_rectangle(ax, y1, bx, y2, fill="#10B981", outline="")

        # 4. Línea guía del cursor al pasar el mouse (estilo YouTube)
        if self._hover_x is not None and x_start <= self._hover_x <= x_end:
            self.create_line(self._hover_x, y1 - 4, self._hover_x, y2 + 4, fill="#E9D5FF", width=1)

        # 5. Marcador A (Inicio del fragmento)
        if ax is not None:
            self.create_line(ax, y1 - 7, ax, y2 + 7, fill="#34D399", width=3)
            self.create_polygon(ax - 5, y1 - 12, ax + 5, y1 - 12, ax, y1 - 6, fill="#34D399", outline="")

        # 6. Marcador B (Fin del fragmento)
        if bx is not None:
            self.create_line(bx, y1 - 7, bx, y2 + 7, fill="#34D399", width=3)
            self.create_polygon(bx - 5, y1 - 12, bx + 5, y1 - 12, bx, y1 - 6, fill="#34D399", outline="")

        # 7. Cabezal actual (Playhead)
        r = 7 if self._drag_mode == "playhead" else 6
        self.create_oval(cur_x - r, cy - r, cur_x + r, cy + r, fill="#F3E8FF", outline="#A855F7", width=2)