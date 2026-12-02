"""Editor de wallpapers: encuadre, vista previa, exportación y superresolución IA."""

from __future__ import annotations

from __future__ import annotations

import os
import sys
import tempfile
import threading
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
import theme as T
from imaging import DEFAULT_ADJ, PRESETS, apply_adjustments, crop_box

from PIL import Image, ImageEnhance, ImageOps, ImageTk

# Límite seguro (~150 MP, soporta hasta 16K sin riesgo de colgar la RAM)
Image.MAX_IMAGE_PIXELS = 150_000_000

TARGETS = {
    "Libre (Ajustar con el mouse)": "free",
    "Icono / Avatar 512×512 (1:1)": (512, 512),
    "Cuadrado 2048×2048 (1:1)": (2048, 2048),
    "Original (sin forzar tamaño)": None,
    "Escritorio 1920×1080 (16:9)": (1920, 1080),
    "Escritorio 2560×1440 (16:9)": (2560, 1440),
    "Escritorio 3840×2160 (4K)": (3840, 2160),
    "Cine 3840×1632": (3840, 1632),
    "Ultrawide 3440×1440 (21:9)": (3440, 1440),
    "Portátil 2560×1600 (16:10)": (2560, 1600),
    "Móvil 1080×1920 (9:16)": (1080, 1920),
    "Personalizado…": "custom",
}

ADJ_SLIDERS = [
    ("Brillo", "brightness", 0.5, 1.5),
    ("Contraste", "contrast", 0.5, 1.5),
    ("Saturación", "saturation", 0.0, 2.0),
    ("Nitidez", "sharpness", 0.0, 3.0),
    ("Temperatura", "temperature", -1.0, 1.0),
    ("Viñeta", "vignette", 0.0, 1.0),
]

AI_MODELS = [
    "realesrgan-x4plus",
    "realesrgan-x4plus-anime",
    "realesr-animevideov3",
]


def _render_snapshot(src, box, target, adjustments):
    """Renderiza desde la imagen original, no desde el proxy de la vista previa."""
    left, top, right, bottom = box

    left = max(0, min(int(round(left)), src.width - 1))
    top = max(0, min(int(round(top)), src.height - 1))
    right = max(left + 1, min(int(round(right)), src.width))
    bottom = max(top + 1, min(int(round(bottom)), src.height))

    result = src.crop((left, top, right, bottom))

    if target is not None and result.size != target:
        result = result.resize(
            target,
            resample=Image.Resampling.LANCZOS,
            reducing_gap=3.0,
        )

    return apply_adjustments(result, adjustments)


class WallpaperEditor(ctk.CTkFrame):
    def __init__(self, master, on_status=None, output_dir="wallpapers"):
        super().__init__(master, fg_color=T.BG, corner_radius=0)

        self.on_status = on_status or (lambda msg: None)
        self.output_dir = str(Path(output_dir).expanduser())

        self.path = None
        self.src = None
        self.proxy = None
        self._dim = None
        self._photo = None

        self.adj = dict(DEFAULT_ADJ)
        self.zoom = 1.0
        self.cx = self.cy = 0.0

        self._scale = 1.0
        self._offset = (0, 0)
        self._drag = None
        self._drag_mode = None  # 'move', 'nw', 'ne', 'sw', 'se', 'n', 's', 'e', 'w'
        self.free_box = None

        self._redraw_job = None
        self._proxy_job = None
        self._sliders = {}

        self._exporting = False
        self._ai_busy = False

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_viewer()

    # --------------------------------------------------------------- UI

    def _build_sidebar(self):
        side = ctk.CTkScrollableFrame(
            self, width=300, fg_color=T.PANEL, corner_radius=0
        )
        side.grid(row=0, column=0, sticky="nsew")

        T.section(side, "🖼 Imagen")

        ctk.CTkButton(
            side,
            text="Abrir imagen…",
            fg_color=T.SOFT_HOVER,
            hover_color=T.ACCENT,
            command=self.abrir_dialogo,
        ).pack(fill="x", padx=18, pady=3)

        self.lbl_info = ctk.CTkLabel(
            side,
            text="Captura un fotograma en el reproductor o abre una imagen.",
            text_color=T.MUTED,
            anchor="w",
            justify="left",
            wraplength=260,
        )
        self.lbl_info.pack(fill="x", padx=18, pady=(2, 0))

        T.section(side, "📐 Encuadre")

        self.target_var = ctk.StringVar(
            value="Escritorio 1920×1080 (16:9)"
        )
        ctk.CTkOptionMenu(
            side,
            values=list(TARGETS),
            variable=self.target_var,
            fg_color=T.SOFT,
            button_color=T.ACCENT,
            button_hover_color=T.ACCENT_HOVER,
            command=lambda _: self._on_target_change(),
        ).pack(fill="x", padx=18, pady=3)

        row = ctk.CTkFrame(side, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=3)

        self.ent_w = ctk.CTkEntry(
            row, width=80, placeholder_text="ancho",
            fg_color=T.SOFT, border_color=T.ACCENT
        )
        self.ent_h = ctk.CTkEntry(
            row, width=80, placeholder_text="alto",
            fg_color=T.SOFT, border_color=T.ACCENT
        )
        self.ent_w.pack(side="left")
        ctk.CTkLabel(row, text=" × ", text_color=T.MUTED).pack(side="left")
        self.ent_h.pack(side="left")

        for entry in (self.ent_w, self.ent_h):
            entry.configure(state="disabled")
            entry.bind("<KeyRelease>", lambda _e: self._schedule_redraw())

        self.lbl_zoom = ctk.CTkLabel(
            side, text="Zoom 1.00×", text_color=T.TEXT, anchor="w"
        )
        self.lbl_zoom.pack(fill="x", padx=18, pady=(10, 0))

        self.sl_zoom = ctk.CTkSlider(
            side,
            from_=1.0,
            to=6.0,
            progress_color=T.ACCENT,
            button_color="#C084FC",
            command=self._on_zoom_slider,
        )
        self.sl_zoom.set(1.0)
        self.sl_zoom.pack(fill="x", padx=18, pady=(0, 4))

        tools = ctk.CTkFrame(side, fg_color="transparent")
        tools.pack(fill="x", padx=18, pady=4)

        for txt, cmd in (
            ("⟲", lambda: self._transform("rot_l")),
            ("⟳", lambda: self._transform("rot_r")),
            ("⇋", lambda: self._transform("flip_h")),
            ("⇅", lambda: self._transform("flip_v")),
            ("◎", self._center),
        ):
            ctk.CTkButton(
                tools,
                text=txt,
                width=44,
                fg_color=T.SOFT,
                hover_color=T.SOFT_HOVER,
                command=cmd,
            ).pack(side="left", padx=(0, 6))

        T.section(side, "🎨 Ajustes")

        self.filter_var = ctk.StringVar(value="Original")
        ctk.CTkOptionMenu(
            side,
            values=list(PRESETS),
            variable=self.filter_var,
            fg_color=T.SOFT,
            button_color=T.ACCENT,
            button_hover_color=T.ACCENT_HOVER,
            command=self._apply_preset,
        ).pack(fill="x", padx=18, pady=3)

        for label, key, lo, hi in ADJ_SLIDERS:
            self._add_slider(side, label, key, lo, hi)

        ctk.CTkButton(
            side,
            text="↺ Restablecer ajustes",
            fg_color=T.SOFT,
            hover_color=T.SOFT_HOVER,
            command=lambda: self._apply_preset("Original"),
        ).pack(fill="x", padx=18, pady=(8, 3))

        T.section(side, "✨ Superresolución IA")

        self.ai_model_var = ctk.StringVar(value="realesrgan-x4plus")

        self.ai_model_menu = ctk.CTkOptionMenu(
            side,
            values=AI_MODELS,
            variable=self.ai_model_var,
            fg_color=T.SOFT,
            button_color=T.ACCENT,
            button_hover_color=T.ACCENT_HOVER,
            command=self._update_ai_help,
        )
        self.ai_model_menu.pack(fill="x", padx=18, pady=3)

        self.lbl_ai_help = ctk.CTkLabel(
            side, text="", text_color=T.MUTED, justify="left", anchor="w", wraplength=260
        )
        self.lbl_ai_help.pack(fill="x", padx=18, pady=(4, 6))
        self._update_ai_help()

        # Selector de factor de escala para no forzar x4 innecesariamente
        scale_row = ctk.CTkFrame(side, fg_color="transparent")
        scale_row.pack(fill="x", padx=18, pady=(0, 6))
        ctk.CTkLabel(scale_row, text="Escala:", text_color=T.TEXT).pack(side="left", padx=(0, 8))
        self.ai_scale_var = ctk.StringVar(value="2")
# Selector de factor de escala
        scale_row = ctk.CTkFrame(side, fg_color="transparent")
        scale_row.pack(fill="x", padx=18, pady=(0, 6))
        ctk.CTkLabel(scale_row, text="Escala:", text_color=T.TEXT).pack(side="left", padx=(0, 8))
        
        self.ai_scale_var = ctk.StringVar(value="2")
        
        def _update_ai_btn_text(*_):
            self.btn_ai.configure(text=f"Mejorar con IA ×{self.ai_scale_var.get()}…")

        ctk.CTkSegmentedButton(
            scale_row,
            values=["2", "3", "4"],
            variable=self.ai_scale_var,
            selected_color=T.ACCENT,
            selected_hover_color=T.ACCENT_HOVER,
            unselected_color=T.SOFT,
            command=_update_ai_btn_text  # <-- Enlaza el cambio al botón
        ).pack(side="left", fill="x", expand=True)

        self.btn_ai = ctk.CTkButton(
            side,
            text="Mejorar con IA ×2…",
            fg_color=T.SOFT_HOVER,
            hover_color=T.ACCENT,
            command=self.mejorar_ia,
        )
        self.btn_ai.pack(fill="x", padx=18, pady=3)

        ctk.CTkLabel(
            side,
            text="Opcional. La IA reconstruye detalles estimados; "
                 "no recupera información original perdida.",
            text_color=T.MUTED,
            justify="left",
            anchor="w",
            wraplength=260,
        ).pack(fill="x", padx=18, pady=(2, 8))

        T.section(side, "💾 Exportar")

        self.fmt_var = ctk.StringVar(value="PNG")
        ctk.CTkSegmentedButton(
            side,
            values=["PNG", "JPG", "WebP"],
            variable=self.fmt_var,
            selected_color=T.ACCENT,
            selected_hover_color=T.ACCENT_HOVER,
            unselected_color=T.SOFT,
        ).pack(fill="x", padx=18, pady=3)

        self.lbl_q = ctk.CTkLabel(
            side, text="Calidad JPG/WebP: 100",
            text_color=T.TEXT, anchor="w"
        )
        self.lbl_q.pack(fill="x", padx=18, pady=(8, 0))

        self.sl_q = ctk.CTkSlider(
            side,
            from_=70,
            to=100,
            number_of_steps=30,
            progress_color=T.ACCENT,
            button_color="#C084FC",
            command=lambda v: self.lbl_q.configure(
                text=f"Calidad JPG/WebP: {int(v)}"
            ),
        )
        self.sl_q.set(100)
        self.sl_q.pack(fill="x", padx=18, pady=(0, 6))

        self.btn_export = ctk.CTkButton(
            side,
            text="Exportar wallpaper…",
            fg_color=T.GREEN,
            hover_color=T.GREEN_HOVER,
            command=self.exportar,
        )
        self.btn_export.pack(fill="x", padx=18, pady=3)

        self.btn_set = ctk.CTkButton(
            side,
            text="🖥 Poner como fondo de escritorio",
            fg_color=T.SOFT_HOVER,
            hover_color=T.ACCENT,
            command=self.poner_fondo,
            state="normal" if sys.platform == "win32" else "disabled",
        )
        self.btn_set.pack(fill="x", padx=18, pady=3)

    def _add_slider(self, parent, label, key, lo, hi):
        lbl = ctk.CTkLabel(
            parent,
            text=f"{label}: {DEFAULT_ADJ[key]:.2f}",
            text_color=T.TEXT,
            anchor="w",
        )
        lbl.pack(fill="x", padx=18, pady=(6, 0))

        slider = ctk.CTkSlider(
            parent,
            from_=lo,
            to=hi,
            progress_color=T.ACCENT,
            button_color="#C084FC",
            command=lambda v, k=key, l=lbl, n=label: self._on_adj(
                k, v, l, n
            ),
        )
        slider.set(DEFAULT_ADJ[key])
        slider.pack(fill="x", padx=18, pady=(0, 2))
        self._sliders[key] = (slider, lbl, label)

    def _build_viewer(self):
        area = ctk.CTkFrame(self, fg_color=T.BG, corner_radius=0)
        area.grid(row=0, column=1, sticky="nsew")
        area.grid_rowconfigure(0, weight=1)
        area.grid_columnconfigure(0, weight=1)

        self.canvas = tk.Canvas(
                    area, bg=T.VIEWER_BG, highlightthickness=0, cursor="arrow"
                )
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=20, pady=(20, 8))
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        
        # Binds completos para la lógica interactiva
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._drag_stop)
        self.canvas.bind("<Motion>", self._on_mouse_motion)
        
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", lambda _e: self._wheel_zoom(1.1))
        self.canvas.bind("<Button-5>", lambda _e: self._wheel_zoom(1 / 1.1))

        self._hint = self.canvas.create_text(
            10, 10,
            text="Sin imagen — captura un fotograma en el reproductor "
                 "o abre una imagen",
            fill=T.MUTED,
            font=("Segoe UI", 12),
            anchor="nw",
        )

        self.lbl_out = ctk.CTkLabel(
            area, text="", text_color=T.TEXT_DIM, anchor="w"
        )
        self.lbl_out.grid(row=1, column=0, sticky="ew", padx=24, pady=(0, 14))

    # ------------------------------------------------------------- cargar imagen

    def abrir_dialogo(self):
        project_dir = Path(__file__).resolve().parent
        wallpapers_dir = project_dir / "wallpapers"
        wallpapers_dir.mkdir(parents=True, exist_ok=True)

        # Si ya hay una imagen abierta, empezar en su carpeta.
        if self.path and Path(self.path).is_file():
            initial_dir = str(Path(self.path).parent)
        else:
            initial_dir = str(wallpapers_dir)

        path = filedialog.askopenfilename(
            title="Abrir imagen para wallpaper",
            initialdir=initial_dir,
            filetypes=[
                (
                    "Imágenes",
                    "*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff"
                )
            ],
        )

        if path:
            self.load_image(path)

    def load_image(self, path):
        """Carga una imagen completa; también se puede llamar desde el reproductor."""
        try:
            with Image.open(path) as opened:
                opened.load()
                self.src = ImageOps.exif_transpose(opened).convert("RGB")
        except Exception as exc:
            self.on_status(f" • No se pudo abrir la imagen: {exc}")
            return

        self.path = str(Path(path).resolve())
        self.proxy = None
        self._dim = None

        self.zoom = 1.0
        self.sl_zoom.set(1.0)
        self.lbl_zoom.configure(text="Zoom 1.00×")

        self.cx = self.src.width / 2
        self.cy = self.src.height / 2

        self.lbl_info.configure(
            text=f"{os.path.basename(self.path)}\n"
                 f"{self.src.width} × {self.src.height} px"
        )

        self.canvas.delete("all")

        # Recalcular tras el cambio de imagen y también cuando la pestaña
        # termine de mostrarse y el Canvas tenga dimensiones reales.
        self.after_idle(self._build_proxy)
        self.after(150, self._build_proxy)

        self.on_status(
            f" • Imagen cargada: {os.path.basename(self.path)} "
            f"({self.src.width}×{self.src.height})"
        )

    def _build_proxy(self):
        if self.src is None or not self.winfo_exists():
            return

        cw = max(240, self.canvas.winfo_width() - 4)
        ch = max(180, self.canvas.winfo_height() - 4)

        scale = min(cw / self.src.width, ch / self.src.height)
        width = max(2, int(round(self.src.width * scale)))
        height = max(2, int(round(self.src.height * scale)))

        # El proxy solo se usa para la vista previa.
        self.proxy = self.src.resize(
            (width, height),
            resample=Image.Resampling.LANCZOS,
            reducing_gap=3.0,
        )
        self._dim = ImageEnhance.Brightness(self.proxy).enhance(0.28)

        self._scale = width / self.src.width
        self._offset = (
            (self.canvas.winfo_width() - width) // 2,
            (self.canvas.winfo_height() - height) // 2,
        )

        self._schedule_redraw()

    def _on_canvas_resize(self, _event):
        if self.src is None:
            self.canvas.coords(
                self._hint,
                self.canvas.winfo_width() / 2,
                self.canvas.winfo_height() / 2,
            )
            return

        if self._proxy_job:
            try:
                self.after_cancel(self._proxy_job)
            except tk.TclError:
                pass

        self._proxy_job = self.after(120, self._build_proxy)

    # ------------------------------------------------------------- parámetros

    def _out_size(self):
        target = TARGETS[self.target_var.get()]

        if target == "custom":
            try:
                width = int(self.ent_w.get())
                height = int(self.ent_h.get())

                if 16 <= width <= 16384 and 16 <= height <= 16384:
                    return width, height
            except ValueError:
                pass

            return 1920, 1080

        return target

    def _aspect(self):
        target = self._out_size()

        if target:
            return target[0] / target[1]

        return self.src.width / self.src.height

    def _box(self):
            if self.src is None:
                return (0, 0, 1, 1)
            if self.free_box is not None and TARGETS[self.target_var.get()] == "free":
                return tuple(self.free_box)
            return crop_box(
                self.src.width,
                self.src.height,
                self._aspect(),
                self.zoom,
                self.cx,
                self.cy,
            )

    def _on_target_change(self):
            mode = TARGETS[self.target_var.get()]
            custom = mode == "custom"
            for entry in (self.ent_w, self.ent_h):
                entry.configure(state="normal" if custom else "disabled")
            if mode == "free" and self.src is not None and self.free_box is None:
                self.free_box = list(crop_box(self.src.width, self.src.height, self.src.width / self.src.height, self.zoom, self.cx, self.cy))
            self._schedule_redraw()

    def _on_zoom_slider(self, value):
        self.zoom = float(value)
        self.lbl_zoom.configure(text=f"Zoom {self.zoom:.2f}×")
        self._schedule_redraw()

    def _on_wheel(self, event):
        self._wheel_zoom(1.1 if event.delta > 0 else 1 / 1.1)

    def _wheel_zoom(self, factor):
        if self.src is None:
            return

        self.zoom = min(6.0, max(1.0, self.zoom * factor))
        self.sl_zoom.set(self.zoom)
        self.lbl_zoom.configure(text=f"Zoom {self.zoom:.2f}×")
        self._schedule_redraw()

    def _on_adj(self, key, value, label_widget, name):
        self.adj[key] = float(value)
        label_widget.configure(text=f"{name}: {float(value):.2f}")
        self._schedule_redraw()

    def _apply_preset(self, name):
        self.filter_var.set(name)
        self.adj = {**DEFAULT_ADJ, **PRESETS[name]}

        for key, (slider, label, title) in self._sliders.items():
            slider.set(self.adj[key])
            label.configure(text=f"{title}: {self.adj[key]:.2f}")

        self._schedule_redraw()

    def _transform(self, operation):
        if self.src is None:
            return

        operations = {
            "rot_l": Image.Transpose.ROTATE_90,
            "rot_r": Image.Transpose.ROTATE_270,
            "flip_h": Image.Transpose.FLIP_LEFT_RIGHT,
            "flip_v": Image.Transpose.FLIP_TOP_BOTTOM,
        }

        self.src = self.src.transpose(operations[operation])
        self._center()
        self._build_proxy()

    def _center(self):
        if self.src is None:
            return

        self.cx = self.src.width / 2
        self.cy = self.src.height / 2
        self._schedule_redraw()

    # ------------------------------------------------------------- arrastre
# ------------------------------------------------------------- arrastre
    
    def _hit_test(self, ex, ey):
        if self.src is None: return "outside"
        left, top, right, bottom = self._box()
        ox, oy = self._offset
        s = self._scale
        x0, y0, x1, y1 = ox + left * s, oy + top * s, ox + right * s, oy + bottom * s
        tol = 20  # Tolerancia amplia para agarrar bordes fácilmente

        on_l, on_r = abs(ex - x0) <= tol, abs(ex - x1) <= tol
        on_t, on_b = abs(ey - y0) <= tol, abs(ey - y1) <= tol

        if on_t and on_l: return "nw"
        if on_t and on_r: return "ne"
        if on_b and on_l: return "sw"
        if on_b and on_r: return "se"
        if on_t and x0 < ex < x1: return "n"
        if on_b and x0 < ex < x1: return "s"
        if on_l and y0 < ey < y1: return "w"
        if on_r and y0 < ey < y1: return "e"
        if x0 < ex < x1 and y0 < ey < y1: return "move"
        return "outside"

    def _on_mouse_motion(self, event):
        if self.src is None or self._drag is not None:
            return

        mode = self._hit_test(event.x, event.y)
        cursors = {
            "nw": "size_nw_se", "se": "size_nw_se",
            "ne": "size_ne_sw", "sw": "size_ne_sw",
            "n": "size_ns", "s": "size_ns",
            "w": "size_we", "e": "size_we",
            "move": "fleur",
            "outside": "arrow"
        }
        
        new_cursor = cursors.get(mode, "arrow")
        if getattr(self, "_current_cursor", "") != new_cursor:
            self.canvas.configure(cursor=new_cursor)
            self._current_cursor = new_cursor

    def _drag_start(self, event):
        if self.src is None: return
        self._drag = (event.x, event.y)
        self._drag_mode = self._hit_test(event.x, event.y)
        if self.free_box is None:
            self.free_box = list(self._box())

    def _drag_stop(self, event):
        self._drag = None
        self._drag_mode = None
        self._on_mouse_motion(event)

    def _drag_move(self, event):
        if self.src is None or self._drag is None or self._scale <= 0:
            return

        dx = (event.x - self._drag[0]) / self._scale
        dy = (event.y - self._drag[1]) / self._scale
        self._drag = (event.x, event.y)

        mode = self._drag_mode
        is_free = TARGETS.get(self.target_var.get()) == "free"

        # 1. Clic afuera = Mover toda la cámara (Paneo)
        if mode == "outside":
            self.cx -= dx
            self.cy -= dy
            self._schedule_redraw()
            return

        # 2. Clic adentro = Mover el recuadro
        if mode == "move":
            if is_free and self.free_box:
                l, t, r, b = self.free_box
                w, h = r - l, b - t
                nl = max(0, min(self.src.width - w, l + dx))
                nt = max(0, min(self.src.height - h, t + dy))
                self.free_box = [nl, nt, nl + w, nt + h]
            else:
                self.cx += dx
                self.cy += dy
            self._schedule_redraw()
            return

        # 3. Arrastrar esquinas/bordes (Redimensionar Libre)
        if is_free and self.free_box:
            l, t, r, b = self.free_box
            if "w" in mode: l = min(r - 32, max(0, l + dx))
            if "e" in mode: r = max(l + 32, min(self.src.width, r + dx))
            if "n" in mode: t = min(b - 32, max(0, t + dy))
            if "s" in mode: b = max(t + 32, min(self.src.height, b + dy))
            self.free_box = [l, t, r, b]
            self.cx = (l + r) / 2
            self.cy = (t + b) / 2
        else:
            # 4. Arrastrar esquinas/bordes (Proporción Fija, ej. 16:9)
            l, t, r, b = self._box()
            w, h = r - l, b - t
            
            delta_w = 0
            if "e" in mode: delta_w = dx
            elif "w" in mode: delta_w = -dx
            elif "s" in mode: delta_w = dy * (w / h)
            elif "n" in mode: delta_w = -dy * (w / h)

            new_w = max(32.0, w + delta_w)
            
            target_ratio = self._aspect()
            base_w = min(self.src.width, self.src.height * target_ratio)
            self.zoom = min(6.0, max(1.0, base_w / new_w))
            
            # Desplazar el centro para estirar desde el borde opuesto
            if "e" in mode: self.cx += dx / 2
            if "w" in mode: self.cx += dx / 2
            if "s" in mode: self.cy += dy / 2
            if "n" in mode: self.cy += dy / 2
            
            self.sl_zoom.set(self.zoom)
            self.lbl_zoom.configure(text=f"Zoom {self.zoom:.2f}×")

        self._schedule_redraw()
        
    def _drag_stop(self, event):
        self._drag = None
        self._drag_mode = None
        self._on_mouse_motion(event)
    # ------------------------------------------------------------- vista previa

    def _schedule_redraw(self):
        if self._redraw_job is None:
            self._redraw_job = self.after(5, self._redraw)

    def _redraw(self):
            self._redraw_job = None

            if self.src is None or self.proxy is None or self._dim is None:
                return

            left, top, right, bottom = self._box()
            self.cx = (left + right) / 2
            self.cy = (top + bottom) / 2

            scale = self._scale
            pb = (
                int(round(left * scale)),
                int(round(top * scale)),
                int(round(right * scale)),
                int(round(bottom * scale)),
            )

            pb = (
                max(0, pb[0]),
                max(0, pb[1]),
                min(self.proxy.width, pb[2]),
                min(self.proxy.height, pb[3]),
            )

            frame = self._dim.copy()
            if pb[2] > pb[0] and pb[3] > pb[1]:
                crop = self.proxy.crop(pb)
                crop = apply_adjustments(crop, self.adj)
                frame.paste(crop, pb[:2])

            self._photo = ImageTk.PhotoImage(frame)
            ox, oy = self._offset

            self.canvas.delete("all")
            self.canvas.create_image(ox, oy, image=self._photo, anchor="nw")

            # PRIMERO calculamos x0 y x1
            x0, y0 = ox + pb[0], oy + pb[1]
            x1, y1 = ox + pb[2], oy + pb[3]

            self.canvas.create_rectangle(
                x0, y0, x1, y1, outline="#C084FC", width=2
            )

            # DESPUÉS dibujamos los nodos y las líneas usando esos cálculos
            xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
            for hx, hy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1), (xm, y0), (xm, y1), (x0, ym), (x1, ym)):
                self.canvas.create_rectangle(
                    hx - 4, hy - 4, hx + 4, hy + 4, fill="#FFFFFF", outline="#9333EA", width=2
                )

            for i in (1, 2):
                self.canvas.create_line(
                    x0 + (x1 - x0) * i / 3, y0,
                    x0 + (x1 - x0) * i / 3, y1,
                    fill="#C084FC", dash=(2, 4),
                )
                self.canvas.create_line(
                    x0, y0 + (y1 - y0) * i / 3,
                    x1, y0 + (y1 - y0) * i / 3,
                    fill="#C084FC", dash=(2, 4),
                )

            crop_w = right - left
            crop_h = bottom - top
            target = self._out_size() or (round(crop_w), round(crop_h))
            factor = target[0] / max(1, crop_w)

            note = f" · ampliación ×{factor:.2f}" if factor > 1.05 else ""
            warn = " · ⚠ ampliación elevada" if factor > 1.8 else ""

            self.lbl_out.configure(
                text=f"Salida {target[0]}×{target[1]} px · "
                    f"recorte de origen {round(crop_w)}×{round(crop_h)}"
                    f"{note}{warn}"
            )
            self._redraw_job = None

            if self.src is None or self.proxy is None or self._dim is None:
                return

            left, top, right, bottom = self._box()
            self.cx = (left + right) / 2
            self.cy = (top + bottom) / 2

            scale = self._scale
            pb = (
                int(round(left * scale)),
                int(round(top * scale)),
                int(round(right * scale)),
                int(round(bottom * scale)),
            )

            pb = (
                max(0, pb[0]),
                max(0, pb[1]),
                min(self.proxy.width, pb[2]),
                min(self.proxy.height, pb[3]),
            )

            frame = self._dim.copy()
            if pb[2] > pb[0] and pb[3] > pb[1]:
                crop = self.proxy.crop(pb)
                crop = apply_adjustments(crop, self.adj)
                frame.paste(crop, pb[:2])

            self._photo = ImageTk.PhotoImage(frame)
            ox, oy = self._offset

            self.canvas.delete("all")
            # Dibujar nodos (handles) en esquinas y centros para redimensionar con el mouse
            xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
            for hx, hy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1), (xm, y0), (xm, y1), (x0, ym), (x1, ym)):
                self.canvas.create_rectangle(
                    hx - 4, hy - 4, hx + 4, hy + 4, fill="#FFFFFF", outline="#9333EA", width=2
                )

            self.canvas.create_image(ox, oy, image=self._photo, anchor="nw")

            x0, y0 = ox + pb[0], oy + pb[1]
            x1, y1 = ox + pb[2], oy + pb[3]

            self.canvas.create_rectangle(
                x0, y0, x1, y1, outline="#C084FC", width=2
            )

            for i in (1, 2):
                self.canvas.create_line(
                    x0 + (x1 - x0) * i / 3, y0,
                    x0 + (x1 - x0) * i / 3, y1,
                    fill="#C084FC", dash=(2, 4),
                )
                self.canvas.create_line(
                    x0, y0 + (y1 - y0) * i / 3,
                    x1, y0 + (y1 - y0) * i / 3,
                    fill="#C084FC", dash=(2, 4),
                )

            crop_w = right - left
            crop_h = bottom - top
            target = self._out_size() or (round(crop_w), round(crop_h))
            factor = target[0] / max(1, crop_w)

            note = f" · ampliación ×{factor:.2f}" if factor > 1.05 else ""
            warn = " · ⚠ ampliación elevada" if factor > 1.8 else ""

            self.lbl_out.configure(
                text=f"Salida {target[0]}×{target[1]} px · "
                    f"recorte de origen {round(crop_w)}×{round(crop_h)}"
                    f"{note}{warn}"
            )

    # ------------------------------------------------------------- render/export

    def _render(self):
        if self.src is None:
            raise RuntimeError("No hay ninguna imagen cargada.")

        return _render_snapshot(
            self.src,
            self._box(),
            self._out_size(),
            dict(self.adj),
        )

    def exportar(self):
        if self.src is None or self._exporting:
            return

        fmt = self.fmt_var.get()
        ext = {"PNG": ".png", "JPG": ".jpg", "WebP": ".webp"}[fmt]

        os.makedirs(self.output_dir, exist_ok=True)
        stem = Path(self.path or "wallpaper").stem

        out = filedialog.asksaveasfilename(
            initialdir=self.output_dir,
            initialfile=f"{stem}_wall{ext}",
            defaultextension=ext,
            filetypes=[(fmt, f"*{ext}")],
        )

        if out:
            self._start_export(out, then_set=False)

    def poner_fondo(self):
        if self.src is None or self._exporting:
            return

        os.makedirs(self.output_dir, exist_ok=True)

        out = os.path.join(self.output_dir, "_fondo_actual.png")
        self._start_export(out, then_set=True)

    def _start_export(self, out, then_set):
        if self._exporting:
            return

        self._exporting = True
        self.btn_export.configure(state="disabled", text="Exportando…")
        self.on_status(" • Renderizando desde la imagen original…")

        # Capturar los parámetros en el hilo principal para no consultar
        # controles Tkinter desde el hilo de exportación.
        src_copy = self.src.copy()
        box = self._box()
        target = self._out_size()
        adjustments = dict(self.adj)
        quality = int(self.sl_q.get())

        threading.Thread(
            target=self._export_worker,
            args=(out, quality, then_set, src_copy, box, target, adjustments),
            daemon=True,
        ).start()

    def _export_worker(
        self, out, quality, then_set, src, box, target, adjustments
    ):
        try:
            img = _render_snapshot(src, box, target, adjustments)
            ext = Path(out).suffix.lower()

            if ext in (".jpg", ".jpeg"):
                img.save(
                    out,
                    "JPEG",
                    quality=quality,
                    subsampling=0,
                    optimize=True,
                )
            elif ext == ".webp":
                img.save(out, "WEBP", quality=quality, method=6)
            else:
                img.save(out, "PNG", compress_level=6)

            if then_set and sys.platform == "win32":
                import ctypes

                bg_path = os.path.abspath(
                    os.path.join(self.output_dir, "temp_bg.jpg")
                )
                img.convert("RGB").save(
                    bg_path,
                    "JPEG",
                    quality=100,
                    subsampling=0,
                )

                success = ctypes.windll.user32.SystemParametersInfoW(
                    20, 0, bg_path, 1 | 2
                )
                if not success:
                    raise ctypes.WinError()

            if then_set:
                message = f" • Fondo aplicado ({img.width}×{img.height})"
            else:
                message = (
                    f" • Exportado: {out} ({img.width}×{img.height})"
                )

        except Exception as exc:
            message = f" • Error al exportar/poner fondo: {exc}"

        self.after(0, self._export_done, message)

    def _export_done(self, message):
        self._exporting = False
        self.btn_export.configure(
            state="normal", text="Exportar wallpaper…"
        )
        self.on_status(message)

    # ------------------------------------------------------------- superresolución IA
    def _update_ai_help(self, *_):
            """Explica para qué sirve el modelo de IA seleccionado."""
            descriptions = {
                "realesrgan-x4plus": (
                    "FOTOGRAFÍAS Y ESCENAS REALISTAS\n\n"
                    "Recomendado para paisajes, fotografías y capturas "
                    "de películas o videojuegos realistas. "
                    "Es la mejor opción para empezar."
                ),
                "realesrgan-x4plus-anime": (
                    "ANIME E ILUSTRACIONES\n\n"
                    "Orientado a dibujos, anime y líneas definidas. "
                    "Puede dar mejores resultados que el modelo normal "
                    "en imágenes de estilo animado."
                ),
                "realesr-animevideov3": (
                    "FOTOGRAMAS DE ANIMACIÓN\n\n"
                    "Alternativa para anime y vídeo animado. "
                    "Prueba ambos modelos de anime y compara cuál "
                    "conserva mejor el estilo de la imagen."
                ),
            }

            model = self.ai_model_var.get()
            self.lbl_ai_help.configure(
                text=descriptions.get(model, "Selecciona un modelo de IA.")
            )


    def mejorar_ia(self):
            """Mejora la imagen original con Real-ESRGAN de forma portable y segura en memoria."""
            if self.src is None or self._ai_busy or self._exporting:
                return

            project_dir = Path(__file__).resolve().parent
            exe = project_dir / "tools" / "realesrgan-ncnn-vulkan.exe"
            ai_dir = project_dir / "wallpapers_ai"

            if not exe.is_file():
                self.on_status(f" • No se encuentra Real-ESRGAN: {exe}")
                return

            scale_str = getattr(self, "ai_scale_var", None)
            scale = int(scale_str.get()) if scale_str else 2
            
            out_w, out_h = self.src.width * scale, self.src.height * scale
            out_mp = (out_w * out_h) / 1_000_000

            # Protección dura contra desbordamiento de RAM/VRAM (>120 Megapíxeles)
            if out_mp > 120:
                self.on_status(
                    f" • Operación cancelada: la salida sería de {out_w}×{out_h} px ({out_mp:.0f} MP), "
                    "lo cual saturaría la RAM/VRAM. Usa una escala menor (×2)."
                )
                return

            try:
                ai_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                self.on_status(f" • No se pudo crear wallpapers_ai: {exc}")
                return

            stem = Path(self.path or "wallpaper").stem
            model = self.ai_model_var.get()

            out = filedialog.asksaveasfilename(
                title="Guardar imagen mejorada con IA",
                initialdir=str(ai_dir),
                initialfile=f"{stem}_AIx{scale}.png",
                defaultextension=".png",
                filetypes=[("Imagen PNG", "*.png")],
            )

            if not out:
                return

            input_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    prefix="ivideo_ai_", suffix=".png", delete=False
                ) as temp:
                    input_path = temp.name
                self.src.save(input_path, "PNG")
            except Exception as exc:
                if input_path and os.path.exists(input_path):
                    try:
                        os.remove(input_path)
                    except OSError:
                        pass
                self.on_status(f" • No se pudo preparar la imagen: {exc}")
                return

            self._ai_busy = True
            self.btn_ai.configure(state="disabled", text=f"Mejorando ×{scale}…")
            
            warn_vram = " (⚠ Alta resolución: alto consumo de VRAM)" if out_mp > 35 else ""
            self.on_status(
                f" • Procesando con {model} (×{scale} → {out_w}×{out_h} px){warn_vram}…"
            )

            threading.Thread(
                target=self._ai_worker,
                args=(str(exe), input_path, out, model, str(scale)),
                daemon=True,
            ).start()

    def _ai_worker(self, exe, input_path, out, model, scale_str):
            error = None

            try:
                # 1. Ejecutar SIEMPRE la IA en su factor nativo (x4) para evitar artifacts de tiling
                subprocess.run(
                    [
                        exe,
                        "-i", input_path,
                        "-o", out,
                        "-n", model,
                        "-s", "4",
                        "-t", "0",
                    ],
                    cwd=os.path.dirname(exe),
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )

                if not os.path.isfile(out):
                    raise RuntimeError("Real-ESRGAN terminó sin crear el archivo PNG.")

                # 2. Si el usuario pidió x2 o x3, hacemos downsampling de alta calidad (Lanczos)
                target_scale = int(scale_str)
                if target_scale < 4:
                    with Image.open(out) as img:
                        # El tamaño original de origen (antes del x4) es w/4, h/4
                        target_w = (img.width * target_scale) // 4
                        target_h = (img.height * target_scale) // 4
                        resized = img.resize((target_w, target_h), Image.Resampling.LANCZOS)
                        resized.save(out, "PNG")

            except subprocess.CalledProcessError as exc:
                details = (exc.stdout or "").strip()
                error = (
                    f"Real-ESRGAN falló (código {exc.returncode})."
                    + (f" Detalles: {details[-1800:]}" if details else "")
                )
            except Exception as exc:
                error = str(exc)
            finally:
                try:
                    os.remove(input_path)
                except OSError:
                    pass

            self.after(0, self._ai_done, out, error)

    def _ai_done(self, out, error):
        self._ai_busy = False
        self.btn_ai.configure(
            state="normal",
            text="Mejorar con IA ×4…",
        )

        if error:
            self.on_status(f" • Error de Real-ESRGAN: {error}")
            return

        self.on_status(
            f" • Imagen mejorada correctamente: {out}"
        )

        # Se carga el resultado para continuar editándolo.
        self.load_image(out)