#!/usr/bin/env bash
set -euo pipefail
INPUT=$(cat)

# ─────────────────────────────────────────────────────────────────────
# bswitch プロジェクト整合ガード（SessionStart）
# セッション開始時に `bswitch check` を実行し、「作業ディレクトリ」と
# 「現在Backlogへ付与中のプロジェクト」をコンテキストへ注入して、
# 両者が対応しているかをAI自身に判定・報告させる。
# 目的: 別ターミナルで別プロファイルへswitch済みのまま作業を続け、
# 無関係な顧客のプロジェクトへ書き込んでしまう事故を、作業開始前に気づかせる。
# SessionStartはツール実行をブロックできないため本スクリプトは注意喚起に留まる。
# ─────────────────────────────────────────────────────────────────────

BSWITCH="$HOME/.local/bin/bswitch"

CWD=$(echo "$INPUT" | jq -r '.cwd // empty')

# bswitch未導入環境では何もしない
[[ -x "$BSWITCH" ]] || exit 0

# checkはJSONをstderrに出す（stdoutはシェル関数のeval対象のため常に空）。
# check自体の失敗（config未作成等）・JSON以外の出力は注意喚起を諦めてスキップする（fail-open）。
CHECK_JSON=$("$BSWITCH" check 2>&1 >/dev/null) || exit 0
echo "$CHECK_JSON" | jq -e 'type == "array"' >/dev/null 2>&1 || exit 0

GRANT_COUNT=$(echo "$CHECK_JSON" | jq 'length')

# 期限内の付与が0件なら Backlog を使っていない状態。
# Backlogと無関係な作業のノイズになるため何も出力しない。
[[ "$GRANT_COUNT" == "0" ]] && exit 0

# 全プロファイル一覧（bswitch list相当）は注入しない。
# 毎セッション全プロジェクトキーがコンテキストに載るのを避けるため、
# 判断に必要な「付与中の分」だけを出す。
GRANT_LINES=$(echo "$CHECK_JSON" | jq -r \
  '.[] | "  - profile=\(.profile) project=\(.project) permission=\(.permission)"')

# 個人設定ディレクトリかどうかを機械的に判定してフラグを立てる
PERSONAL_CONFIG_FLAG=""
case "$CWD" in
  "$HOME/.claude"*|"$HOME/.config"*|"$HOME/.local"*|"$HOME/dotfiles"*)
    PERSONAL_CONFIG_FLAG="⚠️ この作業ディレクトリは個人設定・ツール設定ディレクトリです。プロジェクト対応の判定は「判断不能」を選んでください。"
    ;;
esac

# 前半は cwd と付与内容を埋め込むため展開ありのheredoc。
cat <<EOF
【bswitch: セッション開始時チェック — 最初の応答で必ず実行すること】
作業ディレクトリ: ${CWD}
${PERSONAL_CONFIG_FLAG}
現在Backlogへ付与中の権限:
${GRANT_LINES}
EOF

# 後半はバッククォートや <...> を含む固定文面のため、シェル展開を止めた引用付きheredocで出す。
cat <<'EOF'

このセッションの最初の応答で、ユーザーの依頼に着手する前に、次を必ず実行すること。
Backlogを操作する予定があるかどうかに関わらず、セッション開始時に1回必ず行う。

1. 上記の作業ディレクトリのパス・ディレクトリ名・そこにある CLAUDE.md / README から、
   このディレクトリがどの案件・顧客・プロジェクトのものかを把握する
2. それが上記の付与中プロジェクト（project=）と意味的に対応しているかを判定する
   判定基準（以下の順に評価すること）:
   - ✅ 整合: ディレクトリ名・CLAUDE.md・READMEのプロジェクト名とプロジェクトキーが
     明確かつ完全に対応する。例: ディレクトリ名 customer-a ↔ project=CUSTOMER_A
   - ⚠️ 要確認: プロジェクトキーに含まれる名称がディレクトリ名等に部分一致するが、
     完全一致でない場合。同名の別組織・別プロダクトの可能性がある。
     例: project=ACME ↔ ディレクトリ acme-consulting
   - ❓ 判断不能: 以下のいずれかに該当する場合
     * 個人設定・ツール設定ディレクトリ（~/.claude, ~/.config, dotfiles等）
     * 名前の一致が全くない
     * 略称・頭文字からの推測のみ（例: "AC" → "Acme" の類推は不可）
   - 🚨 不一致: 明確に異なる案件・顧客のディレクトリである場合
   ⚠️ 証拠が不十分な場合は✅ではなく⚠️か❓を選ぶこと。安全側に倒すこと。
3. 判定結果を応答の**冒頭**に**1行**で報告する。次の書式をそのまま使うこと
   （絵文字・太字・バッククォートを含める。ユーザーが一目で気づけるようにするため）:

   - プロジェクトが対応しない
     🚨 **bswitch: プロジェクト不一致** — この作業ディレクトリ（`<推定した案件>`）は付与中の Backlog プロジェクト `<project>` と対応しません。`bswitch switch <profile>` を実行してください

   - 部分一致で要確認
     ⚠️ **bswitch: 要確認** — `<project>` と作業ディレクトリは名前が部分一致（`<一致した語>`）しますが、別の組織・別プロダクトの可能性があります。Backlog 操作前に正しいプロジェクトか確認してください

   - 対応を判断できない
     ❓ **bswitch: 判断不能** — 作業ディレクトリが Backlog プロジェクト `<project>` (<permission>) に対応するか判断できません。Backlog 操作前にプロジェクトを確認してください

   - 対応する
     ✅ **bswitch** — 作業ディレクトリは Backlog プロジェクト `<project>` (<permission>) と対応しています

このセッション中は継続して次を守ること:
- 上記の判定が不一致・要確認・判断不能のまま Backlog を操作しない。必要ならユーザーへ対象プロジェクトを確認する
- 権限エラーが出ても、権限のある別プロジェクトへ書き込んで回避してはならない
EOF

exit 0
