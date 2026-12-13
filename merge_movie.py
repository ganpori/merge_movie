import datetime
import math
import os
import subprocess
import tempfile
from pathlib import Path

import upload_video


def sort_list_path_gopro_mp4(list_path_mp4):
    return sorted(list_path_mp4, key=lambda path: (path.stat().st_mtime_ns, path.name))


def calc_file_mtime(path_file):
    # atime	アクセス時間	指定日数内にアクセスされたファイル
    # ctime	作成時間	指定日数内に属性変更されたファイル
    # mtime	修正時間（iノード管理）	指定日数内に修正、更新されたファイル
    file_stat = path_file.stat()
    datetime_mtime = datetime.datetime.fromtimestamp(
        file_stat.st_mtime
    )  # mtimeはファイルの最終更新日時.JSTかUTC化に注意。windowsでやった時はなぜかJSTになってた
    return datetime_mtime


def count_activity_number_by_mtime_diff(list_path_mp4_sorted):
    # 活動は一回か二回のどちらかになるはずだからactivity_numberの値は1か2しか想定しない。
    activity_number = 1
    list_mtime = [calc_file_mtime(path_mp4) for path_mp4 in list_path_mp4_sorted]
    list_mtime_diff = [
        mtime - list_mtime[i - 1] for i, mtime in enumerate(list_mtime)
    ]  # 0個めと-1個めの比較で-のdiffが出てくるけど判定時にマイナスであれば引っかからないから問題なし。ただ取扱注意。

    threshold_time = datetime.timedelta(hours=1)
    for mtime_diff in list_mtime_diff:
        if mtime_diff > threshold_time:
            activity_number += 1
    if activity_number > 2:
        raise ValueError(f"動画が３分割以上されてます。{activity_number=}")
    return activity_number


def _get_border_index(list_path_sorted):
    threshold_time = datetime.timedelta(hours=1)
    list_mtime = [calc_file_mtime(path_mp4) for path_mp4 in list_path_sorted]
    for i, mtime in enumerate(list_mtime):
        mtime_diff = (
            mtime - list_mtime[i - 1]
        )  # 0個めと-1個めの比較で-のdiffが出てくるけど判定時にマイナスであれば引っかからないから問題なし。ただ取扱注意。
        if mtime_diff > threshold_time:
            border_index = i
    return border_index


def video_duration(path):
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
        text=True,
    )
    value = result.stdout.strip()
    if value in ("", "N/A"):
        raise ValueError(f"映像の長さを取得できません: {path}")
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"映像の長さが不正です: {path}")
    return seconds


def _merge_movie_from_list_path(list_path_mp4_sorted):
    expected = sum(video_duration(path) for path in list_path_mp4_sorted)
    output = Path(f"{calc_file_mtime(list_path_mp4_sorted[0]):%Y%m%d}.mp4")
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        manifest = Path(tmp) / "clips.txt"
        partial = Path(tmp) / "merged.mp4"
        with manifest.open("w", encoding="utf-8", newline="\n") as fp:
            for path in list_path_mp4_sorted:
                name = path.absolute().as_posix()
                if "\n" in name or "\r" in name:
                    raise ValueError("動画のパスに改行が含まれています")
                escaped = name.replace("'", "'\\''")
                fp.write(f"file '{escaped}'\n")

        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-n",
                "-loglevel",
                "error",
                "-xerror",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(manifest),
                "-c",
                "copy",
                str(partial),
            ],
            check=True,
        )
        if not partial.is_file() or not partial.stat().st_size:
            raise ValueError("結合した動画が空か存在しません")
        actual = video_duration(partial)
        # Audio padding can shift the next clip's starting timestamp.
        tolerance = min(0.1 * len(list_path_mp4_sorted), expected * 0.05)
        if abs(expected - actual) > tolerance:
            raise ValueError(
                f"動画の長さが一致しません: 入力 {expected:.3f}秒, 出力 {actual:.3f}秒"
            )
        while True:
            try:
                if os.name == "nt":
                    partial.rename(output)
                else:
                    os.link(partial, output)
                return output
            except FileExistsError:
                output = output.with_stem(output.stem + "_")


def main(path_data_dir):
    list_path_mp4 = [
        path.absolute()
        for path in path_data_dir.glob("*")
        if path.suffix.lower() == ".mp4" and path.is_file()
    ]
    if not list_path_mp4:
        raise FileNotFoundError(f"MP4がありません: {path_data_dir}")

    # ffmpegに与えるファイル一覧txtの作成
    list_path_mp4_sorted = sort_list_path_gopro_mp4(list_path_mp4=list_path_mp4)
    activity_number = count_activity_number_by_mtime_diff(
        list_path_mp4_sorted
    )  # 何種類あるか判断。1 or 2のみ想定
    # その種類の数に合わせてlistを分割

    # listの数に合わせて結合を実行
    if activity_number == 1:
        path_output_mp4 = _merge_movie_from_list_path(list_path_mp4_sorted)
        return [path_output_mp4]  # リストで返してその中身をuploadするようにする
    elif activity_number == 2:
        border_index = _get_border_index(list_path_mp4_sorted)

        path_output_mp4_first = _merge_movie_from_list_path(
            list_path_mp4_sorted[:border_index]
        )
        path_output_mp4_second = _merge_movie_from_list_path(
            list_path_mp4_sorted[border_index:]
        )
        return [path_output_mp4_first, path_output_mp4_second]
    else:
        raise ValueError


def get_path_data_dir():
    if os.name == "nt":
        path_data_dir = Path("D:/DCIM/DJI_001")
    elif os.name == "posix":
        path_data_dir = None
        for path_sd_dir in Path("/media/taikirq/").glob("*"):
            path_data_dir_candidate = path_sd_dir / "DCIM/DJI_001/"
            if path_data_dir_candidate.exists():
                path_data_dir = path_data_dir_candidate
        if path_data_dir is None:
            raise FileNotFoundError("data dir is not found")
    return path_data_dir


def run(path_data_dir):
    upload_video.get_authenticated_service()
    for output in main(path_data_dir):
        upload_video.main(path_upload_file=output)


if __name__ == "__main__":
    run(get_path_data_dir())
