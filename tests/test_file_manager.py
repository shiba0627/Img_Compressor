import tempfile
import unittest
from pathlib import Path

import file_manager
from file_manager import SaveError, build_filename, ensure_output_dir, process_and_save, sanitize_stem
from image_processor import CompressionSettings, encode_image, load_image
from tests.helpers import make_bmp, make_jpeg, make_rgba_png, make_webp


class FilenameTests(unittest.TestCase):
    def test_examples(self):
        self.assertEqual(build_filename("sample", CompressionSettings(percent=50, format="JPEG", quality=85),
                                        (960, 540)), "sample_resize50_quality85.jpg")
        self.assertEqual(build_filename("sample", CompressionSettings(resize_mode="pixels", width=1280,
                                                                      format="WEBP", quality=90),
                                        (1280, 720)), "sample_1280x720_quality90.webp")
        self.assertEqual(build_filename("sample", CompressionSettings(percent=50, format="PNG",
                                                                      compress_level=9),
                                        (960, 540)), "sample_resize50_compress9.png")
        self.assertEqual(build_filename("sample", CompressionSettings(percent=100, format="BMP"),
                                        (10, 10)), "sample_resize100.bmp")

    def test_sanitize(self):
        self.assertEqual(sanitize_stem('a<b>c:d"e/f\\g|h?i*j'), "a_b_c_d_e_f_g_h_i_j")
        self.assertEqual(sanitize_stem("  "), "image")
        self.assertEqual(sanitize_stem("CON"), "_CON")
        self.assertEqual(sanitize_stem("name. "), "name")
        self.assertLessEqual(len(sanitize_stem("x" * 500)), 120)


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.out = self.dir / "output"

    def tearDown(self):
        self.tmp.cleanup()

    def test_creates_dir_and_no_overwrite(self):
        src = make_jpeg(self.dir / "sample.jpg")
        original = src.read_bytes()
        s = CompressionSettings(percent=50, format="JPEG", quality=85)
        paths = [process_and_save(src, s, self.out) for _ in range(3)]
        self.assertEqual([p.name for p in paths], ["sample_resize50_quality85.jpg",
                                                   "sample_resize50_quality85_1.jpg",
                                                   "sample_resize50_quality85_2.jpg"])
        self.assertEqual(src.read_bytes(), original)  # 元画像は変更されない

    def test_saved_matches_preview(self):
        """プレビュー (メモリ上のエンコード) と保存結果が完全一致する。"""
        cases = [
            (make_rgba_png(self.dir / "a.png"), CompressionSettings(percent=50, format="PNG", compress_level=9)),
            (make_jpeg(self.dir / "b.jpg"), CompressionSettings(percent=70, format="JPEG", quality=60)),
            (make_webp(self.dir / "c.webp"), CompressionSettings(resize_mode="pixels", width=200,
                                                                 format="WEBP", quality=75)),
            (make_bmp(self.dir / "d.bmp"), CompressionSettings(percent=100, format="BMP")),
            (make_rgba_png(self.dir / "e.png"), CompressionSettings(percent=40, format="JPEG", quality=90)),
        ]
        for src, s in cases:
            with self.subTest(src=src.name, fmt=s.format):
                preview = encode_image(load_image(src), s)
                saved = process_and_save(src, s, self.out)
                self.assertEqual(saved.read_bytes(), preview.data)
                self.assertTrue(saved.name.endswith(file_manager.FORMAT_EXTENSIONS[s.format]))

    def test_output_dir_creation_failure(self):
        blocker = self.dir / "file"
        blocker.write_text("x")
        with self.assertRaises(SaveError):
            ensure_output_dir(blocker / "sub")


if __name__ == "__main__":
    unittest.main()
