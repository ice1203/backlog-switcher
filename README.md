# bswitch

Backlog権限スイッチャーCLI。Grantedの `assume` と同じ手触りで、「必要なプロジェクトに・必要な権限だけで・必要なときだけ」仮想ユーザー（サービスアカウント）をプロジェクトへ参加させる個人用ツールです。

## 1. 概要

Backlogでは「何ができるか（閲覧のみ/編集可）」はユーザーアカウント自体のスペースレベル設定で決まり、プロジェクト単位で読取専用の指定はできません。マスターユーザー（人間）がAPIで操作できるレバーは「プロジェクトへの参加/除名」だけです。

そこで強さの異なる仮想ユーザー（サービスアカウント）を2つ用意し、**どちらを参加させるかで権限レベルを表現**します。

| 仮想ユーザー | 種別 | 制限 | 用途 |
|---|---|---|---|
| reader | 一般ユーザー | 課題の閲覧のみ | `permission = read` |
| writer | 一般ユーザー | 制限なし | `permission = write` / `admin` |

`bswitch switch <profile>` を実行すると:

1. config定義済みの**全プロジェクト**から両仮想ユーザーを除名（排他動作）
2. 対象プロジェクトへ、permissionに応じた仮想ユーザーだけを参加させる
3. 現在のシェルに `BSWITCH_MCP_URL` (MCP サーバーの接続先) を反映する

参加・除名はマスターユーザーとして Backlog API を呼んで行います。マスターユーザーは bswitch が OAuth で認証し、トークンを OS のキーチェーンに保存します。API キーは使いません。

仮想ユーザーは Backlog MCP サーバーの OAuth で認証します。OAuth のトークンにはスコープがなく、認可した仮想ユーザーの権限をすべて持ちますが、仮想ユーザーにできることは「参加しているプロジェクト」で絞られるため、強い権限のユーザーで AI に操作させるより安全になります。

### 1.1 Claude Code から Backlog を操作する仕組み

Claude Code からは、Backlog 公式の MCP サーバーを OAuth モードで動かして Backlog を操作します。仮想ユーザーの参加・除名は bswitch が行い、MCP サーバーは仮想ユーザーとして認可されたトークンで Backlog を操作します。Claude Code の環境変数 `BROWSER` に bswitch 同梱の `bswitch-open-browser` を設定しておくと、MCP の認可画面は、そのとき付与中の仮想ユーザーの Chrome プロファイルで開きます。付与がないときは認可画面を開かないため、マスターユーザーとして認可されることはありません。

MCP サーバーの接続先は、`bswitch switch` がシェルに設定する環境変数 `BSWITCH_MCP_URL` で Claude Code に登録します。`bswitch switch` を実行したシェルで起動した Claude Code だけが MCP サーバーにつながり、それ以外のターミナルで起動した Claude Code からは Backlog を操作できません。

```mermaid
sequenceDiagram
    actor 人 as 利用者
    box 手元の Mac
        participant bswitch
        participant Claude as Claude Code
        participant Browser as Chrome<br/>(仮想ユーザー用プロファイル)
        participant MCP as Backlog MCP サーバー<br/>(Docker, localhost:3333)
    end
    box インターネット
        participant Backlog as Backlog スペース
    end

    人->>bswitch: bswitch switch customer-a
    bswitch->>Backlog: マスターとして、仮想ユーザーを<br/>プロジェクトに参加させる
    bswitch->>人: このシェルに BSWITCH_MCP_URL を設定

    人->>Claude: 同じシェルで claude を起動し /mcp で認証
    Claude->>Browser: 認可画面を開く (bswitch-open-browser が<br/>付与中の仮想ユーザーのプロファイルを選ぶ)
    人->>Browser: 仮想ユーザーとして許可
    Browser->>MCP: 認可コード
    MCP->>Backlog: トークンを取得 (仮想ユーザー)

    人->>Claude: 「課題を一覧して」
    Claude->>MCP: MCP ツールを呼ぶ
    MCP->>Backlog: 仮想ユーザーとして API を呼ぶ<br/>(参加中のプロジェクトだけ見える)
```

bswitch は、どの仮想ユーザー (reader / writer) をどのプロジェクトに参加させるかをコントロールします。AI は MCP サーバーを通じて、MCP サーバーで認可した (ログインした) 仮想ユーザーとして Backlog を操作します。どの仮想ユーザーで認可するかによって、AI が操作できる範囲が変わります。

仕様の詳細と出典は [docs/api.md](docs/api.md) の「OAuth 2.0」を参照してください。

## 2. セットアップ手順

### 2.1 インストール

**推奨: リポジトリをクローンせずにインストール**

```bash
uv tool install git+https://github.com/ice1203/backlog-switcher
```

**更新**

```bash
uv tool install --reinstall git+https://github.com/ice1203/backlog-switcher
```

以後 `bswitch` コマンドをPATH上のどこからでも直接実行できます。

```bash
bswitch list
bswitch switch customer-a
```

**開発用: editable install**

```bash
cd /path/to/backlog-switcher
uv tool install -e .
```

ソースコードを変更すればすぐ反映されます。

### 2.2 Chrome プロファイルと開発アプリの準備

1. 仮想ユーザー (reader / writer) ごとに Chrome プロファイルを作り、それぞれの仮想ユーザーで Backlog スペースにログインする
2. Backlog Developer サイト (https://backlog.com/developer/applications/) で MCP サーバー用の開発アプリを登録し、Client ID と Client Secret を 1Password に保存する

   <details>
   <summary>登録画面の入力内容</summary>

   「Manage application」から Nulab アカウントでログインし、「Register new application」で次を入力して「Create」を押します。

   - Redirect URI: `http://localhost:3333/callback`
   - Application name: Backlog の許可画面に表示される名前。自分のアプリとわかる名前にする
   - 言語欄は English と日本語のどちらか一方を残し、「Set this language as a default」で既定にする

   Client Secret はパスワードと同様に扱います。外部に出た場合は再発行してください。

   </details>

3. 同じ画面で、bswitch 用の開発アプリを MCP サーバー用とは別に登録し、Client ID と Client Secret を 1Password に保存する。bswitch がマスターユーザーの認可を受け取るためのアプリです

   - Redirect URI: `http://localhost:5034/callback` (ポートを変えるときは、config の `oauth_callback_port` も同じ値にします)
   - Application name: 例 `bswitch (自分の名前)`

   開発アプリに登録できる Redirect URI は1つで、MCP サーバーの `/callback` とはポートも異なるため、MCP サーバー用のアプリとは分けます。

### 2.3 config作成

`~/.config/backlog-switcher/config`（INI形式）を作成します。パスは環境変数 `BSWITCH_CONFIG` で上書き可能です。

```ini
[default]
space = your-space.backlog.jp      ; スペースのホスト名
writer_user = svc-writer@example.com   ; 制限なし仮想ユーザー（メールアドレスまたは数値ID）
reader_user = svc-reader@example.com   ; 「課題の閲覧のみ」仮想ユーザー（同上）
writer_browser_profile = Profile 2     ; writer で認可画面を開く Chrome のプロファイル。MCP サーバーの認可に必須
reader_browser_profile = Profile 3     ; reader で認可画面を開く Chrome のプロファイル（同上）
mcp_url = http://localhost:3333/mcp    ; 任意。MCP サーバーの接続先（省略時はこの値）
default_duration = 8h       ; 任意。--duration未指定時の有効期限（未設定なら8h）
oauth_client_id_ref = op://<保管庫>/<項目>/client_id         ; bswitch 用の開発アプリの Client ID の 1Password の参照
oauth_client_secret_ref = op://<保管庫>/<項目>/client_secret ; 同じく Client Secret の参照
oauth_callback_port = 5034  ; 任意。マスターの認可を受け取るポート（省略時はこの値）

[profile customer-a]
project = CUSTOMER_A        ; Backlogプロジェクトキー
permission = read           ; read | write | admin

[profile customer-b]
project = CUSTOMER_B
permission = write
```

- `writer_user` と `reader_user` は、少なくとも一方を設定します。片方だけのときは、その権限のプロファイルだけを使えます
- `writer_browser_profile` / `reader_browser_profile` には、仮想ユーザーでログインした Chrome プロファイルのディレクトリ名を書きます。ディレクトリ名は、対象のプロファイルで `chrome://version` を開き、「プロフィール パス」の末尾で確認します
- `mcp_url` は `http://` または `https://` で始まる URL で書きます。MCP サーバーの接続先が `http://localhost:3333/mcp` 以外のとき (リモートの MCP サーバーを使うときなど) に書きます。`bswitch switch` はこの値を `BSWITCH_MCP_URL` に設定し、`bswitch-open-browser` はこの URL のホストを MCP サーバーとして扱います
- `oauth_client_id_ref` / `oauth_client_secret_ref` は、`op://` で始まる 1Password の参照で書きます（値そのものは書けません）。bswitch は、マスターユーザーの認可とトークンの更新のときだけ `op read` で読みます。`list` / `restore` / `check` など Backlog API を呼ばないコマンドは、この2つがなくても動きます

configが存在しない場合、`bswitch` はサンプルconfigをstderrに表示して終了します（自動生成はしません）。

### 2.4 マスターユーザーの認可

`bswitch status` を実行すると、既定のブラウザで Backlog の認可画面が開きます。マスターユーザー（人間）として許可すると、bswitch はトークンを受け取り、状態を表示します。

```bash
bswitch status
# → ブラウザでマスターユーザーとして認可してください: https://your-space.backlog.jp/OAuth2AccessRequest.action?...
```

- 受け取ったアクセストークンとリフレッシュトークンは、OS のキーチェーン（サービス名 `bswitch`、アカウント名はスペースのホスト名）に保存します。config・state.json・環境変数には書きません
- アクセストークン（有効期間1時間）が切れたら、bswitch がリフレッシュトークンで更新します。更新できないとき（リフレッシュトークンが無効になったときなど）は、`switch` / `release` / `status` が認可画面を開き直します
- 認可を待つ間だけ、bswitch は `localhost:5034`（`oauth_callback_port`）で待ち受けます。5分以内に許可しないとエラーで終了します
- 認可画面で拒否しても、Backlog は bswitch に結果を返しません。許可しない場合は、ターミナルで Ctrl+C を押して中断します
- 保存したトークンは `bswitch logout` で削除できます

### 2.5 シェル統合の追記

`.zshrc` に以下を追記します（詳細は「4. シェル統合のセットアップ手順」）。

```zsh
eval "$(command bswitch shell-init zsh)"
```

### 2.6 MCP サーバーと Claude Code の設定

1. 公式の MCP サーバーを OAuth モードで起動する準備をする (env ファイルと `~/.zshrc` の関数)

   <details>
   <summary>env ファイルと起動・停止用の関数</summary>

   `~/.config/backlog-mcp/env` を作り、`chmod 600` にします。値は 1Password の参照で書きます。

   ```bash
   MCP_TRANSPORT=http
   MCP_HTTP_HOST=0.0.0.0
   MCP_HTTP_ALLOWED_HOSTS=localhost
   MCP_SERVER_BASE_URL=http://localhost:3333
   BACKLOG_DOMAIN=example.backlog.jp
   BACKLOG_OAUTH_CLIENT_ID=op://<保管庫>/<項目>/client_id
   BACKLOG_OAUTH_CLIENT_SECRET=op://<保管庫>/<項目>/client_secret
   ENABLE_TOOLSETS=issue,project
   ```

   `MCP_HTTP_HOST=0.0.0.0` は、どこからでも接続を受ける設定です (Docker で動かすために必要です)。次の関数で起動すると `-p 127.0.0.1:3333:3333` で接続元をこの Mac に絞るため、外部からは接続できません。

   `MCP_HTTP_ALLOWED_HOSTS` は、MCP サーバーが受け付ける接続先のホスト名 (リクエストの Host ヘッダー) を決める設定です。Mac のブラウザや Claude Code は `http://localhost:3333` に接続するため、`localhost` を指定します。これ以外のホスト名で届いたリクエストは拒否されます。悪意のある Web ページからブラウザ経由で MCP サーバーを操作される攻撃 (DNS リバインディング) を防ぐためのもので、`0.0.0.0` で待ち受けるときは実質必須です。ポート番号は見ないため、`localhost:3333` を書く必要はありません。

   `~/.zshrc` に次の関数を追記します。イメージは OAuth モードに対応した v0.12.0 以降を、ダイジェストで固定してください。

   ```zsh
   # Backlog MCP Server (公式, OAuth モード) の起動と停止
   backlog-mcp-up() {
     if [ "$(docker inspect -f '{{.State.Running}}' backlog-mcp 2>/dev/null)" = "true" ]; then
       echo "backlog-mcp is already running"
       return 0
     fi
     docker rm -f backlog-mcp >/dev/null 2>&1
     env -u BACKLOG_OAUTH_CLIENT_ID -u BACKLOG_OAUTH_CLIENT_SECRET op run --env-file="$HOME/.config/backlog-mcp/env" -- docker run -d --rm --name backlog-mcp -p 127.0.0.1:3333:3333 -e MCP_TRANSPORT -e MCP_HTTP_HOST -e MCP_HTTP_ALLOWED_HOSTS -e MCP_SERVER_BASE_URL -e BACKLOG_DOMAIN -e BACKLOG_OAUTH_CLIENT_ID -e BACKLOG_OAUTH_CLIENT_SECRET -e ENABLE_TOOLSETS ghcr.io/nulab/backlog-mcp-server@sha256:<ダイジェスト>
   }
   backlog-mcp-down() { docker stop backlog-mcp; }
   backlog-mcp-logs() { docker logs -f backlog-mcp; }
   ```

   - すでに起動していれば何もしません。停止したコンテナが残っていれば削除してから起動します (同じ名前のコンテナがあると `docker run` が失敗するため)
   - `env -u` で、シェルにある同じ名前の変数 (Backlog CLI の bee も `BACKLOG_OAUTH_CLIENT_ID` / `BACKLOG_OAUTH_CLIENT_SECRET` を使います) を外してから起動します。コンテナには env ファイルの値だけが渡ります。シェルの値はそのまま残ります

   </details>

2. Claude Code の `~/.claude/settings.json` の `env` に `BROWSER` を設定する (既存の `env` があれば要素として追記します)

   ```json
   "env": {
     "BROWSER": "bswitch-open-browser"
   }
   ```

3. Claude Code に MCP サーバーを登録する

   ```bash
   claude mcp add --transport http --scope user backlog-oauth '${BSWITCH_MCP_URL}'
   ```

   URL には `bswitch switch` が設定する環境変数 `BSWITCH_MCP_URL` を書きます。Claude Code は起動するたびに、起動したシェルの値で `${BSWITCH_MCP_URL}` を置き換えます。シングルクォートで囲むのは、登録する時点でシェルが変数を展開しないようにするためです。`bswitch switch` を実行していないシェルでは URL が置き換わらず、`/mcp` に `'url' is not a valid URL` と表示されて `backlog-oauth` はつながりません

4. MCP サーバーを起動する。一度起動すれば、停止するか Mac を再起動するまで動き続けます

   ```bash
   backlog-mcp-up
   ```

## 3. 使い方

`bswitch` の対話UI・警告・エラー・`list`/`status` の表示結果はすべてstderrに出力されます。stdoutには（シェル関数がevalする）export/unset行のみが出力されます。

### 3.1 基本フロー

```bash
# どんなプロファイルがあるか確認
bswitch list
```

```bash
# プロジェクトAを読み取り専用で操作したい
bswitch switch customer-a-read

# → reader が CUSTOMER_A に参加する
# → BSWITCH_MCP_URL に MCP サーバーの接続先がセットされる
# → 同じシェルで起動した Claude Code は、MCP サーバーを通じて reader として Backlog を操作する
```

```bash
# 書き込みが必要になった → 切り替え
bswitch switch customer-a-write

# → 自動で reader が除名され、writer が参加する（排他動作）
# → Claude Code の /mcp で backlog-oauth を認証し直すと、writer として操作できる（「3.2」）
```

```bash
# 作業終了 → 参加中のプロジェクトから仮想ユーザーを除名
bswitch release

# → BSWITCH_MCP_URL がunsetされる
```

### 3.2 Claude Code から Backlog を操作する

```bash
bswitch switch <profile>
claude
```

`/mcp` で `backlog-oauth` を認証するのは、初回、MCP サーバーを起動し直したとき、reader と writer を切り替えたときです。認可画面は、`bswitch switch` で参加させた仮想ユーザーのプロファイルで開きます。Claude Code は、`bswitch switch` を実行したシェルで起動します。別のターミナルで起動した Claude Code は `backlog-oauth` につながりません。

- **認可したユーザーの確認**: 認証した後に `backlog-oauth` でプロジェクト一覧を取得させ、仮想ユーザーが参加しているプロジェクトだけが返ることを確かめます
- **reader と writer の切り替え**: 認可したユーザーは MCP の認証情報に結びついています。`bswitch switch` で切り替えたら、`/mcp` で `backlog-oauth` の認証情報を消去し、「Authenticate」を押して認証し直します
- **MCP サーバーや Mac を再起動したとき**: MCP サーバーはクライアント登録とトークンをメモリにのみ保持するため、`/mcp` で接続すると `invalid_client` (`Unknown client_id`) になります。認証情報を消去してから認証し直します

### 3.3 Claude Code で使うときの注意

- **`BROWSER` は子プロセスにも引き継がれる**: Claude Code が実行するコマンドのうち `BROWSER` を見るもの (`gh` の Web 認証、Python の `webbrowser` など) も `bswitch-open-browser` を通ります。Backlog スペースと MCP サーバー以外の URL は既定のブラウザで開くため、通常は影響しません
- **`BROWSER` の扱いは公式ドキュメントに記載がない**: Claude Code が `BROWSER` で認可画面を開くことは実機で確認した挙動です。Claude Code の更新で変わる可能性があります
- **認可画面が開かないとき**: `bswitch-open-browser` は、マスターユーザーで認可させないため、仮想ユーザーのプロファイルを決められないときは URL を開かずに終了します（終了コード1）。理由は `bswitch-open-browser: エラー:` で始まるメッセージとして stderr に出ます。Claude Code の画面で理由がわからないときは、同じシェルで `bswitch-open-browser "https://<space>/"` を実行するとメッセージを確かめられます

  | メッセージ | 対処 |
  |---|---|
  | `有効な付与がありません` | `bswitch switch <profile>` を実行してから認証し直す |
  | `<reader / writer> の Chrome プロファイルが設定されていない` | config の `[default]` に、メッセージにある `writer_browser_profile` / `reader_browser_profile` を書く |
  | `reader と writer の付与が混ざっている` | `bswitch release` のあと `bswitch switch <profile>` を実行し直す |
  | `mcp_url (...) と一致しない` | config の `mcp_url` と、MCP サーバーの `MCP_SERVER_BASE_URL` のホスト名・ポートをそろえる（`localhost` と `127.0.0.1` は別のホストとして扱います） |
  | `config を読めない` / `設定ファイルが見つかりません` | メッセージにある config の誤りを直す（config がないときは「2.3 config作成」） |
  | `open` 自身のエラー（`Unable to find application named 'Google Chrome'` など。`bswitch-open-browser: エラー:` は付かない） | Google Chrome が入っているか、プロファイル名（`chrome://version` の「プロフィール パス」の末尾）が合っているかを確かめる |

- **Backlog CLI (bee) はログイン中のユーザーで操作する**: bswitch が切り替えるのは、MCP サーバーを通じて操作する仮想ユーザーだけです。bee の認証は切り替えないため、bee はそのとき bee にログインしているユーザー（通常はマスターユーザー）として操作します

### 3.4 便利な機能

```bash
# どのプロファイル使うか迷ったら → 対話UIで選べる
bswitch              # 引数なしで実行すると対話選択モード（bswitch switch と同じ）

# 期限付き（2時間後に自動解除対象になる）
bswitch switch customer-a-read --duration 2h

# 付与中の権限に合わせた環境変数だけをこのシェルにセット（付与・API呼び出しなし）
bswitch r

# 今の状態を確認
bswitch status

# 期限切れの付与を手動で解除
bswitch enforce

# キーチェーンに保存したマスターのトークンを削除
bswitch logout
```

### 3.5 ポイント

- `switch` するたびに**前のプロファイルは自動で解除**されます（排他動作）。手動で `release` してから `switch` する必要はありません。
- `release` は「参加中の付与を外す」コマンドです。作業終了時に使います。state.jsonが消えた等で残留参加が疑われる場合は `bswitch release --all` でconfig定義済みの全プロジェクトを走査して回収できます。
- シェル統合（`eval "$(command bswitch shell-init zsh)"`）を入れないと、`BSWITCH_MCP_URL` は実際にはセットされません（stdoutに出力されるだけです。ターミナルに直接出力したときは警告も出ます）。
- `--duration` を指定しなくても、configに `default_duration = 8h` と書いておけば自動で期限付きになります。

### 3.6 サブコマンド一覧

#### `bswitch switch [profile...]`

仮想ユーザーを対象プロジェクトへ参加させます（排他動作: 先に前回付与分（state.jsonに記録されたプロジェクト）から仮想ユーザー2人を除名してから、選択分を参加させます）。

引数なしの `bswitch` は `bswitch switch`（対話選択モード）のショートカットとして動作します。

```bash
# プロファイル名を直接指定
bswitch switch customer-a

# 複数プロファイルを同時付与（read系とwrite/admin系の混在は不可。write+adminの混在は可）
bswitch switch customer-b customer-c

# 引数なし: インタラクティブ選択UI（fuzzy filter付き単一選択）
bswitch              # ショートカット
bswitch switch       # 同じ動作

# --multi: チェックボックス式の複数選択UI
bswitch switch --multi

# 有効期限付き付与（30s/30m/2h/8h形式）
bswitch switch customer-a --duration 2h
```

#### `bswitch restore`（短縮形: `bswitch r`）

state.jsonに記録された付与中の権限に合わせて、`switch` と同じ環境変数（`BSWITCH_MCP_URL`）だけを現在のシェルにセットします。別のターミナルで `switch` した付与を、このシェルの Claude Code から使いたいときに実行します。

- 環境変数がセットされるのは、このコマンドを明示的に実行したときだけです（shell-init等から自動で呼ばれることはありません）
- Backlog APIを呼ばず、マスターのトークンも使いません。参加・除名・期限延長は行わないため、このコマンドで新たにプロジェクトへアクセスできるようになることはありません
- 期限切れの付与は対象外です。有効な付与が0件なら、`release` と同じ環境変数をunsetしてからエラー（終了コード1）で終了します（`bswitch switch <profile>` を実行してください）

```bash
bswitch restore
bswitch r       # 同じ動作
```

#### `bswitch release [--all]`

state.jsonに記録された参加中プロジェクトから両仮想ユーザーを除名し、`BSWITCH_MCP_URL` をunsetします。API キー方式の版 (v0.1.0) が設定した `BACKLOG_API_KEY` / `BACKLOG_SPACE` / `BACKLOG_DOMAIN` / `BACKLOG_PROJECT` もunsetします。付与記録が0件ならAPIは呼びません。

`--all` を付けると、config定義済みの全プロジェクトを走査して除名します。state.json消失等で通常のreleaseから漏れた残留参加を回収する回復経路です（プロジェクト数×4回の更新系API呼び出しを消費するため、通常は不要です）。

```bash
bswitch release        # 参加中プロジェクトのみ（通常はこちら）
bswitch release --all  # config全プロジェクトを走査（回復用）
```

#### `bswitch status`

各プロファイルのプロジェクトについて、仮想ユーザーの参加状況・権限・有効期限を表示します。

```bash
bswitch status
```

#### `bswitch list`

configのプロファイル一覧（プロファイル名・プロジェクトキー・権限）を表示します。API呼び出しは行いません。

```bash
bswitch list
```

#### `bswitch enforce`

期限切れの付与だけを解除します（定期実行用）。解除対象がなければ、マスターのトークンにも触れずに終了コード0で終わります。`switch` / `release` / `status` も冒頭で同じ処理（遅延強制）を行います。定期実行のセットアップは「5. launchdによるenforce定期実行の手動セットアップ手順」を参照してください。

`enforce` はブラウザでの認可をしません。キーチェーンに保存したトークンで動き、トークンを更新できないときは、除名せずにエラー（終了コード1）で終了します。そのときは、ターミナルで `bswitch status` を実行して認可し直してください。

```bash
bswitch enforce
```

#### `bswitch check`

期限内の付与を JSON で stderr に出力します。SessionStart hook とステータスラインのサンプルが読みます（「6.」「7.」）。Backlog APIは呼びません。

```bash
bswitch check
# [{"profile": "customer-a", "project": "CUSTOMER_A", "permission": "read", "expires_at": "2026-11-15T18:00:00+00:00"}]
```

#### `bswitch logout`

キーチェーンに保存したマスターのトークンを削除します。保存していなくても終了コード0です。次に `switch` / `release` / `status` を実行すると、認可画面が開きます。

```bash
bswitch logout
```

#### `bswitch shell-init zsh`

シェル統合用の関数定義を出力します（`.zshrc` にeval経由で読み込む）。詳細は次章。

## 4. シェル統合のセットアップ手順

Grantedと同様、子プロセスは親シェルの環境変数を変更できないため、シェル関数ラッパー方式で実現しています。

1. `.zshrc` に以下を追記します。

   ```zsh
   eval "$(command bswitch shell-init zsh)"
   ```

2. シェルを再読み込みします。

   ```bash
   source ~/.zshrc
   ```

3. これで `bswitch` はシェル関数として定義されます。`bswitch switch <profile>` を実行すると、内部で `command bswitch "$@"` を実行して標準出力（export/unset行のみ）を `eval` し、現在のシェルに環境変数が反映されます。

## 5. launchdによるenforce定期実行の手動セットアップ手順

Backlog のプロジェクトへの参加には期限を設定できないため、`--duration` の期限が来ても、誰かが外すまで仮想ユーザーはプロジェクトに参加したままです。`switch` / `release` / `status` も冒頭で期限切れの付与を外しますが、しばらく bswitch を実行しない場合に備えて `bswitch enforce` を定期実行しておきます。自動インストールは提供しないため、以下の手順で手動セットアップしてください。

`enforce` は、キーチェーンに保存したマスターのトークンで動きます。ファイルに認証情報を書く必要はありません。

### 5.1 前提

- 「2.4 マスターユーザーの認可」を済ませ、キーチェーンにトークンがあること
- トークンの更新にはクライアントシークレットが要るため、`enforce` は更新のときに `op read` を実行します。1Password がロックされていると更新できず、その回の `enforce` は除名せずにエラーで終わります（ログに理由が出ます）。1Password のロックを解除したあとの回で除名されます
- launchd から動いた `enforce` が `op read` を実行すると、1Password のロックを解除していても、画面にアクセスの許可や解除の承認を求めるダイアログが出ることがあります（ターミナル以外から `op` を使うため）。承認しなかった回は除名されず、次の回に持ち越します。ダイアログが出るのは、期限切れの付与を外すときにトークンの更新も必要な場合だけです
- リフレッシュトークンが無効になったとき（`bswitch logout` のあとなど）も、`enforce` はブラウザを開かずにエラーで終わります。ターミナルで `bswitch status` を実行して認可し直してください

### 5.2 セットアップ

1. `bswitch` のパスを確かめる（`uv tool install` で入れた場合は通常 `~/.local/bin/bswitch`）。

   ```bash
   command -v bswitch
   ```

2. launchd用plistを作成する（`~/Library/LaunchAgents/com.example.bswitch-enforce.plist`）。`<username>` は自分のユーザー名に置き換えます。

   ```xml
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
       <key>Label</key>
       <string>com.example.bswitch-enforce</string>
       <key>ProgramArguments</key>
       <array>
           <string>/Users/<username>/.local/bin/bswitch</string>
           <string>enforce</string>
       </array>
       <key>EnvironmentVariables</key>
       <dict>
           <key>PATH</key>
           <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
       </dict>
       <key>StartInterval</key>
       <integer>300</integer>
       <key>StandardOutPath</key>
       <string>/tmp/bswitch-enforce.log</string>
       <key>StandardErrorPath</key>
       <string>/tmp/bswitch-enforce.log</string>
   </dict>
   </plist>
   ```

   `EnvironmentVariables` の `PATH` は、`enforce` がトークンの更新で実行する `op` を見つけるためのものです。`command -v op` の結果のディレクトリが含まれるようにします。

3. 読み込んで有効化する。

   ```bash
   launchctl load ~/Library/LaunchAgents/com.example.bswitch-enforce.plist
   ```

4. 停止・削除する場合。

   ```bash
   launchctl unload ~/Library/LaunchAgents/com.example.bswitch-enforce.plist
   ```

### 5.3 トークンが漏れたとき

Backlog の個人設定には、許可したアプリを取り消す画面がありません。開発アプリを作り直して、Client ID と Client Secret を入れ替えます。

1. `bswitch logout` でキーチェーンのトークンを削除する
2. Backlog Developer サイトで bswitch 用の開発アプリを削除し、同じ Redirect URI (`http://localhost:5034/callback`) で登録し直す（「2.2」の手順3）
3. 新しい Client ID と Client Secret で 1Password の値を差し替える
4. ターミナルで `bswitch status` を実行して認可し直す

アクセストークンは最長1時間で切れます。リフレッシュトークンは、更新に Client Secret が必要なため、それだけでは使えません。開発アプリを削除したときに発行済みのトークンが無効になるかは、確かめていません。

## 6. ステータスライン統合

`bswitch check` の結果を Claude Code のステータスライン・tmux・starship などに表示するサンプルスクリプトを `docs/examples/bswitch-statusline.js` に用意しています。

### 出力例

```
🔀 customer-a(write)   # 付与中のプロファイルと権限
(何も出力しない)        # 期限内の付与なし、または bswitch 未インストール
```

Claude Code の `statusline.js`・tmux・starship などから `node bswitch-statusline.js` を呼び出して使います。スクリプト全文は [`docs/examples/bswitch-statusline.js`](docs/examples/bswitch-statusline.js) を参照してください。

## 7. Claude Code hook 連携

Claude Code の `SessionStart` hook と組み合わせると、AI エージェントが意図しないプロジェクトへ書き込む事故に、作業を始める前に気づけます。サンプルスクリプトと導入手順を [`docs/examples/claude-code-hooks.md`](docs/examples/claude-code-hooks.md) に用意しています。

| hook | スクリプト | 役割 | 強制力 |
|---|---|---|---|
| `SessionStart` | [`bswitch_session_guard.sh`](docs/examples/bswitch_session_guard.sh) | **プロジェクト整合の注意喚起**。作業ディレクトリと付与中プロジェクトをコンテキストへ注入し、対応しているかを AI 自身に判定・報告させる | なし |

### SessionStart hook の動作

セッション開始時に、作業ディレクトリと現在の付与状態を Claude のコンテキストへ注入し、両者が対応しているかを応答の冒頭に1行で報告させます。

```
✅ **bswitch** — `CUSTOMER_A` (read) で整合
🚨 **bswitch: プロジェクト不一致** — この作業ディレクトリは `顧客A` に見えますが、付与中は `CUSTOMER_B` (write) です
❓ **bswitch: 判断不能** — `CUSTOMER_A` (read) 付与中。この作業ディレクトリとの対応が判断できません
```

Backlog を操作するかどうかに関わらずセッション開始時に1回判定させるため、Backlog と無関係な作業でもズレに気づけます。期限内の付与が0件のときは何も注入しないため、Backlog を使わないプロジェクトでの作業にノイズは出ません。

`SessionStart` hook は仕様上ツール実行をブロックできないため、これは注意喚起です。

## 開発

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest              # 単体テスト（実APIは呼ばない）
```

E2E テストは、`BSWITCH_E2E_SPACE` のスペースの、`BSWITCH_E2E_PROJECT` で指定したプロジェクトだけを操作します（2人の仮想ユーザーの参加・除名と、writer のプロジェクト管理者フラグの付け外し。最後に2人とも外します）。マスターのトークンはキーチェーンから読むため、先にそのスペースの config で `bswitch status` を実行して認可しておきます（E2E はブラウザを開きません）。

```bash
BSWITCH_E2E=1 BSWITCH_E2E_SPACE=... BSWITCH_E2E_PROJECT=... BSWITCH_E2E_WRITER_EMAIL=... BSWITCH_E2E_READER_EMAIL=... \
  BSWITCH_E2E_OAUTH_CLIENT_ID_REF=op://... BSWITCH_E2E_OAUTH_CLIENT_SECRET_REF=op://... \
  uv run pytest tests/e2e/
```
