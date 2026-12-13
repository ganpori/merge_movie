import hashlib
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from filelock import FileLock

import upload_video as upload
from movie_runtime import STATE_DIR, Progress, UserError, cli
from youtube_transport import ExpiredSession

URI = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=PRIVATE"


class TestUpload(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.console = self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(redirect_stderr(self.console))
        self.path = Path("video.mp4")
        self.path.write_bytes(b"1234")
        self.record = STATE_DIR / (hashlib.sha256(b"1234").hexdigest() + ".json")
        self.real_auth = upload.authenticated_session
        self.auth = self.enterContext(patch.object(upload, "authenticated_session"))
        self.session = self.auth.return_value.__enter__.return_value

    def test_restart_then_skip_renamed(self):
        self.session.post.return_value = MagicMock(
            status_code=200, headers={"Location": URI}
        )
        self.session.put.side_effect = KeyboardInterrupt
        with self.assertRaises(SystemExit) as exit:
            cli(lambda: upload.main(self.path))
        self.assertEqual(exit.exception.code, 130)
        self.assertEqual(json.loads(self.record.read_bytes()), {"uri": URI})

        self.session.reset_mock()
        complete = MagicMock(status_code=201)
        complete.json.return_value = {"id": "done"}
        self.session.put.side_effect = [
            MagicMock(status_code=308, headers={"Range": "bytes=0-1"}),
            complete,
        ]
        cli(lambda: upload.main(self.path))
        self.session.post.assert_not_called()
        probe, tail = self.session.put.call_args_list
        self.assertEqual(probe.kwargs["headers"]["Content-Range"], "bytes */4")
        self.assertEqual(tail.kwargs["data"], b"34")
        self.assertEqual(json.loads(self.record.read_bytes()), {"id": "done"})
        self.auth.reset_mock()
        renamed = self.path.rename("other.mp4")
        self.assertEqual(upload.main(renamed), "done")
        self.auth.assert_not_called()
        log = (STATE_DIR / "run.log").read_text(encoding="utf-8")
        self.assertIn("中断", log)
        self.assertIn("投稿完了", log)
        self.assertNotIn("PRIVATE", log + self.console.getvalue())

    def test_corrupted_record_blocks_send(self):
        STATE_DIR.mkdir()
        self.record.write_text("{}")
        with self.assertRaises(UserError):
            upload.main(self.path)
        self.auth.assert_not_called()

    def test_concurrent_send_blocked(self):
        STATE_DIR.mkdir()
        with (
            FileLock(str(self.record.with_suffix(".lock"))),
            self.assertRaises(UserError),
        ):
            upload.main(self.path)
        self.auth.assert_not_called()

    def test_expired_requires_explicit_restart(self):
        STATE_DIR.mkdir()
        self.record.write_text(json.dumps({"uri": URI}))
        self.session.put.return_value = MagicMock(status_code=404)
        with self.assertRaises(ExpiredSession):
            upload.main(self.path)
        self.session.post.assert_not_called()
        with patch.object(
            upload, "transfer", side_effect=[ExpiredSession("expired"), "new"]
        ) as send:
            self.assertEqual(upload.main(self.path, restart_expired=True), "new")
            self.assertIsNone(send.call_args.args[2])

    def test_progress_from_resume(self):
        with patch("movie_runtime.time.monotonic", side_effect=[0, 1, 1, 3]):
            p = Progress("送信", 10 * 2**20)
            p.resume(4 * 2**20)
            p.update(6 * 2**20)
        self.assertIn("60.0%  1.0 MiB/s  残り 0:00:04", self.console.getvalue())

    def test_no_secrets_in_error_log(self):
        with self.assertRaises(SystemExit):
            cli(MagicMock(side_effect=RuntimeError(URI)))
        self.assertNotIn(
            "PRIVATE",
            (STATE_DIR / "run.log").read_text(encoding="utf-8")
            + self.console.getvalue(),
        )

    def test_restart_without_record_never_posts(self):
        with self.assertRaises(UserError):
            upload.main(self.path, restart_expired=True)
        self.auth.assert_not_called()

    def test_missing_oauth_file(self):
        with self.assertRaisesRegex(UserError, "client_secrets"):
            self.real_auth()
