#!/usr/bin/env bash
#: usage: ./.protocol/tools/trunk_verify.sh [--once | --watch [--interval N] [--for SECONDS]]
#: role: cli
set -uo pipefail

TOOLS_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=repo_lock_scope.sh
source "$TOOLS_DIR/lib/protocol_roots.sh"
source "$TOOLS_DIR/lib/repo_lock_scope.sh"

die() { printf '%s\n' "$1" >&2; exit 2; }

ORIGINAL_ARGS=("$@")
MODE=once
INTERVAL=30
FOR=28800
while [ $# -gt 0 ]; do
    case "$1" in
        --once) MODE=once ;;
        --watch) MODE=watch ;;
        --interval) [ -n "${2:-}" ] || die "--interval 要給秒數"; INTERVAL="$2"; shift ;;
        --for) [ -n "${2:-}" ] || die "--for 要給秒數"; FOR="$2"; shift ;;
        -h|--help) sed -n 2,3p "$0" | sed "s/^# //"; exit 0 ;;
        *) die "不認得的參數：$1（用法：trunk_verify.sh [--once | --watch [--interval N] [--for SECONDS]]）" ;;
    esac
    shift
done

COMMON="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
    || die "目前所在目錄不是 git repo——這支工具用 cwd 判斷要操作哪個 repo。"
REPO="$(dirname "$COMMON")"
SCOPE="$(repo_scope_id "$REPO")"
PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY=python3
LOCK_FILE="$("$PY" -S "$TOOLS_DIR/lib/services_registry.py" --repo "$REPO" --lock trunk_verify)" \
    || die "取得鎖檔路徑失敗"
LOCK_DIR="$(dirname "$LOCK_FILE")"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/claude-trunk-verify-$SCOPE"
RED_FILE="$STATE_DIR/red"
TREE="$REPO/.worktrees/trunk-verify"
CMD="${TRUNK_VERIFY_CMD:-make verify-steps}"
DOCS_CMD="${TRUNK_VERIFY_DOCS_CMD:-make verify-docs}"
ACTIVE_CMD="$CMD"
ROUND_KIND=full
LIMIT="${TRUNK_VERIFY_TIMEOUT:-1800}"
RED_NODES_MAX="${TRUNK_RED_NODES_MAX:-200}"
ZERO=0000000000000000000000000000000000000000

mkdir -p "$LOCK_DIR" || die "建不出鎖目錄 $LOCK_DIR"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    printf '已有驗證者在跑（pid %s）——這一支什麼都不做。\n' \
        "$(cat "$LOCK_DIR/trunk.pid" 2>/dev/null || echo '?')"
    exit 0
fi
printf '%s\n' "$$" > "$LOCK_DIR/trunk.pid"

VERIFY_PID=''
YIELD_PID=''
interrupt_verification() {
    trap '' TERM INT HUP
    [ -n "$YIELD_PID" ] && kill -TERM "$YIELD_PID" 2>/dev/null
    if [ -n "$VERIFY_PID" ]; then
        kill -TERM -- "-$VERIFY_PID" 2>/dev/null || true
        local deadline=$((SECONDS + 10))
        while kill -0 "$VERIFY_PID" 2>/dev/null && [ "$SECONDS" -lt "$deadline" ]; do
            sleep .05
        done
        if kill -0 "$VERIFY_PID" 2>/dev/null; then
            kill -KILL -- "-$VERIFY_PID" 2>/dev/null || true
        fi
        wait "$VERIFY_PID" 2>/dev/null || true
    fi
    rm -f "$LOCK_DIR/current"  # interrupted verification is not a result
    exit 143
}
trap interrupt_verification TERM INT HUP

link_list() {
    local configured=''
    if [ -f "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" ]; then
        configured="$(PROTOCOL_REPO_ROOT="$REPO" python3 -S "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" get worktree_links)" || return 1
    fi
    if [ -n "$configured" ]; then
        printf '%s\n' "$configured" | cut -f1
    else
        printf '%s\n' .venv frontend/node_modules
    fi
}

MISSING_LINKS=''
ensure_links() {
    local list rel
    list="$(link_list)" || { printf 'protocol 設定檔無法讀取（worktree_links）。\n' >&2; return 1; }
    MISSING_LINKS=''
    while IFS= read -r rel; do
        [ -n "$rel" ] || continue
        if [ ! -e "$REPO/$rel" ]; then
            [ -d "$REPO/$(dirname "$rel")" ] && MISSING_LINKS="${MISSING_LINKS:+$MISSING_LINKS }$rel"
            continue
        fi
        if [ ! -e "$TREE/$rel" ] && [ ! -L "$TREE/$rel" ]; then
            mkdir -p "$(dirname "$TREE/$rel")"
            ln -sT "$REPO/$rel" "$TREE/$rel" 2>/dev/null || true
        fi
    done <<< "$list"
    if [ -f "$REPO/.env" ] && [ ! -e "$TREE/.env" ]; then
        cp "$REPO/.env" "$TREE/.env" 2>/dev/null || true
    fi
}

ensure_tree() {  # ensure_tree <sha>
    if [ ! -e "$TREE/.git" ]; then
        mkdir -p "$REPO/.worktrees"
        git -C "$REPO" worktree add -q --detach "$TREE" "$1" || return 1
    fi
    ensure_links
}

prepare_tree() {  # prepare_tree <sha>
    ensure_tree "$1" || return 1
    git -C "$TREE" checkout -q -f --detach "$1" || return 1
    git -C "$TREE" clean -q -ffdx || return 1
    if [ -L "$REPO/.protocol" ] && [ -e "$REPO/.protocol" ] &&
       ! git -C "$REPO" ls-files --error-unmatch .protocol >/dev/null 2>&1 &&
       [ ! -e "$TREE/.protocol" ] && [ ! -L "$TREE/.protocol" ]; then
        ln -sT "$(readlink -f "$REPO/.protocol")" "$TREE/.protocol" || return 1
    fi
    ensure_links
}

candidate_core() {
    local core="$TREE"
    if [ -e "$TREE/.protocol" ]; then
        core="$(cd -P "$TREE/.protocol" && pwd -P)" || return 1
    elif [ -f "$PROTOCOL_CORE_ROOT/.protocol-core" ]; then
        core="$PROTOCOL_CORE_ROOT"
    fi
    printf '%s\n' "$core"
}

yield_to_integration() {
    local lock max waited=0 started=$SECONDS pid
    lock="$(integration_yield_lock "$REPO")"
    max="${TRUNK_YIELD_MAX:-900}"
    mkdir -p "$(dirname "$lock")" 2>/dev/null || return 0
    exec 7>"$lock" || return 0
    flock -x -w "$max" 7 &
    pid=$!
    YIELD_PID=$pid
    wait "$pid"
    local rc=$?
    YIELD_PID=''
    waited=$((SECONDS - started))
    if [ "$rc" -ne 0 ]; then
        printf '讓路逾時（%s 秒），照跑\n' "$waited" >&2
    elif [ "$waited" -gt 1 ]; then
        printf '讓路給整合：等了 %s 秒\n' "$waited" >&2
    fi
}

admit_when_quiet() {
    local file load limit max poll started=$SECONDS waited pid announced=0
    file="${TRUNK_LOADAVG_FILE:-/proc/loadavg}"
    max="${TRUNK_ADMIT_MAX_WAIT:-1200}"
    poll="${TRUNK_ADMIT_POLL:-15}"
    limit="${TRUNK_ADMIT_LOAD:-$(awk -v c="${TRUNK_ADMIT_CPUS:-$(nproc)}" 'BEGIN { print c * 0.75 }')}"
    while :; do
        [ -r "$file" ] || return 0
        load="$(awk '{ print $1 }' "$file" 2>/dev/null)"
        [ -n "$load" ] || return 0
        awk -v l="$load" -v t="$limit" 'BEGIN { exit !(l < t) }' && break
        waited=$((SECONDS - started))
        if [ "$waited" -ge "$max" ]; then
            printf '准入逾時（%s 秒），照跑\n' "$waited" >&2
            return 0
        fi
        if [ "$announced" -eq 0 ]; then
            printf '等負載降下來：load %s ≥ %s\n' "$load" "$limit" >&2
            announced=1
        fi
        sleep "$poll" &
        pid=$!
        YIELD_PID=$pid
        wait "$pid"
        YIELD_PID=''
    done
    [ "$announced" -eq 1 ] && printf '准入：等了 %s 秒\n' "$((SECONDS - started))" >&2
    return 0
}

green_at() {
    prepare_tree "$1" || { printf '建不出驗證用的樹：%s\n' "$TREE" >&2; return 2; }
    admit_when_quiet
    yield_to_integration
    exec 7>&-
    local started rc output="${2:-$LOCK_DIR/verify-output}"
    started="$(date +%s)"
    printf '%s\t%s\t%s\t%s\n' "$1" "$started" "${BISECT_STEP:-0}" "$ROUND_KIND" > "$LOCK_DIR/current"
    PROTOCOL_REPO_ROOT="$TREE" PROTOCOL_CORE_ROOT="$(candidate_core)" timeout "$LIMIT" bash -c 'cd "$1" && exec bash -c "$2"' bash "$TREE" "$ACTIVE_CMD" > "$output" 2>&1 &
    VERIFY_PID=$!
    wait "$VERIFY_PID"
    rc=$?
    VERIFY_PID=''
    cat "$output" >&2
    rm -f "$LOCK_DIR/current"
    local times=durations
    [ "$ROUND_KIND" = full ] || times=durations-docs
    mkdir -p "$STATE_DIR"
    printf '%s\n' "$(( $(date +%s) - started ))" >> "$STATE_DIR/$times"
    tail -n 20 "$STATE_DIR/$times" > "$STATE_DIR/$times.tmp"
    mv "$STATE_DIR/$times.tmp" "$STATE_DIR/$times"
    return "$rc"
}

node_prefix() {
    local prefix='' py
    if [ -f "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" ]; then
        prefix="$(PROTOCOL_REPO_ROOT="$REPO" python3 -S "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" get trunk_flake_rerun)" || return 1
    fi
    [ "$prefix" != off ] || return 1
    py="$TREE/.venv/bin/python"
    [ -x "$py" ] || py=python3
    NODE_PREFIX="${prefix:-env -u PYTEST_ADDOPTS $py -m pytest -q -p no:xdist}"
}

run_nodes() {  # run_nodes <sha> <output> <node>...
    local sha="$1" output="$2" quoted rc
    shift 2
    printf -v quoted ' %q' "$@"
    prepare_tree "$sha" || return 125
    PROTOCOL_REPO_ROOT="$TREE" PROTOCOL_CORE_ROOT="$(candidate_core)" timeout 600 bash -c 'cd "$1" && exec bash -c "$2"' bash "$TREE" "$NODE_PREFIX$quoted" > "$output" 2>&1 &
    VERIFY_PID=$!
    wait "$VERIFY_PID"
    rc=$?
    VERIFY_PID=''
    cat "$output" >&2
    return "$rc"
}

nodes_green_at() {  # nodes_green_at <sha>  (uses BISECT_NODES)
    NODES_RC=0
    run_nodes "$1" "$LOCK_DIR/rerun-output" "${BISECT_NODES[@]}" || NODES_RC=$?
    [ "$NODES_RC" -eq 0 ] || [ "$NODES_RC" -eq 4 ] || [ "$NODES_RC" -eq 5 ]
}

NODES_RC=0
BISECT_NODES=()

bisect_first_red() {  # bisect_first_red <sha>...
    local -a C=("$@")
    local lo=0 hi=$(( ${#C[@]} - 1 )) mid rc BISECT_STEP=0
    while [ "$lo" -lt "$hi" ]; do
        mid=$(( (lo + hi) / 2 ))
        BISECT_STEP=$(( BISECT_STEP + 1 ))
        rc=0
        if [ "${#BISECT_NODES[@]}" -gt 0 ]; then
            nodes_green_at "${C[$mid]}" || rc=$?
            if [ "$NODES_RC" -eq 124 ]; then  # midpoint timeout: recheck this candidate
                BISECT_NODES=()
                printf '紅的節點單跑逾時，改跑全套\n'
                rc=0
                green_at "${C[$mid]}" || rc=$?
            fi
        else
            green_at "${C[$mid]}" || rc=$?
        fi
        if [ "$rc" -eq 0 ]; then
            lo=$(( mid + 1 ))
        else
            hi=$mid
        fi
    done
    CULPRIT="${C[$lo]}"
}

confirm_flake() {  # confirm_flake <tip>
    local node attempt count stamp joined
    local -a nodes
    mapfile -t nodes < <(awk '/^FAILED / { name = substr($0, 8); sub(/ - .*/, "", name); print name }' \
        "$LOCK_DIR/tip-output")
    [ "${#nodes[@]}" -ge 1 ] && [ "${#nodes[@]}" -le 20 ] || return 1
    node_prefix || return 1
    for attempt in 1 2 3; do
        run_nodes "$1" "$LOCK_DIR/rerun-output" "${nodes[@]}" || return 1
    done
    joined="$(IFS=,; printf '%s' "${nodes[*]}")"
    printf 'trunk flake：%s 條單跑 3 次皆綠，視為綠（%s）\n' "${#nodes[@]}" "$joined"
    for node in "${nodes[@]}"; do
        stamp="$(date -Is)"
        printf '%s\t%s\t%s\n' "$stamp" "$1" "$node" >> "$STATE_DIR/flakes.tsv"
        count="$(awk -F '\t' -v node="$node" '$3 == node { n++ } END { print n + 0 }' "$STATE_DIR/flakes.tsv")"
        if [ "$(( count % 3 ))" -eq 0 ]; then
            printf '%s\t%s\t%s\t%s\n' "$stamp" "$node" "$count" "$1" >> "$STATE_DIR/flake-alerts.tsv"
            bash "$TOOLS_DIR/notify.sh" "trunk flake ×$count: $node" || true
        fi
    done
    return 0
}

choose_round() {  # choose_round <ver> <tip>
    local ver="$1" tip="$2" regex files
    ROUND_KIND=full
    ACTIVE_CMD="$CMD"
    [ -n "$ver" ] || return 0
    [ -f "$TOOLS_DIR/needs_reverify.sh" ] || return 0
    regex="$(cd "$REPO" && PROTOCOL_REPO_ROOT="$REPO" bash "$TOOLS_DIR/needs_reverify.sh" --exempt-regex 2>/dev/null)" || return 0
    [ -n "$regex" ] || return 0
    files="$(git -C "$REPO" diff --name-only "$ver" "$tip" 2>/dev/null)" || return 0
    [ -n "$files" ] || return 0
    printf '%s\n' "$files" | grep -qvE "$regex" && return 0
    if [ -z "${TRUNK_VERIFY_DOCS_CMD:-}" ]; then
        prepare_tree "$tip" || return 0
        (cd "$TREE" && PROTOCOL_REPO_ROOT="$TREE" PROTOCOL_CORE_ROOT="$(candidate_core)" make -n verify-docs >/dev/null 2>&1) || return 0
    fi
    ROUND_KIND=docs
    ACTIVE_CMD="$DOCS_CMD"
}

LAST_RED_TIP=''
NEW_RED=0
SAID_STALE=0
if [ -f "$RED_FILE" ]; then
    LAST_RED_TIP="$(cut -f2 "$RED_FILE" | head -n1)"
fi

known_red_still_red() {  # known_red_still_red <tip> <ver>
    local tip="$1" known nodes_n
    local -a nodes
    [ "$ROUND_KIND" = full ] && [ -f "$RED_FILE" ] && [ -f "$STATE_DIR/red-nodes" ] || return 1
    mapfile -t nodes < "$STATE_DIR/red-nodes"
    nodes_n="${#nodes[@]}"
    [ "$nodes_n" -ge 1 ] && [ "$nodes_n" -le "$RED_NODES_MAX" ] || return 1
    known="$(cut -f1 "$RED_FILE" | head -n1)"
    [ -n "$known" ] && git -C "$REPO" merge-base --is-ancestor "$known" "$tip" 2>/dev/null || return 1
    node_prefix || return 1
    BISECT_NODES=("${nodes[@]}")
    if nodes_green_at "$tip"; then BISECT_NODES=(); return 1; fi
    BISECT_NODES=()
    if [ "$NODES_RC" -eq 124 ]; then  # known-red timeout
        printf '紅的節點單跑逾時，改跑全套\n'
        return 1
    fi
    printf '%s\t%s\t%s\t%s\n' "$known" "$tip" "$(date -Is)" "$(cut -f4 "$RED_FILE" | head -n1)" > "$RED_FILE"
    printf '%s\t%s\t%s\t%s\t%s\n' "$(date -Is)" "$known" "$tip" "$nodes_n" \
        "$(git -C "$REPO" log -1 --format=%s "$known")" >> "$STATE_DIR/red-history.tsv"
    LAST_RED_TIP="$tip"
    printf 'trunk red（沿用 culprit %s：紅的 %d 條在新 tip 仍紅，不跑全套）\n' "${known:0:12}" "$nodes_n"
}

round() {
    local TIP VER OLD NEW
    while true; do
        TIP="$(git -C "$REPO" rev-parse master)" || return 2
        VER="$(git -C "$REPO" rev-parse -q --verify refs/heads/verified 2>/dev/null || true)"
        if [ "$TIP" = "$VER" ]; then
            printf 'verified 已追上 master（%s）。\n' "${TIP:0:12}"
            return 0
        fi
        if [ "$TIP" = "$LAST_RED_TIP" ]; then
            if [ "$SAID_STALE" -eq 0 ]; then
                printf 'master 仍停在已報過的紅（%s）——不重驗，等 master 前進。\n' "${TIP:0:12}"
                SAID_STALE=1
            fi
            return 1   # same red tip: do not rerun it
        fi
        choose_round "$VER" "$TIP"
        if [ "$ROUND_KIND" = docs ]; then
            printf '驗證 %s（文件輪：只跑 reads_repo_docs）…\n' "${TIP:0:12}"
        else
            printf '驗證 %s（verified=%s）…\n' "${TIP:0:12}" "${VER:0:12}"
        fi

        if known_red_still_red "$TIP" "$VER"; then
            return 1
        fi

        if green_at "$TIP" "$LOCK_DIR/tip-output" || confirm_flake "$TIP"; then
            OLD="${VER:-$ZERO}"
            if ! git -C "$REPO" update-ref refs/heads/verified "$TIP" "$OLD"; then
                printf 'verified 被別人動過，CAS 失敗，不覆寫（期望舊值 %s）。\n' "$OLD" >&2
                return 6
            fi
            rm -f "$RED_FILE" "$STATE_DIR/red-tests" "$STATE_DIR/red-nodes"
            printf 'verified -> %s\n' "$TIP"
            if [ -x "$REPO/tools/publish_release.sh" ]; then  # mount-literal: 只有協定 repo 自己切版，消費者沒有這個檔就跳過
                "$REPO/tools/publish_release.sh" --repo "$REPO" || true  # mount-literal: 只有協定 repo 自己切版，消費者沒有這個檔就跳過
            fi
            NEW="$(git -C "$REPO" rev-parse master)"
            [ "$NEW" = "$TIP" ] && return 0
            continue    # master moved while we were verifying: catch up
        fi

        awk '/^FAILED / { n++; name = substr($0, 8); sub(/ - .*/, "", name);
                          if (n <= 20) print name }
             END { if (n > 20) printf "…另外 %d 條\n", n - 20 }' \
            "$LOCK_DIR/tip-output" > "$STATE_DIR/red-tests.tmp"
        mkdir -p "$STATE_DIR"
        awk '/^FAILED / { name = substr($0, 8); sub(/ - .*/, "", name); print name }' \
            "$LOCK_DIR/tip-output" > "$STATE_DIR/red-nodes.tmp"

        local KNOWN=''
        if [ -f "$RED_FILE" ] && [ -f "$STATE_DIR/red-nodes" ]; then
            KNOWN="$(cut -f1 "$RED_FILE" | head -n1)"
            if [ -z "$KNOWN" ] || ! git -C "$REPO" merge-base --is-ancestor "$KNOWN" "$TIP" 2>/dev/null \
                || [ -n "$(sort -u "$STATE_DIR/red-nodes.tmp" | comm -23 - <(sort -u "$STATE_DIR/red-nodes"))" ]; then
                KNOWN=''
            fi
        fi

        local -a CANDS
        if [ -n "$VER" ]; then
            mapfile -t CANDS < <(git -C "$REPO" rev-list --first-parent --reverse "$VER..$TIP")
        else
            CANDS=("$TIP")
        fi
        [ "${#CANDS[@]}" -gt 0 ] || CANDS=("$TIP")
        local CULPRIT SUBJECT
        local -a NODES
        if [ -n "$KNOWN" ]; then
            CULPRIT="$KNOWN"
        else
            BISECT_NODES=()
            mapfile -t NODES < "$STATE_DIR/red-nodes.tmp"
            if [ "${#NODES[@]}" -ge 1 ] && [ "${#NODES[@]}" -le "$RED_NODES_MAX" ] && node_prefix; then
                BISECT_NODES=("${NODES[@]}")
                if nodes_green_at "$TIP"; then
                    BISECT_NODES=()
                    printf '紅的節點單跑不紅，二分改跑全套\n'
                elif [ "$NODES_RC" -eq 124 ]; then
                    BISECT_NODES=()
                    printf '紅的節點單跑逾時，改跑全套\n'
                else
                    printf '二分只跑紅的 %d 條節點\n' "${#NODES[@]}"
                fi
            fi
            bisect_first_red "${CANDS[@]}"
            BISECT_NODES=()
        fi
        SUBJECT="$(git -C "$REPO" log -1 --format=%s "$CULPRIT")"
        local ENV_NOTE=''
        [ -n "$MISSING_LINKS" ] && ENV_NOTE="（驗證環境缺 $MISSING_LINKS，可能不是 trunk 紅）"
        if [ -n "$KNOWN" ]; then
            printf 'trunk red（沿用 culprit %s：失敗集合未超出上次，不重新二分）\n' "${CULPRIT:0:12}"
        else
            printf 'trunk red: %s %s%s\n' "$CULPRIT" "$SUBJECT" "$ENV_NOTE"
        fi
        mkdir -p "$STATE_DIR"
        printf '%s\t%s\t%s\t%s\n' "$CULPRIT" "$TIP" "$(date -Is)" "$ENV_NOTE" > "$RED_FILE"
        mv "$STATE_DIR/red-tests.tmp" "$STATE_DIR/red-tests"
        mv "$STATE_DIR/red-nodes.tmp" "$STATE_DIR/red-nodes"
        local FAILED
        FAILED="$(awk '/^FAILED / { n++ } END { print n + 0 }' "$LOCK_DIR/tip-output")"
        printf '%s\t%s\t%s\t%s\t%s\n' "$(date -Is)" "$CULPRIT" "$TIP" "$FAILED" "$SUBJECT" \
            >> "$STATE_DIR/red-history.tsv"
        LAST_RED_TIP="$TIP"
        if [ -z "$KNOWN" ]; then
            bash "$TOOLS_DIR/notify.sh" "trunk red at ${CULPRIT:0:8}: $SUBJECT$ENV_NOTE" >/dev/null 2>&1 || true
            NEW_RED=1
        fi
        return 1
    done
}

if [ "$MODE" = once ]; then
    round
    exit $?
fi

WATCHED=("$0" "$TOOLS_DIR/lib/repo_lock_scope.sh")
FINGERPRINTS=()
for file in "${WATCHED[@]}"; do
    digest=$(sha256sum -- "$file" 2>/dev/null) || digest=''
    FINGERPRINTS+=("${digest%% *}")
done
START=$SECONDS
while true; do
    round
    rc=$?
    if [ "$rc" -eq 1 ] && [ "$NEW_RED" -eq 1 ]; then
        printf '（watch 繼續：發現新的紅燈，已通知；等 master 前進）\n'
        NEW_RED=0
    fi
    [ "$rc" -eq 6 ] && printf '（watch 繼續：下一輪會重讀 verified）\n'
    [ $(( SECONDS - START + INTERVAL )) -ge "$FOR" ] && break
    changed=()
    ENTRY="$0"
    if [ -e "$REPO/.protocol" ] && [ "$(readlink -f "$REPO/.protocol/tools")" != "$TOOLS_DIR" ]; then
        changed+=(.protocol)
        ENTRY="$REPO/.protocol/tools/trunk_verify.sh"
    fi
    for i in "${!WATCHED[@]}"; do
        digest=$(sha256sum -- "${WATCHED[$i]}" 2>/dev/null) || continue
        digest=${digest%% *}
        if [ -n "${FINGERPRINTS[$i]}" ] && [ "$digest" != "${FINGERPRINTS[$i]}" ]; then
            changed+=("$(basename "${WATCHED[$i]}")")
        fi
    done
    if [ "${#changed[@]}" -gt 0 ]; then
        remaining=$(( FOR - SECONDS + START ))
        args=()
        skip=0
        for arg in "${ORIGINAL_ARGS[@]}"; do
            if [ "$skip" -eq 1 ]; then skip=0
            elif [ "$arg" = --for ]; then skip=1
            else args+=("$arg")
            fi
        done
        printf 'trunk_verify: 原始檔變了，重新載入（%s）\n' "${changed[*]}"
        exec 9>&-  # Release the old open-file lock before the new process acquires it.
        exec "$ENTRY" "${args[@]}" --for "$remaining"
    fi
    sleep "$INTERVAL"
done
exit 0
