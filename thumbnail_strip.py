"""Sistema de caché en RAM y vista previa flotante instantánea para líneas de tiempo."""
from __future__ import annotations

import threading
import cv2
import customtkinter as ctk
from PIL import Image, ImageTk
import theme as T


class ThumbnailCache:
    """Pre-carga un mapa ligero de miniaturas (160x90) en RAM para acceso en 0ms."""

    def __init__(self, num_slots: int = 120, size: tuple[int, int] = (160, 90)):
        self.num_slots = num_slots
        self.size = size
        self._frames: dict[int, Image.Image] = {}
        self._total_frames = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def load_video(self, path: str, total_frames: int):
        self.close()
        self._total_frames = max(1, total_frames)
        self._stop_event.clear()
        with self._lock:
            self._frames.clear()
        self._thread = threading.Thread(
            target=self._worker, args=(path, self._total_frames), daemon=True, name="thumb-cache"
        )
        self._thread.start()

    def _worker(self, path: str, total: int):
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            return
        try:
            # Llenado en 2 pasadas: primero cada 8 slots (rápido), luego el resto
            slots_order = list(range(0, self.num_slots, 4)) + [
                i for i in range(self.num_slots) if i % 4 != 0
            ]
            for s in slots_order:
                if self._stop_event.is_set():
                    return
                f_idx = int((s / max(1, self.num_slots - 1)) * (total - 1))
                cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
                ok, bgr = cap.read()
                if ok and bgr is not None:
                    small = cv2.resize(bgr, self.size, interpolation=cv2.INTER_AREA)
                    rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                    pil_img = Image.fromarray(rgb)
                    with self._lock:
                        self._frames[s] = pil_img
        finally:
            cap.release()

    def get_thumbnail(self, frame_idx: int) -> Image.Image | None:
        if self._total_frames <= 0:
            return None
        slot = int((frame_idx / max(1, self._total_frames - 1)) * (self.num_slots - 1))
        slot = max(0, min(self.num_slots - 1, slot))
        with self._lock:
            if slot in self._frames:
                return self._frames[slot]
            if not self._frames:
                return None
            # Si aún se está generando, devuelve el slot más cercano disponible en RAM
            closest = min(self._frames.keys(), key=lambda k: abs(k - slot))
            return self._frames[closest]

    def close(self):
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.3)
        self._thread = None


class HoverPreview(ctk.CTkFrame):
    """Widget flotante que rastrea el puntero sobre el slider sin fallos de sub-widgets."""

    WIDTH = 172
    HEIGHT = 122

    def __init__(self, host_frame: ctk.CTkFrame, slider: ctk.CTkSlider, cache: ThumbnailCache):
        super().__init__(
            host_frame,
            width=self.WIDTH,
            height=self.HEIGHT,
            fg_color=T.PANEL,
            corner_radius=8,
            border_width=1,
            border_color=T.ACCENT,
        )
        self.pack_propagate(False)
        self.host = host_frame
        self.slider = slider
        self.cache = cache
        self._last_slot_img = None
        self._photo = None
        self._visible = False
        self._total_frames = 0
        self._fps = 30.0

        self.img_label = ctk.CTkLabel(
            self, text="Cargando…", width=160, height=90, text_color=T.MUTED
        )
        self.img_label.pack(padx=5, pady=(5, 0))

        self.time_label = ctk.CTkLabel(
            self, text="00:00", font=ctk.CTkFont(size=11, weight="bold"), text_color=T.TEXT
        )
        self.time_label.pack(pady=(0, 4))

        # Enlazar tanto al CTkSlider como a su canvas interno para que nunca pierda el rastro
        targets = [self.slider]
        if hasattr(self.slider, "_canvas"):
            targets.append(self.slider._canvas)
        for w in targets:
            w.bind("<Enter>", self._on_enter, add="+")
            w.bind("<Motion>", self._on_motion, add="+")
            w.bind("<ButtonRelease-1>", self._on_motion, add="+")

    def set_video_info(self, total_frames: int, fps: float):
        self._total_frames = total_frames
        self._fps = fps

    def hide(self):
        if self._visible:
            self._visible = False
            self.place_forget()

    def _on_enter(self, event):
        self._on_motion(event)

    def _on_motion(self, _event=None):
        if self._total_frames <= 0 or self._fps <= 0:
            return
        self._update_from_pointer()

    def update_hover(self, _event, total_frames: int, fps: float):
        self._total_frames = total_frames
        self._fps = fps
        self._update_from_pointer()

    def _update_from_pointer(self):
        if self._total_frames <= 0 or self._fps <= 0:
            return

        # Coordenadas absolutas del puntero en pantalla (inmunes a qué sub-widget tiene el foco)
        px, py = self.slider.winfo_pointerxy()
        sx = self.slider.winfo_rootx()
        sy = self.slider.winfo_rooty()
        sw = max(1, self.slider.winfo_width())
        sh = max(1, self.slider.winfo_height())

        # Margen de tolerancia vertical de 14px para que no parpadee al rozar el borde de la barra
        if not (sx - 6 <= px <= sx + sw + 6 and sy - 14 <= py <= sy + sh + 14):
            self.hide()
            return

        x_local = max(0, min(px - sx, sw))
        percent = x_local / sw

        target_frame = int(percent * (self._total_frames - 1))
        secs = target_frame / self._fps
        self.time_label.configure(text=T.fmt_time(secs))

        pil_img = self.cache.get_thumbnail(target_frame)
        if pil_img is not None and pil_img is not self._last_slot_img:
            self._last_slot_img = pil_img
            self._photo = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(160, 90))
            self.img_label.configure(image=self._photo, text="")

        host_w = max(1, self.host.winfo_width())
        host_h = max(1, self.host.winfo_height())

        rel_x_px = (sx - self.host.winfo_rootx()) + x_local
        rel_y_px = (sy - self.host.winfo_rooty()) - self.HEIGHT - 10

        rx = max(0.02, min((rel_x_px - self.WIDTH / 2) / host_w, 1.0 - (self.WIDTH / host_w) - 0.02))
        ry = max(0.02, rel_y_px / host_h)

        self.place(relx=rx, rely=ry)
        self.lift()
        if not self._visible:
            self._visible = True
            self.after(50, self._check_still_inside)

    def _check_still_inside(self):
        """Verifica suavemente si el mouse salió de la barra sin depender del evento <Leave>."""
        if not self._visible:
            return
        px, py = self.slider.winfo_pointerxy()
        sx, sy = self.slider.winfo_rootx(), self.slider.winfo_rooty()
        sw, sh = self.slider.winfo_width(), self.slider.winfo_height()
        if not (sx - 6 <= px <= sx + sw + 6 and sy - 14 <= py <= sy + sh + 14):
            self.hide()
        else:
            self.after(50, self._check_still_inside)
    """Widget flotante desacoplado que se posiciona exactamente sobre un slider."""

    WIDTH = 172
    HEIGHT = 122

    def __init__(self, host_frame: ctk.CTkFrame, slider: ctk.CTkSlider, cache: ThumbnailCache):
        super().__init__(
            host_frame,
            width=self.WIDTH,
            height=self.HEIGHT,
            fg_color=T.PANEL,
            corner_radius=8,
            border_width=1,
            border_color=T.ACCENT,
        )
        self.pack_propagate(False)
        self.host = host_frame
        self.slider = slider
        self.cache = cache
        self._last_slot_img = None
        self._photo = None

        # Usamos tk.Label interno para evitar el overhead y bugs de escala de CTkImage en hover
        self.img_label = ctk.CTkLabel(
            self, text="Cargando…", width=160, height=90, text_color=T.MUTED
        )
        self.img_label.pack(padx=5, pady=(5, 0))

        self.time_label = ctk.CTkLabel(
            self, text="00:00", font=ctk.CTkFont(size=11, weight="bold"), text_color=T.TEXT
        )
        self.time_label.pack(pady=(0, 4))

        self.slider.bind("<Motion>", self._on_motion, add="+")
        self.slider.bind("<Leave>", lambda _e: self.hide(), add="+")

    def hide(self):
        self.place_forget()

    def _on_motion(self, event):
        pass  # El controlador llama a update_hover con los datos del motor

    def update_hover(self, event, total_frames: int, fps: float):
        if total_frames <= 0 or fps <= 0:
            return

        sw = max(1, self.slider.winfo_width())
        x_local = max(0, min(event.x, sw))
        percent = x_local / sw

        target_frame = int(percent * (total_frames - 1))
        secs = target_frame / fps
        self.time_label.configure(text=T.fmt_time(secs))

        # Imagen instantánea desde la RAM (0ms)
        pil_img = self.cache.get_thumbnail(target_frame)
        if pil_img is not None and pil_img is not self._last_slot_img:
            self._last_slot_img = pil_img
            self._photo = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(160, 90))
            self.img_label.configure(image=self._photo, text="")

        # Matemática exacta inmune al bug de DPI de Windows:
        # Usamos transformación proporcional sobre el host_frame
        host_w = max(1, self.host.winfo_width())
        host_h = max(1, self.host.winfo_height())

        rel_x_px = (self.slider.winfo_rootx() - self.host.winfo_rootx()) + x_local
        rel_y_px = (self.slider.winfo_rooty() - self.host.winfo_rooty()) - self.HEIGHT - 10

        # Usamos relx y rely (de 0.0 a 1.0) que CustomTkinter NUNCA distorsiona con el DPI
        rx = max(0.02, min((rel_x_px - self.WIDTH / 2) / host_w, 1.0 - (self.WIDTH / host_w) - 0.02))
        ry = max(0.02, rel_y_px / host_h)

        self.place(relx=rx, rely=ry)
        self.lift()