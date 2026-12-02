"""Gestor de archivos: vídeos descargados, clips HD, GIFs y wallpapers con miniaturas en segundo plano."""
from __future__ import annotations

import os
import queue
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import cv2
import customtkinter as ctk
from PIL import Image

import theme as T

VIDEO_EXT = (".mp4", ".mkv", ".avi", ".mov", ".webm")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
THUMB = (128, 72)


def open_folder(path):
    os.makedirs(path, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(os.path.abspath(path))  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def _make_thumb(path):
    try:
        if path.lower().endswith(VIDEO_EXT):
            cap = cv2.VideoCapture(path)
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            if n > 10:
                cap.set(cv2.CAP_PROP_POS_FRAMES, n // 10)
            ok, fr = cap.read()
            cap.release()
            if not ok:
                return None
            img = Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
        else:
            img = Image.open(path)
            if getattr(img, "is_animated", False):
                img.seek(0)
            img.draft("RGB", (THUMB[0] * 2, THUMB[1] * 2))
            img = img.convert("RGB")
        img.thumbnail(THUMB)
        return img
    except Exception:  # noqa: BLE001
        return None


class FilesView(ctk.CTkFrame):
    def __init__(self, master, open_video, open_image):
        super().__init__(master, fg_color=T.BG, corner_radius=0)
        self.open_video = open_video
        self.open_image = open_image

        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.dirs = (
            ("🎬 Vídeos descargados", os.path.join(base_dir, "downloads"), VIDEO_EXT, "video"),
            ("✂️ Clips HD recortados", os.path.join(base_dir, "videos"), VIDEO_EXT, "video"),
            ("🎞️ GIFs creados", os.path.join(base_dir, "gifs"), (".gif",), "gif"),
            ("🖼 Wallpapers", os.path.join(base_dir, "wallpapers"), IMAGE_EXT, "image"),
            ("✨ Wallpapers IA", os.path.join(base_dir, "wallpapers_ai"), IMAGE_EXT, "image"),
        )
        self.pool = ThreadPoolExecutor(max_workers=2)
        self._refs = []
        self._q = queue.Queue()
        self._closed = False
        self.after(60, self._poll)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=24, pady=(18, 6))
        ctk.CTkLabel(
            top, text="📁 Archivos", font=ctk.CTkFont(size=20, weight="bold"), text_color=T.TEXT_DIM
        ).pack(side="left")
        ctk.CTkButton(
            top, text="↻ Actualizar", width=110, fg_color=T.SOFT, hover_color=T.SOFT_HOVER, command=self.refresh
        ).pack(side="right")

        self.body = ctk.CTkScrollableFrame(self, fg_color=T.BG)
        self.body.pack(fill="both", expand=True, padx=14, pady=(0, 14))

    def refresh(self):
        for w in self.body.winfo_children():
            w.destroy()
        self._refs.clear()
        for title, folder, exts, kind in self.dirs:
            head = ctk.CTkFrame(self.body, fg_color="transparent")
            head.pack(fill="x", pady=(14, 4), padx=6)
            ctk.CTkLabel(
                head, text=title, font=ctk.CTkFont(size=14, weight="bold"), text_color=T.TEXT_DIM
            ).pack(side="left")
            ctk.CTkButton(
                head,
                text="Abrir carpeta",
                width=110,
                fg_color=T.SOFT,
                hover_color=T.SOFT_HOVER,
                command=lambda f=folder: open_folder(f),
            ).pack(side="right")

            files = []
            if os.path.isdir(folder):
                files = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(exts)]
                files.sort(key=os.path.getmtime, reverse=True)
            if not files:
                ctk.CTkLabel(self.body, text="  (vacío)", text_color=T.MUTED, anchor="w").pack(fill="x", padx=10)
            for p in files:
                self._row(p, kind)

    def _row(self, path, kind):
        row = ctk.CTkFrame(self.body, fg_color=T.PANEL, corner_radius=8)
        row.pack(fill="x", padx=6, pady=3)
        thumb = ctk.CTkLabel(row, text="…", width=THUMB[0], height=THUMB[1], text_color=T.MUTED)
        thumb.pack(side="left", padx=8, pady=8)

        size_mb = os.path.getsize(path) / 1_048_576
        info = ctk.CTkLabel(
            row, text=f"{os.path.basename(path)}\n{size_mb:.1f} MB", anchor="w", justify="left", text_color=T.TEXT
        )
        info.pack(side="left", fill="x", expand=True, padx=6)

        if kind == "video":
            ctk.CTkButton(
                row,
                text="Abrir en reproductor",
                width=150,
                fg_color=T.ACCENT,
                hover_color=T.ACCENT_HOVER,
                command=lambda p=path: self.open_video(p),
            ).pack(side="right", padx=10)
        elif kind == "image":
            ctk.CTkButton(
                row,
                text="Abrir en editor",
                width=150,
                fg_color=T.ACCENT,
                hover_color=T.ACCENT_HOVER,
                command=lambda p=path: self.open_image(p),
            ).pack(side="right", padx=10)

        ctk.CTkButton(
            row,
            text="Ver",
            width=60,
            fg_color=T.SOFT,
            hover_color=T.SOFT_HOVER,
            command=lambda p=path: open_folder(os.path.dirname(p)),
        ).pack(side="right", padx=(0, 6 if kind == "gif" else 0))

        fut = self.pool.submit(_make_thumb, path)

        def done(f, label=thumb):
            img = f.result()
            if img is None:
                return

            def apply():
                try:
                    ci = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
                    self._refs.append(ci)
                    label.configure(image=ci, text="")
                except Exception:  # noqa: BLE001
                    pass

            self._q.put(apply)

        fut.add_done_callback(done)

    def _poll(self):
        if self._closed:
            return
        try:
            while True:
                self._q.get_nowait()()
        except queue.Empty:
            pass
        self.after(60, self._poll)

    def close(self):
        self._closed = True
        self.pool.shutdown(wait=False, cancel_futures=True)