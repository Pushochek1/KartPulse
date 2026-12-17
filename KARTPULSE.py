#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KARTPULSE v1.0 — телеметрия прокатного картинга
================================================
Десктопное приложение: разбор протокола заезда (PDF/CSV), статистика,
график темпа, пометки кругов, дебриф с персональным планом, история сессий.

Запуск из исходников:   python KARTPULSE.py
Сборка exe (Windows):   двойной клик по build.bat
"""
import csv
import json
import math
import os
import re
import statistics
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from datetime import date

import customtkinter as ctk
import pdfplumber

# ---------------- Тема / бренд ----------------
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

BG = "#0A0A0B"
CARD = "#151517"
CARD2 = "#1C1C1F"
BORDER = "#26262A"
TEXT = "#F5F5F7"
MUTED = "#8E8E93"
CYAN = "#00E5FF"
GREEN = "#00FF9D"
RED = "#FF453A"
YELLOW = "#FFD60A"
ORANGE = "#FF9F0A"

APP_NAME = "KARTPULSE"
VERSION = "v1.0"
DEFAULT_TRACKS = ["Зеленокарт", "ЦАМК ДОСААФ", "ПандаПарк"]
NOTE_OPTIONS = ["—", "Прогрев", "Вылет", "Трафик", "Пит", "Техника"]

DATA_DIR = os.path.join(os.path.expanduser("~"), ".kartpulse")
DATA_FILE = os.path.join(DATA_DIR, "sessions.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")


def resource_path(name):
    """Путь к ресурсу: работает и из исходников, и внутри собранного exe."""
    if getattr(sys, "frozen", False):
        return os.path.join(sys._MEIPASS, name)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


# ---------------- Статистика ----------------
def quantile(sorted_vals, q):
    if not sorted_vals:
        return float("nan")
    pos = (len(sorted_vals) - 1) * q
    b = math.floor(pos)
    r = pos - b
    if b + 1 < len(sorted_vals):
        return sorted_vals[b] + (sorted_vals[b + 1] - sorted_vals[b]) * r
    return sorted_vals[b]


def classify_laps(laps, iqr_mult=1.5):
    """Адаптивная классификация: выброс = выше Q3 + IQR*mult или явная пометка."""
    times = [l["time"] for l in laps if math.isfinite(l["time"])]
    if not times:
        return {"clean": [], "excluded": [], "best": float("nan"), "threshold": float("nan")}
    s = sorted(times)
    q1, q3 = quantile(s, 0.25), quantile(s, 0.75)
    iqr = q3 - q1
    threshold = q3 + (iqr if iqr > 0 else 0.5) * iqr_mult
    clean, excluded = [], []
    for l in laps:
        explicit = l.get("note", "—") not in ("", "—")
        auto = l["time"] > threshold
        (excluded if (explicit or auto) else clean).append(l)
    clean_times = [l["time"] for l in clean]
    best = min(clean_times) if clean_times else min(times)
    return {"clean": clean, "excluded": excluded, "best": best, "threshold": threshold}


def compute_stats(laps, iqr_mult=1.5):
    c = classify_laps(laps, iqr_mult)
    clean_times = [l["time"] for l in c["clean"]]
    top3 = sorted(clean_times)[:3]
    potential = statistics.mean(top3) if top3 else float("nan")
    sd = statistics.stdev(clean_times) if len(clean_times) > 1 else 0.0
    med = statistics.median(clean_times) if clean_times else float("nan")
    ordered = sorted(c["clean"], key=lambda x: x["n"])
    fatigue = float("nan")
    if len(ordered) >= 6:
        h = len(ordered) // 2
        fatigue = statistics.mean([l["time"] for l in ordered[h:]]) - statistics.mean(
            [l["time"] for l in ordered[:h]]
        )
    first3 = sorted(laps, key=lambda x: x["n"])[:3]
    warmup = (statistics.mean([l["time"] for l in first3]) - c["best"]) if first3 and math.isfinite(c["best"]) else float("nan")
    score = 100.0
    score -= min(35, sd * 18)
    if laps:
        score -= min(25, (len(c["excluded"]) / len(laps)) * 40)
    if math.isfinite(fatigue):
        score -= min(15, max(0, fatigue) * 8)
    if math.isfinite(potential) and math.isfinite(c["best"]):
        score -= min(15, max(0, potential - c["best"]) * 10)
    score = max(5, min(100, round(score)))
    grade = "S" if score >= 90 else "A" if score >= 80 else "B" if score >= 65 else "C" if score >= 50 else "D"
    return {**c, "clean_times": clean_times, "top3": top3, "potential": potential,
            "sd": sd, "med": med, "fatigue": fatigue, "warmup": warmup,
            "score": score, "grade": grade}


def fmt(t):
    return "—" if t is None or not math.isfinite(t) else f"{t:.3f}"


# ---------------- Хранилище ----------------
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ---------------- Парсер PDF ----------------
def parse_pdf(file_path, pilot_name):
    """Возвращает (found_names, laps). found_names — кандидаты из файла."""
    laps_data = []
    found_names = []
    time_re = re.compile(r"^\d{1,2}\.\d{3}$")
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            words = page.extract_words(x_tolerance=2, y_tolerance=3)
            if not words:
                continue
            cutoff_y = float("inf")
            for w in words:
                if "daily" in w["text"].lower() or "best" in w["text"].lower():
                    cutoff_y = w["top"]
                    break
            for w in words:
                if re.match(r"^[A-Za-zА-Яа-яЁё\-]{3,}$", w["text"]):
                    if w["text"].lower() not in [n.lower() for n in found_names]:
                        found_names.append(w["text"])
            name_words = [w for w in words if pilot_name and pilot_name.lower() in w["text"].lower()]
            if not name_words:
                continue
            target_x = sum((w["x0"] + w["x1"]) / 2 for w in name_words) / len(name_words)
            lap_nums, times = [], []
            for w in words:
                if w["top"] >= cutoff_y:
                    continue
                if w["text"].isdigit():
                    v = int(w["text"])
                    if 1 <= v <= 100:
                        lap_nums.append(w)
                elif time_re.match(w["text"]):
                    times.append(w)
            col_times = [t for t in times if abs(((t["x0"] + t["x1"]) / 2) - target_x) < 40]
            for t in col_times:
                lap_time = float(t["text"])
                closest, md = None, float("inf")
                for l in lap_nums:
                    d = abs(l["top"] - t["top"])
                    if d < md:
                        md, closest = d, l["text"]
                if closest is not None and md < 25:
                    is_avg = any(
                        ("lap" in w["text"].lower() or "avg" in w["text"].lower())
                        and abs(w["top"] - t["top"]) < 15
                        for w in words
                    )
                    if not is_avg:
                        laps_data.append((int(closest), lap_time))
    uniq = {}
    for lap, t in laps_data:
        uniq.setdefault(lap, t)
    return found_names, sorted(uniq.items(), key=lambda x: x[0])


def parse_csv_text(text):
    laps = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in re.split(r"[;,\t]", line) if p.strip()]
        time_v, num_v = None, None
        for p in parts:
            m = re.search(r"(\d{1,2}\.\d{3})", p.replace(",", "."))
            if m:
                time_v = float(m.group(1))
            if re.match(r"^\d{1,3}$", p) and num_v is None:
                num_v = int(p)
        if time_v is None:
            m = re.search(r"(\d{1,2}\.\d{3})", line.replace(",", "."))
            if m:
                time_v = float(m.group(1))
        if time_v is not None and 5 < time_v < 300:
            laps.append({"n": num_v if num_v is not None else len(laps) + 1,
                         "time": time_v, "note": "—"})
    seen = {}
    for l in laps:
        seen.setdefault(l["n"], l)
    return sorted(seen.values(), key=lambda x: x["n"])


# ---------------- Приложение ----------------
class KartPulseApp:
    def __init__(self, root):
        self.root = root
        self.root.title(f"{APP_NAME} — телеметрия картинга {VERSION}")
        self.root.geometry("1360x900")
        self.root.minsize(1080, 700)
        self.root.configure(fg_color=BG)

        # Иконка окна (та же, что у exe)
        try:
            self._icon_img = tk.PhotoImage(file=resource_path("kartpulse.png"))
            self.root.iconphoto(True, self._icon_img)
        except Exception:
            self._icon_img = None

        self.sessions = load_json(DATA_FILE, [])
        self.settings = load_json(SETTINGS_FILE, {"tracks": DEFAULT_TRACKS, "pilot": "", "iqr": 1.5})
        if not isinstance(self.settings.get("tracks"), list) or not self.settings["tracks"]:
            self.settings["tracks"] = list(DEFAULT_TRACKS)
        self.current_id = None
        self.quiz_vars = {}
        self._tip = None

        self._build_ui()
        self._refresh_history_list()
        self._show_empty()

        # Служебный режим для автоматической проверки сборки
        if os.environ.get("KARTPULSE_SMOKE"):
            self.root.after(1500, self.root.destroy)

    # ---------- UI ----------
    def _build_ui(self):
        # --- Сайдбар ---
        self.sidebar = ctk.CTkFrame(self.root, width=300, corner_radius=0, fg_color=CARD)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)

        # Логотип
        logo_row = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        logo_row.pack(pady=(22, 2), padx=20)
        try:
            from PIL import Image as PILImage
            self._logo_img = ctk.CTkImage(PILImage.open(resource_path("kartpulse.png")), size=(44, 44))
            ctk.CTkLabel(logo_row, image=self._logo_img, text="").pack(side="left", padx=(0, 12))
        except Exception:
            mark = tk.Canvas(logo_row, width=44, height=44, bg=CARD, highlightthickness=0)
            mark.pack(side="left", padx=(0, 12))
            mark.create_rectangle(2, 2, 42, 42, outline=BORDER, fill=BG)
            mark.create_line(9, 22, 15, 22, 20, 13, 25, 31, 30, 22, 35, 22, fill=CYAN, width=2)
        logo_txt = ctk.CTkFrame(logo_row, fg_color="transparent")
        logo_txt.pack(side="left")
        ctk.CTkLabel(logo_txt, text="KARTPULSE", font=("Segoe UI", 16, "bold"), text_color=TEXT).pack(anchor="w")
        ctk.CTkLabel(logo_txt, text=f"TELEMETRY ENGINE · {VERSION.upper()}",
                     font=("Segoe UI", 8, "bold"), text_color=MUTED).pack(anchor="w")

        # Главные действия — сразу, крупно
        ctk.CTkButton(self.sidebar, text="⬆  ЗАГРУЗИТЬ PDF ПРОТОКОЛА", height=52, fg_color=CYAN, text_color="black",
                      hover_color="#33EBFF", font=ctk.CTkFont(size=14, weight="bold"),
                      command=self.load_pdf).pack(fill="x", padx=20, pady=(18, 8))
        ctk.CTkButton(self.sidebar, text="Импорт CSV (круг;время)", height=42, fg_color="transparent",
                      border_color=BORDER, text_color=TEXT, command=self.load_csv).pack(fill="x", padx=20, pady=(0, 12))

        # Детали заезда — свёрнуты по умолчанию
        self.details_open = False
        self.details_btn = ctk.CTkButton(self.sidebar, text="▸  Детали заезда и настройки", height=40,
                                         fg_color=CARD2, text_color=MUTED, anchor="w",
                                         font=ctk.CTkFont(size=12), command=self._toggle_details)
        self.details_btn.pack(fill="x", padx=20, pady=(0, 4))
        self.details_frame = ctk.CTkFrame(self.sidebar, fg_color="transparent")

        self._side_label("ПИЛОТ (ИМЯ В PDF)", self.details_frame)
        self.name_entry = ctk.CTkEntry(self.details_frame, height=38, fg_color=BG, border_color=BORDER)
        self.name_entry.pack(fill="x", padx=20, pady=(4, 12))
        if self.settings.get("pilot"):
            self.name_entry.insert(0, self.settings["pilot"])

        self._side_label("ТРАССА", self.details_frame)
        self.track_combo = ctk.CTkComboBox(self.details_frame, values=self.settings["tracks"], height=38,
                                           fg_color=BG, border_color=BORDER, button_color=BORDER)
        self.track_combo.pack(fill="x", padx=20, pady=(4, 12))

        self._side_label("ДАТА / КАРТ", self.details_frame)
        row = ctk.CTkFrame(self.details_frame, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(4, 12))
        self.date_entry = ctk.CTkEntry(row, height=36, fg_color=BG, border_color=BORDER)
        self.date_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.date_entry.insert(0, date.today().isoformat())
        self.kart_entry = ctk.CTkEntry(row, width=80, height=36, fg_color=BG, border_color=BORDER, placeholder_text="№")
        self.kart_entry.pack(side="right")

        self._side_label("УСЛОВИЯ", self.details_frame)
        self.weather_combo = ctk.CTkComboBox(self.details_frame, values=["Не указано", "Сухо", "Влажно", "Дождь", "Холодно", "Жарко"],
                                             height=36, fg_color=BG, border_color=BORDER, button_color=BORDER)
        self.weather_combo.pack(fill="x", padx=20, pady=(4, 16))
        self.weather_combo.set("Не указано")

        self._side_label("ЧУВСТВИТЕЛЬНОСТЬ К МЕДЛЕННЫМ КРУГАМ", self.details_frame)
        self.iqr_var = tk.StringVar(value=str(self.settings.get("iqr", 1.5)))
        self.iqr_entry = ctk.CTkEntry(self.details_frame, height=36, fg_color=BG, border_color=BORDER,
                                      textvariable=self.iqr_var)
        self.iqr_entry.pack(fill="x", padx=20, pady=(4, 6))
        self.iqr_var.trace_add("write", self._on_iqr_change)
        ctk.CTkLabel(self.details_frame, text="Меньше — в зачёт идут почти все круги.\nБольше — только самые ровные.",
                     font=ctk.CTkFont(size=10), text_color=MUTED, justify="left").pack(anchor="w", padx=20)

        # История
        self._side_label("ИСТОРИЯ СЕССИЙ")
        self.hist_frame = ctk.CTkScrollableFrame(self.sidebar, fg_color="transparent", height=180)
        self.hist_frame.pack(fill="x", padx=20, pady=(4, 12))

        self.status_label = ctk.CTkLabel(self.sidebar, text="Загрузите PDF протокола или CSV",
                                         font=ctk.CTkFont(size=11), text_color=MUTED)
        self.status_label.pack(side="bottom", pady=16, padx=20)

        # --- Основная область ---
        self.main = ctk.CTkFrame(self.root, fg_color="transparent")
        self.main.pack(side="right", fill="both", expand=True, padx=18, pady=18)

        self.header = ctk.CTkFrame(self.main, fg_color="transparent")
        self.header.pack(fill="x", pady=(0, 12))
        self.title_label = ctk.CTkLabel(self.header, text="Нет сессии",
                                        font=ctk.CTkFont(size=20, weight="bold"), text_color=TEXT)
        self.title_label.pack(side="left")
        ctk.CTkButton(self.header, text="Экспорт CSV", width=110, height=36, fg_color="transparent",
                      border_color=BORDER, text_color=TEXT, command=self.export_csv).pack(side="right", padx=(8, 0))
        ctk.CTkButton(self.header, text="Экспорт JSON", width=110, height=36, fg_color="transparent",
                      border_color=BORDER, text_color=TEXT, command=self.export_json).pack(side="right")

        # KPI
        self.kpi_frame = ctk.CTkFrame(self.main, fg_color="transparent")
        self.kpi_frame.pack(fill="x", pady=(0, 14))
        self.kpi_best = self._kpi_card("ЛУЧШИЙ КРУГ", GREEN)
        self.kpi_pot = self._kpi_card("ПОТЕНЦИАЛ · ТОП-3", CYAN)
        self.kpi_sd = self._kpi_card("СТАБИЛЬНОСТЬ σ", YELLOW)
        self.kpi_laps = self._kpi_card("ЧИСТЫХ КРУГОВ", TEXT)
        self.kpi_grade = self._kpi_card("PACE RATING", ORANGE)

        # Вкладки
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", background=CARD, foreground=MUTED, padding=[18, 9], font=("Segoe UI", 11, "bold"))
        style.map("TNotebook.Tab", background=[("selected", CARD2)], foreground=[("selected", CYAN)])
        style.configure("Treeview", background=CARD, foreground=TEXT, fieldbackground=CARD, borderwidth=0,
                        font=("Consolas", 11), rowheight=32)
        style.configure("Treeview.Heading", background=CARD2, foreground=CYAN, font=("Segoe UI", 10, "bold"))
        style.map("Treeview", background=[("selected", "#0E3A44")])

        self.notebook = ttk.Notebook(self.main)
        self.notebook.pack(fill="both", expand=True)

        self.tab_overview = ctk.CTkFrame(self.notebook, fg_color=CARD, corner_radius=10)
        self.tab_laps = ctk.CTkFrame(self.notebook, fg_color=CARD, corner_radius=10)
        self.tab_debrief = ctk.CTkFrame(self.notebook, fg_color=CARD, corner_radius=10)
        self.tab_history = ctk.CTkFrame(self.notebook, fg_color=CARD, corner_radius=10)
        self.notebook.add(self.tab_overview, text=" 📈 Обзор ")
        self.notebook.add(self.tab_laps, text=" 📋 Все круги ")
        self.notebook.add(self.tab_debrief, text=" 🧠 Дебрифа ")
        self.notebook.add(self.tab_history, text=" 🏆 История ")

        self._build_overview_tab()
        self._build_laps_tab()
        self._build_debrief_tab()
        self._build_history_tab()

    def _side_label(self, text, parent=None):
        ctk.CTkLabel(parent or self.sidebar, text=text, font=ctk.CTkFont(size=10, weight="bold"),
                     text_color=MUTED).pack(anchor="w", padx=20, pady=(10, 0))

    def _toggle_details(self):
        self.details_open = not self.details_open
        if self.details_open:
            self.details_frame.pack(fill="x", pady=(0, 8), after=self.details_btn)
            self.details_btn.configure(text="▾  Детали заезда и настройки", text_color=TEXT)
        else:
            self.details_frame.pack_forget()
            self.details_btn.configure(text="▸  Детали заезда и настройки", text_color=MUTED)

    def _kpi_card(self, title, color):
        card = ctk.CTkFrame(self.kpi_frame, fg_color=CARD, corner_radius=10, border_color=BORDER, border_width=1)
        card.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkLabel(card, text=title, font=ctk.CTkFont(size=9, weight="bold"), text_color=MUTED).pack(pady=(12, 0))
        lbl = ctk.CTkLabel(card, text="—", font=ctk.CTkFont(family="Consolas", size=24, weight="bold"), text_color=color)
        lbl.pack(pady=(2, 12))
        return lbl

    def _build_overview_tab(self):
        self.diag_label = ctk.CTkLabel(self.tab_overview, text="Диагностика заезда",
                                       font=ctk.CTkFont(size=14, weight="bold"), text_color=CYAN)
        self.diag_label.pack(anchor="w", padx=16, pady=(14, 6))
        self.diag_text = tk.Text(self.tab_overview, bg=BG, fg=TEXT, font=("Segoe UI", 11), relief="flat",
                                 wrap="word", padx=12, pady=10, height=7)
        self.diag_text.pack(fill="x", padx=16, pady=(0, 10))
        self.diag_text.config(state="disabled")
        self.graph_holder = ctk.CTkFrame(self.tab_overview, fg_color="transparent")
        self.graph_holder.pack(fill="both", expand=True, padx=16, pady=(0, 14))

    def _build_laps_tab(self):
        inner = ctk.CTkFrame(self.tab_laps, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=12, pady=12)
        sb = tk.Scrollbar(inner)
        sb.pack(side="right", fill="y")
        self.tree = ttk.Treeview(inner, columns=("lap", "time", "delta", "status", "note"),
                                 show="headings", yscrollcommand=sb.set)
        for col, txt, w in [("lap", "КРУГ", 70), ("time", "ВРЕМЯ", 130), ("delta", "Δ К ЛУЧШЕМУ", 140),
                            ("status", "СТАТУС", 110), ("note", "ПОМЕТКА (двойной клик)", 220)]:
            self.tree.heading(col, text=txt)
            self.tree.column(col, width=w, anchor="center" if col != "note" else "w")
        self.tree.pack(fill="both", expand=True)
        sb.config(command=self.tree.yview)
        self.tree.bind("<Double-1>", self._on_note_edit)
        self.tree.tag_configure("best", background="#0B2E1F", foreground=GREEN)
        self.tree.tag_configure("excluded", foreground=MUTED)
        ctk.CTkLabel(inner, text="Двойной клик по строке — отметить причину медленного круга",
                     font=ctk.CTkFont(size=11), text_color=MUTED).pack(anchor="w", pady=(8, 0))

    def _build_debrief_tab(self):
        self.debrief_scroll = ctk.CTkScrollableFrame(self.tab_debrief, fg_color="transparent")
        self.debrief_scroll.pack(fill="both", expand=True, padx=16, pady=14)
        ctk.CTkLabel(self.debrief_scroll, text="ИНЖЕНЕРНЫЙ ДЕБРИФА", font=ctk.CTkFont(size=18, weight="bold"),
                     text_color=CYAN).pack(anchor="w", pady=(0, 8))
        self.facts_text = tk.Text(self.debrief_scroll, bg=BG, fg=TEXT, font=("Segoe UI", 11), relief="flat",
                                  wrap="word", padx=12, pady=10, height=8)
        self.facts_text.pack(fill="x", pady=(0, 12))
        self.facts_text.config(state="disabled")
        self.quiz_holder = ctk.CTkFrame(self.debrief_scroll, fg_color="transparent")
        self.quiz_holder.pack(fill="x")
        ctk.CTkButton(self.debrief_scroll, text="🎯 ПОЛУЧИТЬ ПЕРСОНАЛЬНЫЙ ПЛАН", height=44, fg_color=GREEN,
                      text_color="black", font=ctk.CTkFont(size=13, weight="bold"),
                      command=self._show_plan).pack(pady=14)
        self.plan_text = tk.Text(self.debrief_scroll, bg="#0B1F1A", fg=GREEN, font=("Segoe UI", 11), relief="flat",
                                 wrap="word", padx=14, pady=12, height=12)
        self.plan_text.pack(fill="x", pady=(0, 14))
        self.plan_text.config(state="disabled")

    def _build_history_tab(self):
        ctk.CTkLabel(self.tab_history, text="Личные рекорды по трассам",
                     font=ctk.CTkFont(size=14, weight="bold"), text_color=CYAN).pack(anchor="w", padx=16, pady=(14, 8))
        self.records_text = tk.Text(self.tab_history, bg=BG, fg=TEXT, font=("Consolas", 11), relief="flat",
                                    wrap="word", padx=12, pady=10, height=8)
        self.records_text.pack(fill="x", padx=16, pady=(0, 10))
        self.records_text.config(state="disabled")
        ctk.CTkLabel(self.tab_history, text="Все сессии (двойной клик — открыть)",
                     font=ctk.CTkFont(size=14, weight="bold"), text_color=CYAN).pack(anchor="w", padx=16, pady=(4, 8))
        self.hist_tree = ttk.Treeview(self.tab_history, columns=("date", "track", "best", "laps"),
                                      show="headings", height=10)
        for col, txt, w in [("date", "ДАТА", 120), ("track", "ТРАССА", 200), ("best", "ЛУЧШИЙ", 120), ("laps", "КРУГОВ", 90)]:
            self.hist_tree.heading(col, text=txt)
            self.hist_tree.column(col, width=w, anchor="center")
        self.hist_tree.pack(fill="x", padx=16, pady=(0, 10))
        self.hist_tree.bind("<Double-1>", self._on_hist_load)
        btns = ctk.CTkFrame(self.tab_history, fg_color="transparent")
        btns.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkButton(btns, text="Открыть выбранную", height=38, fg_color=CARD2, border_color=BORDER,
                      text_color=TEXT, command=self._on_hist_load).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btns, text="Удалить выбранную", height=38, fg_color="transparent", border_color=BORDER,
                      text_color=RED, command=self._delete_selected_session).pack(side="left")

    # ---------- Состояние ----------
    def _iqr(self):
        try:
            v = float(self.iqr_var.get().replace(",", "."))
            return v if 1 <= v <= 4 else 1.5
        except Exception:
            return 1.5

    def _on_iqr_change(self, *_):
        try:
            v = float(self.iqr_var.get().replace(",", "."))
        except ValueError:
            return
        if 1 <= v <= 4 and v != self.settings.get("iqr"):
            self.settings["iqr"] = v
            save_json(SETTINGS_FILE, self.settings)
            if self.current_id:
                self._render_all()

    def current_session(self):
        return next((s for s in self.sessions if s["id"] == self.current_id), None)

    def _collect_meta(self):
        return {
            "pilot": self.name_entry.get().strip(),
            "track": self.track_combo.get().strip(),
            "date": self.date_entry.get().strip() or date.today().isoformat(),
            "kart": self.kart_entry.get().strip(),
            "weather": self.weather_combo.get(),
        }

    def _create_session(self, laps):
        import time as _t
        meta = self._collect_meta()
        s = {"id": f"{int(_t.time()*1000)}", "createdAt": int(_t.time()),
             "pilot": meta["pilot"], "track": meta["track"], "date": meta["date"],
             "kart": meta["kart"], "weather": meta["weather"],
             "laps": sorted([{"n": int(l["n"]), "time": float(l["time"]), "note": l.get("note", "—")} for l in laps],
                            key=lambda x: x["n"])}
        self.sessions.append(s)
        self.current_id = s["id"]
        self.settings["pilot"] = meta["pilot"]
        if meta["track"] and meta["track"] not in self.settings["tracks"]:
            self.settings["tracks"].append(meta["track"])
            self.track_combo.configure(values=self.settings["tracks"])
        save_json(DATA_FILE, self.sessions)
        save_json(SETTINGS_FILE, self.settings)
        self._refresh_history_list()
        self._render_all()
        return s

    # ---------- Импорт ----------
    def load_pdf(self):
        path = filedialog.askopenfilename(filetypes=[("PDF", "*.pdf")])
        if not path:
            return
        name = self.name_entry.get().strip()
        self.status_label.configure(text="Анализ PDF…", text_color=CYAN)
        self.root.update()
        try:
            found, laps = parse_pdf(path, name)
        except Exception as e:
            self.status_label.configure(text="Ошибка PDF", text_color=RED)
            messagebox.showerror("Ошибка", f"Не удалось прочитать PDF:\n{e}")
            return
        if laps:
            self._create_session([{"n": n, "time": t, "note": "—"} for n, t in laps])
            self.status_label.configure(text=f"✅ PDF: {len(laps)} кругов", text_color=GREEN)
            self.notebook.select(0)
        else:
            self.status_label.configure(text="❌ Пилот не найден", text_color=RED)
            if not self.details_open:
                self._toggle_details()
            hint = "\n".join(found[:12]) if found else "(имена не распознаны)"
            messagebox.showwarning("Пилот не найден",
                                   f"Имя «{name}» не найдено в файле.\nПроверьте написание в разделе «Детали заезда».\n\nНайденные слова:\n{hint}")

    def load_csv(self):
        path = filedialog.askopenfilename(filetypes=[("CSV", "*.csv"), ("Текст", "*.txt")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8-sig") as f:
                laps = parse_csv_text(f.read())
        except Exception as e:
            messagebox.showerror("CSV", f"Не удалось прочитать файл:\n{e}")
            return
        if not laps:
            messagebox.showerror("CSV", "Не найдено времён. Формат: круг;время (например 1;32.450).")
            return
        self._create_session(laps)
        self.status_label.configure(text=f"✅ CSV: {len(laps)} кругов", text_color=GREEN)

    # ---------- Рендер ----------
    def _show_empty(self):
        self.title_label.configure(text="Нет сессии")
        for lbl in (self.kpi_best, self.kpi_pot, self.kpi_sd, self.kpi_laps, self.kpi_grade):
            lbl.configure(text="—")
        self.diag_text.config(state="normal")
        self.diag_text.delete("1.0", "end")
        self.diag_text.insert("end", "1. Загрузите PDF протокола заезда (или CSV с временами)\n"
                                     "2. Посмотрите разбор и отметьте медленные круги\n"
                                     "3. Получите план на следующий заезд во вкладке «Дебрифа»")
        self.diag_text.config(state="disabled")
        for w in self.graph_holder.winfo_children():
            w.destroy()
        for item in self.tree.get_children():
            self.tree.delete(item)

    def _render_all(self):
        s = self.current_session()
        if not s:
            self._show_empty()
            self._refresh_history_list()
            return
        st = compute_stats(s["laps"], self._iqr())
        self.title_label.configure(text=f"{s['track']} — {s['pilot'] or 'Пилот'}")
        self.kpi_best.configure(text=fmt(st["best"]))
        self.kpi_pot.configure(text=fmt(st["potential"]))
        self.kpi_sd.configure(text="± " + fmt(st["sd"]))
        self.kpi_laps.configure(text=f"{len(st['clean'])}/{len(s['laps'])}")
        self.kpi_grade.configure(text=f"{st['grade']} · {st['score']}")
        self._render_diag(s, st)
        self._render_graph(s, st)
        self._render_table(s, st)
        self._render_debrief(s, st)
        self._render_history_tab()

    def _render_diag(self, s, st):
        lines = []
        lines.append(f"Лучший круг: {fmt(st['best'])}  ·  Потенциал (Топ-3): {fmt(st['potential'])}  ·  Медиана: {fmt(st['med'])}")
        if math.isfinite(st["fatigue"]):
            tag = "Проблема" if st["fatigue"] > 0.6 else "Внимание" if st["fatigue"] > 0.25 else "Норма"
            lines.append(f"Усталость (2-я − 1-я половина): {st['fatigue']:+.3f} с  [{tag}]")
        if math.isfinite(st["warmup"]):
            lines.append(f"Прогрев (первые 3 круга − лучший): +{st['warmup']:.3f} с")
        lines.append(f"Исключено кругов: {len(st['excluded'])} (порог {fmt(st['threshold'])})")
        lines.append(f"Pace Rating: {st['grade']} ({st['score']}/100)")
        self.diag_text.config(state="normal")
        self.diag_text.delete("1.0", "end")
        self.diag_text.insert("end", "\n".join(lines))
        self.diag_text.config(state="disabled")

    # ---------- График (нативный Canvas) ----------
    def _render_graph(self, s, st):
        for w in self.graph_holder.winfo_children():
            w.destroy()
        laps = sorted(s["laps"], key=lambda x: x["n"])
        if not laps:
            return
        canvas = tk.Canvas(self.graph_holder, bg=BG, highlightthickness=0, height=320)
        canvas.pack(fill="both", expand=True)
        canvas.bind("<Configure>", lambda e, c=canvas, ss=s, tt=st: self._draw_graph(c, ss, tt))
        canvas.after(60, lambda c=canvas, ss=s, tt=st: self._draw_graph(c, ss, tt))

    def _draw_graph(self, canvas, s, st):
        try:
            canvas.delete("all")
        except Exception:
            return
        W = max(canvas.winfo_width(), 400)
        H = max(canvas.winfo_height(), 240)
        P = {"l": 56, "r": 20, "t": 16, "b": 30}
        laps = sorted(s["laps"], key=lambda x: x["n"])
        times = [l["time"] for l in laps]
        # Масштаб оси — по чистым кругам, чтобы детально видеть сам темп.
        # Выбросы (инциденты) за масштабом рисуются треугольниками у края.
        base_times = [l["time"] for l in st["clean"]] or times
        ymin, ymax = min(base_times), max(base_times)
        pad = max(0.35, (ymax - ymin) * 0.25)
        ymin -= pad
        ymax += pad
        xmin, xmax = laps[0]["n"], laps[-1]["n"]

        def X(n):
            return P["l"] + (0.5 if xmax == xmin else (n - xmin) / (xmax - xmin)) * (W - P["l"] - P["r"])

        def Yraw(t):
            return P["t"] + (1 - (t - ymin) / (ymax - ymin)) * (H - P["t"] - P["b"])

        top, bot = P["t"] + 14, H - P["b"] - 14

        def Y(t):
            return max(top, min(bot, Yraw(t)))

        def out_of_range(t):
            return t > ymax or t < ymin

        tick_fmt = "{:.2f}" if (ymax - ymin) < 3 else "{:.1f}"
        # Сетка — мягкая, ненавязчивая
        for i in range(5):
            t = ymin + (ymax - ymin) * i / 4
            y = Yraw(t)
            canvas.create_line(P["l"], y, W - P["r"], y, fill="#22252A", dash=(2, 5))
            canvas.create_text(P["l"] - 8, y, text=tick_fmt.format(t), fill="#6E7580", anchor="e", font=("Consolas", 9))

        # Линия темпа — прямые сегменты строго по фактическим временам
        pts = []
        for l in laps:
            pts += [X(l["n"]), Y(l["time"])]
        if len(pts) >= 4:
            canvas.create_line(*pts, fill="#5CA9C4", width=2, joinstyle="round")

        if math.isfinite(st["best"]) and ymin <= st["best"] <= ymax:
            y = Yraw(st["best"])
            canvas.create_line(P["l"], y, W - P["r"], y, fill="#6FCF97", dash=(7, 6), width=1)
            canvas.create_text(W - P["r"], P["t"] + 2, text=f"лучший круг  {fmt(st['best'])}",
                               fill="#6FCF97", anchor="e", font=("Consolas", 9))

        clean_keys = {(l["n"], l["time"]) for l in st["clean"]}
        best_n = next((l["n"] for l in st["clean"] if l["time"] == st["best"]), None)
        for l in laps:
            x, y = X(l["n"]), Y(l["time"])
            is_best = l["n"] == best_n and l["time"] == st["best"]
            clean = (l["n"], l["time"]) in clean_keys
            color = "#6FCF97" if is_best else ("#5CA9C4" if clean else "#D2705F")
            if out_of_range(l["time"]):
                # инцидент за масштабом — треугольник у края, точное время в подсказке
                if l["time"] > ymax:
                    tid = canvas.create_polygon(x, y - 8, x - 6, y + 3, x + 6, y + 3, fill=color, outline="")
                else:
                    tid = canvas.create_polygon(x, y + 8, x - 6, y - 3, x + 6, y - 3, fill=color, outline="")
            else:
                r = 5.5 if is_best else 4
                tid = canvas.create_oval(x - r, y - r, x + r, y + r, fill=color, outline=BG, width=1)
            canvas.tag_bind(tid, "<Enter>", lambda e, lp=l: self._graph_tip(canvas, lp))
            canvas.tag_bind(tid, "<Leave>", lambda e: self._hide_tip())

        canvas.create_text(P["l"], H - 8, text=f"круг {xmin}", fill="#6E7580", anchor="w", font=("Segoe UI", 9))
        canvas.create_text(W - P["r"], H - 8, text=f"круг {xmax}", fill="#6E7580", anchor="e", font=("Segoe UI", 9))

    def _graph_tip(self, canvas, lap):
        self._hide_tip()
        note = lap.get("note", "—")
        self._tip = tk.Label(canvas, text=f"Круг {lap['n']} · {fmt(lap['time'])} · {note}",
                             bg=CARD2, fg=TEXT, font=("Consolas", 10), padx=8, pady=4, relief="solid", bd=1)
        x, y = canvas.winfo_pointerxy()
        cx = x - canvas.winfo_rootx()
        cy = y - canvas.winfo_rooty()
        self._tip.place(x=min(cx + 12, canvas.winfo_width() - 170), y=max(cy - 32, 4))

    def _hide_tip(self):
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None

    # ---------- Таблица ----------
    def _render_table(self, s, st):
        for item in self.tree.get_children():
            self.tree.delete(item)
        clean_keys = {(l["n"], l["time"]) for l in st["clean"]}
        for l in sorted(s["laps"], key=lambda x: x["n"]):
            clean = (l["n"], l["time"]) in clean_keys
            is_best = clean and l["time"] == st["best"]
            delta = "ЛУЧШИЙ" if is_best else (f"+{l['time']-st['best']:.3f}" if clean else "—")
            status = "чистый" if clean else (l.get("note") or "исключён")
            tag = "best" if is_best else ("" if clean else "excluded")
            self.tree.insert("", "end", iid=f"lap_{l['n']}",
                             values=(l["n"], fmt(l["time"]), delta, status, l.get("note", "—")), tags=(tag,))

    def _on_note_edit(self, _event=None):
        s = self.current_session()
        if not s:
            return
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0], "values")
        lap_n = int(vals[0])
        cur = vals[4]
        dlg = ctk.CTkToplevel(self.root)
        dlg.title(f"Круг №{lap_n}")
        dlg.geometry("320x380")
        dlg.resizable(False, False)
        dlg.configure(fg_color=BG)
        try:
            dlg.grab_set()
        except Exception:
            pass
        ctk.CTkLabel(dlg, text=f"Круг №{lap_n} — что помешало?",
                     font=ctk.CTkFont(size=15, weight="bold"), text_color=TEXT).pack(pady=(20, 12))
        for opt in NOTE_OPTIONS:
            active = (opt == cur)
            ctk.CTkButton(dlg, text=opt + (" ✓" if active else ""), height=42,
                          fg_color=(CYAN if active else CARD2),
                          text_color=("black" if active else TEXT),
                          command=lambda o=opt, d=dlg, n=lap_n: self._set_note(d, s, n, o)).pack(fill="x", padx=24, pady=4)
        ctk.CTkButton(dlg, text="Отмена", height=36, fg_color="transparent", border_color=BORDER,
                      text_color=MUTED, command=dlg.destroy).pack(fill="x", padx=24, pady=(12, 16))

    def _set_note(self, dlg, s, lap_n, note):
        for l in s["laps"]:
            if l["n"] == lap_n:
                l["note"] = note
        save_json(DATA_FILE, self.sessions)
        dlg.destroy()
        self._render_all()
        self.status_label.configure(text=f"Круг {lap_n}: «{note}» — пересчитано", text_color=GREEN)

    # ---------- Дебрифа ----------
    def _render_debrief(self, s, st):
        self.facts_text.config(state="normal")
        self.facts_text.delete("1.0", "end")
        self.facts_text.insert("end",
                               f"Лучший: {fmt(st['best'])} · Потенциал: {fmt(st['potential'])} · σ: {fmt(st['sd'])}\n"
                               f"Чистых: {len(st['clean'])}/{len(s['laps'])} · Рейтинг: {st['grade']} ({st['score']}/100)\n")
        self.facts_text.config(state="disabled")
        for w in self.quiz_holder.winfo_children():
            w.destroy()
        self.quiz_vars = {}
        qs = []
        if math.isfinite(st["fatigue"]) and st["fatigue"] > 0.4:
            qs.append(("Почему вторая половина медленнее?", ["Устал физически", "Перегрел шины", "Борьба / трафик", "Расслабился"]))
        elif st["sd"] > 1.0:
            qs.append(("Почему темп рваный?", ["Ошибался (вылеты)", "Борьба с другими", "Техника", "Не хватило опыта"]))
        else:
            qs.append(("Как удалось держать ровный темп?", ["Ехал в потоке", "Ехал на 90%", "Хорошо прогрел шины", "Повезло с трафиком"]))
        if st["excluded"]:
            nums = ", ".join("№" + str(l["n"]) for l in st["excluded"])
            qs.append((f"Что произошло на кругах {nums}?", ["Меня подрезали", "Я вылетел сам", "Техника подвела", "Это был пит-стоп"]))
        for q, opts in qs:
            frame = ctk.CTkFrame(self.quiz_holder, fg_color=CARD2, corner_radius=8)
            frame.pack(fill="x", pady=4)
            ctk.CTkLabel(frame, text=q, font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT).pack(anchor="w", padx=12, pady=(8, 4))
            var = tk.StringVar(value="")
            self.quiz_vars[q] = var
            for o in opts:
                ctk.CTkRadioButton(frame, text=o, variable=var, value=o, fg_color=CYAN).pack(anchor="w", padx=24, pady=2)
            ctk.CTkLabel(frame, text="").pack()
        self.plan_text.config(state="normal")
        self.plan_text.delete("1.0", "end")
        self.plan_text.config(state="disabled")

    def _show_plan(self):
        s = self.current_session()
        if not s:
            messagebox.showinfo("Дебрифа", "Сначала загрузите сессию.")
            return
        st = compute_stats(s["laps"], self._iqr())
        answers = [v.get() for v in self.quiz_vars.values()]
        a1 = answers[0] if answers else ""
        out = ["🎯 ПЕРСОНАЛЬНЫЙ ПЛАН НА СЛЕДУЮЩИЙ ЗАЕЗД\n"]
        if "Устал" in a1:
            out.append("🔴 ФИЗИКА: Вторая половина просела. Задача — выносливость.\n👉 3× в неделю по 3 км. В карте расслабляйте плечи, следите за дыханием. Цель — ровные последние 5 кругов.\n")
        elif "Борьба" in a1 or "трафик" in a1.lower():
            out.append("🟡 ТАКТИКА: Время теряется в борьбе.\n👉 Оборона по внутренней без дёрганий. Обгон — только на выходе из поворота. Цель: 0 контактов.\n")
        elif "Ошибался" in a1 or "вылет" in a1.lower():
            out.append("🔴 ПИЛОТАЖ: Ошибки стоят дороже атаки.\n👉 Следующий заезд на 90%. Цель: 10 кругов подряд с разницей ≤0.2 с.\n")
        elif "опыта" in a1:
            out.append("🟢 ОПЫТ: Всё приходит с кругами.\n👉 Запоминайте точки торможения, называйте повороты вслух.\n")
        elif "потоке" in a1 or "90%" in a1 or "прогрел" in a1:
            out.append("🟢 ПОТОК: Вы в Flow — лучшее состояние.\n👉 Воспроизведите его (музыка, тот же прогрев). Цель: удержать σ ниже 0.5.\n")
        else:
            out.append("🟢 БАЗА: Проблем нет — работайте на стабильность.\n👉 Цель: повторить Топ-3 потенциал как лучший круг. Езжайте на 95% и держите ритм.\n")
        a2 = answers[1] if len(answers) > 1 else ""
        if st["excluded"]:
            if "подрезали" in a2.lower() or "трафик" in a2.lower():
                out.append("🚗 ТРАФИК: объезжайте новичков по внешней, не ныряйте внутрь.\n")
            elif "вылет" in a2.lower():
                out.append("💥 ВЫЛЕТ: выезжайте плавно, следующие 2 круга просто успокойтесь и верните ритм.\n")
            elif "пит" in a2.lower():
                out.append("🔧 ПИТ: заезжайте в боксы по оптимальной траектории.\n")
            elif "техник" in a2.lower():
                out.append("⚙️ ТЕХНИКА: проверьте карт (давление, цепь, тормоза) перед следующим заездом.\n")
        if math.isfinite(st["warmup"]) and st["warmup"] > 2.5:
            out.append(f"⏱️ ПРОГРЕВ: первые круги медленные (+{st['warmup']:.2f} с). Первые 2 круга — прогрев, 3-й — в темпе.\n")
        out.append(f"\n🔥 ВЕРДИКТ: Лучший {fmt(st['best'])} · Потенциал {fmt(st['potential'])} · Рейтинг {st['grade']}. Сверьтесь с планом после следующего заезда.")
        self.plan_text.config(state="normal")
        self.plan_text.delete("1.0", "end")
        self.plan_text.insert("end", "\n".join(out))
        self.plan_text.config(state="disabled")

    # ---------- История ----------
    def _render_history_tab(self):
        by_track = {}
        for sess in self.sessions:
            st = compute_stats(sess["laps"], self._iqr())
            t = by_track.setdefault(sess["track"], {"best": float("inf"), "count": 0, "laps": 0})
            t["count"] += 1
            t["laps"] += len(sess["laps"])
            if math.isfinite(st["best"]):
                t["best"] = min(t["best"], st["best"])
        lines = []
        for track, v in sorted(by_track.items()):
            lines.append(f"{track}: рекорд {fmt(v['best'])} · сессий {v['count']} · кругов {v['laps']}")
        self.records_text.config(state="normal")
        self.records_text.delete("1.0", "end")
        self.records_text.insert("end", "\n".join(lines) if lines else "Пока нет сессий.")
        self.records_text.config(state="disabled")
        for item in self.hist_tree.get_children():
            self.hist_tree.delete(item)
        for sess in sorted(self.sessions, key=lambda x: (x.get("date", ""), x.get("createdAt", 0)), reverse=True):
            st = compute_stats(sess["laps"], self._iqr())
            self.hist_tree.insert("", "end", iid=sess["id"],
                                  values=(sess.get("date", ""), sess.get("track", ""), fmt(st["best"]), len(sess["laps"])))

    def _on_hist_load(self, _event=None):
        sel = self.hist_tree.selection()
        if not sel:
            messagebox.showinfo("История", "Выберите сессию в списке.")
            return
        self._select_session(sel[0])

    def _delete_selected_session(self):
        sel = self.hist_tree.selection()
        if not sel:
            messagebox.showinfo("История", "Выберите сессию в списке.")
            return
        if not messagebox.askyesno("Удалить", "Удалить выбранную сессию из истории?"):
            return
        sid = sel[0]
        self.sessions = [x for x in self.sessions if x["id"] != sid]
        if self.current_id == sid:
            self.current_id = None
        save_json(DATA_FILE, self.sessions)
        self._refresh_history_list()
        self._render_all()
        self.status_label.configure(text="Сессия удалена", text_color=MUTED)

    def _sync_form(self, s):
        self.name_entry.delete(0, "end")
        self.name_entry.insert(0, s.get("pilot", ""))
        if s.get("track") in self.settings["tracks"]:
            self.track_combo.set(s["track"])
        self.date_entry.delete(0, "end")
        self.date_entry.insert(0, s.get("date", date.today().isoformat()))
        self.kart_entry.delete(0, "end")
        self.kart_entry.insert(0, s.get("kart", ""))
        if s.get("weather") in ["Не указано", "Сухо", "Влажно", "Дождь", "Холодно", "Жарко"]:
            self.weather_combo.set(s.get("weather"))

    def _refresh_history_list(self):
        for w in self.hist_frame.winfo_children():
            w.destroy()
        if not self.sessions:
            ctk.CTkLabel(self.hist_frame, text="Пока пусто.", text_color=MUTED).pack(pady=10)
            return
        for sess in sorted(self.sessions, key=lambda x: (x.get("date", ""), x.get("createdAt", 0)), reverse=True):
            st = compute_stats(sess["laps"], self._iqr())
            active = sess["id"] == self.current_id
            btn = ctk.CTkButton(self.hist_frame,
                                text=f"{sess.get('date','')} · {sess.get('track','')} · {fmt(st['best'])}",
                                fg_color=CARD2 if not active else "#0E3A44", text_color=TEXT, anchor="w",
                                command=lambda sid=sess["id"]: self._select_session(sid))
            btn.pack(fill="x", pady=3)

    def _select_session(self, sid):
        self.current_id = sid
        s = self.current_session()
        if s:
            self._sync_form(s)
        self._refresh_history_list()
        self._render_all()
        self.notebook.select(0)

    # ---------- Экспорт ----------
    def export_csv(self):
        s = self.current_session()
        if not s:
            messagebox.showinfo("Экспорт", "Нет сессии для экспорта.")
            return
        st = compute_stats(s["laps"], self._iqr())
        clean_keys = {(l["n"], l["time"]) for l in st["clean"]}
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                           initialfile=f"kartpulse_{s['track']}_{s['date']}.csv")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["lap", "time", "delta", "status", "note"])
            for l in sorted(s["laps"], key=lambda x: x["n"]):
                clean = (l["n"], l["time"]) in clean_keys
                w.writerow([l["n"], f"{l['time']:.3f}", f"{l['time']-st['best']:.3f}" if clean else "",
                            "clean" if clean else "excluded", l.get("note", "—")])
        messagebox.showinfo("Экспорт", "CSV сохранён.")

    def export_json(self):
        s = self.current_session()
        if not s:
            messagebox.showinfo("Экспорт", "Нет сессии для экспорта.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON", "*.json")],
                                           initialfile=f"kartpulse_{s['track']}_{s['date']}.json")
        if not path:
            return
        save_json(path, s)
        messagebox.showinfo("Экспорт", "JSON сохранён.")


class Splash:
    """Заставка при запуске: анимация пульса и прогресса, плавное появление окна."""

    W, H = 440, 300
    PULSE_PTS = [(110, 218), (150, 218), (168, 200), (188, 236), (205, 218), (250, 218),
                 (268, 204), (288, 232), (305, 218), (330, 218)]

    def __init__(self, root, on_ready):
        self.root = root
        self.on_ready = on_ready
        self._built = False
        root.withdraw()
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.configure(bg="#0B0D10")
        x = (self.win.winfo_screenwidth() - self.W) // 2
        y = (self.win.winfo_screenheight() - self.H) // 2
        self.win.geometry(f"{self.W}x{self.H}+{x}+{y}")
        self.canvas = tk.Canvas(self.win, width=self.W, height=self.H, bg="#0B0D10", highlightthickness=0)
        self.canvas.pack()
        try:
            self._img = tk.PhotoImage(file=resource_path("kartpulse.png"))
            while self._img.width() > 128:
                self._img = self._img.subsample(2, 2)
            self.canvas.create_image(self.W // 2, 88, image=self._img)
        except Exception:
            pass
        self.canvas.create_text(self.W // 2, 162, text="KARTPULSE", font=("Segoe UI", 21, "bold"), fill="#F2F5F8")
        self.canvas.create_text(self.W // 2, 190, text=f"TELEMETRY ENGINE · {VERSION.upper()}",
                                font=("Segoe UI", 9, "bold"), fill="#8E8E93")
        # пульс-линия: тусклая база + анимированная яркая часть с «головой»
        flat = [c for p in self.PULSE_PTS for c in p]
        self.canvas.create_line(*flat, fill="#22252A", width=2, joinstyle="round")
        self.pulse_line = self.canvas.create_line(0, 0, 0, 0, fill="#00E5FF", width=2, joinstyle="round")
        self.pulse_head = self.canvas.create_oval(0, 0, 0, 0, fill="#00FF9D", outline="")
        # прогресс-бар
        self.canvas.create_rectangle(110, 252, 330, 257, fill="#22252A", outline="")
        self.bar = self.canvas.create_rectangle(110, 252, 110, 257, fill="#00E5FF", outline="")
        self.t = 0
        try:
            self.win.attributes("-alpha", 0.0)
        except Exception:
            pass
        self.win.after(20, self._tick)

    def _point_at(self, frac):
        pts = self.PULSE_PTS
        total = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
        target = total * frac
        acc = 0.0
        for i in range(len(pts) - 1):
            seg = math.dist(pts[i], pts[i + 1])
            if acc + seg >= target:
                k = (target - acc) / seg if seg else 0.0
                x1, y1 = pts[i]
                x2, y2 = pts[i + 1]
                return x1 + (x2 - x1) * k, y1 + (y2 - y1) * k
            acc += seg
        return pts[-1]

    def _tick(self):
        self.t += 1
        frac = min(1.0, self.t / 55)
        self.canvas.coords(self.bar, 110, 252, 110 + 220 * frac, 257)
        x, y = self._point_at(frac)
        reveal = []
        for px, py in self.PULSE_PTS:
            if px <= x:
                reveal += [px, py]
        reveal += [x, y]
        self.canvas.coords(self.pulse_line, *reveal)
        self.canvas.coords(self.pulse_head, x - 4, y - 4, x + 4, y + 4)
        try:
            self.win.attributes("-alpha", min(1.0, self.t / 12))
        except Exception:
            pass
        if frac < 1:
            self.win.after(18, self._tick)
        else:
            if not self._built:
                self._built = True
                self.on_ready()  # строим главное окно, пока заставка ещё видна
            self.win.after(220, self._fade_out)

    def _fade_out(self):
        try:
            a = float(self.win.attributes("-alpha"))
        except Exception:
            a = 0
        a -= 0.12
        if a > 0:
            try:
                self.win.attributes("-alpha", a)
            except Exception:
                pass
            self.win.after(16, self._fade_out)
        else:
            self.win.destroy()
            self.root.deiconify()
            self._fade_main(0.0)

    def _fade_main(self, a):
        try:
            self.root.attributes("-alpha", a)
        except Exception:
            return
        if a < 1:
            self.root.after(16, lambda: self._fade_main(min(1.0, a + 0.12)))


if __name__ == "__main__":
    root = ctk.CTk()
    if os.environ.get("KARTPULSE_SMOKE"):
        app = KartPulseApp(root)  # служебный режим проверки — без заставки
    else:
        app_box = {}

        def build_app():
            app_box["app"] = KartPulseApp(root)

        Splash(root, on_ready=build_app)
    root.mainloop()
