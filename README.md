# merge_movie

DJIのSDカードからMP4を更新日時順に結合し、YouTubeへ投稿します。
元動画と結合した動画はどちらも残ります。

**通常実行すると、結合後にYouTubeへ公開設定（`public`）で送信します。**
投稿前の確認画面はありません。公開範囲と投稿先のチャンネルを確認してから実行してください。
[YouTube側の制限](https://developers.google.com/youtube/v3/docs/videos/insert)により非公開になる場合があります。

## 普段の使い方

セットアップ済みなら、SDカードを挿してPowerShellで次を実行します。

```powershell
cd C:\Users\hmyrw\repos\merge_movie
uv run --locked python merge_movie.py
```

動画、認証情報、履歴の基準はコマンドを実行したフォルダです。
毎回同じフォルダで実行してください。

1. Windowsではローカルドライブとリムーバブルドライブ、Linuxでは `/media` と `/run/media` 配下から、MP4のある `DCIM/DJI_001` を探します。候補が複数あれば停止します。
2. 直下のMP4を更新日時順、同時刻ならファイル名順に並べます。隣の動画と1時間を超えて離れていれば分割します。3グループ以上のときは停止します。
3. 全入力の合計サイズに、64 MiB または合計の1%の大きい方を加えた空き容量があるか確認します。
4. FFmpegで再エンコードせずに結合します。終了コード、出力サイズ、映像の長さを検証し、先頭動画の日付で `20261101.mp4` のように保存します。同名ファイルがあれば末尾に `_` を追加します。
5. 結合したファイルを照合し、未投稿なら送信します。タイトルは拡張子を除いたファイル名、カテゴリはスポーツです。結合中は処理倍率、照合・送信中は MiB/s と進捗率、残り時間の目安を表示します。

### 入力フォルダを指定する

自動検出できない場合やカードが複数ある場合は、MP4が入ったフォルダを指定します。保存先と同じフォルダは指定できません。

```powershell
$env:MERGE_MOVIE_INPUT = 'E:\DCIM\DJI_001'
uv run --locked python merge_movie.py
Remove-Item Env:MERGE_MOVIE_INPUT
```

## 中断したアップロードを再開する

結合済みのMP4があれば、SDカードを挿し直す必要はありません。PC再起動後も、元と同じ作業フォルダで対象の動画を指定します。

```powershell
uv run --locked python upload_video.py ".\20261101.mp4"
```

- 送信中の履歴があれば、[YouTubeの再開手順](https://developers.google.com/youtube/data/guides/using_resumable_upload_protocol)に従って受信位置を確認し、続きから8 MiBずつ送信します。一時的な通信障害では、進捗がない間に最大5回再試行します。
- 投稿済みなら動画IDを表示してスキップします。履歴がなければ新規投稿します。引数なしの `upload_video.py` は作業フォルダの `*.mp4` のうちファイル名順で最後のものを選ぶため、対象を明示するのがおすすめです。
- `merge_movie.py` を再実行すると結合からやり直します。投稿済みの内容でも結合ファイルが追加で残ります。
- 結合自体が中断されたときは、SDカードを接続して通常実行からやり直してください。

### 再開期限が切れたとき

HTTP 404 または 410 で停止したら、先に [YouTube Studio](https://studio.youtube.com/) で投稿済み・処理中の動画を確認します。
**投稿されていないことを確認できた場合だけ**、次を実行します。

```powershell
uv run --locked python upload_video.py ".\20261101.mp4" --restart-expired
```

保存済みの送信先が期限切れの場合だけ最初から送ります。投稿済みの履歴は上書きしません。再開履歴がなければ停止します。

## 初回セットアップ

1. [uv](https://docs.astral.sh/uv/getting-started/installation/) と [FFmpeg](https://ffmpeg.org/download.html) をインストールし、`ffmpeg` と `ffprobe` をPATHに追加します。
2. リポジトリ直下で次を実行します。Pythonの既定は3.15です。

```powershell
uv sync --locked
uv run --locked python -V
ffmpeg -version
ffprobe -version
```

3. [Google Cloud Console](https://console.cloud.google.com/) で YouTube Data API v3 を有効にし、OAuth同意画面とデスクトップアプリ用のOAuthクライアントを設定します。テスト中のプロジェクトなら使用するアカウントをテストユーザーに追加します。
4. クライアントのJSONをリポジトリ直下に `client_secrets.json` として保存します。初回送信時にブラウザで投稿先アカウントを選び、YouTubeへのアップロードを許可します。次回から `token.pickle` を再利用します。自分の環境で生成した信頼できるファイルだけを使用してください。

## ログと投稿履歴

| 場所 | 内容 |
|---|---|
| `.merge_movie/run.log` | 開始・完了時刻、結合結果、送信結果、再試行、エラー。約2 MBごとに切り替え、旧ログを3本保存 |
| `.merge_movie/<SHA-256>.json` | 送信中は再開用URL、成功後は動画ID |
| `.merge_movie/<SHA-256>.lock` | 同じ動画を同時に送信しないためのロック |

ファイルの全バイトが一致すれば、名前が違っても同じ動画と判定します。再エンコードやメタデータ変更で内容が変わると別の動画です。
履歴はローカルの作業フォルダ単位で、チャンネル間の区別はありません。導入前の投稿や別PCの投稿は照合できません。
履歴を消すと再開と重複判定ができなくなります。再開用URLや認証情報を含むため、`.merge_movie`、`token.pickle`、`client_secrets.json` は共有しないでください。

```powershell
Get-Content .merge_movie\run.log -Tail 30 -Encoding UTF8
```

## 困ったとき

| 状況 | 確認すること |
|---|---|
| 空き容量不足 | 表示された必要量と保存先の空きを確認します。結合済みなら送信だけ再開できます。 |
| 映像の長さが一致しない | 元動画が最後まで再生できるか、録画設定が途中で変わっていないか確認します。 |
| 認証エラー、HTTP 401 | OAuthクライアント、使用するGoogleアカウント、接続状態を確認します。 |
| HTTP 403、429 | チャンネルの投稿権限、APIの利用上限を確認します。 |
| 履歴の破損、投稿結果が不明 | 手動で履歴を消す前にYouTube Studioで投稿状況を確認します。 |

## 開発・テスト

```powershell
uv run --locked python -m unittest -v
uv run --locked ruff check .
uv run --locked ruff format --check .
```

テストでは一時フォルダと実際のFFmpegを使います。YouTube通信は模擬するため、認証情報や実物のSDカードは不要です。
