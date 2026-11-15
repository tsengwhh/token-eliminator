#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/seize.sh <票檔> --reason <為什麼比派棒快>
#: role: cli
#
# 裁決端要一路把一張票做到底、不再來回派 PUSH 棒時，用這支腳本把那個決定
# 變成看得見的（`session-workflow/issues/184`）。2026-08-22 裁決端已經這樣
# 做過三次（`issues/176` 兩次、`issues/179` 一次），每次都更快，而三次都
# 沒有任何機制知道——`legs.tsv` 沒有那一列，`board.py` 的成本段看不到。
#
# 這支腳本只做兩件查表的事，不做判斷（`CLAUDE.md`〈可重複的工作要落成腳本〉：
# 判準是「這一步有沒有判斷」）：
#   1. 印出 docs/agents/decider-role.md〈裁決端可以搶下一張票，而搶的條件是列舉的〉那三個條件目前讀得到的值。
#   2. 在 legs.tsv 寫一列 `stage=seize`，在票 header 加一行 `Seized:` 並把 `Owner:` 改成 `decider`。
# 要不要搶仍然是人的判斷——三個條件裡任一個成立「可以搶」，
# 但這支腳本不會替你按下去。
set -euo pipefail

REPO="$PROTOCOL_REPO_ROOT"
PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY=python3

die() { printf '%s\n' "$*" >&2; exit 1; }

[ $# -ge 1 ] || die "用法：$0 <票檔> --reason <為什麼比派棒快>"
TICKET="$1"; shift
REASON=''
while [ $# -gt 0 ]; do
    case "$1" in
        --reason) REASON="${2:-}"; shift 2 ;;
        *) die "不認得的參數：$1" ;;
    esac
done
[ -n "$REASON" ] || die "--reason 是必填的：搶票要留下為什麼比派棒快"

# 正規化成 repo-relative 路徑，跟 push_one.sh 對 TICKET 的處理一致；一個不在
# $REPO 底下的絕對路徑（測試用的 fixture）就照原樣當作 TICKET_FILE，不硬套
# $REPO 前綴。
case "$TICKET" in
    "$REPO"/*) TICKET="${TICKET#"$REPO"/}" ;;
esac
case "$TICKET" in
    /*) TICKET_FILE="$TICKET" ;;
    *)  TICKET_FILE="$REPO/$TICKET" ;;
esac
[ -f "$TICKET_FILE" ] || die "找不到票檔：$TICKET"

# shellcheck source=./repo_lock_scope.sh
source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
if [ -n "${CLAUDE_PUSH_LEGS_FILE:-}" ]; then
    LEGS_FILE="$CLAUDE_PUSH_LEGS_FILE"
else
    LEGS_FILE="${XDG_STATE_HOME:-$HOME/.local/state}/claude-push-one-$(repo_scope_id "$REPO")/legs.tsv"
fi

bounces="$(grep -m1 '^Bounces:' "$TICKET_FILE" 2>/dev/null | sed 's/^Bounces:[[:space:]]*//' || true)"
hits="$(grep -m1 '^Hits:' "$TICKET_FILE" 2>/dev/null | sed 's/^Hits:[[:space:]]*//' || true)"
[ -n "$bounces" ] || bounces=0
[ -n "$hits" ] || hits=0

cat >&2 <<EOF
可以搶的條件（.protocol/docs/agents/decider-role.md〈裁決端可以搶下一張票，而搶的條件是列舉的〉），三個裡任一個成立就可以搶
——要不要搶仍然是人的判斷，這支腳本不會替你決定：

  1. Bounces: ${bounces}（要 ≥ 1，且退回的理由已被審票棒寫成具體驗收條件，
     例如三格突變表——那時候剩下的是打字，不是設計）
  2. Hits: ${hits}（要 ≥ 1，有一棒撞牆）
  3. 這張票的累計棒數 ≥ max_landed_legs 的一半——這支腳本不重算，
     見 ./.protocol/tools/board.py 的成本段（PUSH 執行成本／PUSH 棒 那幾行）

搶完不可以無聲關票：路由到 needs-review，第二雙眼睛的兩個選項見
.protocol/docs/agents/decider-role.md 同一節（一棒只驗突變輸出的 review，或使用者在場時由使用者說一句）。
EOF

RUN_ID="seize-$(date +%Y%m%dT%H%M%S)-$$"
TIMESTAMP="$(date -Is)"

mkdir -p "$(dirname "$LEGS_FILE")" 2>/dev/null || die "無法建立 $(dirname "$LEGS_FILE")"
printf '%s\t%s\tseize\tfinished\trun=%s\texit=0\twall=0\tverify_wait=0\tagent=decider\t\treason=%s\n' \
    "$TIMESTAMP" "$TICKET" "$RUN_ID" "$REASON" >> "$LEGS_FILE" \
    || die "無法寫入 $LEGS_FILE"

# `Seized:`是 append-only，跟 `Actor:` 同一種形狀（check_queue.py 的
# `_header_field`／`ticket_actors`：header block 在第一個空行結束，
# 用名字找,不是固定行號）——已經在那裡的 `Seized:` 別動，加新的一行。
"$PY" - "$TICKET_FILE" "$RUN_ID" "$TIMESTAMP" "$TICKET" "$PROTOCOL_CORE_ROOT/tools" <<'PYEOF'
import sys

path, run_id, timestamp, ticket, tools = sys.argv[1:]
sys.path.insert(0, tools + '/lib')
import board_model

# Match the driver's lock-based liveness, including the lock-before-record window.
for run in board_model.push_runs() or []:
    matches = run.ticket == ticket if run.record_found else any(
        run.lock.name == (ticket + '-' + stage).replace('/', '-').replace('.', '-') + '.lock'
        for stage in board_model.unmerged_work._LEG_STAGES
    )
    if run.in_flight and matches:
        print(f'這張票有一棒在跑（run={run.run_id or "未知"}），seize 不會停它；整合時後到的一方會衝突', file=sys.stderr)

with open(path, encoding='utf-8') as handle:
    lines = handle.read().split('\n')
end = 0
while end < len(lines) and lines[end].strip():
    end += 1
for index in range(end):
    head, sep, rest = lines[index].partition(':')
    if sep and head.strip().lower() == 'owner':
        leading_ws = rest[:len(rest) - len(rest.lstrip(' '))]
        lines[index] = f'{head}:{leading_ws}decider'
lines.insert(end, f'Seized: {run_id}/{timestamp}')
with open(path, 'w', encoding='utf-8') as handle:
    handle.write('\n'.join(lines))
PYEOF

printf '%s\n' '已把 Owner 改成 decider，派工器不會再派' >&2
printf '[seize] 已記錄：%s / run=%s\n' "$TICKET" "$RUN_ID" >&2
printf '%s\n' "$RUN_ID"
