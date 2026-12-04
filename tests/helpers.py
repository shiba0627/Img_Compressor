"""テスト用の画像生成ヘルパー。"""

from pathlib import Path

from PIL import Image


def make_rgba_png(path: Path, size=(200, 100)) -> Path:
    """左半分が不透明な赤、右半分が完全透明な PNG を作る。"""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    img.paste((255, 0, 0, 255), (0, 0, size[0] // 2, size[1]))
    img.save(path)
    return path


def make_photo_like(size=(400, 300)) -> Image.Image:
    """圧縮率の差が出やすいグラデーション + ノイズ画像。"""
    img = Image.radial_gradient("L").resize(size).convert("RGB")
    noise = Image.effect_noise(size, 40).convert("RGB")
    return Image.blend(img, noise, 0.4)


def make_jpeg(path: Path, size=(400, 300), **kwargs) -> Path:
    make_photo_like(size).save(path, "JPEG", quality=95, **kwargs)
    return path


def make_webp(path: Path, size=(400, 300)) -> Path:
    make_photo_like(size).save(path, "WEBP", quality=95)
    return path


def make_bmp(path: Path, size=(120, 80)) -> Path:
    make_photo_like(size).save(path, "BMP")
    return path
