# Triage Labels

The skills speak in terms of five canonical triage roles. This file maps those roles to the actual label strings used in this repo's issue tracker.

Because this repo uses the local-markdown tracker, a "label" is the value of the `Status:` line — **line 1 of the issue file**, with `Owner:` on line 2 — not a tracker-side label object. A status written anywhere else in the file does not count.

| Label in mattpocock/skills | Label in our tracker | Meaning                                  |
| -------------------------- | -------------------- | ---------------------------------------- |
| `needs-triage`             | `needs-triage`       | Maintainer needs to evaluate this issue  |
| `needs-info`               | `needs-info`         | Waiting on a fact that does not exist yet -- from a person, an unrun measurement, or an unlanded ticket (`session-workflow/issues/173`) |
| `ready-for-agent`          | `ready-for-agent`    | Fully specified, ready for an AFK agent  |
| `ready-for-human`          | `ready-for-human`    | Requires human implementation            |
| `wontfix`                  | `wontfix`            | Will not be actioned                     |

When a skill mentions a role (e.g. "apply the AFK-ready triage label"), use the corresponding label string from this table.

## `resolved`, `needs-review` and `needs-close` (local, beyond the five)

These exist here because this tracker also carries the *close* of a ticket, which the five canonical roles do not model:

| Label | Meaning |
| --- | --- |
| `draft` | **Created but not written yet.** `.protocol/tools/new_issue.sh` sets this on every ticket it makes, whatever the `Owner:` says. It is the only open status `inbox_scan.py` never routes, so nobody is woken by a file that so far contains a header and a title (`session-workflow/issues/39`). Promote it by hand — to `needs-triage` for the decider, `ready-for-agent` for an implementer — once the body is there. **`check_queue.py` still requires a QUEUE row for it**, so forgetting costs "nobody was woken", not "nobody can find it". |
| `needs-review` | Whoever made the last change finished. **Set `Owner:` to somebody else — never yourself.** The work is done and committed, but the ticket is not closed. |
| `needs-close` | **Reviewed and passed.** What a reviewer writes instead of closing it themselves (`session-workflow/issues/55`, the user's decision, 2026-08-09). `Owner: decider`. Still **open**: it blocks the decider's turn from ending, which is the point — the change exists because a phase finished and the decider did not learn it had. |
| `resolved` | Closed. **The decider sets this**, on receiving a `needs-close`. |

**Nobody closes their own work, and since 2026-08-09 nobody but the decider closes anything.** Implementer finished → `needs-review` with `Owner: push` while the ticket is on the PUSH chain (the next review leg picks it up) or `Owner: decider` otherwise; the reviewer passes → `needs-close` / `Owner: decider` rather than `resolved`. Two hops, and the second one is what makes finishing visible to the person tracking progress. Decider ruled *and* implemented → `needs-review` / `Owner: push` (the review leg provides the second pair of eyes). No exceptions, and no judging whether the other side cares — that judgement is the thing being removed.

**The one branch:** if the Resolution contains a 「只列不裁」 section — a gap the implementer listed rather than settled — it goes `needs-triage` / `Owner: decider` instead. Peers review code quality; what the requirement should be still goes up. Rationale, the review's minimum actions, and the one-week condition for reverting all of this: `cross-session-decisions.md`, `session-workflow/issues/27`.

Why the extra round trip: a Resolution can be honest, complete, and still contain a fact that contradicts the Decision — `issues/24` shipped a floor whose own report said `measurable: False`, i.e. "done, and it did not achieve what you asked for". Under implementer-closes, nothing routed that back; the gap surfaced only because the user asked. Routing every finished ticket through one review is unconditional, and unconditional beats "notice when it matters" — noticing is a judgement, and a judgement that fails leaves no trace.

`needs-review` and `needs-close` both count as **open**: they block the addressed session's turn from ending (`.protocol/tools/hooks/stop_gate.sh` reads the inbox itself at the end of every turn -- P4 deleted the watcher that used to carry this, and the gate is now the only delivery mechanism), and `.protocol/tools/check_queue.py` still requires a `QUEUE.md` row for each.

`needs-review` now means exactly one thing — *somebody changed something, review that change* — and `check_queue.py` enforces it: a `needs-review` ticket whose last section is a `## Decision` is a ruling nobody was asked to implement, and it fails. That check was refused in `issues/51` and became possible only once `needs-close` took the second meaning away.

Edit the right-hand column to match whatever vocabulary you actually use.
