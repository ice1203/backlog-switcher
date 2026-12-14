# 設計ドキュメント

## 目的

AI（Claude Code等）にBacklogを操作させる際、常時強い権限のユーザーで操作させるのは危険。
Grantedの `assume` と同じ手触りで「必要なプロジェクトに・必要な権限だけで・必要なときだけ」AI用仮想ユーザーを参加させるCLIを作り、AIの操作を最小権限に絞る。

## 権限モデルの前提

- Backlogでは「何ができるか（閲覧のみ/編集可）」は**ユーザーアカウント自体のスペースレベル設定**で決まり、プロジェクト単位で読取専用の指定はできない（公式ドキュメント確認済み）
- マスターユーザー（人間）がAPIで操作できるレバーは「**プロジェクトへの参加/除名**」のみ
- 強さの異なるAI用仮想ユーザーを2人用意し、**どちらを参加させるかで権限レベルを表現する**

| 仮想ユーザー | 種別 | 制限 | 用途 |
|---|---|---|---|
| reader | 一般ユーザー | 課題の閲覧のみ | `permission = read` |
| writer | 一般ユーザー | 制限なし | `permission = write` / `admin` |

- AI は Backlog MCP サーバーの OAuth で仮想ユーザーとして認可したトークンで操作する。トークンにスコープはないが、仮想ユーザーの能力が「参加状況」で絞られるため安全
- Backlog のプロジェクトへの参加には期限を設定できない（Add Project User の API は `userId` だけを受け取る）。期限切れの付与は bswitch が外す

## 認証

| 対象 | 方式 | トークンの保持 |
|---|---|---|
| マスターユーザー（参加・除名） | bswitch が OAuth 2.0 の認可コードグラントで認可する（ADR-011） | アクセストークンとリフレッシュトークンを OS のキーチェーンに保存し、bswitch が更新する |
| 仮想ユーザー（AI の操作） | Backlog MCP サーバーの OAuth モード（ADR-008 / ADR-009） | MCP サーバーが保持・更新する。bswitch は扱わない |

- bswitch はコマンドの実行中だけ `127.0.0.1:<oauth_callback_port>` でコールバックサーバーを立て、認可コードを受け取る
- 認可 URL とトークンエンドポイントへの POST は RFC 6749 4.1 / 6 に沿って組み立て、`state` は `secrets.token_urlsafe(32)` で作る
- 開発アプリのクライアント ID / シークレットは config に 1Password の参照（`op://`）で書き、認可・更新のときだけ `op read` で読む
- トークンの読み込み〜更新〜保存と `logout` の削除は、スペースごとのロックファイル（`~/.config/backlog-switcher/token-<space>.lock`）で排他にする。キーチェーンの項目はスペース単位のため、`BSWITCH_CONFIG` で別の場所の config を使っても同じロックを使う
- 定期実行の `enforce` はブラウザでの認可をせず、トークンを更新できなければエラーにする

## 権限レベル

| permission | 操作 |
|---|---|
| `read` | reader を参加させる |
| `write` | writer を参加させる |
| `admin` | writer を参加させ、さらにプロジェクト管理者フラグ付与を**試行**。API権限エラー時は write に縮退して警告表示 |

`admin` の縮退理由: プロジェクト管理者追加APIのドキュメント上の実行可能権限は「管理者」のみだが、UI上はプロジェクト管理者でもフラグを付けられるという実体験報告があり、API挙動は未確定。

## スコープ

### in-scope

- Python製CLI `bswitch`（サブコマンド: `switch` / `release` / `status` / `list` / `enforce` / `restore` / `check` / `logout` / `shell-init`）と、認可画面を振り分ける `bswitch-open-browser`
- TTL（自動解除）: 状態ファイル（`state.json`）に付与中のプロファイル・ユーザーID・期限を記録。認証情報は記録しない
- 遅延強制: `switch` / `release` / `status` / `enforce` は実行冒頭で期限切れの付与があれば自動解除
- 環境変数エクスポート（Granted風シェル統合）
- 設定ファイル `~/.config/backlog-switcher/config`（INI形式）
- モックによる単体テスト一式
- 実機E2Eテスト（環境変数 `BSWITCH_E2E_*` で指定したテスト用スペース・プロジェクトのみを対象）

### out-of-scope

- 本番スペースでの検証
- launchdタイマーの自動インストール（READMEに手動手順を書くのみ）
- 仮想ユーザーの作成・制限設定の自動化
- 複数スペースの同時管理
- リモートの MCP サーバーでの動作確認（`mcp_url` で接続先を変えられるところまで）

## 環境変数設計

入力と出力を完全分離する:

| 変数名 | 入力/出力 | 用途 |
|---|---|---|
| `BSWITCH_CONFIG` | 入力（任意） | configファイルパスの上書き |
| `BSWITCH_MCP_URL` | 出力専用 | switch / restore 成功後に config の `mcp_url` をセット。Claude Code の MCP サーバーの登録で参照する。bswitch自身は読まない |
| `BACKLOG_API_KEY` / `BACKLOG_SPACE` / `BACKLOG_DOMAIN` / `BACKLOG_PROJECT` | unset のみ | API キー方式の版 (v0.1.0) が設定した値をシェルに残さないため、switch / restore は `BACKLOG_API_KEY` を、release と付与がないときの restore は4つすべてを unset する |
| `BSWITCH_E2E` | 入力（任意） | `1` のときのみE2Eテストを実行 |

## シェル統合の仕組み

子プロセスは親シェルの環境変数を変更できないため、Grantedと同じシェル関数ラッパー方式を採用:

- `.zshrc` に `eval "$(command bswitch shell-init zsh)"` を書くと `bswitch` シェル関数が定義される
- バイナリが出力するexport/unset行をevalする
- 対話UI・通常メッセージはstderr、eval対象はstdoutへ分離

## bswitch check の仕様

`bswitch status` は Backlog API を複数回呼ぶため頻繁実行に向かない。
`check` は **Backlog API を一切呼ばず**、`state.json` の期限内の付与を JSON で出力する軽量コマンド。
SessionStart hook とステータスラインからの実行を想定している。

- 出力先は stderr（stdout はシェル関数の eval 対象のため空にする）
- 形式: `[{"profile": "...", "project": "...", "permission": "read", "expires_at": "<ISO8601> または null"}]`。キーの順は消費側との契約
- 期限内の付与がない場合: `[]`
- マスターのトークンを使わない

## bswitch restore の仕様

state.json に記録された期限内の付与がある場合に、`switch` と同じ export 行を、**Backlog API を呼ばずに**現在のシェルへ出力するコマンド。短縮形 `r` を持つ。
明示的に実行したときだけ動作し、shell-init 等から自動で呼び出さない。

1. `load_config()` / `load_state()` で設定と状態を読む（マスターのトークンは使わない。遅延強制も行わない）
2. 期限内の grant が0件なら、unset 行を stdout に出してから exit 1（期限切れの `BSWITCH_MCP_URL` をシェルに残さないため）
3. 1件以上なら `make_export_lines()` で export 行を stdout に出力する

state.json は変更しない（期限延長・記録の削除はしない）。

## --multi の仕様

- **read系とwrite/admin系の混在選択は不可**: MCP サーバーで認可する仮想ユーザーが1人に定まらないため。混在を検出したらエラーを表示し、何も付与せず終了（部分適用しない）
- write と admin の混在は可（どちらも writer）

## 技術制約

- Python 3.13+、uv管理（`pyproject.toml`）
- 依存は最小限: httpx（HTTP）、InquirerPy（対話UI）、keyring（キーチェーン）、configparser（INI・標準ライブラリ）
- 外部コマンド依存は1Password CLI（`op`）と、ブラウザを開く macOS の `open` のみ許可
- 型ヒント必須、ruffでlint/format

## 禁止事項

- トークン・クライアントシークレットをファイル・ログ・エラーメッセージ・テストコードに書き出さない（トークンの保存先はキーチェーンのみ）
- config定義外のプロジェクトに対する参加/除名操作をしない
- マスターユーザー自身のプロジェクト参加状態を変更しない
- 本ツールが呼ぶBacklog APIは「プロジェクトユーザー追加/削除/一覧・プロジェクト管理者追加/削除/一覧・ユーザー一覧・OAuth のトークンエンドポイント」のみ
- 単体テスト（pytestデフォルト実行）から実API・実キーチェーン・ソケットを使わない
- E2Eが操作してよいのは環境変数 `BSWITCH_E2E_SPACE` で指定したスペースの、環境変数 `BSWITCH_E2E_PROJECT` で指定したプロジェクトのみ
- E2E対象以外のスペースへは一切アクセスしない

## 判断指針

- 優先順位: **安全（誤って権限を広げない）> シンプルさ > 機能の豊富さ > 利便性**
- 既存のAWSプロファイル/Grantedの慣習に寄せる
- API呼び出しの失敗は「何をしようとして・どのプロジェクトで・何が返ったか」が分かるメッセージにする（トークンは伏せる）
- API呼び出しは安全に再実行可能にする（既に参加済みユーザーの追加、未参加ユーザーの除名で異常終了しない）
