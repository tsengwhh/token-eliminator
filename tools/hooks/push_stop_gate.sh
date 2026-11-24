#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
# Experimental Stop hook for PUSH sessions only (`push-lifecycle/issues/01`, P0).
#
# It asks the one question a session created for a stage can actually answer:
#
#     did the thing you were created to do land in git?
#
# and that is the whole design. The measured runaway -- 41 Stop hooks, 81 turns,
# $0.354 on haiku (`docs/report/2026-08-12-three-actor-models.md` §4) -- did not
# happen because the gate lacked a cap. It happened because the gate asked "is
# there a ticket addressed to you", a one-shot session has no address, and so
# the answer could never become yes. **A satisfiable gate gets satisfied and
# lets go.** `--max-budget-usd` goes back to being the last brake rather than
# the only one.
#
# ## The safety cell, which matters more than the gate
#
# `.claude/settings.json`'s `Stop` entry is repo-wide and has no matcher, so a
# "did you commit?" hook registered there would fire for the four resident
# sessions too -- and ending a turn without committing is their normal, correct
# behaviour. So this script is **not registered there**. It runs only for a
# session `push_one.sh` created, and it recognises one by an environment marker
# that script exports. **No marker, `exit 0`, before anything else is read.**
#
# That is a declaration, and `architecture.md` §2.5 says identity is derived,
# never declared. The rule still holds, because §2.5 is about **which slot am
# I** -- a claim that outlives the thing it describes and then makes a gate
# block the wrong session. This declares **what was I created to do**, and the
# session and the task are born and die together: there is no moment at which
# this marker can be stale. Whoever reads this next: that is the distinction,
# and it is why this is not the thing §2.5 forbids.
#
# ## Bounded nudging, as belt and braces
#
# The satisfiable question is the fix. The block counter below is not a second
# fix -- it is an admission that "satisfiable" is my claim about a question I
# wrote, and if I am wrong the failure mode is the one already measured. After
# `MAX_BLOCKS` it lets the turn end and says why, so a wrong claim costs a
# bounded number of turns instead of a budget cap. **The bound is per run**
# (`CLAUDE_PUSH_RUN`) -- keyed on ticket-and-stage, which is what it used to be, a
# session killed halfway spent the next one's allowance (`issues/02`).
#
# ## Why the counter file is not deleted any more
#
# `issues/01` had to close with "the gate really blocked" unobserved online --
# only on a fake repo -- because the tally was removed at the moment it let go.
# There is now a `.record` beside it: one append-only line per decision, with the
# verdict, the block count and the HEAD it saw. No new file format and no logging
# framework; a tab-separated line answers "did it ever block".

set -uo pipefail

MAX_BLOCKS=3

# No marker means this is not a PUSH session. Nothing else in this file may run
# before that check -- the four resident sessions reach this line too.
if [ -z "${CLAUDE_PUSH_TICKET:-}" ]; then
    exit 0
fi

REPO="$PROTOCOL_REPO_ROOT"
TICKET="$CLAUDE_PUSH_TICKET"
STAGE="${CLAUDE_PUSH_STAGE:-implement}"
# Same default as `push_one.sh`'s `STATE_DIR` (`session-workflow/issues/135`,
# porting `issues/96`); `push_one.sh` always exports `CLAUDE_PUSH_STATE_DIR`
# for the session it starts, so this fallback runs only if that env did not
# reach here.
source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
if [ -n "${CLAUDE_PUSH_STATE_DIR:-}" ]; then
    STATE_DIR="$CLAUDE_PUSH_STATE_DIR"
else
    STATE_DIR="${XDG_RUNTIME_DIR:-/tmp}/claude-push-one-$(repo_scope_id "$REPO")"
fi
# Keyed by **run**, not by ticket-and-stage. Measured in `issues/01`'s review: a
# session killed halfway left its tally behind, and the next run for the same
# ticket started with that count against its allowance -- so `MAX_BLOCKS` bounded
# something other than what the docstring says. `CLAUDE_PUSH_RUN` is per
# invocation of `push_one.sh`; without it (an older caller) the old key is used
# and the old caveat applies.
KEY="$(printf '%s' "${CLAUDE_PUSH_RUN:-$TICKET-$STAGE}" | tr '/.' '--')"
COUNTER="$STATE_DIR/$KEY.blocks"
# The record, which is not deleted. `issues/01` closed with "the gate really
# blocked" unobserved online, and the reason was this: the tally was removed the
# moment it let go, so the only evidence of a block was the absence of a runaway.
# One line per decision, append-only.
RECORD="$(push_run_record_path "$STATE_DIR" "${CLAUDE_PUSH_RUN:-$TICKET-$STAGE}")"

cat >/dev/null 2>&1 || true   # drain the payload; this gate reads git, not stdin

# The committed header, not the working tree's. A stage is done when the next
# actor can see it, and the next actor reads `git`.
committed_status() {
    git -C "$REPO" show "master:$TICKET" 2>/dev/null | head -1 |
        sed -n 's/^[Ss]tatus:[[:space:]]*//p' | tr -d '\r' | tr '[:upper:]' '[:lower:]'
}

STATUS="$(committed_status)"

# `ready-for-agent` is the state this session was handed. Anything else means it
# routed the ticket onward, which the protocol only lets you do after the work
# is committed -- so this one read answers both halves of "did it land".
note() {  # <verdict> [count] -- one append-only line: which decision, against what
    mkdir -p "$STATE_DIR" 2>/dev/null || return 0
    printf '%s\t%s\t%s\t%s\tblocks=%s\thead=%s\n' \
        "$(date -Is)" "$TICKET" "$STAGE" "$1" "${2:-0}" \
        "$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?')" \
        >> "$RECORD" 2>/dev/null || true
}

# A run may close a ticket only if two things are both true
# (`session-workflow/issues/174`, Decision 二): the leg is dispatched as
# `$STAGE = close`, AND `$CLAUDE_PUSH_RUN` was not already an `Actor:` on the
# ticket at `$CLAUDE_PUSH_BASE`. Either alone is not enough:
#
#   - Actor-only (this file's first cut at `issues/174`) misses that a *fresh*
#     implement/review leg has never been an `Actor:` at its own BASE -- its
#     own `Actor:` line is added by its own commit, so it is always absent
#     from BASE. That fresh leg would then close itself, which is exactly what
#     "the implementer cannot declare done" forbids (`issues/174` review's
#     PROBE B).
#   - Stage-only (`issues/170`'s WIP) is a role check, and a role is not what
#     makes self-closing wrong -- having already worked the ticket is. It
#     would let the *same run*, redispatched as a `close` leg, close a ticket
#     it had itself just implemented.
#
# So both: `$STAGE` rules out implement/review outright, and the `Actor:`
# check rules out a close leg that is really the same run coming back.
#
# Compared against `$CLAUDE_PUSH_BASE` -- the ticket as it stood when *this*
# leg was dispatched -- not current master. A leg's own routing commit adds
# its own `Actor:` line the same as any other commit does, and by the time
# this Stop hook reads master that line is already there; comparing against
# master would make every legitimate close block itself.
#
# Fails closed, and the two ways to fail are checked separately so neither
# hides behind the other: if `$CLAUDE_PUSH_BASE` or `$CLAUDE_PUSH_RUN` is
# unset, or the ticket cannot be read at `$CLAUDE_PUSH_BASE` (bad sha, or the
# ticket path absent from that tree), `SELF_ACTOR` stays at its default of 1
# (refuse) -- "cannot prove innocence" refuses here, it does not pass. Folding
# "git show failed" into the same exit code as "run not found" would let an
# unreadable BASE through as if it had been checked (`issues/174` review's
# PROBE A/A2).
#
# Checked before the let-go branch on purpose: `resolved` is "not
# ready-for-agent", so without this it would read as a clean handoff.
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
            # Not an actor this ticket already had before this run was
            # dispatched -- a fresh leg (e.g. an independent close) doing the
            # job it was created for. Fall through: no block for
            # resolved/wontfix here, and the main-tree-dirty check below
            # still applies.
            :
        else
        # `issues/115`: this branch used to block unconditionally, and a leg that
        # had done nothing wrong was held forever. The decider can legitimately
        # close a ticket while its review leg is still integrating -- that
        # happened on 2026-08-17 and the leg fired this message seven times with
        # no lever to stop it. A blocking hook needs a bounded failure and a
        # formal exit (`docs/agents/README.md`), and this one had neither.
        #
        # Deliberately not deciding *who* made it `resolved`: that means walking
        # `git log` for the line that changed `Status:` on every turn of every
        # leg, to buy an accusation the message no longer makes.
        mkdir -p "$STATE_DIR" 2>/dev/null || true
        CLOSED_COUNT=$(( $(cat "$COUNTER" 2>/dev/null || echo 0) + 1 ))
        printf '%s' "$CLOSED_COUNT" > "$COUNTER"
        if [ "$CLOSED_COUNT" -gt "$MAX_BLOCKS" ]; then
            # **The counter is not cleared here**, and that is the whole point.
            # The other branch clears it because the leg is expected to fix the
            # header, so the next turn is a different situation. Here nothing the
            # leg can do changes `master`'s status, so clearing it would restart
            # the cycle -- measured while writing the test for `issues/115`:
            # blocked, blocked, blocked, released, blocked again, forever.
            if [ "$CLOSED_COUNT" -eq $(( MAX_BLOCKS + 1 )) ]; then
                printf '[push gate] %s 在 master 上已經是 %s，擋了 %s 次，放行。\n' \
                    "$TICKET" "$STATUS" "$MAX_BLOCKS" >&2
                note 'let-go:closed' "$CLOSED_COUNT"
            fi
            exit 0
        fi
        note "refused:${STAGE}-closed-$STATUS" "$CLOSED_COUNT"
        # Two different mechanisms need two different messages
        # (`session-workflow/issues/174` review's PROBE from the third
        # dispatch cause): a `close` leg blocked here actually failed the
        # Actor:/BASE check above, so naming that check is accurate. An
        # `implement`/`review` leg is blocked purely because `$STAGE != close`
        # -- the Actor:/BASE check above never ran for it, so telling it "you
        # were already an Actor" is a false accusation. A fresh implement leg
        # reading the old message would find both listed causes false (it was
        # never an Actor, and BASE/RUN are readable) and conclude "not me,
        # nothing to do" -- `issues/113`'s failure shape.
        if [ "$STAGE" = 'close' ]; then
            MECHANISM="在被派來做這一棒之前就已經是這張票的 Actor，或這一棒讀不到
CLAUDE_PUSH_BASE／CLAUDE_PUSH_RUN（安全預設是拒絕）——兩種情況都不能自己關這張票。"
        else
            MECHANISM="不是 close 棒——只有 close 棒可以關票，這跟你是不是這張票的
Actor、跟 CLAUDE_PUSH_BASE／CLAUDE_PUSH_RUN 都無關。"
        fi
        # The disposition list is `$STAGE`-specific (`session-workflow/issues/177`):
        # it used to be one shared text offering `needs-close`/`needs-triage` no
        # matter which leg read it, and those two are a *review* leg's exits, not
        # an implement leg's. An implement leg that reaches this branch wrote
        # `resolved`/`wontfix` itself; its only legal exit is `needs-review`
        # (`CLAUDE.md`'s 收尾) -- `needs-close` on a ticket no review leg ever
        # touched is exactly the silent-looking-reviewed failure `CLAUDE.md`
        # names ("`needs-close` 掛在一張沒審過的票上，讀起來與審過的一模一樣").
        # `close` keeps the review-shaped text unchanged: what a close leg should
        # be told here is the one judgment call this ticket did not answer (see
        # its Resolution) rather than something to guess at in code.
        # `$STAGE` only ever reaches this `case` as `implement`, `review`,
        # `close`, or `triage` (`session-workflow/issues/171`) --
        # `STAGE="${CLAUDE_PUSH_STAGE:-implement}"` above already turns an
        # unset/unreadable value into `implement`, so the fallback branch
        # below is honestly named `review|close)`, not `*)`
        # (`session-workflow/issues/177`, Decision 三).
        case "$STAGE" in
            implement)
                # `Owner: decider`, not `push`: this leg wrote `resolved`/
                # `wontfix` itself, so this is an abnormal exit, and
                # `Owner: push` would let `push_driver.unclaimed()` pick the
                # ticket back up as if nothing had happened -- the chain must
                # not auto-continue past a leg that misjudged its own exit
                # (`session-workflow/issues/177`, Decision 二).
                DISPOSITION="  1. 是你寫的 → 把 header 改回去並 commit：
       Status: needs-review / Owner: decider / Stage: review"
                ;;
            review|close)
                DISPOSITION="  1. 是你寫的 → 把 header 改回去並 commit：
       審查完成 → Status: needs-close / Owner: decider / Stage: close
       需要裁決 → Status: needs-triage / Owner: decider / Stage: close"
                ;;
            triage)
                # `triage` has no closing authority at all (`issues/171`
                # 〈明確不要做的〉), so this branch only fires if that
                # instruction was ignored. The revert offers triage's own
                # three normal exits plus its own dispatch state, not a
                # single "undo" -- there is no one right answer to put back.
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

# A PUSH leg must not leave repository changes sitting in the main tree.
#
# **The predicate is "is the main tree dirty", not "is cwd the main tree"**
# (`issues/123`). It used to be the latter, shared with `push_write_guard.sh`
# through `main_tree_guard.sh` -- and that is still the right question at
# `PreToolUse`, where the write has not happened yet. At `Stop` it is not: a leg
# that follows `CLAUDE.md`'s integration order ends with `git worktree remove`,
# so **cwd is always the main tree by then** and the check is a constant. The
# layer is kept rather than dropped because it did catch `issues/107`, which
# wrote into the main tree and never cleaned up -- and that case differs from a
# clean finish in exactly this: uncommitted work.
#
# **What it cannot see**, in `kill_guard.py`'s spirit: a main-tree write the leg
# already committed to master (`git status` is clean then), and any write made
# through `Bash` (`PreToolUse` only matches Write|Edit|MultiEdit|NotebookEdit).
# **Both holes are known and named; neither is closed here.**
#
# One exemption, and `issues/123`'s ruling caps the list at one: the guards
# append to this file themselves, so it makes `git status` permanently
# non-empty. A second entry needs a new ruling, not an edit.
STOP_DIRTY_EXEMPT=('.scratch/rule-hits.log')
# `issues/382`: a review leg handing over `needs-close` must have `重現：` lines
# that `close_reproduced.py` can parse. The leg is still alive and can fix the
# line; the headless close turn that finds it later cannot. Bounded by its own
# counter and released with a note, so the close side falls back to today's way.
if [ "$STAGE" = 'review' ] && [ "$STATUS" = 'needs-close' ] &&
    [ -x "$PROTOCOL_CORE_ROOT/tools/close_reproduced.py" ]; then
    REPRO_COUNTER="$STATE_DIR/$KEY.repro-count"
    if REPRO_ERR="$("$PROTOCOL_CORE_ROOT/tools/close_reproduced.py" --check "$TICKET" 2>&1 >/dev/null)"; then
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

# **The state this *stage* was handed, not a single literal** (`issues/124`).
# The old test compared against `ready-for-agent` for every leg, and the comment
# above says why that value: it is what the session was handed. True for
# implement, false for review -- a review leg is handed `needs-review`, and
# `ready-for-agent` is one of the two exits its own prompt names ("I found
# something, implement it"). So the leg that reviewed most carefully was the one
# held hardest.
#
# `session-workflow/issues/170`〈Decision 三〉甲: `close` is the third stage, and
# this `case` was written when there were two. A close leg is handed
# `needs-close`, so under `*)` the inequality below held on its first turn and
# the gate recorded `let-go:routed` for a leg that had done nothing -- exactly
# `issues/124`'s defect, returning with a new stage. Before `170` made `close`
# dispatchable `*)` was a dead path for it; the commits that opened the path
# re-opened the hole.
#
# `session-workflow/issues/171` added the fourth stage this comment used to
# say could not arrive here without a `push_one.sh:142` `die` first -- `triage`
# is now a real, dispatchable stage too, handed `needs-triage`, so it gets its
# own named branch rather than reopening the `*)` hole a fifth stage would hit.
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
