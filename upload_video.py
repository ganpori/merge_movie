import argparse
import hashlib
import json
import os
import pickle
import tempfile
from pathlib import Path

from filelock import FileLock, Timeout
from google.auth.exceptions import GoogleAuthError, RefreshError
from google.auth.transport.requests import AuthorizedSession, Request
from google_auth_oauthlib.flow import InstalledAppFlow
from requests.exceptions import RequestException

from movie_runtime import STATE_DIR, Progress, UserError, cli, info
from youtube_transport import ExpiredSession, transfer

SCOPE = "https://www.googleapis.com/auth/youtube.upload"
TOKEN = Path("token.pickle")


def atomic_write(path: Path, data: bytes):
    with tempfile.TemporaryDirectory(dir=STATE_DIR) as tmp:
        staged = Path(tmp) / path.name
        with staged.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        staged.replace(path)


def authenticated_session():
    try:
        credentials = pickle.loads(TOKEN.read_bytes()) if TOKEN.exists() else None
        if credentials and credentials.expired and credentials.refresh_token:
            try:
                credentials.refresh(Request())
            except RefreshError:
                info("認証の有効期限が切れました。再ログインしてください。")
                credentials = None
        if not credentials or not credentials.valid:
            if not Path("client_secrets.json").is_file():
                raise UserError(
                    "Google OAuth の client_secrets.json を実行フォルダに置いてください。"
                )
            info("ブラウザで YouTube の投稿先アカウントを確認してください。")
            flow = InstalledAppFlow.from_client_secrets_file(
                "client_secrets.json", scopes=[SCOPE]
            )
            credentials = flow.run_local_server(port=0, timeout_seconds=300)
        atomic_write(TOKEN, pickle.dumps(credentials))
        return AuthorizedSession(credentials)
    except UserError:
        raise
    except Exception as exc:
        raise UserError(
            "Google 認証に失敗しました。通信、OAuth 設定、token.pickle を確認してください。"
        ) from exc


def fingerprint(path: Path):
    before = path.stat()
    if not path.is_file() or path.suffix.lower() != ".mp4" or not before.st_size:
        raise UserError("空でない MP4 ファイルを指定してください。")
    digest = hashlib.sha256()
    progress = Progress("動画の照合", before.st_size)
    with path.open("rb") as source:
        while block := source.read(4 * 1024**2):
            digest.update(block)
            progress.update(source.tell())
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise UserError(
            "照合中に動画が変更されました。書き込み完了後に再実行してください。"
        )
    progress.finish()
    return digest.hexdigest()


def read_record(record: Path):
    try:
        data = json.loads(record.read_bytes())
        if isinstance(data, dict) and len(data) == 1:
            for key in ("id", "uri"):
                if isinstance(data.get(key), str) and data[key].strip():
                    return data.get("id"), data.get("uri")
    except FileNotFoundError:
        return None, None
    except ValueError:
        pass
    raise UserError(
        "投稿履歴が破損しています。二重投稿を防ぐため停止しました。YouTube Studio を確認してください。"
    )


def upload_once(path: Path, record: Path, restart_expired: bool):
    video_id, uri = read_record(record)
    if video_id:
        info(f"投稿済みのためスキップ: {path.name} (ID {video_id})")
        return video_id

    if restart_expired and not uri:
        raise UserError(
            "再開履歴がないため新規送信を停止しました。指定した動画を確認してください。"
        )

    def save_uri(session_uri):
        atomic_write(record, json.dumps({"uri": session_uri}).encode())

    info(f"{'送信再開' if uri else '送信開始'}: {path.name} (公開)")
    try:
        with authenticated_session() as session:
            try:
                video_id = transfer(session, path, uri, save_uri)
            except ExpiredSession:
                if not uri or not restart_expired:
                    raise
                info("期限切れの送信を最初からやり直します。")
                video_id = transfer(session, path, None, save_uri)
    except GoogleAuthError as exc:
        raise UserError(
            "認証に失敗しました。Google アカウントの権限を確認してください。"
        ) from exc
    except RequestException as exc:
        raise UserError(
            "通信が中断されました。接続を確認し、同じ動画を指定して再実行してください。"
        ) from exc
    if not video_id:
        raise UserError("投稿結果が不明です。YouTube Studio を確認してください。")
    atomic_write(record, json.dumps({"id": video_id}).encode())
    info(f"投稿完了: {path.name} (ID {video_id})")
    return video_id


def main(path_upload_file=None, *, restart_expired=False):
    if path_upload_file is None:
        candidates = sorted(Path.cwd().glob("*.mp4"))
        if not candidates:
            raise UserError("投稿対象の MP4 がありません。")
        path_upload_file = candidates[-1]
    path = Path(path_upload_file)
    if not path.is_file():
        raise UserError(f"投稿する動画が見つかりません: {path.name}")
    STATE_DIR.mkdir(mode=0o700, exist_ok=True)
    record = STATE_DIR / f"{fingerprint(path)}.json"
    try:
        with FileLock(str(record.with_suffix(".lock")), timeout=0):
            return upload_once(path, record, restart_expired)
    except Timeout as exc:
        raise UserError("同じ動画を別のプロセスで送信中です。") from exc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="結合済みの動画を YouTube に公開投稿または再開"
    )
    parser.add_argument("video", nargs="?", type=Path)
    parser.add_argument(
        "--restart-expired",
        action="store_true",
        help="未投稿を確認した動画の再開期限が切れていれば新規送信",
    )
    args = parser.parse_args()
    if args.restart_expired and args.video is None:
        parser.error("--restart-expired には動画の指定が必要です")
    cli(lambda: main(args.video, restart_expired=args.restart_expired))
