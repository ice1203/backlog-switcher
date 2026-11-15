---
name: bswitch-setup
description: |
  backlog-switcher (bswitch) の初回セットアップ・config更新を対話的に行う。
  インストール、Chrome プロファイルと開発アプリ (MCP サーバー用・bswitch 用) の準備、config 生成・更新、
  シェル統合、マスターユーザーの認可、MCP サーバーと Claude Code の設定まで一気通貫でガイドする。
  「bswitchをセットアップしたい」「bswitchのconfigを更新したい」「プロファイルを追加したい」と言われたら必ず使用する。
argument-hint: "[setup|update]"
---

# bswitch セットアップスキル

backlog-switcher の初回セットアップ（`setup`）と config 更新（`update`）を対話的にガイドする。
手順の正本はリポジトリの `README.md`（「2. セットアップ手順」）。このスキルはその順に沿って、入力を集めて config を組み立てる。

## 引数

| 引数 | 意味 |
|---|---|
| `setup`（デフォルト）| 初回インストールから config 作成・マスターの認可・MCP サーバーの設定まで |
| `update` | 既存 config へのプロファイル追加・変更 |

引数なし・判断できない場合は既存 config の有無で自動判定する。

---

## ファイル操作の原則

ファイル・設定の書き込みが発生するすべてのステップで以下を守る:

1. **事前に内容を提示して了承を取る** — 「以下の内容を `{パス}` に書き込みます。よいですか？」と確認してから実行する
2. **書き込み失敗時はユーザーに委譲** — Claude が書き込めない場合（権限エラー等）は、実行すべきコマンドをそのまま提示してユーザーに実行してもらう
3. **実行系コマンド（インストール等）も同様** — `uv tool install` など副作用のあるコマンドは事前に提示・了承確認してから Claude が実行する
4. **ブラウザが開くコマンドはユーザーに実行してもらう** — マスターユーザーの認可（`bswitch status`）はユーザー自身のターミナルで実行してもらう

**config に認証情報の値（Client Secret・トークン）を直接書くことは禁止。** 開発アプリの Client ID / Client Secret は 1Password の参照（`op://...`）で書く。

---

## 実行フロー

### Step 0. モード判定

既存 config のパスを確認する:

```bash
echo "${BSWITCH_CONFIG:-$HOME/.config/backlog-switcher/config}"
```

そのパスが存在すれば `update` モード（Step 4 から）、なければ `setup` モードで進む。
引数で明示された場合はそちらを優先する。

---

### Step 1. インストール確認（setup モードのみ）

`bswitch --help` を実行して既にインストール済みか確認する。

未インストールの場合、以下をユーザーに実行してもらう:

```bash
uv tool install git+https://github.com/ice1203/backlog-switcher
```

実行完了を確認してから次へ進む。`bswitch --help` が通れば成功。

---

### Step 2. Chrome プロファイルと開発アプリの準備（setup モードのみ）

README「2.2 Chrome プロファイルと開発アプリの準備」に沿って、ユーザーに次を準備してもらう:

1. 仮想ユーザー（reader / writer）ごとの Chrome プロファイル（それぞれの仮想ユーザーで Backlog にログインしておく）
2. MCP サーバー用の開発アプリ（Redirect URI: `http://localhost:3333/callback`）
3. bswitch 用の開発アプリ（Redirect URI: `http://localhost:5034/callback`）

2 と 3 の Client ID / Client Secret は 1Password に保存してもらう。終わったら、bswitch 用の開発アプリの参照を確認する:

```
bswitch 用の開発アプリの Client ID の 1Password の参照を入力してください（例: op://Personal/bswitch-app/client_id）:
同じく Client Secret の参照を入力してください（例: op://Personal/bswitch-app/client_secret）:
```

`op://` で始まらない値は受け付けない（値そのものを書いた可能性があるため、再入力を促す）。

---

### Step 3. スペースホスト名の確認

`update` モードで既存 config に `space =` があれば自動取得する。

なければ:

```
Backlog スペースのホスト名を入力してください（例: your-space.backlog.jp）:
```

---

### Step 4. 仮想ユーザーと Chrome プロファイル

`update` モードでは既存 config の値を使い、変更したいときだけ聞く。

```
writer ユーザーのメールアドレス（または数値ID）を入力してください:
reader ユーザーのメールアドレス（または数値ID）を入力してください（不要の場合はスキップ）:
writer で認可画面を開く Chrome のプロファイルのディレクトリ名を入力してください（例: Profile 2）:
reader で認可画面を開く Chrome のプロファイルのディレクトリ名を入力してください（reader をスキップした場合は不要）:
```

プロファイルのディレクトリ名は、対象のプロファイルで `chrome://version` を開き、「プロフィール パス」の末尾で確認してもらう。
reader をスキップした場合、config の `reader_user` / `reader_browser_profile` 行は省略する。
メールアドレスとプロジェクトキーが正しいかは、Step 8 の `bswitch status` で確かめる。

---

### Step 5. プロジェクトとプロファイル

追加したいプロジェクトのキーを入力してもらう（Backlog のプロジェクトの URL や、プロジェクト一覧画面で確認できる）:

```
追加したいプロジェクトキーを入力してください（複数はカンマ区切り。例: PROJ_A,PROJ_B）:
```

permission ごとのプロファイルを自動生成して提示する。確認は取らず、案を見せてから修正があれば聞く。

**生成ルール**:
- writer が設定されている場合 → `write` と `admin` のプロファイルを生成
- reader が設定されている場合 → `read` のプロファイルを生成
- プロファイル名 = プロジェクトキーを小文字・アンダースコアをハイフンに変換 + `-read` / `-write` / `-admin` サフィックス（例: `PROJ_A` → `proj-a-read`, `proj-a-write`, `proj-a-admin`）

全プロジェクト分をまとめて提示する:

```
以下の内容で config に追加します。よいですか？

[profile proj-a-read]
project = PROJ_A
permission = read

[profile proj-a-write]
project = PROJ_A
permission = write

[profile proj-a-admin]
project = PROJ_A
permission = admin

...（全プロジェクト分）
```

---

### Step 6. config 生成・更新

生成内容が決まったら、書き込む前に全文をユーザーに提示して了承を取る:

```
以下の内容を `{configパス}` に書き込みます。よいですか？

--- (内容) ---
```

了承後に書き込む。Claude が書き込めない場合は以下をユーザーに提示して実行を依頼する:

```bash
mkdir -p ~/.config/backlog-switcher
cat > ~/.config/backlog-switcher/config << 'EOF'
(内容)
EOF
```

**setup モード**: `~/.config/backlog-switcher/` ディレクトリを作成し config を新規作成。

**update モード**: 既存 config を `$TMPDIR` にバックアップしてから、新規プロファイルを追記。既存プロファイルと同名が指定された場合は上書き確認をしてから変更。

生成する config の形式:

```ini
[default]
space = {SPACE}
writer_user = {writer のメールアドレスまたは数値ID}
reader_user = {reader のメールアドレスまたは数値ID}      ; reader スキップ時は省略
writer_browser_profile = {writer の Chrome プロファイル}
reader_browser_profile = {reader の Chrome プロファイル}  ; reader スキップ時は省略
oauth_client_id_ref = {Step 2 で確認した Client ID の参照}
oauth_client_secret_ref = {Step 2 で確認した Client Secret の参照}
default_duration = 8h

[profile {プロファイル名}]
project = {プロジェクトキー}
permission = {read|write|admin}
```

書き込み後に `bswitch list` を実行して正常に読み込まれることを確認する。

---

### Step 7. シェル統合（setup モードのみ）

`~/.zshrc` に以下がなければ、追記内容を提示して了承を得てから書き込む:

```bash
eval "$(command bswitch shell-init zsh)"
```

追記後: 新しいターミナルを開くか `source ~/.zshrc` で反映できることを伝える。

---

### Step 8. マスターユーザーの認可と config の確認

ユーザー自身のターミナルで次を実行してもらう（ブラウザが開くため、Claude は実行しない）:

```bash
bswitch status
```

1. 既定のブラウザで Backlog の認可画面が開くので、マスターユーザー（人間）として許可してもらう
2. 各プロファイルの参加状況が表示されれば成功。トークンはキーチェーンに保存される

エラーになったときの見分け方:

| 出力 | 対処 |
|---|---|
| `oauth_client_id_ref ... を 1Password から読めませんでした` | 1Password のロックを解除し、config の参照先を確認する |
| `認可が拒否されました` | もう一度 `bswitch status` を実行し、認可画面で許可する |
| `ポート 5034 で認可の結果を待ち受けられません` | ほかのプログラムがポートを使っていないか確認する。変える場合は config の `oauth_callback_port` と開発アプリの Redirect URI をそろえる |
| メールアドレスが見つからない旨のエラー | Step 4 の `writer_user` / `reader_user` を直す |
| プロジェクトへのユーザー一覧取得に失敗 | Step 5 のプロジェクトキーを直す（マスターユーザーがそのプロジェクトの管理者であることも確認する） |

---

### Step 9. MCP サーバーと Claude Code の設定（setup モードのみ）

README「2.6 MCP サーバーと Claude Code の設定」に沿って案内する:

1. MCP サーバーの env ファイルと `backlog-mcp-up` 関数（MCP サーバー用の開発アプリの参照を使う）
2. `~/.claude/settings.json` の `env` に `"BROWSER": "bswitch-open-browser"` を追記する（既存の `env` を上書きしない）
3. `claude mcp add --transport http --scope user backlog-oauth '${BSWITCH_MCP_URL}'` で MCP サーバーを登録する
4. `backlog-mcp-up` で MCP サーバーを起動する

---

### Step 10. 完了サマリ

```
✅ セットアップ完了

config: {configパス}
プロファイル: {追加したプロファイル名一覧}

使い方:
  bswitch          # プロファイル選択 → 対象プロジェクトへ参加
  claude           # 同じシェルで起動し、/mcp で backlog-oauth を認証
  bswitch list     # プロファイル一覧
  bswitch status   # 現在の参加状況・有効期限
  bswitch release  # 作業後のクリーンアップ
```

---

### Step 11. ステータスライン統合（任意）

以下を案内して、希望すれば設定を手伝う:

```
bswitch check の結果（付与中のプロファイルと権限）を Claude Code のステータスラインや starship・tmux に表示できます。
サンプルスクリプトが docs/examples/bswitch-statusline.js にあります。
セットアップしますか？
```

Claude Code の `statusline.js`・tmux・starship などから `node bswitch-statusline.js` を呼び出して使う構成を案内する。ユーザーの環境に応じて配置場所を決めてもらい、各ツールの設定ファイルから呼び出す形を一緒に確認する。

---

### Step 12. Claude Code hook 連携（任意）

以下を案内して、希望すれば設定を手伝う:

```
Claude Code の SessionStart hook（bswitch_session_guard.sh）を使うと、
セッション開始時に「作業ディレクトリ」と「付与中プロジェクト」を Claude に伝え、
対応しているかを冒頭1行で報告させられます（例: ✅ bswitch — CUSTOMER_A (read) で整合）。

サンプルと導入手順が docs/examples/claude-code-hooks.md にあります。
セットアップしますか？
```

スクリプトは `docs/examples/bswitch_session_guard.sh` にある。`~/.claude/hooks/` へ配置し、`~/.claude/settings.json` の `hooks.SessionStart` へ追記する構成を案内する。手順の詳細・settings.json の断片・注入内容の説明は `docs/examples/claude-code-hooks.md` にまとまっているため、それを参照しながら進める。

`settings.json` を編集する際は、**既存の `hooks.SessionStart` 配列を上書きせず要素として追記する**こと（他の hook が登録されている場合、配列ごと置き換えると失われる）。編集後に `python3 -m json.tool ~/.claude/settings.json > /dev/null` で JSON の妥当性を確認する。
