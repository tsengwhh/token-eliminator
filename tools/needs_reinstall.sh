#!/usr/bin/env bash
#: role: cli
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
set -uo pipefail

usage() {
    cat <<'USAGE'
usage: needs_reinstall.sh [上游路徑]

問一個機械問題：這份協定是不是落後上游了？判準是兩個 SHA
（.protocol/tools/.protocol-version 記下的那個，與上游 repo 現在的 HEAD）。

  exit 0  已經是最新的
  exit 1  舊了，印出落後幾個 commit，以及要在上游跑的那一行
  exit 3  答不出來——三種成因，各自印出是哪一種：
            .protocol/tools/.protocol-version 不存在（沒裝過，或有人手抄過去）
            上游路徑不存在（repo 被搬走或改名了）
            上游不是 git repo
          第四種也回 3：上游不認得記下的那個 SHA
          （上游 rebase 過，或消費者手上這版反而比上游新）。
          「我不認得你手上那一版」與「你舊了 N 版」是不同的答案，
          把前者印成後者就是在編一個數字。

  上游路徑  預設讀 .protocol-version 第 2 行；repo 被搬走時用這個覆寫，
            因為搬完之後檔案裡那行就是錯的。

它不會自己更新，也不比對檔案內容——判準只有兩個 SHA。
USAGE
}

case "${1:-}" in
    -h|--help) usage; exit 0 ;;
esac

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OVERRIDE_UPSTREAM="${1:-}"

VERSION_FILE="$HERE/.protocol-version"
LOCK_TEXT="$(python3 "$HERE/internal/protocol_core.py" lock-read "$PROTOCOL_REPO_ROOT" 2>/dev/null)"
if [ -z "$LOCK_TEXT" ]; then
    printf '答不出來：%s 不存在（沒裝過，或有人手抄過去）。\n' "$VERSION_FILE" >&2
    exit 3
fi

RECORDED_SHA="$(printf '%s\n' "$LOCK_TEXT" | sed -n '1p' | tr -d '[:space:]')"
if [ -z "$RECORDED_SHA" ]; then
    printf '答不出來：%s 第一行是空的，讀不到記下的 SHA。\n' "$VERSION_FILE" >&2
    exit 3
fi

if [ -n "$OVERRIDE_UPSTREAM" ]; then
    UPSTREAM="$OVERRIDE_UPSTREAM"
else
    UPSTREAM_LINE="$(printf '%s\n' "$LOCK_TEXT" | sed -n '2p')"
    UPSTREAM="${UPSTREAM_LINE#\# 上游：}"
    if [ "$UPSTREAM" = "$UPSTREAM_LINE" ] || [ -z "$UPSTREAM" ]; then
        printf '答不出來：%s 第 2 行讀不出上游路徑（格式應為「# 上游：<path>」）。\n' "$VERSION_FILE" >&2
        printf '也可以用 %s <上游路徑> 直接指定。\n' "$(basename "${BASH_SOURCE[0]}")" >&2
        exit 3
    fi
fi

if [ ! -d "$UPSTREAM" ]; then
    printf '答不出來：上游路徑不存在：%s（repo 被搬走或改名了嗎？用參數指定新路徑）\n' "$UPSTREAM" >&2
    exit 3
fi

if ! git -C "$UPSTREAM" rev-parse --git-dir >/dev/null 2>&1; then
    printf '答不出來：%s 不是 git repo。\n' "$UPSTREAM" >&2
    exit 3
fi

if ! git -C "$UPSTREAM" cat-file -e "${RECORDED_SHA}^{commit}" 2>/dev/null; then
    printf '答不出來：上游不認得記下的那個 SHA（%s）。\n' "$RECORDED_SHA" >&2
    printf '可能是上游 rebase 過，或你手上這份版本反而比上游新（例如從別處投放過）。\n' >&2
    printf '這不是「舊了 N 版」，是「我不認得你手上那一版」——不編一個數字。\n' >&2
    exit 3
fi

UPSTREAM_HEAD="$(git -C "$UPSTREAM" rev-parse HEAD)"

if [ "$RECORDED_SHA" = "$UPSTREAM_HEAD" ]; then
    printf '已經是最新的（%s）\n' "$RECORDED_SHA"
    exit 0
fi

if ! git -C "$UPSTREAM" merge-base --is-ancestor "$RECORDED_SHA" "$UPSTREAM_HEAD" 2>/dev/null; then
    printf '答不出來：記下的 SHA（%s）不在上游目前這條歷史線上。\n' "$RECORDED_SHA" >&2
    printf '可能是上游 rebase 過，或你手上這份版本反而比上游新（例如從別處投放過）。\n' >&2
    printf '這不是「舊了 N 版」，是「我不認得你手上那一版」——不編一個數字。\n' >&2
    exit 3
fi

COUNT="$(git -C "$UPSTREAM" rev-list --count "${RECORDED_SHA}..${UPSTREAM_HEAD}")"
printf '舊了：落後上游 %s 個 commit（%s..%s）\n' "$COUNT" "$RECORDED_SHA" "$UPSTREAM_HEAD"
printf '要跑：(cd %s && ./install.sh <這個消費者 repo 的路徑>)\n' "$UPSTREAM"
exit 1
