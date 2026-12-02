"""Sección de V-Studio para previsualizar y exportar GIF animados."""
from __future__ import annotations

import math
import os
import queue
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import cv2
import customtkinter as ctk
from PIL import Image, ImageTk

import theme as T
from player_core import VideoEngine
from thumbnail_strip import HoverPreview, ThumbnailCache

MAX_DURATION_SECONDS = 10.0
MAX_OUTPUT_FRAMES = 150
MAX_SIDE_PIXELS = 640

class GifExporter(ctk.CTkFrame):
    VIDEO_TYPES = [
        ("Vídeos", "*.mp4 *.mkv *.avi *.mov *.webm *.m4v *.wmv"),
        ("Todos los archivos", "*.*"),
    ]

    def __init__(self, master, on_status=None, **kwargs):
        super().__init__(master, fg_color=T.BG, corner_radius=0, **kwargs)
        
        self.on_status = on_status or (lambda _text: None)
        
        # 1. Crear carpeta exclusiva de GIFs de forma segura
        project_dir = Path(__file__).resolve().parent
        self.output_dir = str(project_dir / "gifs")
        os.makedirs(self.output_dir, exist_ok=True)
        
        # 2. Restaurar tus variables originales intactas
        self._events = queue.Queue()
        self._cancel = threading.Event()
        self._worker = None
        self._closed = False
        self._video_path = ""

        self.preview_engine = VideoEngine()
        self._last_version = 0
        self._photo = None
        self._image_item = None
        self._resize_job = None
        self._dragging_timeline = False
        self._was_playing_before_drag = False
        self._playing_state = False

        # --- SISTEMA ASÍNCRONO DE MINIATURAS ---
        self.thumb_cap = None
        self._thumb_path = None
        self._latest_hover_frame = None
        self._hover_event = threading.Event()
        self.thumb_cache = ThumbnailCache(num_slots=100)

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self, fg_color=T.PANEL, corner_radius=12)
        header.grid(row=0, column=0, sticky="ew", padx=22, pady=(22, 12))
        ctk.CTkLabel(header, text="🎞️ Crear GIF animado", font=ctk.CTkFont(size=22, weight="bold"), text_color=T.TEXT).pack(anchor="w", padx=20, pady=(16, 4))
        ctk.CTkLabel(header, text="Visualiza el vídeo, elige el fragmento en la línea de tiempo y expórtalo como GIF.", text_color=T.MUTED, justify="left", wraplength=950).pack(anchor="w", padx=20, pady=(0, 16))

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=22, pady=(0, 22))
        body.grid_columnconfigure(0, weight=3, minsize=420)
        body.grid_columnconfigure(1, weight=2, minsize=310)
        body.grid_rowconfigure(0, weight=1)

        viewer = ctk.CTkFrame(body, fg_color=T.PANEL, corner_radius=12)
        viewer.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        viewer.grid_columnconfigure(0, weight=1)
        viewer.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(viewer, text="Vista previa", font=ctk.CTkFont(size=16, weight="bold"), text_color=T.TEXT).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 8))

        self.preview_canvas = tk.Canvas(viewer, bg=T.VIEWER_BG, highlightthickness=0, cursor="hand2")
        self.preview_canvas.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 8))
        self._placeholder = self.preview_canvas.create_text(10, 10, text="Ningún vídeo cargado\n\nPulsa «Elegir vídeo…» para empezar", fill=T.MUTED, font=("Segoe UI", 12), justify="center")
        self.preview_canvas.bind("<Configure>", self._on_preview_resize)
        self.preview_canvas.bind("<Button-1>", lambda e: self._toggle_preview())

        self.timeline = ctk.CTkSlider(viewer, from_=0, to=1, number_of_steps=1, progress_color="#A855F7", button_color="#C084FC", button_hover_color="#E9D5FF", command=self._on_timeline)
        self.timeline.grid(row=2, column=0, sticky="ew", padx=18, pady=(4, 0))
        self.timeline.set(0)
        self.timeline.bind("<ButtonPress-1>", self._timeline_press)
        self.timeline.bind("<ButtonRelease-1>", self._timeline_release)

        # --- THUMBNAIL FLOTANTE INTEGRADO ---
        self.hover_preview = HoverPreview(viewer, self.timeline, self.thumb_cache)
        self.timeline.bind(
            "<Motion>",
            lambda ev: self.hover_preview.update_hover(ev, self.preview_engine.total_frames, self.preview_engine.fps)
            if self.preview_engine.loaded else None,
            add="+",
        )
        self.hover_lbl_img = ctk.CTkLabel(self.hover_preview, text="Cargando...", width=160, height=90, text_color=T.MUTED)
        self.hover_lbl_img.pack(padx=5, pady=(5, 0))
        self.hover_lbl_time = ctk.CTkLabel(self.hover_preview, text="00:00", font=ctk.CTkFont(size=11, weight="bold"))
        self.hover_lbl_time.pack(pady=(0, 5))
        
        self.timeline.bind("<Enter>", lambda e: self.hover_preview.lift()) 
        self.timeline.bind("<Leave>", lambda e: self.hover_preview.place_forget())
        self.timeline.bind("<Motion>", self._on_slider_hover)

        transport = ctk.CTkFrame(viewer, fg_color="transparent")
        transport.grid(row=3, column=0, sticky="ew", padx=16, pady=(5, 0))
        transport.grid_columnconfigure(3, weight=1)

        self.step_back_button = ctk.CTkButton(transport, text="◀|", width=42, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=lambda: self._step_preview(-1))
        self.step_back_button.grid(row=0, column=0, padx=(0, 4))
        self.play_button = ctk.CTkButton(transport, text="▶", width=52, fg_color=T.ACCENT, hover_color=T.ACCENT_HOVER, command=self._toggle_preview)
        self.play_button.grid(row=0, column=1, padx=4)
        self.step_forward_button = ctk.CTkButton(transport, text="|▶", width=42, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=lambda: self._step_preview(1))
        self.step_forward_button.grid(row=0, column=2, padx=4)

        self.time_label = ctk.CTkLabel(transport, text="00:00.00 / 00:00.00", font=ctk.CTkFont(size=12, weight="bold"), text_color=T.TEXT_DIM, anchor="e")
        self.time_label.grid(row=0, column=3, sticky="e", padx=(8, 0))

        self.metadata_label = ctk.CTkLabel(viewer, text="Abre un vídeo para ver su resolución, FPS y duración.", text_color=T.MUTED, anchor="w", justify="left", wraplength=700)
        self.metadata_label.grid(row=4, column=0, sticky="ew", padx=18, pady=(6, 8))

        marker_row = ctk.CTkFrame(viewer, fg_color="transparent")
        marker_row.grid(row=5, column=0, sticky="ew", padx=16, pady=(0, 16))
        marker_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(marker_row, text="◀ Usar posición como inicio", fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=self._mark_start).grid(row=0, column=0, sticky="ew", padx=(0, 5))
        ctk.CTkButton(marker_row, text="Usar posición como fin ▶", fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=self._mark_end).grid(row=0, column=1, sticky="ew", padx=(5, 0))

        settings = ctk.CTkScrollableFrame(body, fg_color=T.PANEL, corner_radius=12)
        settings.grid(row=0, column=1, sticky="nsew", padx=(10, 0))

        ctk.CTkLabel(settings, text="1. Vídeo de origen", font=ctk.CTkFont(size=16, weight="bold"), text_color=T.TEXT).pack(anchor="w", padx=18, pady=(18, 8))
        self.path_label = ctk.CTkLabel(settings, text="Ningún vídeo seleccionado", text_color=T.MUTED, anchor="w", justify="left", wraplength=320)
        self.path_label.pack(fill="x", padx=18, pady=(0, 7))
        self.choose_button = ctk.CTkButton(settings, text="Elegir vídeo…", fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=self._choose_video)
        self.choose_button.pack(fill="x", padx=18)

        ctk.CTkLabel(settings, text="2. Intervalo (segundos)", font=ctk.CTkFont(size=16, weight="bold"), text_color=T.TEXT).pack(anchor="w", padx=18, pady=(22, 8))

        self.start_var = tk.StringVar(value="0")
        self.end_var = tk.StringVar(value="3")
        time_options = ctk.CTkFrame(settings, fg_color="transparent")
        time_options.pack(fill="x", padx=18)
        time_options.grid_columnconfigure((0, 1), weight=1)

        ctk.CTkLabel(time_options, text="Inicio", text_color=T.TEXT_DIM).grid(row=0, column=0, sticky="w", pady=(0, 4))
        ctk.CTkLabel(time_options, text="Fin", text_color=T.TEXT_DIM).grid(row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 4))
        self.start_entry = ctk.CTkEntry(time_options, textvariable=self.start_var, fg_color=T.SOFT, border_color=T.ACCENT, placeholder_text="0.0")
        self.start_entry.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        self.end_entry = ctk.CTkEntry(time_options, textvariable=self.end_var, fg_color=T.SOFT, border_color=T.ACCENT, placeholder_text="3.0")
        self.end_entry.grid(row=1, column=1, sticky="ew", padx=(4, 0))

        seek_row = ctk.CTkFrame(settings, fg_color="transparent")
        seek_row.pack(fill="x", padx=18, pady=(8, 0))
        ctk.CTkButton(seek_row, text="Ir al inicio", fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=lambda: self._seek_entry(self.start_var)).pack(side="left", fill="x", expand=True, padx=(0, 4))
        ctk.CTkButton(seek_row, text="Ir al fin", fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=lambda: self._seek_entry(self.end_var)).pack(side="left", fill="x", expand=True, padx=(4, 0))

        ctk.CTkLabel(settings, text="3. Tamaño y fluidez", font=ctk.CTkFont(size=16, weight="bold"), text_color=T.TEXT).pack(anchor="w", padx=18, pady=(22, 8))

        options = ctk.CTkFrame(settings, fg_color="transparent")
        options.pack(fill="x", padx=18)
        options.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkLabel(options, text="Lado mayor", text_color=T.TEXT_DIM).grid(row=0, column=0, sticky="w", pady=(0, 5))
        ctk.CTkLabel(options, text="FPS", text_color=T.TEXT_DIM).grid(row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 5))
        self.size_var = tk.StringVar(value="480")
        self.fps_var = tk.StringVar(value="12")
        self.size_menu = ctk.CTkOptionMenu(options, values=["320", "480", "640"], variable=self.size_var, fg_color=T.SOFT, button_color=T.ACCENT, button_hover_color=T.ACCENT_HOVER)
        self.size_menu.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        self.fps_menu = ctk.CTkOptionMenu(options, values=["8", "10", "12", "15"], variable=self.fps_var, fg_color=T.SOFT, button_color=T.ACCENT, button_hover_color=T.ACCENT_HOVER)
        self.fps_menu.grid(row=1, column=1, sticky="ew", padx=(4, 0))

        self.dither_var = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(settings, text="Suavizar degradados (dithering)", variable=self.dither_var, fg_color=T.ACCENT, hover_color=T.ACCENT_HOVER, text_color=T.TEXT).pack(anchor="w", padx=18, pady=(18, 8))

        ctk.CTkLabel(settings, text=(f"GIF está limitado a 256 colores. Duración máxima: {MAX_DURATION_SECONDS:g}s."), text_color=T.MUTED, justify="left", anchor="w", wraplength=330).pack(fill="x", padx=18, pady=(8, 14))

        self.progress = ctk.CTkProgressBar(settings, progress_color=T.ACCENT, fg_color=T.SOFT)
        self.progress.pack(fill="x", padx=18, pady=(0, 8))
        self.progress.set(0)
        self.progress_label = ctk.CTkLabel(settings, text="Carga un vídeo y elige el fragmento visualmente.", text_color=T.MUTED, justify="left", anchor="w", wraplength=330)
        self.progress_label.pack(fill="x", padx=18, pady=(0, 12))

        button_row = ctk.CTkFrame(settings, fg_color="transparent")
        button_row.pack(fill="x", padx=18, pady=(0, 18))
        self.export_button = ctk.CTkButton(button_row, text="Crear GIF…", fg_color=T.ACCENT, hover_color=T.ACCENT_HOVER, command=self._start_export)
        self.export_button.pack(side="left", fill="x", expand=True, padx=(0, 5))
        self.cancel_button = ctk.CTkButton(button_row, text="Cancelar", width=95, fg_color=T.RED, hover_color="#991B1B", command=self._request_cancel, state="disabled")
        self.cancel_button.pack(side="right", padx=(5, 0))

        self.after(16, self._tick_preview)
        self.after(100, self._poll_events)

    # ---------------------------------------------------------------- NUEVO: Recibir desde reproductor
    def load_clip(self, path: str, mark_a: float, mark_b: float):
        """Carga automáticamente el video y los tiempos marcados en el reproductor principal."""
        self._load_preview_video(path)
        
        self.start_var.set(self._format_seconds(mark_a))
        self.end_var.set(self._format_seconds(mark_b))
        
        if self.preview_engine.loaded:
            self.preview_engine.seek(int(round(mark_a * self.preview_engine.fps)))

    # ---------------------------------------------------------------- Hilo Miniaturas
    def _thumb_worker(self):
        thumb_cap = None
        current_path = None
        while True:
            self._hover_event.wait()
            self._hover_event.clear()
            
            path = getattr(self, '_thumb_path', None)
            if path != current_path:
                if thumb_cap: thumb_cap.release()
                thumb_cap = cv2.VideoCapture(path) if path else None
                current_path = path
                
            frame_idx = getattr(self, '_latest_hover_frame', None)
            if thumb_cap and thumb_cap.isOpened() and frame_idx is not None:
                thumb_cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
                ret, frame = thumb_cap.read()
                if ret:
                    frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    img = Image.fromarray(frame).resize((160, 90), Image.NEAREST)
                    self.after(0, lambda i=img: self._update_hover_image(i))

    def _update_hover_image(self, pil_img):
        self._thumb_ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(160, 90))
        self.hover_lbl_img.configure(image=self._thumb_ctk_img, text="")

    # ---------------------------------------------------------------- vídeo / vista previa
    def _choose_video(self):
        path = filedialog.askopenfilename(title="Seleccionar vídeo", filetypes=self.VIDEO_TYPES)
        if path:
            self._load_preview_video(path)

    def _load_preview_video(self, path: str):
        self.thumb_cache.load_video(path, self.preview_engine.total_frames)
        self._hover_event.set()
        if self.thumb_cap:
            self.thumb_cap.release()
        self.thumb_cap = cv2.VideoCapture(path)

        try:
            self.preview_engine.load(path)
        except Exception as exc:
            messagebox.showerror("No se pudo abrir el vídeo", str(exc), parent=self)
            return

        self._video_path = path
        self._last_version = 0
        self._playing_state = False
        self.play_button.configure(text="▶")
        self.path_label.configure(text=os.path.basename(path), text_color=T.TEXT)
        engine = self.preview_engine
        duration = engine.total_frames / max(engine.fps, 0.001)
        self.start_var.set("0")
        self.end_var.set(self._format_seconds(min(3.0, duration)))
        self.timeline.configure(from_=0, to=max(1, engine.total_frames - 1), number_of_steps=max(1, engine.total_frames - 1))
        self.timeline.set(0)
        self.preview_canvas.itemconfigure(self._placeholder, state="hidden")
        self.metadata_label.configure(text=f"{engine.width}×{engine.height} · {engine.fps:.3f} FPS · {engine.codec} · {self._format_seconds(duration)} s · {engine.total_frames} frames")
        self.preview_engine.set_target_size(max(64, self.preview_canvas.winfo_width()), max(64, self.preview_canvas.winfo_height()))
        self.preview_engine.seek(0)
        self.progress_label.configure(text="Vídeo cargado. Reproduce o arrastra la línea de tiempo y marca inicio y fin.")
        self.on_status(f" • Vídeo para GIF: {os.path.basename(path)}")

    def _on_preview_resize(self, _event=None):
        cw = max(1, self.preview_canvas.winfo_width())
        ch = max(1, self.preview_canvas.winfo_height())
        self.preview_canvas.coords(self._placeholder, cw / 2, ch / 2)
        if self._image_item is not None:
            self.preview_canvas.coords(self._image_item, cw / 2, ch / 2)
        if self._resize_job:
            try:
                self.after_cancel(self._resize_job)
            except tk.TclError:
                pass
        self._resize_job = self.after(120, self._apply_preview_size)

    def _apply_preview_size(self):
        self._resize_job = None
        if self.preview_engine.loaded:
            self.preview_engine.set_target_size(max(64, self.preview_canvas.winfo_width()), max(64, self.preview_canvas.winfo_height()))

    def _tick_preview(self):
        if self._closed:
            return
        try:
            if self.preview_engine.loaded:
                latest = self.preview_engine.get_latest(self._last_version)
                if latest is not None:
                    self._last_version, frame_idx, rgb = latest
                    image = Image.fromarray(rgb)
                    self._photo = ImageTk.PhotoImage(image)
                    cx = self.preview_canvas.winfo_width() // 2
                    cy = self.preview_canvas.winfo_height() // 2
                    if self._image_item is None:
                        self._image_item = self.preview_canvas.create_image(cx, cy, image=self._photo)
                    else:
                        self.preview_canvas.itemconfigure(self._image_item, image=self._photo)
                        self.preview_canvas.coords(self._image_item, cx, cy)
                    
                    self.time_label.configure(text=f"{self._format_seconds(frame_idx / self.preview_engine.fps)} / {self._format_seconds(self.preview_engine.total_frames / self.preview_engine.fps)}")
                    if not self._dragging_timeline:
                        self.timeline.set(frame_idx)

                playing = self.preview_engine.playing
                if playing != self._playing_state:
                    self._playing_state = playing
                    self.play_button.configure(text="⏸" if playing else "▶")
        except (tk.TclError, RuntimeError):
            return
        self.after(16, self._tick_preview)

    def _on_timeline(self, value):
        if self._dragging_timeline:
            val = int(round(float(value)))
            self.time_label.configure(text=f"{self._format_seconds(val / self.preview_engine.fps)} / {self._format_seconds(self.preview_engine.total_frames / self.preview_engine.fps)}")
            if getattr(self, '_debounce_timer', None):
                self.after_cancel(self._debounce_timer)
            self.preview_engine.seek(val, fast=True)

    def _timeline_press(self, _event=None):
        self._dragging_timeline = True
        self._was_playing_before_drag = self.preview_engine.playing
        self.preview_engine.pause()

    def _timeline_release(self, _event=None):
        if self.preview_engine.loaded:
            self.preview_engine.seek(int(round(self.timeline.get())))
        self._dragging_timeline = False
        if self._was_playing_before_drag:
            self.preview_engine.play()

    def _on_slider_hover(self, event):
        if not self.preview_engine.loaded or getattr(self, 'thumb_cap', None) is None:
            return
            
        sw = self.timeline.winfo_width()
        x_in_slider = max(0, min(event.x, sw))
        percent = x_in_slider / sw
        
        target_frame = int(percent * self.preview_engine.total_frames)
        secs = target_frame / self.preview_engine.fps
        self.hover_lbl_time.configure(text=T.fmt_time(secs))
        
        rel_x = self.timeline.winfo_rootx() - self.winfo_rootx() + x_in_slider - 85
        rel_y = self.timeline.winfo_rooty() - self.winfo_rooty() - 130
        
        self.hover_preview.place(x=rel_x, y=rel_y)
        self.hover_preview.lift()
        
        self._latest_hover_frame = target_frame
        self._hover_event.set()

    def _toggle_preview(self):
        if self.preview_engine.loaded:
            self.preview_engine.toggle()

    def _step_preview(self, delta: int):
        if self.preview_engine.loaded:
            self.preview_engine.step(delta)

    def _current_seconds(self) -> float:
        if not self.preview_engine.loaded: return 0.0
        return self.preview_engine.current_index / max(self.preview_engine.fps, 0.001)

    def _mark_start(self):
        if self.preview_engine.loaded:
            self.start_var.set(self._format_seconds(self._current_seconds()))
            self.progress_label.configure(text="Inicio marcado desde la posición actual.")

    def _mark_end(self):
        if self.preview_engine.loaded:
            self.end_var.set(self._format_seconds(self._current_seconds()))
            self.progress_label.configure(text="Fin marcado desde la posición actual.")

    def _seek_entry(self, variable):
        if not self.preview_engine.loaded: return
        try:
            seconds = float(variable.get().strip().replace(",", "."))
        except ValueError:
            messagebox.showerror("Tiempo no válido", "Introduce un tiempo válido en segundos.", parent=self)
            return
        if not math.isfinite(seconds): return
        seconds = max(0.0, min(seconds, self.preview_engine.total_frames / self.preview_engine.fps))
        self.preview_engine.pause()
        self.preview_engine.seek(round(seconds * self.preview_engine.fps))

    @staticmethod
    def _format_seconds(seconds: float) -> str:
        return f"{max(0.0, seconds):.3f}".rstrip("0").rstrip(".") or "0"

    def on_show(self):
        self._apply_preview_size()

    def on_hide(self):
        if hasattr(self, "preview_engine") and self.preview_engine.loaded:
            self.preview_engine.pause()

    # ---------------------------------------------------------------- exportación
    def _start_export(self):
        if self._worker and self._worker.is_alive(): return
        if not self._video_path or not os.path.isfile(self._video_path):
            messagebox.showwarning("Falta el vídeo", "Selecciona primero un archivo de vídeo.", parent=self)
            return
        try:
            start_s = float(self.start_var.get().strip().replace(",", "."))
            end_s = float(self.end_var.get().strip().replace(",", "."))
        except ValueError:
            messagebox.showerror("Intervalo no válido", "Inicio y fin deben ser números en segundos.", parent=self)
            return

        if not math.isfinite(start_s) or not math.isfinite(end_s) or start_s < 0 or end_s <= start_s:
            messagebox.showerror("Intervalo no válido", "El fin debe ser mayor que el inicio y ambos deben ser válidos.", parent=self)
            return
        if end_s - start_s > MAX_DURATION_SECONDS:
            messagebox.showerror("Fragmento demasiado largo", f"Para controlar la memoria, el fragmento debe durar como máximo {MAX_DURATION_SECONDS:g} segundos.", parent=self)
            return

        fps_out = int(self.fps_var.get())
        max_side = int(self.size_var.get())
        frames_expected = int(math.ceil((end_s - start_s) * fps_out))
        if frames_expected < 1 or frames_expected > MAX_OUTPUT_FRAMES:
            messagebox.showerror("Ajustes no válidos", "El número de fotogramas supera el límite seguro.", parent=self)
            return

        base = os.path.splitext(os.path.basename(self._video_path))[0]
        # Ahora apunta directamente a la nueva carpeta self.output_dir
        output = filedialog.asksaveasfilename(title="Guardar GIF", defaultextension=".gif", initialdir=self.output_dir, initialfile=f"{base}_{start_s:g}-{end_s:g}s.gif", filetypes=[("GIF animado", "*.gif")])
        if not output: return
        if os.path.abspath(output) == os.path.abspath(self._video_path):
            messagebox.showerror("Destino no válido", "El archivo de salida no puede reemplazar el vídeo original.", parent=self)
            return

        self._cancel.clear()
        args = (self._video_path, output, start_s, end_s, fps_out, max_side, bool(self.dither_var.get()))
        self.export_button.configure(state="disabled", text="Creando GIF…")
        self.cancel_button.configure(state="normal", text="Cancelar")
        self.choose_button.configure(state="disabled")
        self.progress.set(0)
        self.progress_label.configure(text="Preparando la conversión…")
        self.on_status(" • Creando GIF animado…")
        self._worker = threading.Thread(target=self._export_worker, args=args, daemon=True, name="gif-export")
        self._worker.start()

    def _request_cancel(self):
        self._cancel.set()
        self.cancel_button.configure(state="disabled", text="Cancelando…")
        self.progress_label.configure(text="Cancelación solicitada…")

    def _export_worker(self, path, output, start_s, end_s, fps_out, max_side, dither):
        cap = None
        temp_path = None
        try:
            cap = cv2.VideoCapture(path)
            if not cap.isOpened(): raise RuntimeError("OpenCV no pudo abrir el vídeo.")
            src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
            if not math.isfinite(src_fps) or src_fps <= 0: src_fps = 30.0
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            start_idx = max(0, int(round(start_s * src_fps)))
            end_idx = max(start_idx + 1, int(round(end_s * src_fps)))
            if total_frames > 0: end_idx = min(end_idx, total_frames)
            if end_idx <= start_idx: raise RuntimeError("El intervalo queda fuera de la duración del vídeo.")

            duration_actual = (end_idx - start_idx) / src_fps
            target_count = min(MAX_OUTPUT_FRAMES, max(1, int(math.ceil(duration_actual * fps_out))))
            target_indices = [start_idx + int(round(i * src_fps / fps_out)) for i in range(target_count)]
            target_indices = [idx for idx in target_indices if idx < end_idx]
            target_indices = list(dict.fromkeys(target_indices))
            targets = set(target_indices)
            if not targets: raise RuntimeError("No hay fotogramas en el intervalo seleccionado.")

            cap.set(cv2.CAP_PROP_POS_FRAMES, start_idx)
            rgb_frames: list[Image.Image] = []
            last_report = -1
            frame_idx = start_idx

            while frame_idx < end_idx:
                if self._cancel.is_set():
                    self._events.put(("cancelled", None))
                    return
                ok, bgr = cap.read()
                if not ok or bgr is None: break
                if frame_idx in targets:
                    h, w = bgr.shape[:2]
                    scale = min(1.0, max_side / max(w, h))
                    if scale < 1.0:
                        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
                        bgr = cv2.resize(bgr, new_size, interpolation=cv2.INTER_AREA)
                    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                    rgb_frames.append(Image.fromarray(rgb))
                frame_idx += 1
                pct = (frame_idx - start_idx) / max(1, end_idx - start_idx)
                report = int(pct * 100)
                if report != last_report:
                    last_report = report
                    self._events.put(("progress", (min(1.0, pct), f"Leyendo vídeo… {report}%")))

            if self._cancel.is_set():
                self._events.put(("cancelled", None))
                return
            if not rgb_frames: raise RuntimeError("No se pudo extraer ningún fotograma.")

            sample_count = min(8, len(rgb_frames))
            sample_positions = sorted({round(i * (len(rgb_frames) - 1) / max(1, sample_count - 1)) for i in range(sample_count)})
            cell_w, cell_h = 96, 96
            sheet = Image.new("RGB", (cell_w * len(sample_positions), cell_h), (0, 0, 0))
            for column, pos in enumerate(sample_positions):
                sample = rgb_frames[pos].copy()
                sample.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
                sheet.paste(sample, (column * cell_w, (cell_h - sample.height) // 2))
            palette = sheet.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
            del sheet

            gif_frames: list[Image.Image] = []
            dither_mode = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
            for i, frame in enumerate(rgb_frames):
                if self._cancel.is_set():
                    self._events.put(("cancelled", None))
                    return
                gif_frames.append(frame.quantize(palette=palette, dither=dither_mode))
                if i % 5 == 0 or i == len(rgb_frames) - 1:
                    self._events.put(("progress", (0.9 + 0.09 * (i + 1) / len(rgb_frames), f"Optimizando colores… {i + 1}/{len(rgb_frames)}")))
            del rgb_frames

            if self._cancel.is_set():
                self._events.put(("cancelled", None))
                return

            out_dir = os.path.dirname(os.path.abspath(output))
            fd, temp_path = tempfile.mkstemp(prefix=".gif_export_", suffix=".gif", dir=out_dir)
            os.close(fd)
            duration_ms = max(20, int(round(1000 / fps_out)))
            gif_frames[0].save(temp_path, format="GIF", save_all=True, append_images=gif_frames[1:], duration=duration_ms, loop=0, disposal=2, optimize=True)
            if self._cancel.is_set():
                os.remove(temp_path)
                temp_path = None
                self._events.put(("cancelled", None))
                return
            os.replace(temp_path, output)
            temp_path = None
            self._events.put(("done", output))
        except Exception as exc:
            self._events.put(("error", str(exc)))
        finally:
            if cap is not None: cap.release()
            if temp_path and os.path.exists(temp_path):
                try: os.remove(temp_path)
                except OSError: pass

    # ---------------------------------------------------------------- eventos / cierre
    def _poll_events(self):
        if self._closed: return
        try:
            while True:
                kind, payload = self._events.get_nowait()
                if kind == "progress":
                    value, message = payload
                    self.progress.set(value)
                    self.progress_label.configure(text=message)
                elif kind == "done":
                    self._finish_ui()
                    self.progress.set(1)
                    self.progress_label.configure(text=f"GIF guardado correctamente:\n{payload}")
                    self.on_status(f" • GIF creado: {os.path.basename(payload)}")
                    messagebox.showinfo("GIF creado", f"El GIF se guardó en:\n{payload}", parent=self)
                elif kind == "cancelled":
                    self._finish_ui()
                    self.progress_label.configure(text="Conversión cancelada.")
                    self.on_status(" • Creación de GIF cancelada.")
                elif kind == "error":
                    self._finish_ui()
                    self.progress_label.configure(text="No se pudo crear el GIF.")
                    self.on_status(" • Error al crear el GIF.")
                    messagebox.showerror("Error al crear GIF", payload, parent=self)
        except queue.Empty: pass
        if not self._closed: self.after(100, self._poll_events)

    def _finish_ui(self):
        self.export_button.configure(state="normal", text="Crear GIF…")
        self.cancel_button.configure(state="disabled", text="Cancelar")
        self.choose_button.configure(state="normal")

    def close(self):
        self._closed = True
        self._cancel.set()
        self._thumb_path = None
        self._latest_hover_frame = None
        self._hover_event.set()
        if getattr(self, 'thumb_cap', None):
            self.thumb_cap.release()
        try:
            self.preview_engine.close()
        except Exception:
            pass