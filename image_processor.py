"""画像の読み込み・リサイズ・形式変換・エンコードを担当するモジュール。

GUI に依存しない純粋な処理のみを置く。プレビューと保存は必ず
``encode_image`` を経由するため、両者の圧縮条件は常に一致する。
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

# 保存形式 (Pillow の形式名) -> 拡張子
FORMAT_EXTENSIONS = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "WEBP": ".webp",
    "BMP": ".bmp",
}
# GUI 表示用の名前
FORMAT_LABELS = {"PNG": "PNG", "JPEG": "JPEG", "WEBP": "WebP", "BMP": "BMP"}
LABEL_TO_FORMAT = {v: k for k, v in FORMAT_LABELS.items()}

# 読み込みを許可する拡張子
SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
# 読み込み時に Pillow が返す形式名 -> 保存形式 (MPO はカメラ由来の JPEG)
_SOURCE_FORMAT_MAP = {"PNG": "PNG", "JPEG": "JPEG", "MPO": "JPEG", "BMP": "BMP", "WEBP": "WEBP"}

QUALITY_RANGE = (1, 100)
COMPRESS_LEVEL_RANGE = (0, 9)
PERCENT_RANGE = (1, 100)
# 誤入力による極端なメモリ消費を防ぐための上限
MAX_DIMENSION = 20000

# おすすめ設定。保存形式は変更せず、縮小率と圧縮設定だけを指定する。
PRESETS = {
    "高画質": {"percent": 100, "quality": 90, "compress_level": 9},
    "標準": {"percent": 75, "quality": 80, "compress_level": 9},
    "軽量": {"percent": 50, "quality": 70, "compress_level": 9},
}
CUSTOM_PRESET = "カスタム"


def match_preset(percent: int, quality: int, compress_level: int) -> str:
    """値が一致するプリセット名を返す。どれにも一致しなければ CUSTOM_PRESET。"""
    values = {"percent": percent, "quality": quality, "compress_level": compress_level}
    return next((name for name, preset in PRESETS.items() if preset == values), CUSTOM_PRESET)


RESAMPLE = Image.Resampling.LANCZOS
WHITE = (255, 255, 255)


class ImageLoadError(Exception):
    """画像を読み込めない (未対応形式・破損など)。"""


class SettingsError(ValueError):
    """圧縮設定が不正。"""


@dataclass(frozen=True)
class CompressionSettings:
    """全画像に共通で適用する圧縮設定。"""

    resize_mode: str = "percent"  # "percent" | "pixels"
    percent: int = 100
    width: int | None = None
    height: int | None = None
    # 解像度指定時にどちらの値を基準にするか ("width" | "height")。
    # 縦横比の異なる画像を一括処理する場合、基準側の値を各画像に適用する。
    fixed_side: str = "width"
    allow_upscale: bool = False
    format: str = "JPEG"
    quality: int = 85
    compress_level: int = 6

    def validate(self) -> None:
        if self.format not in FORMAT_EXTENSIONS:
            raise SettingsError(f"未対応の保存形式です: {self.format}")
        if self.resize_mode == "percent":
            lo, hi = PERCENT_RANGE
            if not lo <= self.percent <= hi:
                raise SettingsError(f"縮小率は {lo}～{hi}% の範囲で指定してください。")
        elif self.resize_mode == "pixels":
            if self.fixed_side not in ("width", "height"):
                raise SettingsError("解像度の基準 (幅/高さ) が不正です。")
            value = self.width if self.fixed_side == "width" else self.height
            if value is None:
                raise SettingsError("出力解像度 (幅または高さ) を入力してください。")
            if not 1 <= value <= MAX_DIMENSION:
                raise SettingsError(f"出力解像度は 1～{MAX_DIMENSION} px の範囲で指定してください。")
        else:
            raise SettingsError(f"不正なリサイズ方式です: {self.resize_mode}")
        if self.format in ("JPEG", "WEBP"):
            lo, hi = QUALITY_RANGE
            if not lo <= self.quality <= hi:
                raise SettingsError(f"Quality は {lo}～{hi} の範囲で指定してください。")
        if self.format == "PNG":
            lo, hi = COMPRESS_LEVEL_RANGE
            if not lo <= self.compress_level <= hi:
                raise SettingsError(f"PNG Compression Level は {lo}～{hi} の範囲で指定してください。")


@dataclass
class LoadedImage:
    path: Path
    image: Image.Image  # EXIF 回転補正・モード正規化済み
    source_format: str  # 保存形式名 (PNG/JPEG/WEBP/BMP)
    file_size: int
    icc_profile: bytes | None = None


@dataclass
class EncodedResult:
    data: bytes
    size: tuple[int, int]
    format: str

    @property
    def file_size(self) -> int:
        return len(self.data)


# --------------------------------------------------------------------------
# 読み込み
# --------------------------------------------------------------------------

def is_supported_extension(path: str | os.PathLike) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


def probe_format(path: str | os.PathLike) -> str:
    """ヘッダだけを読んで形式を判定する (高速)。未対応・破損時は ImageLoadError。"""
    path = Path(path)
    if not is_supported_extension(path):
        raise ImageLoadError(f"対応していない拡張子です: {path.name}")
    try:
        with Image.open(path) as im:
            fmt = im.format
    except FileNotFoundError as e:
        raise ImageLoadError(f"ファイルが見つかりません: {path.name}") from e
    except (UnidentifiedImageError, OSError, ValueError) as e:
        raise ImageLoadError(f"画像として認識できません (破損している可能性があります): {path.name}") from e
    if fmt not in _SOURCE_FORMAT_MAP:
        raise ImageLoadError(f"対応していない画像形式です ({fmt}): {path.name}")
    return _SOURCE_FORMAT_MAP[fmt]


def load_image(path: str | os.PathLike) -> LoadedImage:
    """画像を読み込み、EXIF 回転を適用し、処理しやすいモードへ正規化する。"""
    path = Path(path)
    source_format = probe_format(path)
    try:
        file_size = path.stat().st_size
        with Image.open(path) as im:
            im.load()
            icc = im.info.get("icc_profile") if im.mode != "CMYK" else None
            transposed = ImageOps.exif_transpose(im)
        image = normalize_mode(transposed)
    except Image.DecompressionBombError as e:
        raise ImageLoadError(f"画像が大きすぎるため読み込めません: {path.name}") from e
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as e:
        raise ImageLoadError(f"画像の読み込みに失敗しました (破損している可能性があります): {path.name}\n{e}") from e
    return LoadedImage(path=path, image=image, source_format=source_format,
                       file_size=file_size, icc_profile=icc)


def normalize_mode(img: Image.Image) -> Image.Image:
    """画像モードを L / LA / RGB / RGBA のいずれかに揃える。"""
    mode = img.mode
    has_transparency_key = "transparency" in img.info
    if mode in ("RGBA", "LA"):
        return img
    if mode in ("RGB", "L"):
        return img.convert("RGBA") if has_transparency_key else img
    if mode in ("P", "PA"):
        return img.convert("RGBA") if (mode == "PA" or has_transparency_key) else img.convert("RGB")
    if mode == "1":
        return img.convert("L")
    if mode in ("RGBa", "La"):
        return img.convert("RGBA" if mode == "RGBa" else "LA")
    if mode.startswith("I;16"):
        # 16bit グレースケール -> 8bit
        return img.convert("I").point(lambda v: v * (1 / 256)).convert("L")
    if mode in ("I", "F"):
        return img.point(lambda v: v * (1 / 256) if mode == "I" else v).convert("L")
    # CMYK, YCbCr, LAB, HSV など
    return img.convert("RGB")


# --------------------------------------------------------------------------
# サイズ計算
# --------------------------------------------------------------------------

def compute_other_dimension(orig_size: tuple[int, int], *, width: int | None = None,
                            height: int | None = None) -> int:
    """縦横比を維持して、指定されなかった側の長さを返す。"""
    ow, oh = orig_size
    if width is not None:
        return max(1, round(width * oh / ow))
    if height is not None:
        return max(1, round(height * ow / oh))
    raise ValueError("width または height を指定してください")


def calc_target_size(orig_size: tuple[int, int], settings: CompressionSettings) -> tuple[int, int]:
    """設定から出力解像度を計算する。不正な場合は SettingsError。"""
    settings.validate()
    ow, oh = orig_size
    if settings.resize_mode == "percent":
        w = max(1, round(ow * settings.percent / 100))
        h = max(1, round(oh * settings.percent / 100))
    elif settings.fixed_side == "width":
        w = settings.width
        h = compute_other_dimension(orig_size, width=w)
    else:
        h = settings.height
        w = compute_other_dimension(orig_size, height=h)
    if w > MAX_DIMENSION or h > MAX_DIMENSION:
        raise SettingsError(f"出力解像度 {w}×{h} は上限 ({MAX_DIMENSION} px) を超えています。")
    if not settings.allow_upscale and (w > ow or h > oh):
        raise SettingsError(
            f"出力解像度 {w}×{h} が元画像 {ow}×{oh} より大きくなります。\n"
            "拡大する場合は「元画像より大きい解像度を許可」にチェックを入れてください。")
    return w, h


# --------------------------------------------------------------------------
# 変換・エンコード (プレビューと保存の共通ロジック)
# --------------------------------------------------------------------------

def _has_alpha(img: Image.Image) -> bool:
    return img.mode in ("RGBA", "LA")


def flatten_on_white(img: Image.Image) -> Image.Image:
    """アルファチャンネルを白背景に合成する。"""
    if img.mode == "LA":
        bg = Image.new("L", img.size, 255)
        bg.paste(img.getchannel("L"), mask=img.getchannel("A"))
        return bg
    if img.mode == "RGBA":
        bg = Image.new("RGB", img.size, WHITE)
        bg.paste(img, mask=img.getchannel("A"))
        return bg
    return img


def prepare_for_format(img: Image.Image, fmt: str) -> Image.Image:
    """保存形式が扱えるモードへ変換する。"""
    img = normalize_mode(img)
    if fmt in ("JPEG", "BMP"):
        return flatten_on_white(img) if _has_alpha(img) else img
    if fmt == "WEBP":
        if img.mode == "L":
            return img.convert("RGB")
        if img.mode == "LA":
            return img.convert("RGBA")
        return img
    return img  # PNG は L/LA/RGB/RGBA すべて保存可能


def resize_image(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    if img.size == size:
        return img
    return img.resize(size, RESAMPLE)


def encode_image(loaded: LoadedImage, settings: CompressionSettings) -> EncodedResult:
    """リサイズ・形式変換・エンコードをメモリ上で行う。

    プレビュー・保存の双方がこの関数を使う。元画像 (loaded.image) は変更しない。
    """
    target = calc_target_size(loaded.image.size, settings)
    out = prepare_for_format(resize_image(loaded.image, target), settings.format)

    params: dict = {}
    if settings.format == "JPEG":
        params.update(quality=settings.quality, optimize=True)
    elif settings.format == "WEBP":
        params.update(quality=settings.quality)
    elif settings.format == "PNG":
        # optimize=True は compress_level を 9 に上書きするため使わない
        params.update(compress_level=settings.compress_level, optimize=False)
    if loaded.icc_profile and settings.format != "BMP":
        params["icc_profile"] = loaded.icc_profile

    buf = io.BytesIO()
    try:
        out.save(buf, format=settings.format, **params)
    except (OSError, ValueError) as e:
        raise RuntimeError(f"エンコードに失敗しました: {e}") from e
    return EncodedResult(data=buf.getvalue(), size=out.size, format=settings.format)


def decode_bytes(data: bytes) -> Image.Image:
    """エンコード済みデータを画像に戻す (プレビュー表示用)。"""
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        return normalize_mode(im)


# --------------------------------------------------------------------------
# 表示用 (保存処理とは独立)
# --------------------------------------------------------------------------

def make_thumbnail(img: Image.Image, max_w: int, max_h: int, upscale: bool = False) -> Image.Image:
    """縦横比を保って max_w×max_h に収まる表示用の新しい画像を返す。元画像は変更しない。"""
    max_w, max_h = max(1, max_w), max(1, max_h)
    w, h = img.size
    scale = min(max_w / w, max_h / h)
    if not upscale:
        scale = min(scale, 1.0)
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if _has_alpha(img) else "RGB")
    return img.resize(size, RESAMPLE, reducing_gap=2.0)


def format_file_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    return f"{size / 1024:.1f} KB"


def reduction_rate(original: int, compressed: int) -> float:
    """削減率(%) = (1 - 圧縮後サイズ / 元画像サイズ) × 100"""
    if original <= 0:
        return 0.0
    return (1 - compressed / original) * 100
