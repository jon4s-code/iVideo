import customtkinter as ctk

BG = "#0A0510"
HEADER = "#12081C"
PANEL = "#1D1128"
SOFT = "#2A1B3D"
SOFT_HOVER = "#3B2851"
ACCENT = "#7E22CE"
ACCENT_HOVER = "#9333EA"
TEXT = "#E9D5FF"
TEXT_DIM = "#D8B4FE"
MUTED = "#8B7FA0"
GREEN = "#059669"
GREEN_HOVER = "#047857"
RED = "#B91C1C"
VIEWER_BG = "#05020A"


def section(parent, text):
    ctk.CTkLabel(parent, text=text, font=ctk.CTkFont(size=13, weight="bold"),
                 text_color=TEXT_DIM, anchor="w").pack(fill="x", padx=18, pady=(18, 4))


def fmt_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}" if h else f"{m:02d}:{s:05.2f}"