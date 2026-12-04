import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from image_processor import (
    CompressionSettings,
    ImageLoadError,
    SettingsError,
    calc_target_size,
    decode_bytes,
    encode_image,
    load_image,
    make_thumbnail,
    probe_format,
    reduction_rate,
)
from tests.helpers import make_bmp, make_jpeg, make_rgba_png, make_webp


class TargetSizeTests(unittest.TestCase):
    def test_percent(self):
        s = CompressionSettings(resize_mode="percent", percent=50)
        self.assertEqual(calc_target_size((1920, 1080), s), (960, 540))

    def test_pixels_width_keeps_aspect(self):
        s = CompressionSettings(resize_mode="pixels", width=1280, fixed_side="width")
        self.assertEqual(calc_target_size((1920, 1080), s), (1280, 720))

    def test_pixels_height_keeps_aspect(self):
        s = CompressionSettings(resize_mode="pixels", height=540, fixed_side="height")
        self.assertEqual(calc_target_size((1920, 1080), s), (960, 540))

    def test_upscale_requires_permission(self):
        s = CompressionSettings(resize_mode="pixels", width=3840)
        with self.assertRaises(SettingsError):
            calc_target_size((1920, 1080), s)
        s = CompressionSettings(resize_mode="pixels", width=3840, allow_upscale=True)
        self.assertEqual(calc_target_size((1920, 1080), s), (3840, 2160))

    def test_invalid_values(self):
        for s in (CompressionSettings(percent=0), CompressionSettings(percent=101),
                  CompressionSettings(resize_mode="pixels", width=0),
                  CompressionSettings(resize_mode="pixels", width=None),
                  CompressionSettings(format="JPEG", quality=0),
                  CompressionSettings(format="PNG", compress_level=10),
                  CompressionSettings(format="GIF")):
            with self.subTest(s=s), self.assertRaises(SettingsError):
                calc_target_size((100, 100), s)

    def test_tiny_percent_never_zero(self):
        s = CompressionSettings(percent=1)
        self.assertEqual(calc_target_size((10, 10), s), (1, 1))


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_formats_detected(self):
        self.assertEqual(probe_format(make_rgba_png(self.dir / "a.png")), "PNG")
        self.assertEqual(probe_format(make_jpeg(self.dir / "a.jpeg")), "JPEG")
        self.assertEqual(probe_format(make_webp(self.dir / "a.webp")), "WEBP")
        self.assertEqual(probe_format(make_bmp(self.dir / "a.bmp")), "BMP")

    def test_unsupported_and_corrupt(self):
        gif = self.dir / "a.gif"
        Image.new("RGB", (10, 10)).save(gif)
        fake_png = self.dir / "fake.png"
        Image.new("RGB", (10, 10)).save(fake_png, "GIF")  # 拡張子と中身が不一致
        broken = self.dir / "broken.jpg"
        broken.write_bytes(b"not an image at all")
        truncated = self.dir / "truncated.jpg"
        data = make_jpeg(self.dir / "full.jpg").read_bytes()
        truncated.write_bytes(data[: len(data) // 3])
        for p in (gif, fake_png, broken, truncated, self.dir / "missing.png"):
            with self.subTest(p=p.name), self.assertRaises(ImageLoadError):
                load_image(p)

    def test_exif_orientation_applied(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # 90° 回転
        path = make_jpeg(self.dir / "rot.jpg", size=(40, 20), exif=exif.tobytes())
        self.assertEqual(load_image(path).image.size, (20, 40))

    def test_various_modes_encode_to_all_formats(self):
        images = {
            "L": Image.new("L", (30, 20), 128),
            "LA": Image.new("LA", (30, 20), (128, 0)),
            "P": Image.new("P", (30, 20), 3),
            "1": Image.new("1", (30, 20), 1),
            "CMYK": Image.new("CMYK", (30, 20), (0, 50, 100, 0)),
            "I;16": Image.new("I;16", (30, 20), 30000),
        }
        p = Image.new("P", (30, 20), 0)
        p.info["transparency"] = 0
        images["P+trns"] = p
        for name, img in images.items():
            fmt = "JPEG" if name == "CMYK" else "PNG"  # CMYK は JPEG でのみ保存可能
            ext = ".jpg" if fmt == "JPEG" else ".png"
            path = self.dir / f"m_{name.replace(';', '_').replace('+', '_')}{ext}"
            img.save(path, fmt, **({"transparency": 0} if name == "P+trns" else {}))
            loaded = load_image(path)
            for out in ("PNG", "JPEG", "WEBP", "BMP"):
                with self.subTest(mode=name, out=out):
                    r = encode_image(loaded, CompressionSettings(format=out, percent=50))
                    self.assertEqual(r.size, (15, 10))
                    decode_bytes(r.data)


class EncodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.png = load_image(make_rgba_png(self.dir / "t.png"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_png_keeps_alpha(self):
        r = encode_image(self.png, CompressionSettings(format="PNG", percent=50))
        img = decode_bytes(r.data)
        self.assertEqual(img.mode, "RGBA")
        self.assertEqual(img.size, (100, 50))
        self.assertEqual(img.getpixel((90, 25))[3], 0)
        self.assertEqual(img.getpixel((10, 25)), (255, 0, 0, 255))

    def test_webp_keeps_alpha(self):
        r = encode_image(self.png, CompressionSettings(format="WEBP", quality=90))
        img = decode_bytes(r.data)
        self.assertEqual(img.mode, "RGBA")
        self.assertEqual(img.getpixel((190, 50))[3], 0)

    def test_jpeg_and_bmp_flatten_on_white(self):
        for fmt in ("JPEG", "BMP"):
            with self.subTest(fmt=fmt):
                r = encode_image(self.png, CompressionSettings(format=fmt, quality=95, percent=100))
                img = decode_bytes(r.data)
                self.assertEqual(img.mode, "RGB")
                px = img.getpixel((190, 50))
                self.assertTrue(all(c >= 250 for c in px), px)
                red = img.getpixel((10, 50))
                self.assertGreater(red[0], 240)
                self.assertLess(red[1], 15)

    def test_quality_affects_size(self):
        loaded = load_image(make_jpeg(self.dir / "p.jpg"))
        for fmt in ("JPEG", "WEBP"):
            with self.subTest(fmt=fmt):
                low = encode_image(loaded, CompressionSettings(format=fmt, quality=10, percent=100))
                high = encode_image(loaded, CompressionSettings(format=fmt, quality=95, percent=100))
                self.assertLess(low.file_size, high.file_size)

    def test_png_compress_level(self):
        loaded = load_image(make_jpeg(self.dir / "p.jpg"))
        l0 = encode_image(loaded, CompressionSettings(format="PNG", compress_level=0, percent=100))
        l9 = encode_image(loaded, CompressionSettings(format="PNG", compress_level=9, percent=100))
        self.assertLess(l9.file_size, l0.file_size)
        # 可逆圧縮なので画素は同一
        self.assertEqual(decode_bytes(l0.data).tobytes(), decode_bytes(l9.data).tobytes())

    def test_source_image_not_modified(self):
        before = self.png.image.tobytes()
        encode_image(self.png, CompressionSettings(format="JPEG", percent=10))
        self.assertEqual(self.png.image.size, (200, 100))
        self.assertEqual(self.png.image.tobytes(), before)

    def test_deterministic(self):
        s = CompressionSettings(format="WEBP", quality=70, percent=60)
        self.assertEqual(encode_image(self.png, s).data, encode_image(self.png, s).data)


class MiscTests(unittest.TestCase):
    def test_thumbnail_is_separate_and_fits(self):
        img = Image.new("RGB", (1000, 500))
        t = make_thumbnail(img, 200, 200)
        self.assertEqual(t.size, (200, 100))
        self.assertEqual(img.size, (1000, 500))
        self.assertEqual(make_thumbnail(Image.new("RGB", (50, 50)), 200, 200).size, (50, 50))
        self.assertEqual(make_thumbnail(Image.new("RGB", (50, 50)), 200, 100, upscale=True).size,
                         (100, 100))

    def test_reduction_rate(self):
        self.assertAlmostEqual(reduction_rate(1000, 250), 75.0)
        self.assertAlmostEqual(reduction_rate(1000, 1500), -50.0)
        self.assertEqual(reduction_rate(0, 10), 0.0)


if __name__ == "__main__":
    unittest.main()
