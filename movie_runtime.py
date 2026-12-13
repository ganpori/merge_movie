import logging
import subprocess
import sys
import time
from datetime import timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

STATE_DIR = Path(".merge_movie")
logger = logging.getLogger("merge_movie")
logger.propagate = False
logger.addHandler(logging.NullHandler())


class UserError(Exception):
    """Safe to display and log."""


def info(message):
    logger.info(message)
    print(message, flush=True)


def configure_logging():
    STATE_DIR.mkdir(mode=0o700, exist_ok=True)
    handler = RotatingFileHandler(
        STATE_DIR / "run.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    return handler


class Progress:
    def __init__(self, label, total, unit="bytes"):
        self.label, self.total, self.unit = label, total, unit
        self.start = time.monotonic()
        self.last = None
        self.offset = 0

    def resume(self, done):
        self.offset = done
        self.start = time.monotonic()
        self.update(done)

    def update(self, done):
        now = time.monotonic()
        if self.last is not None and now - self.last < 1:
            return
        self.last = now
        done = min(self.total, max(done, 0))
        rate = (done - self.offset) / max(now - self.start, 0.001)
        speed = (
            f"{rate / 2**20:.1f} MiB/s" if self.unit == "bytes" else f"{rate:.1f}倍速"
        )
        eta = (
            str(timedelta(seconds=round((self.total - done) / rate)))
            if rate > 0
            else "計算中"
        )
        line = f"{self.label} {done / self.total:5.1%}  {speed}  残り {eta}"
        print(line.ljust(65), end="\r" if sys.stdout.isatty() else "\n", flush=True)

    def finish(self):
        info(
            f"{self.label} 100% 完了 ({time.monotonic() - self.start:.1f}秒)".ljust(65)
        )


def describe_error(exc):
    if isinstance(exc, UserError):
        return str(exc)
    if isinstance(exc, KeyboardInterrupt):
        return "中断しました。送信途中の場合は同じ動画を指定して再開できます。"
    if isinstance(exc, subprocess.CalledProcessError):
        return f"{Path(exc.cmd[0]).name} が失敗しました。動画の破損、形式、空き容量を確認してください。"
    if isinstance(exc, FileNotFoundError):
        return "必要なファイルがありません。入力パスと ffmpeg / ffprobe の PATH を確認してください。"
    if isinstance(exc, PermissionError):
        return (
            "アクセスできません。保存先の権限やファイルの使用状況を確認してください。"
        )
    if isinstance(exc, OSError) and exc.errno == 28:
        return "ディスクの空き容量が不足しています。"
    if isinstance(exc, OSError):
        return f"読み書きに失敗しました。ストレージの接続を確認してください (errno={exc.errno})。"
    return f"処理に失敗しました ({type(exc).__name__})。"


def cli(action):
    handler = None
    try:
        handler = configure_logging()
        info("処理開始")
        action()
        info("処理完了")
    except (Exception, KeyboardInterrupt) as exc:
        message = describe_error(exc)
        logger.error(message)
        print(f"エラー: {message}", file=sys.stderr)
        raise SystemExit(130 if isinstance(exc, KeyboardInterrupt) else 1) from None
    finally:
        if handler:
            logger.removeHandler(handler)
            handler.close()
