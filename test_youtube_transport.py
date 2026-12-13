import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from requests import Timeout

import youtube_transport as transport
from movie_runtime import UserError

URI = transport.ENDPOINT + "?upload_id=secret"


def response(status, headers=None, body=None):
    result = Mock(status_code=status, headers=headers or {})
    result.json.return_value = body
    return result


class TestTransport(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.mp4"
        self.path.write_bytes(b"abcdef")
        self.session = Mock()
        self.session.post.return_value = response(200, {"Location": URI})
        self.saved = Mock()
        self.enterContext(patch.object(transport.time, "sleep"))
        self.enterContext(patch.object(transport, "Progress"))
        self.enterContext(patch.object(transport, "info"))
        self.done = response(201, body={"id": "video"})

    def upload(self, uri=URI):
        return transport.transfer(self.session, self.path, uri, self.saved)

    def test_chunks_and_checkpoint(self):
        self.session.put.side_effect = [
            response(308, {"Range": "bytes=0-3"}),
            self.done,
        ]
        with patch.object(transport, "CHUNK_SIZE", 4):
            self.assertEqual(self.upload(None), "video")
        self.saved.assert_called_once_with(URI)
        first, last = self.session.put.call_args_list
        self.assertEqual(first.kwargs["data"], b"abcd")
        self.assertEqual(first.kwargs["headers"]["Content-Range"], "bytes 0-3/6")
        self.assertEqual(last.kwargs["data"], b"ef")
        self.assertEqual(last.kwargs["headers"]["Content-Range"], "bytes 4-5/6")
        self.assertFalse(first.kwargs["allow_redirects"])
        self.assertFalse(self.session.post.call_args.kwargs["allow_redirects"])

    def test_checkpoint_error_stops_before_video(self):
        self.saved.side_effect = OSError()
        with self.assertRaises(OSError):
            self.upload(None)
        self.session.put.assert_not_called()

    def test_resume_after_restart(self):
        self.session.put.side_effect = [
            response(308, {"Range": "bytes=0-1"}),
            self.done,
        ]
        self.assertEqual(self.upload(), "video")
        self.session.post.assert_not_called()
        probe, last = self.session.put.call_args_list
        self.assertEqual(probe.kwargs["data"], b"")
        self.assertEqual(probe.kwargs["headers"]["Content-Range"], "bytes */6")
        self.assertEqual(last.kwargs["data"], b"cdef")
        transport.Progress.return_value.resume.assert_called_once_with(2)

    def test_lost_final_response_never_reposts(self):
        self.session.put.side_effect = [Timeout(URI), self.done]
        self.assertEqual(self.upload(None), "video")
        self.session.post.assert_called_once()
        self.assertEqual(self.session.put.call_args.kwargs["data"], b"")

    def test_retry_only_unconfirmed_bytes(self):
        self.session.put.side_effect = [
            response(503),
            response(308, {"Range": "bytes=0-2"}),
            self.done,
        ]
        self.assertEqual(self.upload(None), "video")
        self.assertEqual(
            [call.kwargs["data"] for call in self.session.put.call_args_list],
            [b"abcdef", b"", b"def"],
        )

    def test_bounded_retries_on_no_progress(self):
        self.session.put.return_value = response(308)
        with self.assertRaises(UserError):
            self.upload(None)
        self.assertEqual(self.session.put.call_count, 2 * transport.MAX_RETRIES + 1)
        self.session.post.assert_called_once()

    def test_bad_or_expired_session_never_reposts(self):
        for result in [
            response(404),
            response(410),
            response(401),
            response(201),
            response(308, {"Range": "bytes=0-99"}),
        ]:
            with self.subTest(result=result):
                self.session.put.return_value = result
                with self.assertRaises(UserError) as exc:
                    self.upload()
                self.assertNotIn(URI, str(exc.exception))
                self.session.post.assert_not_called()

    def test_untrusted_session_never_receives_video(self):
        for uri in [
            URI.replace("https:", "http:"),
            URI.replace(".com/", ".com@example.org/"),
            "",
        ]:
            with self.assertRaises(UserError):
                self.upload(uri)
        self.session.put.assert_not_called()
        self.session.post.assert_not_called()

    def test_only_expired_session_allows_manual_restart(self):
        for status in (404, 410):
            self.session.put.return_value = response(status)
            with self.assertRaises(transport.ExpiredSession):
                self.upload()
        for status in (401, 403):
            self.session.put.return_value = response(status)
            with self.assertRaises(UserError) as exc:
                self.upload()
            self.assertNotIsInstance(exc.exception, transport.ExpiredSession)
        self.session.post.assert_not_called()
