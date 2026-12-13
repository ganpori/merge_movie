import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import chdir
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
            movie.sort_list_path_gopro_mp4([self.b, self.a]), [self.a, self.b]
        )

    def test_no_clips(self):
        with self.assertRaises(FileNotFoundError):
            movie.main(self.folder)

    def test_bad_input(self):
        self.a.write_bytes(b"invalid")
        with self.assertRaises(subprocess.CalledProcessError):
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
        old = Path(f"{movie.calc_file_mtime(a):%Y%m%d}.mp4")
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
            patch.object(movie.upload_video, "get_authenticated_service"),
            patch.object(movie.upload_video, "main", side_effect=RuntimeError),
        ):
            with self.assertRaises(RuntimeError):
                movie.run(self.folder)
        self.assertEqual(self.a.read_bytes(), b"source")
        self.assertEqual(other.read_bytes(), b"metadata")
        self.assertEqual(out.read_bytes(), b"merged")

    def test_partial_success_is_not_uploaded(self):
        self.a.write_bytes(b"source")

        def partial(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"partial")

        with (
            patch.object(movie, "video_duration", side_effect=[10, 2]),
            patch.object(movie.subprocess, "run", side_effect=partial),
            patch.object(movie.upload_video, "get_authenticated_service"),
            patch.object(movie.upload_video, "main") as upload,
        ):
            with self.assertRaises(ValueError):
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
            patch.object(movie.upload_video, "get_authenticated_service"),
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
            patch.object(movie.upload_video, "get_authenticated_service"),
            patch.object(movie.upload_video, "main") as upload,
        ):
            with self.assertRaises(subprocess.CalledProcessError) as error:
                movie.run(self.folder)
            self.assertEqual(error.exception.cmd[0], "ffmpeg")
            upload.assert_not_called()
        self.assertEqual(self.a.read_bytes(), b"invalid")
        self.assertEqual(list(Path.cwd().glob("*.mp4")), [])

    def test_empty_output(self):
        self.a.touch()
        with (
            patch.object(movie, "video_duration", return_value=1),
            patch.object(
                movie.subprocess,
                "run",
                side_effect=lambda cmd, **kwargs: Path(cmd[-1]).touch(),
            ),
            self.assertRaises(ValueError),
        ):
            movie.main(self.folder)
        self.assertEqual(list(Path.cwd().glob("*.mp4")), [])
