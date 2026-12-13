"""YouTube Data API の再開可能アップロード。進捗はサーバーの受信位置を使う。"""

import re
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from google.auth.exceptions import TransportError
from google.auth.transport.requests import AuthorizedSession
from requests import RequestException, Response

from movie_runtime import Progress, UserError, info

ENDPOINT = "https://www.googleapis.com/upload/youtube/v3/videos"
CHUNK_SIZE = 8 * 1024 * 1024
MAX_RETRIES = 5
TRANSIENT = {408, 429, 500, 502, 503, 504}
NETWORK_ERRORS = (RequestException, TransportError)


class ExpiredSession(UserError):
    """A saved session is no longer available on YouTube."""


def _check_uri(uri: str) -> None:
    try:
        url = urlsplit(uri)
        if (
            url.scheme == "https"
            and url.netloc in {"www.googleapis.com", "youtube.googleapis.com"}
            and url.path == "/upload/youtube/v3/videos"
            and url.query
        ):
            return
    except ValueError:
        pass
    raise UserError("YouTube の再開先を確認できません。送信を停止しました。")


def _http_error(status: int, *, uploading: bool = False) -> UserError:
    hint = {
        400: "動画の形式やタイトルを確認してください。",
        401: "Google アカウントを再認証してください。",
        403: "チャンネルの権限と API の利用上限を確認してください。",
        404: "再開期限が切れた可能性があります。YouTube Studio で投稿状況を確認してください。",
        410: "再開期限が切れました。YouTube Studio で投稿状況を確認してください。",
        429: "利用上限に達しました。時間をおいて再実行してください。",
    }.get(status, "YouTube の投稿状況を確認してください。")
    error = ExpiredSession if uploading and status in (404, 410) else UserError
    return error(f"YouTube API エラー (HTTP {status})。{hint}")


def _start(session: AuthorizedSession, path: Path, size: int) -> str:
    try:
        response = session.post(
            ENDPOINT,
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": "video/mp4",
            },
            json={
                "snippet": {"title": path.stem, "description": "", "categoryId": "17"},
                "status": {"privacyStatus": "public"},
            },
            timeout=(10, 60),
            allow_redirects=False,
        )
    except NETWORK_ERRORS:
        raise UserError(
            "YouTube に接続できません。接続を確認して再実行してください。"
        ) from None
    if response.status_code != 200:
        raise _http_error(response.status_code)
    return response.headers.get("Location", "")


def _accepted_bytes(response: Response, size: int) -> int:
    value = response.headers.get("Range")
    if value is None:
        return 0
    match = re.fullmatch(r"bytes=0-([0-9]{1,20})", value)
    if not match or int(match[1]) + 1 >= size:
        raise UserError("YouTube の受信位置を確認できません。再実行してください。")
    return int(match[1]) + 1


def _video_id(response: Response) -> str:
    try:
        video_id = response.json()["id"]
        if isinstance(video_id, str) and re.fullmatch(r"[A-Za-z0-9_-]+", video_id):
            return video_id
    except (ValueError, KeyError, TypeError):
        pass
    raise UserError("動画 ID が不明です。YouTube Studio で投稿状況を確認してください。")


def _put(
    session: AuthorizedSession, uri: str, content_range: str, data: bytes
) -> Response | None:
    try:
        return session.put(
            uri,
            data=data,
            headers={
                "Content-Range": content_range,
                "Content-Type": "video/mp4",
                "Content-Length": str(len(data)),
            },
            timeout=(10, 180),
            allow_redirects=False,
        )
    except NETWORK_ERRORS:
        return None


def _retry_after(response: Response | None) -> int:
    if response is None:
        return 0
    value = response.headers.get("Retry-After", "")
    if not value.isdecimal():
        return 0
    if len(value) > 3 or int(value) > 120:
        raise UserError(
            "YouTube から待機を求められました。時間をおいて再実行してください。"
        )
    return int(value)


def transfer(
    session: AuthorizedSession,
    path: Path,
    uri: str | None,
    save_uri: Callable[[str], None],
) -> str:
    size = path.stat().st_size
    if not size:
        raise UserError("空のファイルはアップロードできません。")
    probe = uri is not None
    if uri is None:
        uri = _start(session, path, size)
    _check_uri(uri)
    if not probe:
        save_uri(uri)

    progress = Progress("アップロード", size)
    if not probe:
        progress.update(0)
    offset = retries = 0
    with path.open("rb") as source:
        while True:
            # A zero-byte PUT asks YouTube how much of the last request arrived.
            if probe:
                data = b""
                content_range = f"bytes */{size}"
            else:
                source.seek(offset)
                length = min(CHUNK_SIZE, size - offset)
                data = source.read(length)
                if len(data) != length:
                    raise UserError("アップロード中に動画のサイズが変わりました。")
                content_range = f"bytes {offset}-{offset + length - 1}/{size}"
            response = _put(session, uri, content_range, data)
            status = response.status_code if response is not None else None
            if status in (200, 201):
                video_id = _video_id(response)
                progress.finish()
                return video_id
            if status is not None and status != 308 and status not in TRANSIENT:
                raise _http_error(status, uploading=True)

            delay = _retry_after(response)
            if status == 308:
                accepted = _accepted_bytes(response, size)
                if accepted < offset or (not probe and accepted > offset + len(data)):
                    raise UserError("YouTube の受信位置が送信範囲と一致しません。")
                if accepted > offset:
                    retries = 0
                if probe or accepted > offset:
                    offset = accepted
                    if probe:
                        progress.resume(offset)
                    else:
                        progress.update(offset)
                    probe = False
                    if delay:
                        time.sleep(delay)
                    continue

            if retries >= MAX_RETRIES:
                raise UserError(
                    "送信を中断しました。通信状態を確認し、同じ動画で再実行してください。"
                )
            delay = max(delay, 2**retries)
            retries += 1
            info(
                f"送信の再試行 {retries}/{MAX_RETRIES}。{delay} 秒後に受信位置を確認します。"
            )
            time.sleep(delay)
            probe = True
