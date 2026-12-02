import customtkinter as ctk
import tkinter as tk

import theme as T
from player_tab import PlayerTab
from wallpaper_editor import WallpaperEditor
from files_view import FilesView
from gif_exporter import GifExporter

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")


class VideoStudioApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("IVideo - Pro · Vídeo QC & Wallpapers")
        self.geometry("1320x840")
        self.minsize(1050, 700)
        self.configure(fg_color=T.BG)

        self._tab = "player"

        self._build_header()
        self._build_statusbar()

        self.container = ctk.CTkFrame(self, fg_color=T.BG, corner_radius=0)
        self.container.pack(fill="both", expand=True)

        # Componentes Modulares
        self.player_view = PlayerTab(self.container, self.set_status, self.enviar_a_editor, self.enviar_a_gif)
        self.editor = WallpaperEditor(self.container, on_status=self.set_status)
        self.files = FilesView(self.container, self.enviar_a_reproductor, self.enviar_a_editor)
        self.gif_view = GifExporter(self.container, on_status=self.set_status)

        self._bind_keys()
        self.switch_tab("player")
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_header(self):
        h = ctk.CTkFrame(self, height=56, fg_color=T.HEADER, corner_radius=0)
        h.pack(side="top", fill="x")
        ctk.CTkLabel(
            h, text="⚡ IVideo PRO", font=ctk.CTkFont(size=18, weight="bold"), text_color=T.TEXT
        ).pack(side="left", padx=24)
        nav = ctk.CTkFrame(h, fg_color="transparent")
        nav.pack(side="right", padx=18)
        self.tab_btns = {}
        for key, text in (
            ("player", "🎬 Reproductor"),
            ("editor", "🎨 Editor Wallpaper"),
            ("files", "📁 Archivos"),
            ("gifs", "🎞️ Crear GIF"),
        ):
            b = ctk.CTkButton(
                nav,
                text=text,
                width=150,
                height=34,
                fg_color=T.SOFT,
                hover_color=T.ACCENT_HOVER,
                command=lambda k=key: self.switch_tab(k),
            )
            b.pack(side="left", padx=4, pady=11)
            self.tab_btns[key] = b

    def _build_statusbar(self):
        bar = ctk.CTkFrame(self, height=30, fg_color="#160B24", corner_radius=0)
        bar.pack(side="bottom", fill="x")
        self.status = ctk.CTkLabel(bar, text=" Listo. Abre un vídeo local o pega una URL.", anchor="w", text_color="#C084FC")
        self.status.pack(side="left", fill="x", expand=True, padx=6)
        self.info_lbl = ctk.CTkLabel(bar, text="", anchor="e", text_color=T.MUTED)
        self.info_lbl.pack(side="right", padx=12)

    def switch_tab(self, name):
        self._tab = name
        for w in (self.player_view, self.editor, self.files, self.gif_view):
            w.pack_forget()
        {"player": self.player_view, "editor": self.editor, "files": self.files, "gifs": self.gif_view}[name].pack(
            fill="both", expand=True
        )

        for k, b in self.tab_btns.items():
            b.configure(fg_color=T.ACCENT if k == name else T.SOFT)

        if name == "player":
            self.player_view.engine.set_target_size(
                self.player_view.canvas.winfo_width(), self.player_view.canvas.winfo_height()
            )
        else:
            self.player_view.engine.pause()

        if name == "gifs":
            self.gif_view.on_show()
        else:
            self.gif_view.on_hide()

        if name == "files":
            self.files.refresh()

    def set_status(self, text):
        self.status.configure(text=text)

    def enviar_a_reproductor(self, video_path):
        self.switch_tab("player")
        self.player_view.abrir_video(video_path)

    def enviar_a_editor(self, out_path):
        self.editor.load_image(out_path)
        self.switch_tab("editor")

    def enviar_a_gif(self, path, mark_a, mark_b):
        self.gif_view.load_clip(path, mark_a, mark_b)
        self.switch_tab("gifs")

    def _bind_keys(self):
        def guard(fn):
            def handler(event):
                if self._tab != "player":
                    return
                if isinstance(self.focus_get(), (tk.Entry, tk.Text)):
                    return
                fn()
                return "break"

            return handler

        self.bind("<space>", guard(self.player_view.toggle_play))
        self.bind("<Left>", guard(lambda: self.player_view.engine.step(-1)))
        self.bind("<Right>", guard(lambda: self.player_view.engine.step(1)))
        self.bind("<Shift-Left>", guard(lambda: self.player_view._step_seconds(-1)))
        self.bind("<Shift-Right>", guard(lambda: self.player_view._step_seconds(1)))
        self.bind("<Home>", guard(lambda: self.player_view.engine.seek(0)))
        self.bind("<End>", guard(lambda: self.player_view.engine.seek(self.player_view.engine.total_frames - 1)))
        self.bind("s", guard(self.player_view.capturar))

    def _on_close(self):
        self.files.close()
        self.gif_view.close()
        self.player_view.close()
        self.destroy()


if __name__ == "__main__":
    VideoStudioApp().mainloop()