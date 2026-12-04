"""Tkinter による GUI。画像処理は image_processor / file_manager に委譲する。

重い処理 (読み込み・プレビュー生成・一括保存) はワーカースレッドで行い、
結果は queue 経由で受け取り、ウィジェットの更新はメインスレッドの after() で行う。
"""

from __future__ import annotations

import queue
import re
import sys
import threading
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk

import file_manager
from image_processor import (
    COMPRESS_LEVEL_RANGE,
    CUSTOM_PRESET,
    FORMAT_LABELS,
    LABEL_TO_FORMAT,
    MAX_DIMENSION,
    PERCENT_RANGE,
    PRESETS,
    QUALITY_RANGE,
    CompressionSettings,
    ImageLoadError,
    SettingsError,
    compute_other_dimension,
    decode_bytes,
    encode_image,
    format_file_size,
    load_image,
    make_thumbnail,
    match_preset,
    probe_format,
    reduction_rate,
)

# プレビュー表示用に保持する縮小画像の最大サイズ (保存処理には使わない)
DISPLAY_BASE_SIZE = 1600
POLL_MS = 50
PENDING = "未確定"
NA = "—"

FILE_TYPES = [
    ("画像ファイル", "*.png *.jpg *.jpeg *.bmp *.webp"),
    ("PNG", "*.png"),
    ("JPEG", "*.jpg *.jpeg"),
    ("BMP", "*.bmp"),
    ("WebP", "*.webp"),
]


def parse_int(text: str, name: str) -> int:
    text = str(text).strip()
    if not re.fullmatch(r"[+-]?\d+", text):
        raise SettingsError(f"{name} には整数を入力してください (入力値: '{text}')。")
    return int(text)


class LinkedSlider(ttk.Frame):
    """スライダーと数値入力 (Spinbox) を連動させた入力欄。"""

    def __init__(self, parent, label: str, lo: int, hi: int, default: int, on_change=None):
        super().__init__(parent)
        self.lo, self.hi, self.label = lo, hi, label
        self.var = tk.StringVar(value=str(default))
        self._syncing = False
        ttk.Label(self, text=f"{label} ({lo}～{hi})").grid(row=0, column=0, columnspan=2, sticky="w")
        self.scale = tk.Scale(self, from_=lo, to=hi, orient="horizontal", resolution=1,
                              showvalue=False, command=self._on_scale, highlightthickness=0)
        self.scale.set(default)
        self.scale.grid(row=1, column=0, sticky="ew")
        self.spin = ttk.Spinbox(self, from_=lo, to=hi, width=5, textvariable=self.var)
        self.spin.grid(row=1, column=1, padx=(6, 0))
        self.columnconfigure(0, weight=1)
        self.var.trace_add("write", self._on_text)
        self._on_change = on_change

    def _on_scale(self, value: str) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            self.var.set(str(int(float(value))))
        finally:
            self._syncing = False

    def _on_text(self, *_):
        if not self._syncing:
            self._syncing = True
            try:
                v = int(self.var.get().strip())
                if self.lo <= v <= self.hi:
                    self.scale.set(v)
            except ValueError:
                pass
            finally:
                self._syncing = False
        if self._on_change:
            self._on_change()

    def get_int(self) -> int:
        v = parse_int(self.var.get(), self.label)
        if not self.lo <= v <= self.hi:
            raise SettingsError(f"{self.label} は {self.lo}～{self.hi} の範囲で指定してください。")
        return v

    def set_enabled(self, enabled: bool) -> None:
        self.scale.configure(state="normal" if enabled else "disabled")
        self.spin.state(["!disabled"] if enabled else ["disabled"])


class ImageCompressorApp:
    def __init__(self, root: tk.Tk, output_dir: Path = file_manager.OUTPUT_DIR):
        self.root = root
        self.output_dir = Path(output_dir)

        # 状態
        self.paths: list[Path] = []
        self.current = None            # LoadedImage (選択中の画像。保存には使わない)
        self.current_index: int | None = None
        self.orig_display = None       # 元画像の表示用縮小版
        self.comp_display = None       # 圧縮結果 (デコード済み) の表示用縮小版
        self.preview_result = None     # EncodedResult
        self.preview_settings: CompressionSettings | None = None
        self.settings_dirty = False
        self._photos: dict[str, ImageTk.PhotoImage] = {}

        self._queue: queue.Queue = queue.Queue()
        self._token = 0                 # 選択画像が変わるたびに増やし、古い結果を破棄する
        self._loading = False
        self._previewing = False
        self._saving = False
        self._closing = False
        self._cancel_event = threading.Event()
        self._redraw_job = None
        self._dims_updating = False
        self.fixed_side = "width"

        self._build_ui()
        self._update_format_panel()
        self._update_resize_mode()
        self._update_info()
        self._redraw_previews()

        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.report_callback_exception = self._report_exception
        self._poll_job = root.after(POLL_MS, self._poll_queue)

    # ------------------------------------------------------------------
    # UI 構築
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = self.root
        root.title("画像圧縮ツール")
        root.geometry("1280x820")
        root.minsize(1000, 680)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        left = ttk.Frame(root, padding=8)
        left.grid(row=0, column=0, sticky="ns")
        right = ttk.Frame(root, padding=(0, 8, 8, 8))
        right.grid(row=0, column=1, sticky="nsew")
        self._build_left(left)
        self._build_right(right)

    def _build_left(self, left: ttk.Frame) -> None:
        on_change = self._on_settings_changed

        # 1-3. 画像読み込み・一覧
        files = ttk.LabelFrame(left, text="画像", padding=6)
        files.pack(fill="x")
        btns = ttk.Frame(files)
        btns.pack(fill="x")
        self.btn_open = ttk.Button(btns, text="画像を開く", command=self._open_single)
        self.btn_open.pack(side="left", expand=True, fill="x")
        self.btn_open_multi = ttk.Button(btns, text="複数画像を開く", command=self._open_multiple)
        self.btn_open_multi.pack(side="left", expand=True, fill="x", padx=(4, 0))
        list_frame = ttk.Frame(files)
        list_frame.pack(fill="x", pady=(6, 0))
        self.listbox = tk.Listbox(list_frame, height=7, width=36, exportselection=False,
                                  activestyle="dotbox")
        sb = ttk.Scrollbar(list_frame, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.listbox.bind("<<ListboxSelect>>", self._on_list_select)
        self.count_label = ttk.Label(files, text="画像が読み込まれていません")
        self.count_label.pack(anchor="w", pady=(4, 0))

        # おすすめ設定
        preset = ttk.Frame(left)
        preset.pack(fill="x", pady=(8, 0))
        ttk.Label(preset, text="おすすめ設定:").pack(side="left")
        self.preset_var = tk.StringVar(value=CUSTOM_PRESET)
        self.preset_combo = ttk.Combobox(preset, textvariable=self.preset_var, state="readonly",
                                         width=10, values=[*PRESETS, CUSTOM_PRESET])
        self.preset_combo.pack(side="left", padx=4)
        self.preset_combo.bind("<<ComboboxSelected>>", lambda e: self._apply_preset())

        # 4-6. リサイズ
        resize = ttk.LabelFrame(left, text="リサイズ (Lanczos)", padding=6)
        resize.pack(fill="x", pady=(8, 0))
        self.resize_mode = tk.StringVar(value="percent")
        self.rb_percent = ttk.Radiobutton(resize, text="パーセント指定", value="percent",
                                          variable=self.resize_mode, command=self._update_resize_mode)
        self.rb_pixels = ttk.Radiobutton(resize, text="解像度指定 (px)", value="pixels",
                                         variable=self.resize_mode, command=self._update_resize_mode)
        self.rb_percent.grid(row=0, column=0, sticky="w")
        self.rb_pixels.grid(row=0, column=1, sticky="w")

        pf = ttk.Frame(resize)
        pf.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(pf, text="縮小率:").pack(side="left")
        self.percent_var = tk.StringVar(value="50")
        self.percent_spin = ttk.Spinbox(pf, from_=PERCENT_RANGE[0], to=PERCENT_RANGE[1], width=5,
                                        textvariable=self.percent_var)
        self.percent_spin.pack(side="left", padx=4)
        ttk.Label(pf, text=f"% ({PERCENT_RANGE[0]}～{PERCENT_RANGE[1]})").pack(side="left")

        xf = ttk.Frame(resize)
        xf.grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(xf, text="幅:").pack(side="left")
        self.width_var = tk.StringVar()
        self.width_entry = ttk.Entry(xf, width=7, textvariable=self.width_var)
        self.width_entry.pack(side="left", padx=(2, 6))
        ttk.Label(xf, text="高さ:").pack(side="left")
        self.height_var = tk.StringVar()
        self.height_entry = ttk.Entry(xf, width=7, textvariable=self.height_var)
        self.height_entry.pack(side="left", padx=2)
        ttk.Label(xf, text="px").pack(side="left")

        self.allow_upscale = tk.BooleanVar(value=False)
        self.chk_upscale = ttk.Checkbutton(resize, text="元画像より大きい解像度を許可",
                                           variable=self.allow_upscale)
        self.chk_upscale.grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(resize, text="※ 縦横比は常に維持されます", foreground="#666").grid(
            row=4, column=0, columnspan=2, sticky="w")

        self.percent_var.trace_add("write", lambda *_: on_change())
        self.width_var.trace_add("write", lambda *_: self._on_dim_edit("width"))
        self.height_var.trace_add("write", lambda *_: self._on_dim_edit("height"))
        self.allow_upscale.trace_add("write", lambda *_: on_change())

        # 7-8. 保存形式と圧縮設定
        fmt = ttk.LabelFrame(left, text="保存形式・圧縮設定", padding=6)
        fmt.pack(fill="x", pady=(8, 0))
        row = ttk.Frame(fmt)
        row.pack(fill="x")
        ttk.Label(row, text="保存形式:").pack(side="left")
        self.format_var = tk.StringVar(value=FORMAT_LABELS["JPEG"])
        self.format_combo = ttk.Combobox(row, textvariable=self.format_var, state="readonly", width=8,
                                         values=[FORMAT_LABELS[f] for f in ("PNG", "JPEG", "WEBP", "BMP")])
        self.format_combo.pack(side="left", padx=4)
        self.format_combo.bind("<<ComboboxSelected>>",
                               lambda e: (self._update_format_panel(), on_change()))

        self.format_options = ttk.Frame(fmt)
        self.format_options.pack(fill="x", pady=(6, 0))
        self.quality_slider = LinkedSlider(self.format_options, "Quality", *QUALITY_RANGE, 85,
                                           on_change=on_change)
        self.png_frame = ttk.Frame(self.format_options)
        self.compress_slider = LinkedSlider(self.png_frame, "Compression Level", *COMPRESS_LEVEL_RANGE, 6,
                                            on_change=on_change)
        self.compress_slider.pack(fill="x")
        ttk.Label(self.png_frame, foreground="#666", wraplength=260, justify="left",
                  text="※ 可逆圧縮のため画質は変わりません。値が大きいほど"
                       "ファイルサイズは小さく、処理時間は長くなります。").pack(anchor="w")
        self.bmp_label = ttk.Label(self.format_options, text="BMP は圧縮設定なし (標準保存)",
                                   foreground="#666")

        # 9-10. 実行ボタン・進捗
        act = ttk.Frame(left)
        act.pack(fill="x", pady=(10, 0))
        self.btn_preview = ttk.Button(act, text="プレビュー更新", command=self._on_preview)
        self.btn_preview.pack(fill="x")
        self.btn_save = ttk.Button(act, text="保存 (output/ フォルダ)", command=self._on_save)
        self.btn_save.pack(fill="x", pady=(4, 0))
        self.btn_open_output = ttk.Button(act, text="保存先フォルダを開く",
                                          command=self._on_open_output)
        self.btn_open_output.pack(fill="x", pady=(4, 0))
        self.progress = ttk.Progressbar(act, mode="determinate")
        self.progress.pack(fill="x", pady=(8, 0))
        self.progress_label = ttk.Label(act, text="")
        self.progress_label.pack(anchor="w")
        self.status_label = ttk.Label(left, text="画像を読み込んでください。", foreground="#333",
                                      wraplength=280, justify="left")
        self.status_label.pack(fill="x", pady=(8, 0))

    def _build_right(self, right: ttk.Frame) -> None:
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)

        pv = ttk.Frame(right)
        pv.grid(row=0, column=0, sticky="nsew")
        pv.columnconfigure((0, 1), weight=1, uniform="pv")
        pv.rowconfigure(0, weight=1)
        self.canvases: dict[str, tk.Canvas] = {}
        for col, (key, title) in enumerate((("orig", "Original"), ("comp", "Compressed"))):
            lf = ttk.LabelFrame(pv, text=title, padding=4)
            lf.grid(row=0, column=col, sticky="nsew", padx=(0, 4) if col == 0 else (4, 0))
            c = tk.Canvas(lf, background="#a0a0a0", highlightthickness=0)
            c.pack(fill="both", expand=True)
            c.bind("<Configure>", lambda e: self._schedule_redraw())
            self.canvases[key] = c

        info = ttk.LabelFrame(right, text="画像情報", padding=8)
        info.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        for col in range(3):
            info.columnconfigure(col, weight=1, uniform="info")
        bold = ("TkDefaultFont", 9, "bold")
        for col, text in enumerate(("項目", "元画像", "圧縮後")):
            ttk.Label(info, text=text, font=bold).grid(row=0, column=col, sticky="w")
        ttk.Separator(info).grid(row=1, column=0, columnspan=3, sticky="ew", pady=2)
        self.info_labels: dict[str, ttk.Label] = {}
        for r, (key, title) in enumerate((("res", "解像度"), ("size", "ファイルサイズ"),
                                          ("fmt", "ファイル形式")), start=2):
            ttk.Label(info, text=title).grid(row=r, column=0, sticky="w")
            for col, side in ((1, "orig"), (2, "comp")):
                lbl = ttk.Label(info, text=NA)
                lbl.grid(row=r, column=col, sticky="w")
                self.info_labels[f"{side}_{key}"] = lbl

        extra = ttk.Frame(info)
        extra.grid(row=0, column=3, rowspan=5, sticky="nw", padx=(20, 0))
        for r, (key, title) in enumerate((("saved", "削減量"), ("rate", "容量削減率"),
                                          ("scale", "適用した縮小率"), ("quality", "JPEG / WebP Quality"),
                                          ("level", "PNG Compression Level"), ("outfmt", "保存形式"))):
            ttk.Label(extra, text=title + ":").grid(row=r, column=0, sticky="w")
            lbl = ttk.Label(extra, text=NA)
            lbl.grid(row=r, column=1, sticky="w", padx=(8, 0))
            self.info_labels[key] = lbl
        self.stale_label = ttk.Label(info, text="", foreground="#b05000")
        self.stale_label.grid(row=6, column=0, columnspan=6, sticky="w", pady=(4, 0))

    # ------------------------------------------------------------------
    # 設定
    # ------------------------------------------------------------------
    def _current_format(self) -> str:
        return LABEL_TO_FORMAT.get(self.format_var.get(), "JPEG")

    def _update_format_panel(self) -> None:
        for w in (self.quality_slider, self.png_frame, self.bmp_label):
            w.pack_forget()
        fmt = self._current_format()
        if fmt in ("JPEG", "WEBP"):
            self.quality_slider.pack(fill="x")
        elif fmt == "PNG":
            self.png_frame.pack(fill="x")
        else:
            self.bmp_label.pack(anchor="w")

    def _update_resize_mode(self) -> None:
        self._apply_resize_widget_state()
        if self.resize_mode.get() == "pixels":
            self._fill_dims_if_empty()
        self._on_settings_changed()

    def _apply_resize_widget_state(self) -> None:
        pixels = self.resize_mode.get() == "pixels"
        enabled = not self._saving
        self.percent_spin.state(["!disabled"] if enabled and not pixels else ["disabled"])
        for e in (self.width_entry, self.height_entry):
            e.state(["!disabled"] if enabled and pixels else ["disabled"])

    def _set_dims(self, width: int | str, height: int | str) -> None:
        self._dims_updating = True
        try:
            self.width_var.set(str(width))
            self.height_var.set(str(height))
        finally:
            self._dims_updating = False

    def _fill_dims_if_empty(self) -> None:
        if self.current is None:
            return
        w, h = self.current.image.size
        if not self.width_var.get().strip() and not self.height_var.get().strip():
            self.fixed_side = "width"
            self._set_dims(w, h)
        else:
            self._sync_other_dim()

    def _on_dim_edit(self, side: str) -> None:
        if self._dims_updating:
            return
        self.fixed_side = side
        self._sync_other_dim()
        self._on_settings_changed()

    def _sync_other_dim(self) -> None:
        """基準側 (最後に入力した側) の値から、縦横比を維持してもう一方を自動計算する。"""
        if self.current is None:
            return
        src = self.width_var if self.fixed_side == "width" else self.height_var
        try:
            value = parse_int(src.get(), "")
        except SettingsError:
            return
        if not 1 <= value <= MAX_DIMENSION:
            return
        size = self.current.image.size
        self._dims_updating = True
        try:
            if self.fixed_side == "width":
                self.height_var.set(str(compute_other_dimension(size, width=value)))
            else:
                self.width_var.set(str(compute_other_dimension(size, height=value)))
        finally:
            self._dims_updating = False

    def collect_settings(self) -> CompressionSettings:
        """GUI の入力値から設定を作る。不正な場合は SettingsError。"""
        mode = self.resize_mode.get()
        percent = parse_int(self.percent_var.get(), "縮小率") if mode == "percent" else 100
        width = height = None
        if mode == "pixels":
            if self.fixed_side == "width":
                width = parse_int(self.width_var.get(), "出力幅")
            else:
                height = parse_int(self.height_var.get(), "出力高さ")
        fmt = self._current_format()
        quality = self.quality_slider.get_int() if fmt in ("JPEG", "WEBP") else 85
        level = self.compress_slider.get_int() if fmt == "PNG" else 6
        settings = CompressionSettings(
            resize_mode=mode, percent=percent, width=width, height=height,
            fixed_side=self.fixed_side, allow_upscale=self.allow_upscale.get(),
            format=fmt, quality=quality, compress_level=level)
        settings.validate()
        return settings

    def _apply_preset(self) -> None:
        """選択したおすすめ設定を入力欄へ反映する (保存形式は変えない)。"""
        preset = PRESETS.get(self.preset_var.get())
        if preset is None:  # 「カスタム」は値を変更しない
            self._sync_preset()
            return
        self.resize_mode.set("percent")
        self.percent_var.set(str(preset["percent"]))
        self.quality_slider.var.set(str(preset["quality"]))
        self.compress_slider.var.set(str(preset["compress_level"]))
        self._update_resize_mode()
        self._set_status("おすすめ設定を適用しました。「プレビュー更新」で確認してください。")

    def _sync_preset(self) -> None:
        """現在の入力値に合わせて、おすすめ設定の表示を更新する。"""
        name = CUSTOM_PRESET
        if self.resize_mode.get() == "percent":
            try:
                name = match_preset(int(self.percent_var.get()), int(self.quality_slider.var.get()),
                                    int(self.compress_slider.var.get()))
            except ValueError:
                pass
        self.preset_var.set(name)

    def _on_settings_changed(self) -> None:
        self._sync_preset()
        if self.preview_result is not None and not self.settings_dirty:
            self.settings_dirty = True
            self.stale_label.configure(
                text="※ 設定が変更されています。圧縮後の表示は変更前の設定の結果です。"
                     "「プレビュー更新」で反映してください。")

    # ------------------------------------------------------------------
    # 読み込み
    # ------------------------------------------------------------------
    def _open_single(self) -> None:
        path = filedialog.askopenfilename(title="画像を開く", filetypes=FILE_TYPES)
        if path:
            self.load_paths([path])

    def _open_multiple(self) -> None:
        paths = filedialog.askopenfilenames(title="複数画像を開く", filetypes=FILE_TYPES)
        if paths:
            self.load_paths(list(paths))

    def load_paths(self, paths: list[str | Path]) -> None:
        if self._saving:
            return
        valid: list[Path] = []
        formats: list[str] = []
        errors: list[str] = []
        for p in paths:
            try:
                formats.append(probe_format(p))
                valid.append(Path(p))
            except ImageLoadError as e:
                errors.append(str(e))
        if errors:
            messagebox.showwarning(
                "読み込みエラー",
                "以下のファイルは読み込めないため除外しました:\n\n" + self._join_errors(errors))
        if not valid:
            return

        self.paths = valid
        self.listbox.delete(0, "end")
        for p in valid:
            self.listbox.insert("end", p.name)
        self.count_label.configure(text=f"{len(valid)} 枚の画像 (全画像に共通設定を適用)")
        # 保存形式の初期値は元画像 (先頭) の形式
        self.format_var.set(FORMAT_LABELS[formats[0]])
        self._update_format_panel()
        self._set_dims("", "")
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(0)
        self.select_index(0)

    def _on_list_select(self, _event=None) -> None:
        sel = self.listbox.curselection()
        if sel and sel[0] != self.current_index:
            self.select_index(sel[0])

    def select_index(self, index: int) -> None:
        self._token += 1
        token = self._token
        self.current_index = index
        self.current = None
        self.orig_display = None
        self._clear_preview()
        self._loading = True
        path = self.paths[index]
        self._set_status(f"読み込み中: {path.name}")
        self._redraw_previews()

        def work():
            try:
                loaded = load_image(path)
                display = make_thumbnail(loaded.image, DISPLAY_BASE_SIZE, DISPLAY_BASE_SIZE)
                self._queue.put(("loaded", token, loaded, display))
            except ImageLoadError as e:
                self._queue.put(("load_error", token, str(e)))
            except Exception as e:  # noqa: BLE001 - アプリを落とさない
                self._queue.put(("load_error", token, f"予期しないエラー: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def _on_loaded(self, loaded, display) -> None:
        self._loading = False
        self.current = loaded
        self.orig_display = display
        if self.resize_mode.get() == "pixels":
            self._fill_dims_if_empty()
        self._set_status(f"{loaded.path.name} を読み込みました。設定を変更して「プレビュー更新」を押してください。")
        self._update_info()
        self._redraw_previews()

    # ------------------------------------------------------------------
    # プレビュー
    # ------------------------------------------------------------------
    def _clear_preview(self) -> None:
        self.preview_result = None
        self.preview_settings = None
        self.comp_display = None
        self.settings_dirty = False
        self.stale_label.configure(text="")
        self._update_info()

    def _on_preview(self) -> None:
        if self._previewing or self._saving:
            return
        if not self.paths:
            messagebox.showinfo("プレビュー", "画像が選択されていません。先に画像を読み込んでください。")
            return
        if self.current is None:
            msg = "画像を読み込み中です。しばらくお待ちください。" if self._loading else \
                "選択中の画像を読み込めませんでした。別の画像を選択してください。"
            messagebox.showinfo("プレビュー", msg)
            return
        try:
            settings = self.collect_settings()
        except SettingsError as e:
            messagebox.showerror("設定エラー", str(e))
            return

        token, loaded = self._token, self.current
        self._previewing = True
        self.btn_preview.state(["disabled"])
        self._set_status("プレビューを生成中...")

        def work():
            try:
                result = encode_image(loaded, settings)  # 保存時と同じ処理 (メモリ上のみ)
                decoded = decode_bytes(result.data)
                display = make_thumbnail(decoded, DISPLAY_BASE_SIZE, DISPLAY_BASE_SIZE)
                decoded.close()
                self._queue.put(("preview", token, settings, result, display))
            except SettingsError as e:
                self._queue.put(("preview_error", token, str(e)))
            except Exception as e:  # noqa: BLE001
                self._queue.put(("preview_error", token, f"プレビューの生成に失敗しました: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def _preview_finished(self) -> None:
        self._previewing = False
        if not self._saving:
            self.btn_preview.state(["!disabled"])

    def _on_preview_done(self, settings, result, display) -> None:
        self.preview_settings = settings
        self.preview_result = result
        self.comp_display = display
        self.settings_dirty = False
        self.stale_label.configure(text="")
        self._set_status("プレビューを更新しました。問題なければ「保存」を押してください。")
        self._update_info()
        self._redraw_previews()

    # ------------------------------------------------------------------
    # 保存 (一括)
    # ------------------------------------------------------------------
    def _on_save(self) -> None:
        if self._saving:
            return
        if not self.paths:
            messagebox.showinfo("保存", "画像が選択されていません。先に画像を読み込んでください。")
            return
        try:
            settings = self.collect_settings()
            file_manager.ensure_output_dir(self.output_dir)
        except (SettingsError, file_manager.SaveError) as e:
            messagebox.showerror("保存エラー", str(e))
            return

        paths = list(self.paths)
        total = len(paths)
        self._saving = True
        self._cancel_event.clear()
        self._set_controls_enabled(False)
        self.progress.configure(maximum=total, value=0)
        self.progress_label.configure(text=f"0 / {total} 枚処理済み")
        self._set_status("保存中...")
        cancel = self._cancel_event
        out_dir = self.output_dir

        def work():
            saved, errors = [], []
            for i, p in enumerate(paths, start=1):
                if cancel.is_set():
                    break
                try:
                    saved.append(file_manager.process_and_save(p, settings, out_dir))
                except Exception as e:  # noqa: BLE001 - 失敗しても残りを続行
                    errors.append(f"{p.name}: {e}")
                self._queue.put(("progress", i, total))
            self._queue.put(("save_done", saved, errors, cancel.is_set()))

        self._save_thread = threading.Thread(target=work, daemon=True)
        self._save_thread.start()

    def _on_open_output(self) -> None:
        try:
            file_manager.open_output_dir(self.output_dir)
        except file_manager.SaveError as e:
            messagebox.showerror("エラー", str(e))

    def _on_save_done(self, saved, errors, cancelled) -> None:
        self._saving = False
        self._set_controls_enabled(True)
        if self._closing:
            self._shutdown()
            return
        summary = f"{len(saved)} 枚を保存しました。\n保存先: {self.output_dir}"
        if cancelled:
            summary = "保存を中断しました。\n" + summary
        self._set_status(summary.replace("\n", " "))
        if errors:
            messagebox.showwarning("保存結果",
                                   summary + f"\n\n{len(errors)} 枚でエラーが発生しました:\n\n"
                                   + self._join_errors(errors))
        else:
            messagebox.showinfo("保存結果", summary)

    def _set_controls_enabled(self, enabled: bool) -> None:
        """保存中は設定変更・重複操作を禁止する。"""
        st = ["!disabled"] if enabled else ["disabled"]
        for w in (self.btn_open, self.btn_open_multi, self.rb_percent, self.rb_pixels,
                  self.chk_upscale, self.btn_save):
            w.state(st)
        if not self._previewing:
            self.btn_preview.state(st)
        self.format_combo.configure(state="readonly" if enabled else "disabled")
        self.preset_combo.configure(state="readonly" if enabled else "disabled")
        self.listbox.configure(state="normal" if enabled else "disabled")
        self.quality_slider.set_enabled(enabled)
        self.compress_slider.set_enabled(enabled)
        self._apply_resize_widget_state()

    # ------------------------------------------------------------------
    # 表示
    # ------------------------------------------------------------------
    def _schedule_redraw(self) -> None:
        if self._redraw_job is not None:
            self.root.after_cancel(self._redraw_job)
        self._redraw_job = self.root.after(80, self._redraw_previews)

    def _redraw_previews(self) -> None:
        self._redraw_job = None
        for key, base, empty_text in (
                ("orig", self.orig_display, "読み込み中..." if self._loading else "画像未選択"),
                ("comp", self.comp_display, "プレビュー未更新" if self.current else "")):
            c = self.canvases[key]
            c.delete("all")
            cw, ch = c.winfo_width(), c.winfo_height()
            if base is None or cw < 10 or ch < 10:
                self._photos.pop(key, None)
                c.create_text(max(cw, 2) // 2, max(ch, 2) // 2, text=empty_text, fill="#333")
                continue
            thumb = make_thumbnail(base, cw - 8, ch - 8, upscale=True)
            photo = ImageTk.PhotoImage(thumb)
            self._photos[key] = photo  # 参照を保持しないと表示が消える
            c.create_image(cw // 2, ch // 2, image=photo, anchor="center")

    def _update_info(self) -> None:
        L = self.info_labels
        cur = self.current
        if cur is not None:
            w, h = cur.image.size
            L["orig_res"].configure(text=f"{w} × {h}")
            L["orig_size"].configure(text=format_file_size(cur.file_size))
            L["orig_fmt"].configure(text=FORMAT_LABELS[cur.source_format])
        else:
            for k in ("orig_res", "orig_size", "orig_fmt"):
                L[k].configure(text=NA)

        res, s = self.preview_result, self.preview_settings
        if res is None or s is None or cur is None:
            for k in ("comp_res", "comp_size", "comp_fmt", "saved", "rate", "scale",
                      "quality", "level", "outfmt"):
                L[k].configure(text=PENDING if cur is not None else NA)
            return
        L["comp_res"].configure(text=f"{res.size[0]} × {res.size[1]}")
        L["comp_size"].configure(text=format_file_size(res.file_size))
        L["comp_fmt"].configure(text=FORMAT_LABELS[res.format])
        diff = cur.file_size - res.file_size
        L["saved"].configure(text=f"{format_file_size(diff)} 削減" if diff >= 0
                             else f"{format_file_size(-diff)} 増加")
        L["rate"].configure(text=f"{reduction_rate(cur.file_size, res.file_size):.1f} %")
        if s.resize_mode == "percent":
            L["scale"].configure(text=f"{s.percent} %")
        else:
            L["scale"].configure(text=f"{res.size[0] / cur.image.size[0] * 100:.1f} % (解像度指定)")
        L["quality"].configure(text=str(s.quality) if s.format in ("JPEG", "WEBP") else NA)
        L["level"].configure(text=str(s.compress_level) if s.format == "PNG" else NA)
        L["outfmt"].configure(text=FORMAT_LABELS[s.format])

    def _set_status(self, text: str) -> None:
        self.status_label.configure(text=text)

    @staticmethod
    def _join_errors(errors: list[str], limit: int = 10) -> str:
        text = "\n".join(errors[:limit])
        if len(errors) > limit:
            text += f"\n...ほか {len(errors) - limit} 件"
        return text

    # ------------------------------------------------------------------
    # キュー処理・終了処理
    # ------------------------------------------------------------------
    def _poll_queue(self) -> None:
        try:
            while True:
                msg = self._queue.get_nowait()
                try:
                    self._handle_message(msg)
                except Exception:  # noqa: BLE001
                    self._report_exception(*sys.exc_info())
                if self._closing and not self._saving:
                    return  # destroy 済み
        except queue.Empty:
            pass
        self._poll_job = self.root.after(POLL_MS, self._poll_queue)

    def _handle_message(self, msg: tuple) -> None:
        kind = msg[0]
        if kind == "progress":
            _, done, total = msg
            self.progress.configure(value=done)
            self.progress_label.configure(text=f"{done} / {total} 枚処理済み")
        elif kind == "save_done":
            self._on_save_done(*msg[1:])
        elif kind in ("preview", "preview_error"):
            self._preview_finished()
            if msg[1] != self._token:
                return  # 選択画像が変わったので古い結果は捨てる
            if kind == "preview":
                self._on_preview_done(*msg[2:])
            else:
                self._set_status("プレビューの生成に失敗しました。")
                messagebox.showerror("プレビューエラー", msg[2])
        elif kind in ("loaded", "load_error"):
            if msg[1] != self._token:
                return
            if kind == "loaded":
                self._on_loaded(*msg[2:])
            else:
                self._loading = False
                self._set_status("画像の読み込みに失敗しました。")
                self._redraw_previews()
                messagebox.showerror("読み込みエラー", msg[2])

    def _on_close(self) -> None:
        if self._saving:
            if self._closing:
                return
            if not messagebox.askyesno(
                    "確認", "保存処理中です。\n処理中の画像の保存が終わり次第、中断して終了しますか？"):
                return
            self._closing = True
            self._cancel_event.set()
            self._set_status("保存を中断しています。完了後に終了します...")
            return  # save_done を受け取ってから destroy する
        self._closing = True
        self._shutdown()

    def _shutdown(self) -> None:
        for job in (self._poll_job, self._redraw_job):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        self._poll_job = self._redraw_job = None
        self.root.destroy()

    def _report_exception(self, exc, val, tb) -> None:
        traceback.print_exception(exc, val, tb)
        try:
            messagebox.showerror("エラー", f"予期しないエラーが発生しました:\n{val}")
        except tk.TclError:
            pass


def run() -> None:
    root = tk.Tk()
    ImageCompressorApp(root)
    root.mainloop()
