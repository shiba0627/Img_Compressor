"""出力ファイル名の生成と保存を担当するモジュール。"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from image_processor import (
    FORMAT_EXTENSIONS,
    CompressionSettings,
    EncodedResult,
    encode_image,
    load_image,
)

OUTPUT_DIR = Path(__file__).resolve().parent / "output"

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL",
                   *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_MAX_STEM_LENGTH = 120


class SaveError(Exception):
    """保存先の作成や書き込みに失敗した。"""


def ensure_output_dir(output_dir: Path = OUTPUT_DIR) -> Path:
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise SaveError(f"保存先フォルダを作成できません: {output_dir}\n{e}") from e
    return output_dir


def open_output_dir(output_dir: Path = OUTPUT_DIR) -> None:
    """保存先フォルダを OS のファイルマネージャで開く。無ければ作成する。"""
    ensure_output_dir(output_dir)
    try:
        if sys.platform == "win32":
            os.startfile(output_dir)  # コマンドの "start フォルダ" に相当
        else:
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.Popen([opener, str(output_dir)])
    except OSError as e:
        raise SaveError(f"フォルダを開けません: {output_dir}\n{e}") from e


def sanitize_stem(stem: str) -> str:
    """ファイル名に使えない文字を '_' に置き換える。"""
    stem = _INVALID_CHARS.sub("_", stem).strip().rstrip(". ")
    if not stem:
        stem = "image"
    if stem.split(".")[0].upper() in _RESERVED_NAMES:
        stem = "_" + stem
    return stem[:_MAX_STEM_LENGTH]


def build_filename(source_stem: str, settings: CompressionSettings,
                   output_size: tuple[int, int]) -> str:
    """処理内容が分かるファイル名を作る。

    例: sample_resize50_quality85.jpg / sample_1280x720_quality90.webp /
        sample_resize50_compress9.png / sample_resize100.bmp
    """
    parts = [sanitize_stem(source_stem)]
    if settings.resize_mode == "percent":
        parts.append(f"resize{settings.percent}")
    else:
        parts.append(f"{output_size[0]}x{output_size[1]}")
    if settings.format in ("JPEG", "WEBP"):
        parts.append(f"quality{settings.quality}")
    elif settings.format == "PNG":
        parts.append(f"compress{settings.compress_level}")
    return "_".join(parts) + FORMAT_EXTENSIONS[settings.format]


def write_unique(data: bytes, output_dir: Path, filename: str) -> Path:
    """同名ファイルがあれば _1, _2 ... を付けて、既存ファイルを上書きせずに書き込む。"""
    base = Path(filename)
    for i in range(10000):
        name = base.name if i == 0 else f"{base.stem}_{i}{base.suffix}"
        path = output_dir / name
        try:
            # "x" モードは既存ファイルがあると失敗するので上書きが起こり得ない
            with open(path, "xb") as f:
                f.write(data)
            return path
        except FileExistsError:
            continue
        except OSError as e:
            raise SaveError(f"保存に失敗しました: {path}\n{e}") from e
    raise SaveError(f"保存ファイル名を決定できません: {filename}")


def save_encoded(result: EncodedResult, source_path: Path, settings: CompressionSettings,
                 output_dir: Path = OUTPUT_DIR) -> Path:
    ensure_output_dir(output_dir)
    filename = build_filename(source_path.stem, settings, result.size)
    path = write_unique(result.data, output_dir, filename)
    if path.resolve() == source_path.resolve():  # 念のため (x モードなので通常起こらない)
        raise SaveError("元画像を上書きしようとしました。")
    return path


def process_and_save(source_path: str | Path, settings: CompressionSettings,
                     output_dir: Path = OUTPUT_DIR) -> Path:
    """画像を読み込み、プレビューと同じロジックで変換して保存する。"""
    source_path = Path(source_path)
    loaded = load_image(source_path)
    try:
        result = encode_image(loaded, settings)
    finally:
        loaded.image.close()
    return save_encoded(result, source_path, settings, output_dir)
