# Claude Code hook 連携

bswitch を Claude Code の `SessionStart` hook と組み合わせ、AI エージェントが「意図しないプロジェクトへ書き込む」事故に、作業を始める前に気づかせるためのサンプルと導入手順です。

| hook | スクリプト | 役割 |
|---|---|---|
| `SessionStart` | `bswitch_session_guard.sh` | 作業ディレクトリと付与中のプロジェクトの整合の注意喚起（ブロック不可） |

この hook の位置づけは [README](../../README.md) の「7. Claude Code hook 連携」を参照してください。

## 前提

- `bswitch` が `~/.local/bin/bswitch` にインストールされていること（別パスの場合はスクリプトの `BSWITCH` 変数を書き換える）
- `bswitch` 1.0.0 以降であること。`bswitch check` が期限内の付与を `profile` / `project` / `permission` / `expires_at` の JSON で出力する。次のコマンドで確認する

  ```bash
  bswitch check 2>&1 >/dev/null    # 期限内の付与の一覧（付与0件のときは [] ）
  ```

- `jq` が使えること
- スクリプトは `bash` 経由で起動するため、実行権限（`chmod +x`）は不要

## セットアップ

1. スクリプトを配置する。

   ```bash
   mkdir -p ~/.claude/hooks
   cp docs/examples/bswitch_session_guard.sh ~/.claude/hooks/
   ```

2. `~/.claude/settings.json` の `hooks` へ次を追記する。

   **既存の `hooks.SessionStart` 配列を上書きせず、要素として追記してください。** 他の hook がすでに登録されている場合、配列ごと置き換えるとそれらが失われます。

   ```json
   "hooks": {
     "SessionStart": [
       {
         "matcher": "",
         "hooks": [
           {
             "type": "command",
             "command": "bash ~/.claude/hooks/bswitch_session_guard.sh",
             "timeout": 10,
             "statusMessage": "bswitch プロジェクト整合チェック"
           }
         ]
       }
     ]
   }
   ```

3. 追記後に JSON の妥当性を確認する。

   ```bash
   python3 -m json.tool ~/.claude/settings.json > /dev/null && echo OK
   ```

## SessionStart: `bswitch_session_guard.sh`

### 注入される内容

stdin の hook 入力 JSON から `cwd` を取り出し、`bswitch check` の結果と合わせて **stdout へ平文テキスト**を出力します。Claude Code は `SessionStart` の stdout をそのままコンテキストへ追加します。

期限内の付与が1件以上あるとき、注入されるのは次の3つです。

1. 作業ディレクトリ（`cwd`）と、付与中の各グラント（`profile` / `project` / `permission`）
2. 「作業ディレクトリがどの案件のものかを把握し、付与中プロジェクトと意味的に対応しているか判定せよ」という指示
3. 判定結果を応答の冒頭に1行で報告させる書式（4パターン。実際の表示例は README を参照）

判定は Backlog を操作するかどうかに関わらず、セッション開始時に1回行わせます。Backlog と無関係な作業をしているセッションでも、作業ディレクトリと付与中プロジェクトのズレに冒頭で気づけることが目的です。

### 出力しないもの

- **全プロファイル一覧（`bswitch list` 相当）は注入しません。** プロファイルが多い環境では毎セッション全プロジェクトキーがコンテキストに載ってしまうためです。判定には付与中の1〜2件で足ります
- 認証情報は一切出力しません（`bswitch check` の出力に認証情報は含まれません）

### 無音になる条件

| 状態 | 出力 |
|---|---|
| 期限内の付与0件 | **何も出力しない**（Backlog を使っていない状態） |
| 期限内の付与1件以上 | 現在状態 + 判断指示を注入 |

判定を諦めて無音で `exit 0` する場合もあります（fail-open）。ガードの都合で通常の開発作業が止まらないようにするためです。

- `bswitch` が `BSWITCH` のパスに存在しない（未導入環境）
- `bswitch check` が異常終了した（config 未作成など）
- `check` の出力が JSON 配列としてパースできない

stderr へは何も出力しません。

`source`（`startup` / `resume` / `clear` / `compact` / `fork`）でのフィルタはしていません。コンパクション後は文脈が失われるため、再注入が有効です。

### 運用上の注意

- 注入されるのは指示であって強制ではないため、判定・報告そのものが実行されない可能性があります
- ディレクトリと Backlog プロジェクトの対応は AI の意味的判断に依存するため非決定的です。対応が読み取れない場合は「判断できません」と報告させ、黙って進ませない設計にしています
- セッション途中で別ターミナルが `switch` しても `SessionStart` は再発火しません。切り替えたら新しいセッションを開いてください

## 動作確認

hook は stdin から JSON を受け取るため、pipe で単体確認できます。

```bash
IN='{"session_id":"t","transcript_path":"/tmp/t.jsonl","cwd":"/tmp/workdir","hook_event_name":"SessionStart","source":"startup"}'
echo "$IN" | bash ~/.claude/hooks/bswitch_session_guard.sh
```

期限内の付与が0件の状態では何も出力されないこと（`| wc -c` が `0`）を確認してください。
