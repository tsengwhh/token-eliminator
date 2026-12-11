#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook

set -uo pipefail

MAX_BLOCKS=3

if [ -z "${CLAUDE_PUSH_TICKET:-}" ]; then
    exit 0
fi

REPO="$PROTOCOL_REPO_ROOT"
TICKET="$CLAUDE_PUSH_TICKET"
STAGE="${CLAUDE_PUSH_STAGE:-implement}"
source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
if [ -n "${CLAUDE_PUSH_STATE_DIR:-}" ]; then
    STATE_DIR="$CLAUDE_PUSH_STATE_DIR"
else
    STATE_DIR="${XDG_RUNTIME_DIR:-/tmp}/claude-push-one-$(repo_scope_id "$REPO")"
fi
KEY="$(printf '%s' "${CLAUDE_PUSH_RUN:-$TICKET-$STAGE}" | tr '/.' '--')"
COUNTER="$STATE_DIR/$KEY.blocks"
RECORD="$(push_run_record_path "$STATE_DIR" "${CLAUDE_PUSH_RUN:-$TICKET-$STAGE}")"

cat >/dev/null 2>&1 || true   # drain the payload; this gate reads git, not stdin

committed_status() {
    git -C "$REPO" show "master:$TICKET" 2>/dev/null | head -1 |
        sed -n 's/^[Ss]tatus:[[:space:]]*//p' | tr -d '\r' | tr '[:upper:]' '[:lower:]'
}

STATUS="$(committed_status)"

note() {  # <verdict> [count] -- one append-only line: which decision, against what
    mkdir -p "$STATE_DIR" 2>/dev/null || return 0
    printf '%s\t%s\t%s\t%s\tblocks=%s\thead=%s\n' \
        "$(date -Is)" "$TICKET" "$STAGE" "$1" "${2:-0}" \
        "$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?')" \
        >> "$RECORD" 2>/dev/null || true
}

case "$STATUS" in
    resolved|wontfix)
        SELF_ACTOR=1
        if [ "$STAGE" = 'close' ] && [ -n "${CLAUDE_PUSH_BASE:-}" ] &&
            [ -n "${CLAUDE_PUSH_RUN:-}" ]; then
            if BASE_TICKET="$(git -C "$REPO" show "$CLAUDE_PUSH_BASE:$TICKET" 2>/dev/null)"; then
                if printf '%s\n' "$BASE_TICKET" |
                    sed -n 's/^[Aa]ctor:[[:space:]]*//p' | tr -d '\r' |
                    grep -qxF "$CLAUDE_PUSH_RUN"; then
                    SELF_ACTOR=1
                else
                    SELF_ACTOR=0
                fi
            fi
        fi

        if [ "$SELF_ACTOR" -eq 0 ]; then
            :
        else
        mkdir -p "$STATE_DIR" 2>/dev/null || true
        CLOSED_COUNT=$(( $(cat "$COUNTER" 2>/dev/null || echo 0) + 1 ))
        printf '%s' "$CLOSED_COUNT" > "$COUNTER"
        if [ "$CLOSED_COUNT" -gt "$MAX_BLOCKS" ]; then
            if [ "$CLOSED_COUNT" -eq $(( MAX_BLOCKS + 1 )) ]; then
                printf '[push gate] %s 在 master 上已經是 %s，擋了 %s 次，放行。\n' \
                    "$TICKET" "$STATUS" "$MAX_BLOCKS" >&2
                note 'let-go:closed' "$CLOSED_COUNT"
            fi
            exit 0
        fi
        note "refused:${STAGE}-closed-$STATUS" "$CLOSED_COUNT"
        if [ "$STAGE" = 'close' ]; then
            MECHANISM="在被派來做這一棒之前就已經是這張票的 Actor，或這一棒讀不到
CLAUDE_PUSH_BASE／CLAUDE_PUSH_RUN（安全預設是拒絕）——兩種情況都不能自己關這張票。"
        else
            MECHANISM="不是 close 棒——只有 close 棒可以關票，這跟你是不是這張票的
Actor、跟 CLAUDE_PUSH_BASE／CLAUDE_PUSH_RUN 都無關。"
        fi
        case "$STAGE" in
            implement)
                DISPOSITION="  1. 是你寫的 → 把 header 改回去並 commit：
       Status: needs-review / Owner: decider / Stage: review"
                ;;
            review|close)
                DISPOSITION="  1. 是你寫的 → 把 header 改回去並 commit：
       審查完成 → Status: needs-close / Owner: decider / Stage: close
       需要裁決 → Status: needs-triage / Owner: decider / Stage: close"
                ;;
            triage)
                DISPOSITION="  1. 是你寫的 → 把 header 改回去並 commit，選你原本該路由的其中一個：
       Status: ready-for-agent / Owner: push    / Stage: implement
       Status: needs-review    / Owner: push    / Stage: review
       Status: needs-close     / Owner: decider / Stage: close
       Status: needs-triage    / Owner: decider / Stage: close"
                ;;
        esac
        REASON="$(cat <<EOF
master 上 $TICKET 的 Status: 是 $STATUS。你（run ${CLAUDE_PUSH_RUN:-?}，$STAGE 棒）
$MECHANISM

**這句話沒有指控你。** 有兩種成因，處置不同：

$DISPOSITION
  2. 是裁決端在你整合期間合法關掉的 → **什麼都不用做。**
     不要把它改回去（body 裡已經有 ## 關票 段落，改 header 會製造不一致）。
     這個閘門會在第 $MAX_BLOCKS 次之後自己放行。

（第 $CLOSED_COUNT 次，上限 $MAX_BLOCKS 次）
EOF
        )"
            PY_BIN="$REPO/.venv/bin/python"
            [ -x "$PY_BIN" ] || PY_BIN=python3
            "$PY_BIN" -c 'import json,sys; print(json.dumps({"decision":"block","reason":sys.argv[1]}, ensure_ascii=False))' "$REASON"
            exit 0
        fi
        ;;
esac

STOP_DIRTY_EXEMPT=('.scratch/rule-hits.log')
if [ "$STAGE" = 'implement' ] || [ "$STAGE" = 'review' ]; then
    PY_BIN="$REPO/.venv/bin/python"
    [ -x "$PY_BIN" ] || PY_BIN=python3
    mutation_field() {  # <rev> -- the ticket's Mutation: value at <rev>, lowercased
        git -C "$REPO" show "$1:$TICKET" 2>/dev/null |
            "$PY_BIN" "$PROTOCOL_CORE_ROOT/tools/lib/ticket_header.py" get Mutation 2>/dev/null |
            tr -d '\r' | tr '[:upper:]' '[:lower:]'
    }
    if [ "$(mutation_field master)" = 'none' ]; then
        BASE_MUTATION=''
        [ -n "${CLAUDE_PUSH_BASE:-}" ] && BASE_MUTATION="$(mutation_field "$CLAUDE_PUSH_BASE")"
        if [ "$BASE_MUTATION" != 'none' ]; then
            MUTATION_COUNTER="$STATE_DIR/$KEY.mutation-count"
            mkdir -p "$STATE_DIR" 2>/dev/null || true
            MUTATION_COUNT=$(( $(cat "$MUTATION_COUNTER" 2>/dev/null || echo 0) + 1 ))
            printf '%s' "$MUTATION_COUNT" > "$MUTATION_COUNTER"
            if [ "$MUTATION_COUNT" -gt "$MAX_BLOCKS" ]; then
                if [ "$MUTATION_COUNT" -eq $(( MAX_BLOCKS + 1 )) ]; then
                    note 'released:mutation-exempt-added' "$MUTATION_COUNT"
                fi
            else
                note 'block:mutation-exempt-added' "$MUTATION_COUNT"
                REASON="$TICKET 的 Mutation: none 只能由裁決端在派棒前寫入；這一棒的基底未授權此豁免。
把它從票頭刪掉再 commit。（第 $MUTATION_COUNT 次，上限 $MAX_BLOCKS 次）"
                "$PY_BIN" -c 'import json,sys; print(json.dumps({"decision":"block","reason":sys.argv[1]}, ensure_ascii=False))' "$REASON"
                exit 0
            fi
        fi
    fi
fi
if [ "$STAGE" = 'review' ] && [ "$STATUS" = 'needs-close' ] &&
    [ -x "$PROTOCOL_CORE_ROOT/tools/close_reproduced.py" ]; then
    REPRO_COUNTER="$STATE_DIR/$KEY.repro-count"
    if REPRO_ERR="$("$PROTOCOL_CORE_ROOT/tools/close_reproduced.py" --check --require-review "$TICKET" 2>&1 >/dev/null)"; then
        :
    else
        mkdir -p "$STATE_DIR" 2>/dev/null || true
        REPRO_COUNT=$(( $(cat "$REPRO_COUNTER" 2>/dev/null || echo 0) + 1 ))
        printf '%s' "$REPRO_COUNT" > "$REPRO_COUNTER"
        if [ "$REPRO_COUNT" -gt "$MAX_BLOCKS" ]; then
            if [ "$REPRO_COUNT" -eq $(( MAX_BLOCKS + 1 )) ]; then
                note 'released:repro-unparseable' "$REPRO_COUNT"
            fi
        else
            note 'block:repro-unparseable' "$REPRO_COUNT"
            REASON="$TICKET 的「重現：」行 close_reproduced.py 解析不過：

$REPRO_ERR

「重現：」行用 shlex.split 解析、不經 shell：不能用 \$'…'、不能多行、
要以 "$PROTOCOL_CORE_ROOT/tools/mutate.sh" 開頭；改好再 commit。（第 $REPRO_COUNT 次，上限 $MAX_BLOCKS 次）"
            PY_BIN="$REPO/.venv/bin/python"
            [ -x "$PY_BIN" ] || PY_BIN=python3
            "$PY_BIN" -c 'import json,sys; print(json.dumps({"decision":"block","reason":sys.argv[1]}, ensure_ascii=False))' "$REASON"
            exit 0
        fi
    fi
fi

DIRTY="$(git -C "$REPO" status --porcelain 2>/dev/null || true)"
for _exempt in "${STOP_DIRTY_EXEMPT[@]}"; do
    DIRTY="$(printf '%s\n' "$DIRTY" | grep -v -- "$_exempt" || true)"
done
DIRTY="$(printf '%s' "$DIRTY" | sed '/^[[:space:]]*$/d')"
if [ -n "$DIRTY" ]; then
    note 'block:main-tree-dirty'
    REASON="$(cat <<EOF
主樹有未提交的改動，而你是 $TICKET 的 $STAGE 棒：

$DIRTY

**這句話沒有指控你。** 兩種成因，處置不同：

  1. 是你寫的 → PUSH 棒不在主樹寫入。開一棵 worktree（$PROTOCOL_CORE_ROOT/tools/new_worktree.sh），
     把改動搬過去，commit 後用 $PROTOCOL_CORE_ROOT/tools/integrate.sh --post-merge <worktree> -- <覆蓋測試> 整合。
  2. 是裁決端同時在主樹編輯 → **不是你的，什麼都不用做**，
     這個閘門會在第 $MAX_BLOCKS 次之後自己放行。
EOF
    )"
    mkdir -p "$STATE_DIR" 2>/dev/null || true
    DIRTY_COUNT=$(( $(cat "$COUNTER" 2>/dev/null || echo 0) + 1 ))
    printf '%s' "$DIRTY_COUNT" > "$COUNTER"
    if [ "$DIRTY_COUNT" -gt "$MAX_BLOCKS" ]; then
        note 'let-go:main-tree-dirty' "$DIRTY_COUNT"
        exit 0
    fi
    PY_BIN="$REPO/.venv/bin/python"
    [ -x "$PY_BIN" ] || PY_BIN=python3
    "$PY_BIN" -c 'import json,sys; print(json.dumps({"decision":"block","reason":sys.argv[1]}, ensure_ascii=False))' "$REASON"
    exit 0
fi

case "$STAGE" in
    review)    HANDED='needs-review' ;;
    close)     HANDED='needs-close' ;;
    implement) HANDED='ready-for-agent' ;;
    triage)    HANDED='needs-triage' ;;
    *)         HANDED='ready-for-agent' ;;
esac

if [ -n "$STATUS" ] && [ "$STATUS" != "$HANDED" ]; then
    note 'let-go:routed'
    rm -f "$COUNTER"
    exit 0
fi

mkdir -p "$STATE_DIR" 2>/dev/null || true
COUNT=$(( $(cat "$COUNTER" 2>/dev/null || echo 0) + 1 ))
printf '%s' "$COUNT" > "$COUNTER"

if [ "$COUNT" -gt "$MAX_BLOCKS" ]; then
    printf '[push gate] 已經擋了 %s 次而 %s 的 header 還是 ready-for-agent，放行。\n' \
        "$MAX_BLOCKS" "$TICKET" >&2
    printf '  這代表「commit 了嗎」對這一次不是可滿足的問題——那是這個閘門的設計前提壞了，\n' >&2
    printf '  請把這一行連同該 session 的輸出寫進 push-lifecycle/issues/01。\n' >&2
    note 'let-go:max-blocks' "$COUNT"
    rm -f "$COUNTER"
    exit 0
fi

REASON="$(cat <<EOF
你是為「$TICKET 的 $STAGE 階段」建立的一次性 session，而那件事還沒有落地：
master 上這張票的 Status: 仍然是 $HANDED——與你接手時一樣，所以它沒有被路由過。

協定裡沒有「在這個狀態下結束回合」這個動作。做完最後一筆改動之後：
  1. commit（在你自己的 worktree／branch 上），照 .protocol/docs/agents/integration.md 併回 master
  2. 把票檔第 1–3 行路由到下一棒，一起 commit：
       implement 做完   → Status: needs-review    / Owner: push     / Stage: review
       （L1 且不在 review_policy.py 例外清單 → Status: needs-close / Owner: decider / Stage: close，Resolution 附重現：行）
       review 通過      → Status: needs-close     / Owner: decider  / Stage: close
       review 第一次退回 → Status: ready-for-agent / Owner: push     / Stage: implement / Bounces: 1
       review 第二次退回 → 這代表票問錯了問題，不要再退回實作：
                          Status: needs-triage / Owner: decider / Stage: close / Bounces: 2
       close 做完       → 跑 ./.protocol/tools/close_ticket.sh <票>（它會改三個檔案並檢查一致）
       close 棒不能關   → 票上還有待裁決的問題：
                          Status: needs-triage / Owner: decider / Stage: close
  3. 需要裁決而不是實作 → Status: needs-triage / Owner: decider，同樣要 commit

還沒做完就繼續做，不要停。（第 $COUNT 次提醒，上限 $MAX_BLOCKS 次）
EOF
)"

note 'block' "$COUNT"

PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY=python3
"$PY" -c 'import json,sys; print(json.dumps({"decision":"block","reason":sys.argv[1]}, ensure_ascii=False))' "$REASON"
exit 0
