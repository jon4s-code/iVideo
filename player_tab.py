import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image, ImageTk

import theme as T
from clip_exporter import exportar_clip_hd
from downloader import QUALITIES, DescargaCancelada, descargar_video_web
from player_core import VideoEngine
from thumbnail_strip import HoverPreview, ThumbnailCache, VideoTimeline

SPEEDS = ["0.25x", "0.5x", "1x", "1.5x", "2x"]


def parse_position(text: str, fps: float, total: int):
    text = text.strip().lower().rstrip("s")
    if not text:
        return None
    try:
        if ":" in text:
            secs = 0.0
            for part in text.split(":"):
                secs = secs * 60 + float(part)
            frame = round(secs * fps)
        elif "." in text:
            frame = round(float(text) * fps)
        else:
            frame = int(text)
    except ValueError:
        return None
    return max(0, min(frame, total - 1))


class PlayerTab(ctk.CTkFrame):
    def __init__(self, master, on_status, on_capture_done, on_export_clip):
        super().__init__(master, fg_color=T.BG, corner_radius=0)
        self.on_status = on_status
        self.on_capture_done = on_capture_done
        self.on_export_clip = on_export_clip

        self.mark_a = None
        self.mark_b = None

        self.engine = VideoEngine()
        self.thumb_cache = ThumbnailCache(num_slots=180)
        self._ui_queue = queue.Queue()
        self._last_version = 0
        self._last_idx = -1
        self._photo = None
        self._img_item = None
        self._resize_job = None
        self._dragging = False
        self._resume_after_drag = False
        self._cancel_dl = threading.Event()
        self._last_play_state = False

        self._build_ui()
        self.after(15, self._tick)

    def _build_ui(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        side = ctk.CTkScrollableFrame(self, width=300, fg_color=T.PANEL, corner_radius=0)
        side.grid(row=0, column=0, sticky="nsew")

        T.section(side, "📥 Descarga web")
        self.url_in = ctk.CTkEntry(
            side, placeholder_text="Pega la URL del vídeo…", fg_color=T.SOFT, border_color=T.ACCENT
        )
        self.url_in.pack(padx=18, pady=3, fill="x")
        self.url_in.bind("<Return>", lambda e: self.ejecutar_descarga())

        self.quality_var = ctk.StringVar(value="Máxima (4K/8K)")
        ctk.CTkOptionMenu(
            side,
            values=list(QUALITIES),
            variable=self.quality_var,
            fg_color=T.SOFT,
            button_color=T.ACCENT,
            button_hover_color=T.ACCENT_HOVER,
        ).pack(padx=18, pady=3, fill="x")

        self.compat_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            side,
            text="Preferir H.264 (compatible)",
            variable=self.compat_var,
            fg_color=T.ACCENT,
            hover_color=T.ACCENT_HOVER,
            text_color=T.TEXT,
        ).pack(padx=18, pady=6, anchor="w")

        self.btn_dl = ctk.CTkButton(
            side, text="Descargar", fg_color=T.ACCENT, hover_color=T.ACCENT_HOVER, command=self.ejecutar_descarga
        )
        self.btn_dl.pack(padx=18, pady=3, fill="x")
        self.btn_cancel = ctk.CTkButton(
            side, text="Cancelar", fg_color=T.RED, hover_color="#991B1B", command=self._cancelar_descarga
        )
        self.progress = ctk.CTkProgressBar(side, progress_color=T.ACCENT, fg_color=T.SOFT)
        self.progress.set(0)
        self.lbl_prog = ctk.CTkLabel(side, text="", text_color=T.MUTED, anchor="w")

        T.section(side, "📂 Archivo local")
        ctk.CTkButton(
            side, text="Abrir vídeo…", fg_color=T.SOFT_HOVER, hover_color=T.ACCENT, command=self.cargar_local
        ).pack(padx=18, pady=3, fill="x")

        T.section(side, "🎯 Ir a frame / tiempo")
        row = ctk.CTkFrame(side, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=3)
        self.goto = ctk.CTkEntry(row, placeholder_text="1234  ·  1:23.5", fg_color=T.SOFT, border_color=T.ACCENT)
        self.goto.pack(side="left", fill="x", expand=True)
        self.goto.bind("<Return>", lambda e: self.ir_a())
        ctk.CTkButton(
            row, text="Ir", width=44, fg_color=T.ACCENT, hover_color=T.ACCENT_HOVER, command=self.ir_a
        ).pack(side="left", padx=(6, 0))

        T.section(side, "📸 Captura")
        self.btn_cap = ctk.CTkButton(
            side,
            text="Capturar fotograma (S)",
            fg_color=T.GREEN,
            hover_color=T.GREEN_HOVER,
            command=self.capturar,
            state="disabled",
        )
        self.btn_cap.pack(padx=18, pady=3, fill="x")

        ctk.CTkLabel(
            side,
            text="Se guarda en PNG sin pérdida a la resolución nativa\ndel vídeo y se abre en el editor.",
            text_color=T.MUTED,
            justify="left",
            anchor="w",
            wraplength=260,
        ).pack(padx=18, pady=(2, 4), fill="x")

        T.section(side, "✂ Extraer Clip (Animado / HD)")
        row_ab = ctk.CTkFrame(side, fg_color="transparent")
        row_ab.pack(fill="x", padx=18, pady=3)

        self.btn_mark_a = ctk.CTkButton(
            row_ab, text="[ A ] Inicio", width=80, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=self.set_mark_a
        )
        self.btn_mark_a.pack(side="left", expand=True, fill="x", padx=(0, 3))

        self.btn_mark_b = ctk.CTkButton(
            row_ab, text="[ B ] Fin", width=80, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=self.set_mark_b
        )
        self.btn_mark_b.pack(side="left", expand=True, fill="x", padx=(3, 3))

        self.btn_clear_ab = ctk.CTkButton(
            row_ab,
            text="✕",
            width=32,
            fg_color=T.SOFT,
            hover_color=T.RED,
            command=self.clear_marks,
        )
        self.btn_clear_ab.pack(side="left", padx=(3, 0))

        self.lbl_ab = ctk.CTkLabel(side, text="A: --  |  B: --", text_color=T.TEXT_DIM)
        self.lbl_ab.pack(pady=2)

        self.btn_export_hd = ctk.CTkButton(
            side,
            text="Guardar Clip HD (.mp4)",
            fg_color=T.GREEN,
            hover_color=T.GREEN_HOVER,
            state="disabled",
            command=self.guardar_clip_hd,
        )
        self.btn_export_hd.pack(fill="x", padx=18, pady=3)

        self.exact_cut_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            side,
            text="Corte exacto al frame (H.264 HD)",
            variable=self.exact_cut_var,
            fg_color=T.ACCENT,
            hover_color=T.ACCENT_HOVER,
            text_color=T.TEXT_DIM,
        ).pack(padx=18, pady=(2, 6), anchor="w")

        self.btn_send_clip = ctk.CTkButton(
            side,
            text="Crear GIF / Loop…",
            fg_color=T.ACCENT,
            hover_color=T.ACCENT_HOVER,
            state="disabled",
            command=self.enviar_clip,
        )
        self.btn_send_clip.pack(fill="x", padx=18, pady=3)

        T.section(side, "⌨ Atajos")
        ctk.CTkLabel(
            side,
            justify="left",
            anchor="w",
            text_color=T.MUTED,
            text="Espacio  reproducir/pausa\n← →  ±1 frame\nShift + ← →  ±salto s\nHome / End  inicio / final\nS  capturar frame\nArrastra A / B en la barra para ajustar",
        ).pack(padx=18, pady=(0, 14), fill="x")

        # Contenedor derecho (reproductor)
        self.main_area = ctk.CTkFrame(self, fg_color=T.BG, corner_radius=0)
        self.main_area.grid(row=0, column=1, sticky="nsew")
        self.main_area.grid_rowconfigure(0, weight=1)
        self.main_area.grid_columnconfigure(0, weight=1)

        self.canvas = tk.Canvas(self.main_area, bg=T.VIEWER_BG, highlightthickness=0, cursor="hand2")
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=20, pady=(20, 10))
        self._placeholder = self.canvas.create_text(
            10,
            10,
            fill=T.MUTED,
            font=("Segoe UI", 13),
            justify="center",
            text="Ningún vídeo cargado\n\nHaz clic aquí para abrir un archivo",
        )
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<Button-1>", self._on_canvas_click)

        bar = ctk.CTkFrame(self.main_area, fg_color=T.HEADER, corner_radius=10)
        bar.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 20))
        bar.grid_columnconfigure(0, weight=1)

        self.slider = VideoTimeline(
            bar,
            on_seek=self._on_slider,
            on_drag_start=self._slider_press,
            on_drag_end=self._slider_release,
            on_range_change=self._on_timeline_range_change,
            height=34,
        )
        self.slider.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 4))

        # Vista previa flotante estilo YouTube anclada a self.main_area
        self.hover_preview = HoverPreview(self.main_area, self.slider, self.thumb_cache)
        self.slider.bind(
            "<Motion>",
            lambda ev: self.hover_preview.update_hover(ev, self.engine.total_frames, self.engine.fps)
            if self.engine.loaded
            else None,
            add="+",
        )

        ctrls = ctk.CTkFrame(bar, fg_color="transparent")
        ctrls.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))
        ctrls.grid_columnconfigure(1, weight=1)

        btns = ctk.CTkFrame(ctrls, fg_color="transparent")
        btns.grid(row=0, column=0, sticky="w")

        self.step_var = ctk.StringVar(value="1.0")
        ctk.CTkButton(
            btns, text="⏮", width=38, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=lambda: self.engine.seek(0)
        ).pack(side="left", padx=2)
        ctk.CTkButton(
            btns, text="−", width=30, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=lambda: self._step_custom(-1)
        ).pack(side="left", padx=2)
        ctk.CTkEntry(btns, textvariable=self.step_var, width=45, height=28, fg_color=T.BG, border_color=T.ACCENT).pack(
            side="left", padx=2
        )
        ctk.CTkLabel(btns, text="s", text_color=T.MUTED).pack(side="left", padx=(0, 4))
        ctk.CTkButton(
            btns, text="◀|", width=42, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=lambda: self.engine.step(-1)
        ).pack(side="left", padx=2)
        self.btn_play = ctk.CTkButton(
            btns,
            text="▶",
            width=60,
            fg_color=T.ACCENT,
            hover_color=T.ACCENT_HOVER,
            font=ctk.CTkFont(size=16, weight="bold"),
            command=self.toggle_play,
        )
        self.btn_play.pack(side="left", padx=4)
        ctk.CTkButton(
            btns, text="|▶", width=42, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=lambda: self.engine.step(1)
        ).pack(side="left", padx=2)
        ctk.CTkButton(
            btns, text="+", width=30, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=lambda: self._step_custom(1)
        ).pack(side="left", padx=2)
        ctk.CTkButton(
            btns,
            text="⏭",
            width=38,
            fg_color=T.SOFT,
            hover_color=T.SOFT_HOVER,
            command=lambda: self.engine.seek(self.engine.total_frames - 1),
        ).pack(side="left", padx=2)

        self.lbl_time = ctk.CTkLabel(
            ctrls, text="00:00.00 / 00:00.00", font=ctk.CTkFont(size=13, weight="bold"), text_color=T.TEXT_DIM
        )
        self.lbl_time.grid(row=0, column=1)
        right = ctk.CTkFrame(ctrls, fg_color="transparent")
        right.grid(row=0, column=2, sticky="e")
        self.lbl_frame = ctk.CTkLabel(right, text="Frame 0 / 0", text_color=T.TEXT)
        self.lbl_frame.pack(side="left", padx=10)
        self.speed_var = ctk.StringVar(value="1x")
        ctk.CTkOptionMenu(
            right,
            values=SPEEDS,
            variable=self.speed_var,
            width=80,
            fg_color=T.SOFT,
            button_color=T.ACCENT,
            button_hover_color=T.ACCENT_HOVER,
            command=lambda v: self.engine.set_speed(float(v[:-1])),
        ).pack(side="left")

    def post(self, fn):
        self._ui_queue.put(fn)

    def _tick(self):
        try:
            while True:
                try:
                    self._ui_queue.get_nowait()()
                except queue.Empty:
                    break
            if self.engine.loaded:
                latest = self.engine.get_latest(self._last_version)
                if latest:
                    self._last_version, idx, rgb = latest
                    self._show(rgb)
                    if idx != self._last_idx:
                        self._last_idx = idx
                        self._update_labels(idx)
                playing = self.engine.playing
                if playing != self._last_play_state:
                    self._last_play_state = playing
                    self.btn_play.configure(text="⏸" if playing else "▶")
        finally:
            self.after(12, self._tick)

    def _show(self, rgb):
        img = Image.fromarray(rgb)
        self._photo = ImageTk.PhotoImage(img)
        cx, cy = self.canvas.winfo_width() // 2, self.canvas.winfo_height() // 2
        if self._img_item is None:
            self._img_item = self.canvas.create_image(cx, cy, image=self._photo)
        else:
            self.canvas.itemconfigure(self._img_item, image=self._photo)
            self.canvas.coords(self._img_item, cx, cy)

    def _update_labels(self, idx):
        e = self.engine
        if not self._dragging:
            self.slider.set_frame(idx)
        tot = e.total_frames / e.fps if e.fps > 0 else 0
        self.lbl_time.configure(text=f"{T.fmt_time(idx / e.fps)} / {T.fmt_time(tot)}")
        self.lbl_frame.configure(text=f"Frame {idx} / {e.total_frames - 1}")

    def _on_canvas_resize(self, _):
        self.canvas.coords(self._placeholder, self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2)
        if self._img_item is not None:
            self.canvas.coords(self._img_item, self.canvas.winfo_width() // 2, self.canvas.winfo_height() // 2)
        if self._resize_job:
            self.after_cancel(self._resize_job)
        self._resize_job = self.after(
            120, lambda: self.engine.set_target_size(self.canvas.winfo_width(), self.canvas.winfo_height())
        )

    def _on_canvas_click(self, _):
        if self.engine.loaded:
            self.toggle_play()
        else:
            self.cargar_local()

    # ------------------------------------------------------------ Controles Instantáneos
    def _on_slider(self, value):
        val = int(round(value))
        self._update_labels(val)
        self.engine.seek(val, fast=True)

    def _slider_press(self, _):
        self._dragging = True
        self._resume_after_drag = self.engine.playing
        self.engine.pause()

    def _slider_release(self, _):
        val = int(round(self.slider.get()))
        self._dragging = False
        self.engine.seek(val, fast=False)
        if self._resume_after_drag:
            self.engine.play()

    def _on_timeline_range_change(self, mark_a, mark_b):
        self.mark_a = mark_a
        self.mark_b = mark_b
        self._update_ab_ui(sync_timeline=False)

    def cargar_local(self):
        project_dir = os.path.dirname(os.path.abspath(__file__))
        vid_dir = os.path.join(project_dir, "videos")
        os.makedirs(vid_dir, exist_ok=True)

        path = filedialog.askopenfilename(
            initialdir=vid_dir,
            title="Abrir vídeo",
            filetypes=[("Vídeos", "*.mp4 *.mkv *.avi *.mov *.webm"), ("Todos", "*.*")],
        )
        if path:
            self.abrir_video(path)

    def abrir_video(self, path):
        try:
            self.engine.load(path)
        except Exception as e:
            self.on_status(f" • {e}")
            return
        e = self.engine
        self.thumb_cache.load_video(path, e.total_frames, e.fps)

        self.slider.configure_video(e.total_frames, e.fps)
        self.mark_a = None
        self.mark_b = None
        self._update_ab_ui(sync_timeline=False)

        self._last_version, self._last_idx = 0, -1
        self.canvas.itemconfigure(self._placeholder, state="hidden")
        self.btn_cap.configure(state="normal")
        self.engine.set_speed(float(self.speed_var.get()[:-1]))
        self.engine.set_target_size(self.canvas.winfo_width(), self.canvas.winfo_height())
        self.on_status(f" • Cargado: {os.path.basename(path)}")

    def toggle_play(self):
        if self.engine.loaded:
            self.engine.toggle()

    def _step_seconds(self, secs):
        self.engine.step(int(round(secs * self.engine.fps)))

    def _step_custom(self, direction):
        try:
            secs = float(self.step_var.get().replace(",", "."))
            self.engine.step(int(round(secs * self.engine.fps * direction)))
        except ValueError:
            self.on_status(" • Ingresa un número válido para el salto (ej. 0.5)")

    def ir_a(self):
        if not self.engine.loaded:
            return
        f = parse_position(self.goto.get(), self.engine.fps, self.engine.total_frames)
        if f is None:
            self.on_status(" • Formato no válido. Usa un nº de frame (1234) o un tiempo (1:23.5).")
            return
        self.engine.pause()
        self.engine.seek(f, fast=False)
        self.focus_set()

    def ejecutar_descarga(self):
        url = self.url_in.get().strip()
        if not url:
            self.on_status(" • Pega una URL válida.")
            return
        self._cancel_dl.clear()
        self.btn_dl.configure(state="disabled", text="Descargando…")
        self.btn_cancel.pack(padx=18, pady=3, fill="x", after=self.btn_dl)
        self.progress.pack(padx=18, pady=(6, 0), fill="x", after=self.btn_cancel)
        self.lbl_prog.pack(padx=18, fill="x", after=self.progress)
        self.progress.set(0)
        self.lbl_prog.configure(text="Conectando…")
        self.on_status(" • Descargando…")
        threading.Thread(
            target=self._hilo_dl, args=(url, QUALITIES[self.quality_var.get()], self.compat_var.get()), daemon=True
        ).start()

    def _cancelar_descarga(self):
        self._cancel_dl.set()
        self.lbl_prog.configure(text="Cancelando…")

    def _on_progress(self, d):
        def apply():
            if d["stage"] == "processing":
                self.progress.configure(mode="indeterminate")
                self.progress.start()
                self.lbl_prog.configure(text="Procesando / uniendo audio y vídeo…")
            else:
                self.progress.set(d["percent"])
                speed = f"{d['speed'] / 1_048_576:.1f} MB/s" if d["speed"] else ""
                eta = f" · {int(d['eta'])}s" if d.get("eta") else ""
                self.lbl_prog.configure(text=f"{d['percent'] * 100:.0f}%  {speed}{eta}")

        self.post(apply)

    def _hilo_dl(self, url, max_h, compat):
        try:
            path = descargar_video_web(
                url, max_height=max_h, compat_h264=compat, progress_cb=self._on_progress, cancel_event=self._cancel_dl
            )
            self.post(lambda: self._dl_ok(path))
        except DescargaCancelada:
            self.post(lambda: self._dl_end(" • Descarga cancelada."))
        except Exception as e:
            msg = str(e).splitlines()[0][:160]
            self.post(lambda: self._dl_end(f" • Error de descarga: {msg}"))

    def _dl_end(self, msg):
        self.progress.stop()
        self.progress.configure(mode="determinate")
        for w in (self.btn_cancel, self.progress, self.lbl_prog):
            w.pack_forget()
        self.btn_dl.configure(state="normal", text="Descargar")
        self.on_status(msg)

    def _dl_ok(self, path):
        self._dl_end(f" • Descargado: {os.path.basename(path)}")
        self.abrir_video(path)

    def capturar(self):
        e = self.engine
        if not e.loaded:
            self.on_status(" • Primero debes cargar un vídeo.")
            return

        idx = e.current_index
        e.pause()

        project_dir = os.path.dirname(os.path.abspath(__file__))
        output_dir = os.path.join(project_dir, "wallpapers")
        os.makedirs(output_dir, exist_ok=True)

        raw_name = os.path.splitext(os.path.basename(e.path))[0][:60]
        safe_stem = "".join(c for c in raw_name if c.isalnum() or c in " -_[]()").strip()
        out = os.path.join(output_dir, f"{safe_stem}_f{idx:06d}.png")

        self.on_status(f" • Guardando fotograma {idx} (Instantáneo)…")
        self.btn_cap.configure(state="disabled")

        def work():
            import cv2

            try:
                ok = cv2.imwrite(out, e._last_raw, [cv2.IMWRITE_PNG_COMPRESSION, 3])
                error = "" if ok else "Fallo al escribir el archivo con OpenCV."
            except Exception as exc:
                ok = False
                error = str(exc)

            self.post(lambda: self._cap_done(ok, out, idx, error))

        threading.Thread(target=work, daemon=True).start()

    def _cap_done(self, ok, out, idx, error=""):
        self.btn_cap.configure(state="normal" if self.engine.loaded else "disabled")

        out_path = os.path.abspath(out)
        file_exists = os.path.isfile(out_path)

        if not file_exists:
            detalle = f": {error}" if error else ""
            self.on_status(f" • No se encontró el fotograma {idx} en {out_path}{detalle}")
            return

        try:
            with Image.open(out_path) as img:
                img.verify()
        except Exception as exc:
            self.on_status(f" • El fotograma existe, pero el PNG no es válido: {exc}")
            return

        self.on_status(f" • Fotograma guardado correctamente: {os.path.basename(out_path)}")

        try:
            self.on_capture_done(out_path)
        except Exception as exc:
            self.on_status(f" • El fotograma se guardó, pero no se pudo abrir el editor: {exc}")

    def set_mark_a(self):
        if not self.engine.loaded:
            return
        self.mark_a = self.engine.current_index / self.engine.fps
        if self.mark_b is not None and self.mark_b <= self.mark_a:
            self.mark_b = None
        self._update_ab_ui()

    def set_mark_b(self):
        if not self.engine.loaded:
            return
        self.mark_b = self.engine.current_index / self.engine.fps
        if self.mark_a is not None and self.mark_a >= self.mark_b:
            self.mark_a = None
        self._update_ab_ui()

    def clear_marks(self):
        self.mark_a = None
        self.mark_b = None
        self._update_ab_ui()

    def _update_ab_ui(self, sync_timeline: bool = True):
        ta = T.fmt_time(self.mark_a) if self.mark_a is not None else "--"
        tb = T.fmt_time(self.mark_b) if self.mark_b is not None else "--"
        valid = self.mark_a is not None and self.mark_b is not None and self.mark_b > self.mark_a
        dur_txt = f"  ({self.mark_b - self.mark_a:.2f}s)" if valid else ""
        self.lbl_ab.configure(
            text=f"A: {ta}  |  B: {tb}{dur_txt}",
            text_color="#34D399" if valid else T.TEXT_DIM,
        )

        if sync_timeline:
            self.slider.set_range_seconds(self.mark_a, self.mark_b)

        state = "normal" if valid else "disabled"
        self.btn_send_clip.configure(state=state)
        self.btn_export_hd.configure(state=state)

    def guardar_clip_hd(self):
        if not self.engine.loaded or self.mark_a is None or self.mark_b is None:
            return
        self.engine.pause()
        self.btn_export_hd.configure(state="disabled", text="Exportando HD…")
        self.on_status(" • Recortando fragmento en HD con audio…")

        video_path = self.engine.path
        a, b = self.mark_a, self.mark_b
        reencode = self.exact_cut_var.get()
        out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "videos")

        def work():
            try:
                out_path = exportar_clip_hd(video_path, a, b, out_dir, reencode=reencode)
                self.post(lambda: self._clip_hd_done(True, out_path))
            except Exception as exc:
                self.post(lambda: self._clip_hd_done(False, str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _clip_hd_done(self, ok: bool, info: str):
        valid = self.mark_a is not None and self.mark_b is not None and self.mark_b > self.mark_a
        self.btn_export_hd.configure(state="normal" if valid else "disabled", text="Guardar Clip HD (.mp4)")
        if ok:
            self.on_status(f" • Clip HD guardado en videos/: {os.path.basename(info)}")
        else:
            self.on_status(f" • {info}")

    def enviar_clip(self):
        self.engine.pause()
        self.on_export_clip(self.engine.path, self.mark_a, self.mark_b)

    def close(self):
        self.thumb_cache.close()
        self.engine.close()