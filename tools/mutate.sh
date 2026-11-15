#!/usr/bin/env bash
#: usage: ./.protocol/tools/mutate.sh <檔案> <old> <new> -- <測試指令...>
#: role: cli
# 反向突變六步儀式的腳本化版本。CLAUDE.md 指名它是驗收的主力
# （「突變沒被殺不一定是測試爛」那一節），而 session-workflow/issues/119
# 記著 45 張票各自手打過同一套步驟，其中一次踩到快取讓紅綠兩邊都是假的
# （issues/119 成因①：pytest 用 mtime+size 決定要不要重編，同一秒內改完
# 又改回、且大小沒變時兩個判準都看不出差異）。
#
# 這支工具把六步收進來，唯一留給呼叫者的判斷是「要突變哪個值」——
# 那件事本質上是判斷，issues/119 明寫不要自動選。
#
# 用法：
#   tools/mutate.sh <檔案> <old> <new> [--expect-red <測試識別字>]... -- <測試指令...>
#
#   exit 0  突變被殺：突變後跑紅、還原後跑綠，兩份輸出都印出來
#           （給了 --expect-red 時，另外確認指名的測試都在紅的清單裡）
#   exit 1  突變沒被殺：突變後仍然綠，印出可能的成因（不只是「測試爛」一種）
#   exit 2  用法錯誤，或 <old> 在 <檔案> 裡沒有剛好命中一次
#   exit 3  還原之後與備份不是逐位元組相同——安全網，正常路徑不會走到
#   exit 4  還原之後測試仍然紅——不是「沒被殺」，是還原本身以外的問題
#           （例如快取，或這份測試本來就是紅的），手動核對
#   exit 5  突變被殺，但紅的不是 --expect-red 指名的那條（session-workflow/issues/128：
#           2026-08-18 三次寫錯驗收條件裡，有兩次是「有東西紅了」但紅的不是指名那條，
#           exit 0 蓋不住這個診斷，所以另開一個 exit code）
#
# --expect-red <測試識別字>：可重複給多個。突變被殺後，從測試指令的輸出裡
# 取出實際紅的節點 id（目前只認得 pytest 預設輸出的 `FAILED <nodeid> - ...`
# 這一行），用子字串比對指名的識別字是否命中——呼叫者手上通常只有函式名，
# 而 pytest 印的是 `檔案::函式[參數]`。取不出清單時（測試指令不是 pytest，
# 或輸出裡沒有 FAILED 行）明說「取不出來」並照舊 exit 0——**不當成沒紅**，
# 那個方向的靜默失敗正是本設計要修的東西。不給 --expect-red 時，這整段
# 都不會執行，行為與之前逐位元組相同。
#
# 兩個標題行各印耗時（session-workflow/issues/207）。跑超過 60 秒
# （`MUTATE_SLOW_HINT_THRESHOLD_SECONDS` 可覆寫）時多印一行提示，
# 只印不擋：不影響任何判定或退出碼。
#
# 明確不做的（issues/119「明確不要做的」段）：
#   - 不自動選突變目標：<old>/<new> 由呼叫者給，選擇是判斷，留給人
#   - 不寫進票：只印到標準輸出，貼不貼由人決定
#   - 不動 Makefile 或 pytest.ini
#   - 全程不進版本控制系統：還原靠備份檔逐位元組比對
#     （CLAUDE.md：還原指令分不出「想丟的」跟「不想丟的」，
#     所以這裡另外開一個只有這支工具自己認得的暫存檔）
#   - 不限定測試指令的形狀：`--` 之後全部原樣傳給執行，
#     `tests/__pycache__` 與被突變檔案所在目錄的 `__pycache__` 都清兩次，
#     對非 python 的目標無害（issues/165：後者原本只清前者，
#     突變 `tools/` 裡的檔案時讀到的是還原前那份 .pyc）

set -uo pipefail

# 門檻是任意選的，只影響下面那行提示要不要印，不影響任何判定或退出碼
# （session-workflow/issues/207：一發突變跑全套花了 14:19，而沒有任何東西會講）。
# 可用 MUTATE_SLOW_HINT_THRESHOLD_SECONDS 覆寫，供測試用短門檻，不必真的等 60 秒。
SLOW_HINT_THRESHOLD_SECONDS="${MUTATE_SLOW_HINT_THRESHOLD_SECONDS:-60}"

usage() {
    cat <<'USAGE'
usage: .protocol/tools/mutate.sh <檔案> <old> <new> [--expect-red <測試識別字>]... -- <測試指令...>

反向突變：把 <檔案> 裡唯一命中的 <old> 換成 <new>，跑一次測試指令
（預期紅），還原，再跑一次（預期綠）。兩次輸出都印出來，還原以逐位元組
比對驗證。<old> 必須在 <檔案> 裡剛好命中一次——0 次或 >=2 次都會讓紅綠
兩邊對不上被斷言的那個值。

--expect-red 可重複給多個，突變被殺後比對指名的測試識別字是否都在實際
紅的清單裡（子字串比對，從 pytest 的 FAILED 行取出；取不出來會明說，
不當成沒紅）。不給時完全不影響其餘行為。

  exit 0  突變被殺（紅 -> 綠；給了 --expect-red 時，指名的都在紅的清單裡）
  exit 1  突變沒被殺（仍然綠）
  exit 2  用法錯誤，或 <old> 沒有剛好命中一次
  exit 3  還原後與備份不是逐位元組相同
  exit 4  還原之後測試仍然紅（另有問題，不是「沒被殺」）
  exit 5  突變被殺，但紅的不是 --expect-red 指名的那條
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
while [ "${1:-}" = "--expect-red" ]; do
    if [ "$#" -lt 2 ]; then
        printf '用法錯誤：--expect-red 之後要接一個測試識別字。\n' >&2
        exit 2
    fi
    EXPECT_RED+=("$2")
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

if [ ! -f "$TARGET" ]; then
    printf '用法錯誤：%s 不存在或不是一般檔案。\n' "$TARGET" >&2
    exit 2
fi

# grep -F treats each *line* of the pattern as its own pattern, so a
# multi-line <old> gets miscounted here (a two-line <old> hitting once is
# reported as 2). Only trust this prefilter when <old> is a single line;
# a multi-line <old> skips straight to MUTATE_PY below, whose
# `text.count(old)` is the sole judge and reports the real number
# (session-workflow/issues/209).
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
trap cleanup EXIT

# INT/TERM need their own handler that actually stops the script. A trap that
# only cleans up and returns lets bash resume the interrupted command instead
# of terminating -- the resumed code then runs past a backup `cleanup` already
# deleted, and reports a false "not byte-identical" failure that never happened.
on_signal() {
    local code="$1"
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
        # The multi-line <old> path (grep prefilter skipped above): this is
        # the count that mattered all along -- print it in the same wording
        # the single-line prefilter uses (session-workflow/issues/209).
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

printf '=== 突變後（指令：%s，exit=%s，耗時 %ss）===\n' "$*" "$MUTATED_EXIT" "$MUTATED_ELAPSED"
cat -- "$MUTATED_OUT"
printf '=== 還原後（指令：%s，exit=%s，耗時 %ss）===\n' "$*" "$RESTORED_EXIT" "$RESTORED_ELAPSED"
cat -- "$RESTORED_OUT"

SLOW_HINT_THRESHOLD_NS=$((SLOW_HINT_THRESHOLD_SECONDS * 1000000000))
if [ "$MUTATED_ELAPSED_NS" -ge "$SLOW_HINT_THRESHOLD_NS" ] || [ "$RESTORED_ELAPSED_NS" -ge "$SLOW_HINT_THRESHOLD_NS" ]; then
    printf '提示：這兩次跑分別花了 %ss 與 %ss。一發突變只需要跑覆蓋那段碼的測試檔\n' \
        "$MUTATED_ELAPSED" "$RESTORED_ELAPSED" >&2
    printf '      ——跑全套買到的東西一樣，而且分不出紅的是不是你指名的那一條（見 --expect-red）。\n' >&2
fi

if [ "$MUTATED_EXIT" -ne 0 ] && [ "$RESTORED_EXIT" -eq 0 ]; then
    if [ "${#EXPECT_RED[@]}" -eq 0 ]; then
        printf '突變被殺：紅 -> 綠。\n'
        exit 0
    fi

    mapfile -t ACTUAL_REDS < <(grep -oE '^FAILED [^ ]+' -- "$MUTATED_OUT" | sed 's/^FAILED //')

    if [ "${#ACTUAL_REDS[@]}" -eq 0 ]; then
        printf '突變被殺：紅 -> 綠。\n'
        printf '取不出來：輸出裡沒有 pytest 的 FAILED 行，無法比對 --expect-red\n' >&2
        printf '指名的測試是否在紅的清單裡——不代表沒紅，手動核對突變後那份輸出。\n' >&2
        exit 0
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
