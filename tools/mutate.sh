#!/usr/bin/env bash
#: usage: ./.protocol/tools/mutate.sh <檔案> <old> <new> -- <測試指令...>
#: role: cli

set -uo pipefail

SLOW_HINT_THRESHOLD_SECONDS="${MUTATE_SLOW_HINT_THRESHOLD_SECONDS:-60}"

usage() {
    cat <<'USAGE'
usage: .protocol/tools/mutate.sh <檔案> <old> <new> [--expect-red <測試識別字>]... [--record <票檔>] -- <測試指令...>

反向突變：把 <檔案> 裡唯一命中的 <old> 換成 <new>，跑一次測試指令
（預期紅），還原，再跑一次（預期綠）。兩次輸出都印出來，還原以逐位元組
比對驗證。<old> 必須在 <檔案> 裡剛好命中一次——0 次或 >=2 次都會讓紅綠
兩邊對不上被斷言的那個值。

--expect-red 可重複給多個，突變被殺後比對指名的測試識別字是否都在實際
紅的清單裡（子字串比對，預設支援 pytest 的 FAILED 行與 vitest／jest 的
FAIL／× 行，也可用環境變數 MUTATE_RED_REGEX 自訂抽取規則；取不出來時回
exit 6）。不給時完全不影響其餘行為。

--record <票檔>（可與 --expect-red 交錯）：只有 exit 0（突變被殺）時，把一行
`重現：./.protocol/tools/mutate.sh <參數>`（單引號引用，不含 --record）與一個 text 區塊
（本次 stdout 全文）附加到票檔結尾；不找段落、不改票頭、不 commit，其他 exit 不寫。

  exit 0  突變被殺（紅 -> 綠；給了 --expect-red 時，指名的都在紅的清單裡）
  exit 1  突變沒被殺（仍然綠）
  exit 2  用法錯誤，或 <old> 沒有剛好命中一次
  exit 3  還原後與備份不是逐位元組相同
  exit 4  還原之後測試仍然紅（另有問題，不是「沒被殺」）
  exit 5  突變被殺，但紅的不是 --expect-red 指名的那條
  exit 6  突變被殺，但無法從輸出抽出紅的測試清單，無法驗證 --expect-red
USAGE
}

case "${1:-}" in
    -h|--help) usage; exit 0 ;;
esac

if [ "$#" -lt 5 ]; then
    usage >&2
    exit 2
fi

TARGET="$1"
OLD="$2"
NEW="$3"
shift 3

EXPECT_RED=()
RECORD_TICKET=""
REC_ARGS=("$TARGET" "$OLD" "$NEW")
while [ "${1:-}" = "--expect-red" ] || [ "${1:-}" = "--record" ]; do
    if [ "$#" -lt 2 ]; then
        printf '用法錯誤：%s 之後要接一個值。\n' "$1" >&2
        exit 2
    fi
    if [ "$1" = "--record" ]; then
        RECORD_TICKET="$2"
    else
        EXPECT_RED+=("$2")
        REC_ARGS+=("--expect-red" "$2")
    fi
    shift 2
done

if [ "${1:-}" != "--" ]; then
    printf '用法錯誤：--expect-red 之後、測試指令之前必須是 --。\n' >&2
    exit 2
fi
shift

if [ "$#" -eq 0 ]; then
    printf '用法錯誤：-- 之後要接測試指令。\n' >&2
    exit 2
fi
REC_ARGS+=("--" "$@")

if [ -n "$RECORD_TICKET" ] && [ ! -f "$RECORD_TICKET" ]; then
    printf '用法錯誤：--record %s 不存在或不是一般檔案。\n' "$RECORD_TICKET" >&2
    exit 2
fi

if [ ! -f "$TARGET" ]; then
    printf '用法錯誤：%s 不存在或不是一般檔案。\n' "$TARGET" >&2
    exit 2
fi

if [[ "$OLD" != *$'\n'* ]]; then
    HIT_COUNT="$(grep -o -F -- "$OLD" "$TARGET" | wc -l | tr -d '[:space:]')"
    if [ "$HIT_COUNT" != "1" ]; then
        printf '拒絕：<old> 在 %s 裡命中 %s 次，必須剛好 1 次。\n' "$TARGET" "$HIT_COUNT" >&2
        printf '（0 次或 >=2 次都會讓紅綠兩邊對不上被斷言的那個值）。\n' >&2
        exit 2
    fi
fi

BACKUP="$(mktemp "${TMPDIR:-/tmp}/mutate-sh-backup.XXXXXX")"
MUTATED_OUT="$(mktemp "${TMPDIR:-/tmp}/mutate-sh-mutated-out.XXXXXX")"
RESTORED_OUT="$(mktemp "${TMPDIR:-/tmp}/mutate-sh-restored-out.XXXXXX")"
cp -- "$TARGET" "$BACKUP"

RESTORED=0
CURRENT_CMD_PID=""

restore_target() {
    if [ "$RESTORED" -eq 0 ]; then
        cp -- "$BACKUP" "$TARGET"
        RESTORED=1
    fi
}

cleanup() {
    if [ -n "$CURRENT_CMD_PID" ]; then
        kill "$CURRENT_CMD_PID" 2>/dev/null || true
        wait "$CURRENT_CMD_PID" 2>/dev/null || true
        CURRENT_CMD_PID=""
    fi
    restore_target
    rm -f -- "$BACKUP" "$MUTATED_OUT" "$RESTORED_OUT"
}
RECORD_CAPTURE=""

finalize_record() {
    local code="$1" arg quoted
    [ -n "$RECORD_CAPTURE" ] || return 0
    exec 1>&3 3>&-
    cat -- "$RECORD_CAPTURE"
    if [ "$code" -ne 0 ]; then
        printf -- '--record：exit=%s（突變沒被殺），沒有寫入 %s。\n' "$code" "$RECORD_TICKET" >&2
    else
        local line="重現：./.protocol/tools/mutate.sh"
        for arg in "${REC_ARGS[@]}"; do
            if [[ "$arg" == *$'\n'* ]]; then
                printf -- '--record：參數含換行，一行 重現： 寫不下，沒有寫入 %s。\n' "$RECORD_TICKET" >&2
                line=""
                break
            fi
            quoted="'${arg//\'/\'\"\'\"\'}'"
            line+=" $quoted"
        done
        if [ -n "$line" ]; then
            {
                if [ -s "$RECORD_TICKET" ] && [ -n "$(tail -c 1 -- "$RECORD_TICKET")" ]; then
                    printf '\n'
                fi
                printf '\n%s\n\n```text\n' "$line"
                cat -- "$RECORD_CAPTURE"
                printf '```\n'
            } >>"$RECORD_TICKET"
        fi
    fi
    rm -f -- "$RECORD_CAPTURE"
    RECORD_CAPTURE=""
}

trap 'finalize_record "$?"; cleanup' EXIT

on_signal() {
    local code="$1"
    finalize_record "$code"
    cleanup
    trap - EXIT INT TERM
    printf '中斷：已還原，結束。\n' >&2
    exit "$code"
}
trap 'on_signal 130' INT
trap 'on_signal 143' TERM

run_test() {
    local out_file="$1"
    shift
    "$@" >"$out_file" 2>&1 &
    CURRENT_CMD_PID=$!
    wait "$CURRENT_CMD_PID"
    local status=$?
    CURRENT_CMD_PID=""
    return "$status"
}

elapsed_fmt() {
    local ns="$1"
    printf '%d.%01d' "$((ns / 1000000000))" "$(((ns / 100000000) % 10))"
}

read -r -d '' MUTATE_PY <<'PY' || true
import sys
path, old, new = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, "r", encoding="utf-8") as f:
    text = f.read()
count = text.count(old)
if count != 1:
    print(count)
    sys.exit(1)
with open(path, "w", encoding="utf-8") as f:
    f.write(text.replace(old, new, 1))
PY

MUTATE_HIT_COUNT="$(python3 -c "$MUTATE_PY" "$TARGET" "$OLD" "$NEW")"
MUTATE_STATUS=$?
if [ "$MUTATE_STATUS" -ne 0 ]; then
    if [ -n "$MUTATE_HIT_COUNT" ]; then
        printf '拒絕：<old> 在 %s 裡命中 %s 次，必須剛好 1 次。\n' "$TARGET" "$MUTATE_HIT_COUNT" >&2
        printf '（0 次或 >=2 次都會讓紅綠兩邊對不上被斷言的那個值）。\n' >&2
    else
        printf '拒絕：改值時發現命中次數不是 1（檔案在偵測與改寫之間被動過？）。\n' >&2
    fi
    exit 2
fi

TARGET_PYCACHE="$(dirname -- "$TARGET")/__pycache__"

rm -rf -- tests/__pycache__ "$TARGET_PYCACHE"

MUTATED_START_NS=$(date +%s%N)
run_test "$MUTATED_OUT" "$@"
MUTATED_EXIT=$?
MUTATED_ELAPSED_NS=$(( $(date +%s%N) - MUTATED_START_NS ))
MUTATED_ELAPSED="$(elapsed_fmt "$MUTATED_ELAPSED_NS")"

restore_target

if ! cmp -s -- "$BACKUP" "$TARGET"; then
    printf '致命：還原後與備份不是逐位元組相同，%s 現在的內容不可信，手動核對。\n' "$TARGET" >&2
    exit 3
fi

rm -rf -- tests/__pycache__ "$TARGET_PYCACHE"

RESTORED_START_NS=$(date +%s%N)
run_test "$RESTORED_OUT" "$@"
RESTORED_EXIT=$?
RESTORED_ELAPSED_NS=$(( $(date +%s%N) - RESTORED_START_NS ))
RESTORED_ELAPSED="$(elapsed_fmt "$RESTORED_ELAPSED_NS")"

if [ -n "$RECORD_TICKET" ]; then
    RECORD_CAPTURE="$(mktemp "${TMPDIR:-/tmp}/mutate-sh-record.XXXXXX")"
    exec 3>&1 1>"$RECORD_CAPTURE"
fi

printf '=== 突變後（指令：%s，exit=%s，耗時 %ss）===\n' "$*" "$MUTATED_EXIT" "$MUTATED_ELAPSED"
cat -- "$MUTATED_OUT"
printf '=== 還原後（指令：%s，exit=%s，耗時 %ss）===\n' "$*" "$RESTORED_EXIT" "$RESTORED_ELAPSED"
cat -- "$RESTORED_OUT"

SLOW_HINT_THRESHOLD_NS=$((SLOW_HINT_THRESHOLD_SECONDS * 1000000000))
if [ "$MUTATED_ELAPSED_NS" -ge "$SLOW_HINT_THRESHOLD_NS" ] || [ "$RESTORED_ELAPSED_NS" -ge "$SLOW_HINT_THRESHOLD_NS" ]; then
    printf '提示：這兩次跑分別花了 %ss 與 %ss。一發突變只需要跑覆蓋那段碼的測試檔\n' \
        "$MUTATED_ELAPSED" "$RESTORED_ELAPSED" >&2
    printf '      ——跑全套買到的東西一樣，而且分不出紅的是不是你指名的那一條（見 --expect-red）。\n' >&2
    printf '      （%s 秒這個門檻是任意選的，可用 MUTATE_SLOW_HINT_THRESHOLD_SECONDS 覆寫；只影響這行提示，不影響判定或退出碼。）\n' "$SLOW_HINT_THRESHOLD_SECONDS" >&2
fi

if [ "$MUTATED_EXIT" -ne 0 ] && [ "$RESTORED_EXIT" -eq 0 ]; then
    if [ "${#EXPECT_RED[@]}" -eq 0 ]; then
        printf '突變被殺：紅 -> 綠。\n'
        exit 0
    fi

    if [ -n "${MUTATE_RED_REGEX:-}" ]; then
        mapfile -t ACTUAL_REDS < <(
            sed -E $'s/\x1b\\[[0-9;]*[A-Za-z]//g' -- "$MUTATED_OUT" \
                | grep -oE -- "$MUTATE_RED_REGEX"
        )
    else
        mapfile -t ACTUAL_REDS < <(
            sed -E $'s/\x1b\\[[0-9;]*[A-Za-z]//g' -- "$MUTATED_OUT" | grep -oE '^FAILED [^ ]+' | sed 's/^FAILED //'
            sed -E $'s/\x1b\\[[0-9;]*[A-Za-z]//g' -- "$MUTATED_OUT" | grep -oE '^[[:space:]]*(FAIL|×)[[:space:]]+[^[:space:]].*' | sed -E 's/^[[:space:]]*(FAIL|×)[[:space:]]+//'
        )
    fi

    if [ "${#ACTUAL_REDS[@]}" -eq 0 ]; then
        printf '突變被殺：紅 -> 綠。\n'
        printf '取不出來：輸出裡沒有可辨識的失敗行（pytest FAILED / vitest・jest FAIL・×），無法比對 --expect-red\n' >&2
        printf '指名的測試是否在紅的清單裡——不代表沒紅，可用環境變數 MUTATE_RED_REGEX 覆寫抽取規則。\n' >&2
        exit 6
    fi

    printf '實際紅的（%s 條）：\n' "${#ACTUAL_REDS[@]}"
    printf '  %s\n' "${ACTUAL_REDS[@]}"

    MISMATCH=0
    for want in "${EXPECT_RED[@]}"; do
        hits=0
        for got in "${ACTUAL_REDS[@]}"; do
            case "$got" in
                *"$want"*) hits=$((hits + 1)) ;;
            esac
        done
        printf '指名 %s：命中 %s 次\n' "$want" "$hits"
        if [ "$hits" -eq 0 ]; then
            MISMATCH=1
        fi
    done

    if [ "$MISMATCH" -eq 1 ]; then
        printf '突變被殺，但紅的不是你指名的那條（見上面「實際紅的」清單）。\n' >&2
        exit 5
    fi

    printf '突變被殺：紅 -> 綠，且紅的包含你指名的那條/那些。\n'
    exit 0
fi

if [ "$MUTATED_EXIT" -eq 0 ]; then
    cat >&2 <<'CAUSES'
突變沒被殺（突變後仍然綠）。CLAUDE.md 記著四種成因，不要只想到第一種：
  1. 測試爛——真的沒有斷言到這個值
  2. 突變打在判準的定義域之外（改的不是被斷言的那個值）
  3. 判準本身寫得比它能驗證的範圍大
  4. 測試根本沒跑到這份程式碼
CAUSES
    exit 1
fi

printf '還原之後測試仍然紅——不是「沒被殺」，是還原以外的問題（例如快取，\n' >&2
printf '或這份測試本來就是紅的），手動核對。\n' >&2
exit 4
