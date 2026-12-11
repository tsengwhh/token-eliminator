#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/report_upstream.sh <草稿檔>
#: role: cli
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 2

invalid() { echo "$*" >&2; exit 2; }
failed() { echo "GitHub 回報失敗：$*；草稿：$DRAFT" >&2; exit 3; }
[ "$#" -eq 1 ] || invalid 'usage: ./.protocol/tools/report_upstream.sh <草稿檔>'
DRAFT="$1"
[ -f "$DRAFT" ] && [ -r "$DRAFT" ] || invalid "草稿無法讀取：$DRAFT"
FIRST="$(sed -n '1p' "$DRAFT")"
SLUG="${FIRST#Slug: }"
[[ "$FIRST" == "Slug: $SLUG" && "$SLUG" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ ]] || invalid '草稿 slug 必須符合 ^[a-z0-9]+(-[a-z0-9]+)*$'
[ "$(sed -n '2p' "$DRAFT")" = '' ] || invalid '草稿第 2 行必須空白'
tail -n +3 "$DRAFT" | grep '^## 前提查證' >/dev/null || invalid '草稿內文缺少 ## 前提查證'
tail -n +3 "$DRAFT" | sed -n '/^## 問題/,/^## /p' | grep -v '^## ' | grep '[^[:space:]]' >/dev/null || invalid '草稿內文缺少 ## 問題（或內容為空）'
LOCK_TEXT="$(python3 "$PROTOCOL_CORE_ROOT/tools/internal/protocol_core.py" lock-read "$PROTOCOL_REPO_ROOT" 2>/dev/null)" || invalid '缺少 .protocol/tools/.protocol-version'
SHA="$(printf '%s\n' "$LOCK_TEXT" | sed -n '1p')"
UPSTREAM="$(printf '%s\n' "$LOCK_TEXT" | sed -n '2s/^# 上游：//p')"
UPSTREAM="${UPSTREAM# }"
[ -n "$UPSTREAM" ] && git -C "$UPSTREAM" rev-parse --show-toplevel >/dev/null 2>&1 || invalid 'protocol-version 第 2 行不是上游 git repo 路徑'
ORIGIN="$(git -C "$UPSTREAM" remote get-url origin 2>/dev/null)" || invalid '上游 git repo 沒有 origin'
case "$ORIGIN" in
    git@github.com:*) TARGET="${ORIGIN#git@github.com:}" ;;
    https://github.com/*) TARGET="${ORIGIN#https://github.com/}" ;;
    *) invalid '上游 origin 必須是 github.com 的 ssh 或 https 位址' ;;
esac
TARGET="${TARGET%.git}"
[[ "$TARGET" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || invalid '上游 origin 無法解析 owner/repo'
command -v gh >/dev/null 2>&1 || failed '找不到 gh'
TEMP_BODY="$(mktemp)" || failed '無法建立暫存檔'
TEMP_ERR=''
trap 'rm -f "$TEMP_BODY" "$TEMP_ERR"' EXIT
TEMP_ERR="$(mktemp)" || failed '無法建立暫存檔'
{ printf 'Reporter: %s\nProtocol: %s\n\n' "$(hostname)" "$SHA"; tail -n +3 "$DRAFT"; } > "$TEMP_BODY" || failed '無法寫入暫存檔'
GH_STATUS=0
gh issue create -R "$TARGET" --title "$SLUG" --body-file "$TEMP_BODY" 2> "$TEMP_ERR" || GH_STATUS=$?
cat "$TEMP_ERR" >&2
if [ "$GH_STATUS" -ne 0 ]; then
    if grep -Fq 'defaultBranchRef' "$TEMP_ERR"; then
        echo 'fine-grained PAT 需要 Contents: Read-only（gh issue create 會讀預設分支）' >&2
    fi
    failed 'gh issue create 非零退出'
fi
