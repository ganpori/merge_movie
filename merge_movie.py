import math
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import upload_video
from movie_runtime import Progress, UserError, cli, info

CAMERA_DIR = Path("DCIM/DJI_001")
GROUP_GAP_NS = 3600 * 1_000_000_000
MIB = 1024**2


def storage_roots() -> Iterator[Path]:
    if os.name == "nt":
        from ctypes import windll

        drives = windll.kernel32.GetLogicalDrives()
        for index in range(26):
            if drives & (1 << index):
                drive = f"{chr(ord('A') + index)}:/"
                # Some USB card readers report DRIVE_FIXED instead of DRIVE_REMOVABLE.
                if windll.kernel32.GetDriveTypeW(drive) in (2, 3):
                    yield Path(drive)
    else:
        for base in (Path("/media"), Path("/run/media")):
            yield from base.glob("*/*")
        yield from Path("/media").glob("*")


def mp4_files(folder: Path) -> Iterator[Path]:
    for path in folder.iterdir():
        if path.suffix.lower() == ".mp4" and path.is_file():
            yield path.absolute()


def get_path_data_dir() -> Path:
    if override := os.getenv("MERGE_MOVIE_INPUT"):
        folder = Path(override).expanduser()
        if not folder.is_dir():
            raise UserError(f"MERGE_MOVIE_INPUT のフォルダが見つかりません: {folder}")
        return folder

    candidates = set()
    for root in storage_roots():
        folder = root / CAMERA_DIR
        if folder.is_dir() and any(mp4_files(folder)):
            candidates.add(folder.resolve())
    if not candidates:
        raise UserError(
            "SDカードの DCIM/DJI_001 に MP4 が見つかりません。接続を確認するか MERGE_MOVIE_INPUT を指定してください。"
        )
    if len(candidates) > 1:
        names = ", ".join(map(str, sorted(candidates)))
        raise UserError(
            f"候補が複数あります。MERGE_MOVIE_INPUT で対象を指定してください: {names}"
        )
    return candidates.pop()


def group_clips(folder: Path) -> list[list[Path]]:
    clips = sorted((p.stat().st_mtime_ns, p.name, p) for p in mp4_files(folder))
    if not clips:
        raise UserError(f"MP4がありません: {folder}")
    groups: list[list[Path]] = [[]]
    previous = clips[0][0]
    for timestamp, _, path in clips:
        if timestamp - previous > GROUP_GAP_NS:
            groups.append([])
        groups[-1].append(path)
        previous = timestamp
    if len(groups) > 2:
        raise UserError(
            f"撮影が{len(groups)}回に分かれています。1～2回分ずつ処理してください。"
        )
    return groups


def check_free_space(groups: list[list[Path]]) -> None:
    size = sum(path.stat().st_size for group in groups for path in group)
    required = size + max(64 * MIB, size // 100)
    free = shutil.disk_usage(Path.cwd()).free
    if free < required:
        raise UserError(
            f"保存先 {Path.cwd()} の空き容量が不足しています。必要 {math.ceil(required / MIB):,} MiB、空き {free // MIB:,} MiB"
        )
    info(
        f"入力 {sum(map(len, groups))} 本、{size / MIB:,.1f} MiB。保存先の空き {free // MIB:,} MiB"
    )


def video_duration(path: Path) -> float:
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=duration",
                "-of",
                "csv=p=0",
                str(path),
            ],
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
        seconds = float(result.stdout.strip())
    except FileNotFoundError as exc:
        raise UserError(
            "ffprobe が見つかりません。FFmpeg のインストールと PATH を確認してください。"
        ) from exc
    except (subprocess.CalledProcessError, ValueError) as exc:
        raise UserError(
            f"映像の長さを取得できません。動画の破損や形式を確認してください: {path.name}"
        ) from exc
    if not math.isfinite(seconds) or seconds <= 0:
        raise UserError(f"映像の長さが不正です: {path.name}")
    return seconds


def write_manifest(manifest: Path, clips: list[Path]) -> None:
    with manifest.open("w", encoding="utf-8", newline="\n") as fp:
        for path in clips:
            name = path.absolute().as_posix()
            if "\n" in name or "\r" in name:
                raise UserError("動画のパスに改行が含まれています")
            escaped = name.replace("'", "'\\''")
            fp.write(f"file '{escaped}'\n")


def run_ffmpeg(manifest: Path, partial: Path, duration: float) -> None:
    command = [
        "ffmpeg",
        "-nostdin",
        "-n",
        "-loglevel",
        "error",
        "-xerror",
        "-nostats",
        "-progress",
        "pipe:1",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(manifest),
        "-c",
        "copy",
        str(partial),
    ]
    progress = Progress("動画結合", duration, unit="秒")
    try:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, encoding="utf-8", errors="replace"
        )
    except FileNotFoundError as exc:
        raise UserError(
            "ffmpeg が見つかりません。インストールと PATH を確認してください。"
        ) from exc
    with process:
        try:
            assert process.stdout is not None
            for line in process.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.isdigit():
                    progress.update(int(value) / 1_000_000)
            code = process.wait()
        except BaseException:
            process.kill()
            raise
    if code:
        raise UserError(
            f"FFmpeg が結合に失敗しました（終了コード {code}）。入力動画と保存先の空き容量を確認してください。"
        )
    progress.finish()


def publish(partial: Path, output: Path) -> Path:
    while True:
        try:
            if os.name == "nt":
                partial.rename(output)
            else:
                os.link(partial, output)
            return output
        except FileExistsError:
            output = output.with_stem(output.stem + "_")


def merge_clips(clips: list[Path]) -> Path:
    expected = sum(video_duration(path) for path in clips)
    date = datetime.fromtimestamp(clips[0].stat().st_mtime)
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        manifest = Path(tmp) / "clips.txt"
        partial = Path(tmp) / "merged.mp4"
        write_manifest(manifest, clips)
        run_ffmpeg(manifest, partial, expected)
        if not partial.is_file() or not partial.stat().st_size:
            raise UserError("結合した動画が空か存在しません")
        actual = video_duration(partial)
        # Audio padding can shift the next clip's starting timestamp.
        tolerance = min(0.1 * len(clips), expected * 0.05)
        if abs(expected - actual) > tolerance:
            raise UserError(
                f"動画の長さが一致しません: 入力 {expected:.3f}秒, 出力 {actual:.3f}秒"
            )
        return publish(partial, Path(f"{date:%Y%m%d}.mp4"))


def main(path_data_dir: Path) -> list[Path]:
    if path_data_dir.resolve() == Path.cwd():
        raise UserError(
            "入力と保存先が同じです。動画のフォルダとは別の場所で実行してください。"
        )
    groups = group_clips(path_data_dir)
    check_free_space(groups)
    outputs = []
    for index, clips in enumerate(groups, start=1):
        info(f"結合開始 {index}/{len(groups)}（{len(clips)} 本）")
        output = merge_clips(clips)
        info(f"検証完了 {output}")
        outputs.append(output)
    return outputs


def run(path_data_dir: Path) -> None:
    for output in main(path_data_dir):
        upload_video.main(path_upload_file=output)


if __name__ == "__main__":
    cli(lambda: run(get_path_data_dir()))
