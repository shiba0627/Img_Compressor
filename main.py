"""画像圧縮ツールの起動スクリプト。  使い方: python main.py"""

import sys


def main() -> None:
    try:
        import PIL  # noqa: F401
    except ImportError:
        sys.exit("Pillow がインストールされていません。`pip install -r requirements.txt` を実行してください。")
    from gui import run

    run()


if __name__ == "__main__":
    main()
