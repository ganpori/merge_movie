import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import chdir
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import merge_movie as movie


class TestMerge(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(root))
        self.folder = Path("camera")
        self.folder.mkdir()
        self.a = self.folder / "A.MP4"
        self.b = self.folder / "B.MP4"

    def test_equal_times_keep_every_clip(self):
        for path in (self.b, self.a):
            path.touch()
            os.utime(path, (1700000000, 1700000000))
        self.assertEqual(
            movie.group_clips(self.folder), [[self.a.absolute(), self.b.absolute()]]
        )

    def test_no_clips(self):
        with self.assertRaisesRegex(movie.UserError, "MP4"):
            movie.main(self.folder)

    def test_bad_input(self):
        self.a.write_bytes(b"invalid")
        with self.assertRaisesRegex(movie.UserError, "映像"):
            movie.main(self.folder)
        self.assertEqual(self.a.read_bytes(), b"invalid")
        self.assertEqual(list(Path.cwd().glob("*.mp4")), [])

    def test_real_merge(self):
        self.folder = self.folder.rename("SD card's videos")
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=size=64x64:rate=10:duration=1",
                "-c:v",
                "mpeg4",
                str(self.folder / "A.MP4"),
            ],
            check=True,
        )
        a = self.folder / "A.MP4"
        b = self.folder / "B.MP4"
        shutil.copy2(a, b)
        old = Path(f"{datetime.fromtimestamp(a.stat().st_mtime):%Y%m%d}.mp4")
        old.write_bytes(b"original")
        [out] = movie.main(self.folder)
        self.assertEqual(old.read_bytes(), b"original")
        self.assertEqual(a.read_bytes(), b.read_bytes())
        self.assertAlmostEqual(movie.video_duration(out), 2.0, places=2)

    def test_upload_failure_preserves_files(self):
        self.a.write_bytes(b"source")
        other = self.folder / "metadata.txt"
        other.write_bytes(b"metadata")
        out = Path("merged.mp4")
        out.write_bytes(b"merged")
        with (
            patch.object(movie, "main", return_value=[out]),
            patch.object(movie.upload_video, "main", side_effect=RuntimeError),
        ):
            with self.assertRaises(RuntimeError):
                movie.run(self.folder)
        self.assertEqual(self.a.read_bytes(), b"source")
        self.assertEqual(other.read_bytes(), b"metadata")
        self.assertEqual(out.read_bytes(), b"merged")

    def test_partial_success_is_not_uploaded(self):
        self.a.write_bytes(b"source")

        def partial(manifest, target, duration):
            target.write_bytes(b"partial")

        with (
            patch.object(movie, "video_duration", side_effect=[10, 2]),
            patch.object(movie, "run_ffmpeg", side_effect=partial),
            patch.object(movie.upload_video, "main") as upload,
        ):
            with self.assertRaises(movie.UserError):
                movie.run(self.folder)
            upload.assert_not_called()
        self.assertEqual(list(Path.cwd().glob("*.mp4")), [])
        self.assertTrue(self.a.exists())

    def test_success_preserves_files(self):
        self.a.write_bytes(b"source")
        out = Path("merged.mp4")
        out.write_bytes(b"merged")
        with (
            patch.object(movie, "main", return_value=[out]),
            patch.object(movie.upload_video, "main") as upload,
        ):
            movie.run(self.folder)
            upload.assert_called_once_with(path_upload_file=out)
        self.assertEqual(self.a.read_bytes(), b"source")
        self.assertEqual(out.read_bytes(), b"merged")

    def test_ffmpeg_failure(self):
        self.a.write_bytes(b"invalid")
        with (
            patch.object(movie, "video_duration", return_value=1),
            patch.object(movie.upload_video, "main") as upload,
        ):
            with self.assertRaisesRegex(movie.UserError, "FFmpeg"):
                movie.run(self.folder)
            upload.assert_not_called()
        self.assertEqual(self.a.read_bytes(), b"invalid")
        self.assertEqual(list(Path.cwd().glob("*.mp4")), [])

    def test_empty_output(self):
        self.a.touch()
        with (
            patch.object(movie, "video_duration", return_value=1),
            patch.object(
                movie,
                "run_ffmpeg",
                side_effect=lambda manifest, target, duration: target.touch(),
            ),
            self.assertRaises(movie.UserError),
        ):
            movie.main(self.folder)
        self.assertEqual(list(Path.cwd().glob("*.mp4")), [])

    def test_card_selection(self):
        folder = self.folder / movie.CAMERA_DIR
        second = Path("second") / movie.CAMERA_DIR
        for path in (folder, second):
            path.mkdir(parents=True)
        with (
            patch.dict(os.environ, MERGE_MOVIE_INPUT=""),
            patch.object(
                movie, "storage_roots", return_value=[self.folder, Path("second")]
            ),
        ):
            with self.assertRaisesRegex(movie.UserError, "SDカード"):
                movie.get_path_data_dir()
            (folder / "a.mp4").touch()
            self.assertEqual(movie.get_path_data_dir(), folder.resolve())
            (second / "b.MP4").touch()
            with self.assertRaisesRegex(movie.UserError, "複数"):
                movie.get_path_data_dir()
            os.environ["MERGE_MOVIE_INPUT"] = str(second)
            self.assertEqual(movie.get_path_data_dir(), second)
            os.environ["MERGE_MOVIE_INPUT"] = "missing"
            with self.assertRaisesRegex(movie.UserError, "MERGE_MOVIE_INPUT"):
                movie.get_path_data_dir()

    def test_all_groups_count_for_space_check(self):
        for path, stamp in ((self.a, 1700000000), (self.b, 1700003601)):
            path.write_bytes(b"x")
            os.utime(path, (stamp, stamp))
        self.assertEqual(len(movie.group_clips(self.folder)), 2)
        with (
            patch.object(movie.shutil, "disk_usage") as usage,
            patch.object(movie, "merge_clips") as merge,
            patch.object(movie.upload_video, "main") as upload,
        ):
            usage.return_value.free = 64 * movie.MIB + 1
            with self.assertRaisesRegex(movie.UserError, "空き容量"):
                movie.run(self.folder)
            merge.assert_not_called()
            upload.assert_not_called()

    def test_hour_boundary_and_limit(self):
        for i, stamp in enumerate((1700000000, 1700003600, 1700007201, 1700010802)):
            path = self.folder / f"{i}.MP4"
            path.touch()
            os.utime(path, (stamp, stamp))
            if i == 1:
                self.assertEqual(len(movie.group_clips(self.folder)), 1)
        with self.assertRaisesRegex(movie.UserError, "3回"):
            movie.main(self.folder)

    def test_ffmpeg_progress(self):
        with (
            patch.object(movie.subprocess, "Popen") as popen,
            patch.object(movie, "Progress") as progress,
        ):
            process = popen.return_value
            process.stdout = ["out_time_us=N/A", "out_time_us=1500000", "progress=end"]
            process.wait.return_value = 0
            movie.run_ffmpeg(Path("clips.txt"), Path("merged.mp4"), 3)
            progress.return_value.update.assert_called_once_with(1.5)
            progress.return_value.finish.assert_called_once()
