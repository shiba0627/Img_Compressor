# 画像圧縮ツール

画像を縮小・圧縮し、元画像と見比べてから保存する GUI です（Tkinter + Pillow）。
対応形式：PNG / JPEG / BMP / WebP

## セットアップと起動

[uv](https://docs.astral.sh/uv/) が必要です。Python 3.13 と Pillow は uv が用意します。

```bash
git clone git@github.com:shiba0627/Img_Compressor.git
cd Img_Compressor
uv run python main.py
```

### デスクトップから起動（Windows）

1. `Img_Compressor.bat` をデスクトップにコピー
2. `PROJECT_DIR=` を `main.py` のあるフォルダの絶対パスに書き換え
3. ダブルクリックで起動

## 使い方

1. 「画像を開く」または「複数画像を開く」
2. 設定を変更（全画像に共通）
3. 「プレビュー更新」で、一覧で選んだ画像の結果を確認
4. 「保存」で**全画像**を `output/` に保存
5. 「保存先フォルダを開く」で確認

保存中にウィンドウを閉じると、確認のうえ処理中の 1 枚を終えて中断します。

## 設定

### おすすめ設定

保存形式はそのままで、次の値を一括入力します。手で変えると「カスタム」になります。

| 名前 | 縮小率 | Quality | PNG Level | 用途 |
|---|---|---|---|---|
| 高画質 | 100% | 90 | 9 | 保管・印刷 |
| 標準 | 75% | 80 | 9 | Web・資料 |
| 軽量 | 50% | 70 | 9 | メール・チャット |

### リサイズ

- **パーセント指定**：1～100%
- **解像度指定**：幅か高さを入力（縦横比は維持）。一括保存では最後に入力した側が基準
- 拡大するには「元画像より大きい解像度を許可」にチェック（上限 20000px）

### 圧縮

| 形式 | 設定 | 内容 |
|---|---|---|
| JPEG / WebP | Quality 1～100 | 低いほど軽く、画質は低下 |
| PNG | Compression Level 0～9 | 画質は不変。高いほど軽く、低速 |
| BMP | なし | － |

JPEG・BMP では透過部分が白になります。EXIF の向きは反映し、EXIF 自体は保存しません。

## 保存ファイル名

元画像は上書きしません。同名ファイルがあれば `_1`、`_2` … を付けます。

- `sample_resize50_quality85.jpg`
- `sample_1280x720_quality90.webp`
- `sample_resize50_compress9.png`
- `sample_resize100.bmp`

## 開発

| 操作 | コマンド |
|---|---|
| テスト | `uv run python -m unittest -v` |
| ライブラリ追加 / 削除 | `uv add 名前` / `uv remove 名前` |
| Pillow 更新 | `uv lock --upgrade-package pillow` → `uv sync` |

`pyproject.toml` と `uv.lock` は一緒にコミットします（`requirements.txt` は uv を使わない場合の参考用）。

| ファイル | 役割 |
|---|---|
| `main.py` | 起動 |
| `gui.py` | 画面とイベント処理 |
| `image_processor.py` | 画像処理、おすすめ設定（`PRESETS`） |
| `file_manager.py` | ファイル名と保存 |
| `tests/` | 自動テスト |
