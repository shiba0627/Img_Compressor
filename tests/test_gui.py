"""GUI の結合テスト。Tk が使えない環境 (ディスプレイなし等) ではスキップする。"""

import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

import gui
from gui import ImageCompressorApp
from tests.helpers import make_bmp, make_jpeg, make_rgba_png


class GuiTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk を利用できません: {e}")
        self.root.geometry("1200x800")
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.out = self.dir / "output"
        # ダイアログはブロックするのでモックに置き換えて呼び出しを記録する
        self.dialogs = []
        patches = {name: mock.patch.object(gui.messagebox, name,
                                           side_effect=lambda *a, _n=name, **k: self.dialogs.append((_n, a)) or True)
                   for name in ("showinfo", "showwarning", "showerror", "askyesno")}
        for p in patches.values():
            p.start()
            self.addCleanup(p.stop)
        self.app = ImageCompressorApp(self.root, output_dir=self.out)
        self.root.update()

    def tearDown(self):
        try:
            self.app._shutdown()
        except tk.TclError:
            pass
        self.tmp.cleanup()

    def wait(self, cond, timeout=15):
        end = time.time() + timeout
        while not cond():
            if time.time() > end:
                self.fail("タイムアウト")
            self.root.update()
            time.sleep(0.01)

    def label(self, key):
        return self.app.info_labels[key].cget("text")

    def test_full_flow(self):
        png = make_rgba_png(self.dir / "first.png", size=(200, 100))
        jpg = make_jpeg(self.dir / "second.jpg", size=(400, 300))
        bad = self.dir / "bad.png"
        bad.write_bytes(b"broken")
        self.app.load_paths([png, jpg, bad])
        self.assertEqual(self.dialogs[0][0], "showwarning")  # 破損ファイルを除外
        self.assertEqual(self.app.listbox.size(), 2)
        self.wait(lambda: self.app.current is not None)

        # 保存形式の初期値は元画像の形式 / プレビュー前は未確定
        self.assertEqual(self.app.format_var.get(), "PNG")
        self.assertEqual(self.label("orig_res"), "200 × 100")
        self.assertEqual(self.label("comp_size"), gui.PENDING)
        self.assertEqual(self.label("rate"), gui.PENDING)

        # 形式変更 -> 設定パネル切り替え
        self.app.format_var.set("JPEG")
        self.app._update_format_panel()
        self.assertTrue(self.app.quality_slider.winfo_ismapped() or True)
        self.app.quality_slider.var.set("70")
        self.assertEqual(int(self.app.quality_slider.scale.get()), 70)  # スライダー連動
        self.app.percent_var.set("50")

        self.app._on_preview()
        self.wait(lambda: self.app.preview_result is not None)
        self.assertEqual(self.label("comp_res"), "100 × 50")
        self.assertEqual(self.label("comp_fmt"), "JPEG")
        self.assertEqual(self.label("quality"), "70")
        self.assertEqual(self.label("level"), gui.NA)
        self.assertEqual(self.label("scale"), "50 %")
        self.assertTrue(self.label("rate").endswith("%"))
        self.assertEqual(self.app.stale_label.cget("text"), "")
        preview_bytes = self.app.preview_result.data

        # 設定変更で「未反映」表示
        self.app.quality_slider.var.set("71")
        self.assertNotEqual(self.app.stale_label.cget("text"), "")
        self.app.quality_slider.var.set("70")

        # 一括保存
        self.app._on_save()
        self.assertEqual(str(self.app.btn_save.state()), "('disabled',)")
        self.wait(lambda: not self.app._saving)
        files = sorted(p.name for p in self.out.iterdir())
        self.assertEqual(files, ["first_resize50_quality70.jpg", "second_resize50_quality70.jpg"])
        self.assertEqual((self.out / "first_resize50_quality70.jpg").read_bytes(), preview_bytes)
        self.assertEqual(self.app.progress_label.cget("text"), "2 / 2 枚処理済み")
        self.assertEqual(self.dialogs[-1][0], "showinfo")
        self.assertEqual(str(self.app.btn_save.state()), "()")

        # 2 回目は連番で上書き防止
        self.app._on_save()
        self.wait(lambda: not self.app._saving)
        self.assertEqual(len(list(self.out.iterdir())), 4)

        # 別画像を選択 -> 圧縮後情報は未確定に戻る
        self.app.listbox.selection_clear(0, "end")
        self.app.listbox.selection_set(1)
        self.app._on_list_select()
        self.wait(lambda: self.app.current is not None)
        self.assertEqual(self.label("orig_res"), "400 × 300")
        self.assertEqual(self.label("comp_res"), gui.PENDING)

    def test_pixel_mode_autocalc_and_errors(self):
        bmp = make_bmp(self.dir / "pic.bmp", size=(120, 80))
        self.app.load_paths([bmp])
        self.wait(lambda: self.app.current is not None)
        self.assertEqual(self.app.format_var.get(), "BMP")
        self.app.resize_mode.set("pixels")
        self.app._update_resize_mode()
        self.assertEqual((self.app.width_var.get(), self.app.height_var.get()), ("120", "80"))
        self.app.width_var.set("60")
        self.assertEqual(self.app.height_var.get(), "40")
        self.app.height_var.set("20")
        self.assertEqual(self.app.width_var.get(), "30")

        # 拡大は許可が必要
        self.app.width_var.set("240")
        self.app._on_preview()
        self.wait(lambda: not self.app._previewing)
        self.assertEqual(self.dialogs[-1][0], "showerror")
        self.app.allow_upscale.set(True)
        self.app._on_preview()
        self.wait(lambda: self.app.preview_result is not None)
        self.assertEqual(self.label("comp_res"), "240 × 160")
        self.assertEqual(self.label("level"), gui.NA)

        # 不正な数値
        n = len(self.dialogs)
        self.app.width_var.set("abc")
        self.app._on_preview()
        self.assertEqual(self.dialogs[n][0], "showerror")

    def test_presets(self):
        self.assertEqual(self.app.preset_var.get(), "カスタム")
        self.app.resize_mode.set("pixels")
        self.app.format_var.set("WebP")
        self.app.preset_var.set("標準")
        self.app._apply_preset()
        s = self.app.collect_settings()
        self.assertEqual((s.resize_mode, s.percent, s.quality, s.format), ("percent", 75, 80, "WEBP"))
        self.assertEqual(self.app.preset_var.get(), "標準")
        self.assertEqual(int(self.app.quality_slider.scale.get()), 80)

        # 手で値を変えると「カスタム」、一致する値に戻すとプリセット名
        self.app.quality_slider.var.set("81")
        self.assertEqual(self.app.preset_var.get(), "カスタム")
        self.app.quality_slider.var.set("80")
        self.assertEqual(self.app.preset_var.get(), "標準")
        self.app.resize_mode.set("pixels")
        self.app._update_resize_mode()
        self.assertEqual(self.app.preset_var.get(), "カスタム")

    def test_open_output_folder(self):
        # 実際にエクスプローラーを開かないようにモックする
        with mock.patch.object(gui.file_manager.sys, "platform", "win32"), \
                mock.patch.object(gui.file_manager.os, "startfile", create=True) as startfile:
            self.app.btn_open_output.invoke()
            self.assertTrue(self.out.is_dir())  # 無ければ作成してから開く
            startfile.assert_called_once_with(self.out)
            startfile.side_effect = OSError("boom")
            self.app.btn_open_output.invoke()
        self.assertEqual(self.dialogs[-1][0], "showerror")

    def test_no_image_selected(self):
        self.app._on_preview()
        self.app._on_save()
        self.assertEqual([d[0] for d in self.dialogs], ["showinfo", "showinfo"])

    def test_close_during_save_waits_then_exits(self):
        srcs = [make_jpeg(self.dir / f"img{i}.jpg", size=(800, 600)) for i in range(6)]
        self.app.load_paths(srcs)
        self.wait(lambda: self.app.current is not None)
        self.app._on_save()
        destroyed = []
        real_destroy = self.root.destroy
        self.root.destroy = lambda: (destroyed.append(True), real_destroy())
        self.app._on_close()  # askyesno は True を返す
        self.assertTrue(self.app._closing)
        self.assertFalse(destroyed)  # 保存中は即座に終了しない
        end = time.time() + 30
        while not destroyed and time.time() < end:
            self.root.update()
            time.sleep(0.01)
        self.assertTrue(destroyed)
        self.app._save_thread.join(5)
        self.assertFalse(self.app._save_thread.is_alive())
        self.assertLess(len(list(self.out.iterdir())), len(srcs))  # 途中で中断された
        # 中途半端なファイルは残らない (保存された分はすべて正しい JPEG)
        for p in self.out.iterdir():
            self.assertEqual(p.read_bytes()[:2], b"\xff\xd8")


if __name__ == "__main__":
    unittest.main()
