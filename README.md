# session-workflow
English | [繁體中文](README.zh-TW.md)

**Preface**

It started simply because my budget is tight: I had several Agent tools on $20 plans and wanted to rotate usage across them. At first it was a homegrown Multi-Agent setup, then it gradually turned into a Workflow. Recently, after watching a few algorithm-recommended videos and articles, I looked up and realized what I had was starting to look a little like a small Factory. Still, at its core, it is Vibe coding toy.

**A multi-AI-agent software engineering collaboration protocol that uses Git as its state machine.**

Let multiple AI coding sessions (**Claude Code, Codex, Agy**) divide work in parallel, review each other independently and verify automatically inside the same repo — without overwriting each other, without relying on verbal promises, with conclusions that don't vanish when a conversation is compacted, and with every step fully auditable in `git log`.

> **About this release repo**: it contains only the tools themselves, which have passed the full test suite. Development history and internal tickets are not included.

---

## Core Features

- **Git is the state machine; the ticket is the single source of truth**: each work ticket is `.scratch/<feature>/issues/NN-<slug>.md`, and its first 3 lines (`Status:` / `Owner:` / `Stage:`) drive the entire pipeline. No database, no external broker, no message queue.
- **Stateless one-shot PUSH legs + mixed multi-model execution**: each stage starts a fresh session in its own `git worktree`, commits, hands off and exits when done. Work is dispatched dynamically across **Claude / Codex / Agy** according to each vendor's quota and weight, and review legs cross-review across models by default.
- **Separation of powers + reverse-mutation acceptance (`mutate.sh`)**: implementation, review and ticket closing are always **three independent contexts**. Acceptance doesn't stop at green tests: a defect must be injected back into the code to confirm the tests really turn red (the mutant is killed). The review leg independently reproduces this and pastes the red/green output; the close side checks the evidence via `close_reproduced.py` before letting it through (it does not rerun the mutation). An L1 ticket that is not on the exception list may go straight to `needs-close` after implementation, and the close side verifies `review_policy` and reruns the Resolution's mutation in an isolated tree.
- **Post-Merge Verification + automatic Bisect**: a leg only needs to pass its covering tests and related tests to land quickly via `integrate.sh --post-merge`; the background `trunk_verify.sh --watch` runs the full `make verify` asynchronously, advances `verified` on green, and automatically runs `git bisect` on red to find the culprit.
  When integration hits `exit 11`, the scene is preserved and the conflicting files and a summary of the master commits are listed; in-leg self-resolution and loss-cutting follow the [integration rules](docs/agents/integration.md) (section 〈`exit 11` 衝突自解與止損〉).
- **Multi-layer mechanical hard gates (Hooks)**: no reliance on prompt-text discipline. `Stop` / `PreToolUse` hooks and static checks forcibly block "leaving without committing", "closing a ticket without authority", "a pipeline swallowing the exit code", "accidentally deleting protected files" and "tickets lacking prerequisite verification".
- **Zero resident core, services start and stop on demand**: files, Git and hooks alone are enough to operate manually; when you want an unattended pipeline, a single `./.protocol/tools/services.sh start` enables automatic dispatch, automatic close adjudication, post-merge verification, a live board and Telegram remote control.
- **Cross-machine upstream reporting and an automated release loop (GitHub Issues)**: when a consumer repo on another machine hits a protocol problem, just tell the agent "**回報上游GITHUB**" ("report upstream to GitHub"), and `report_upstream.sh` files an upstream GitHub issue with version information attached. The main development side picks the ticket up with `import_issues.py`, and after the fix is closed it automatically closes the issue and cuts a release; consumers simply `git pull` to upgrade automatically.

---

## How It Works

The `Touches:` overlap mode for automatic dispatch defaults to `soft` and can be set to `strict`; for the candidate-selection cap and launcher limits, see `touches_mode` in the [config table](docs/agents/protocol-config.md).

A `needs-info` ticket waiting for named tickets to close can set `Recheck-After:` in its header; a parent ticket from a split lists all the waiting child tickets,
and the model is started to re-check the recovery evidence only after all prerequisites are `resolved`. For the field format, blocking conditions and how it differs from `After:`, see
[Named-prerequisite recheck for waiting tickets](docs/agents/issue-tracker.md#等待票的具名前置重查).

### 1. The full lifecycle of a ticket

```mermaid
flowchart TD
    A["Open ticket<br/>./.protocol/tools/new_issue.sh"] --> B{"Spec finalized?"}
    B -- "Pending decision" --> C["needs-triage / decider<br/>write ## Decision"]
    B -- "Complete" --> D["ready-for-agent / push / implement"]
    C -- "Needs a human decision" --> H["ready-for-human / parked"]
    C -- "Decision made" --> D

    D -- "Standard PUSH chain<br/>push_driver.py picks a model and dispatches a leg" --> E["One-shot implement leg<br/>implement in worktree + mutate.sh mutation<br/>integrate.sh --post-merge merges back to master"]
    D -- "Fast lane (finished on the spot, interactively)<br/>subagent_brief.sh" --> FT["build-to-spec subagent<br/>implement in worktree + caller integrates"]

    E -- "Spec gap found (list, don't rule)" --> C
    E -- "L2+ or on the exception list" --> G["needs-review / push / review"]
    E -- "L1 and not on the exception list" --> I
    FT --> G

    G -- "Independent cross-model second pair of eyes" --> R["One-shot review leg<br/>rerun covering tests + reproduce mutation, write the '重現：' line"]
    R -- "Bounce (Bounces +1, < 2)" --> D
    R -- "Bounces >= 2 or unresolved gaps" --> C
    R -- "Review passed" --> I["needs-close / decider / close"]

    E -. "Background async full verification" .-> TV["trunk_verify.sh --watch<br/>green advances verified / red bisects the culprit"]
    TV -. "Change is in verified" .-> K

    I --> K["Third context: decider_loop / decider side<br/>close_reproduced.py checks evidence (L1 reruns the mutation)"]
    K -- "Evidence complete and verified" --> L["close_ticket.sh<br/>resolved / closed"]
    K -- "Evidence missing or gap found" --> C

    style E fill:#fde2e4,stroke:#b5179e,color:#1f2328,stroke-width:2px
    style R fill:#e0e7ff,stroke:#4338ca,color:#1f2328,stroke-width:2px
    style TV fill:#fef3c7,stroke:#b45309,color:#1f2328,stroke-width:2px
    style K fill:#dbeafe,stroke:#1d4ed8,color:#1f2328,stroke-width:2px
    style L fill:#dcfce7,stroke:#15803d,color:#1f2328,stroke-width:2px
```

### 2. System architecture and division of background services

```mermaid
flowchart LR
    subgraph Git["Single source of truth (Git Repo)"]
        T[".scratch/ ticket files and QUEUE.md<br/>Status / Owner / Stage"]
        WT["Independent git worktrees<br/>each leg isolated, no overwriting"]
        VR["master and verified refs"]
    end

    subgraph Agents["One-shot execution layer (PUSH legs)"]
        AR["push_one.sh + agent_runner.py<br/>Claude / Codex / Agy"]
        HK["Hard-gate Hooks<br/>push_stop_gate / kill_guard / pipeline_guard"]
        AR --- HK
    end

    subgraph Services["Optional background services (services.sh start)"]
        PD["push_driver.py<br/>auto-dispatch by quota, dependencies and Touches mode"]
        TV["trunk_verify.sh<br/>post-merge full verification and bisect"]
        DL["decider_loop.py<br/>checks review evidence, auto-closes and adjudicates"]
        BD["board.py / Web board<br/>status, cost and in-flight progress"]
        TG["remote_chat.py<br/>Telegram remote chat and landing"]
    end

    PD -- "dispatch leg" --> AR
    AR -- "integrate.sh --post-merge" --> WT
    WT --> VR
    TV -- "advance verified" --> VR
    DL -- "close_reproduced.py" --> T
    T --> PD
    T --> DL
    T --> BD
    TG -- "land.sh" --> T
```

### 3. Rule and role layering

The PUSH, decider and remote-chat launchers each first require reading the matching role contract, and the contract in turn references the procedure skills.
Role contracts are provided through the protocol mount; consumers get them by updating the protocol.

```mermaid
flowchart TD
    G["Global rulebook<br/>shared invariants"] --> R["Process role contracts<br/>permissions, dependencies and routing exits"]
    R -- "load by situation" --> S["Procedure Skills<br/>execution and acceptance steps"]
    R -. "delegate by permission and need" .-> C["Capability Subagents<br/>implementation, exploration or mechanical work"]

    style R fill:#e0e7ff,stroke:#4338ca,color:#1f2328,stroke-width:2px
    style S fill:#dcfce7,stroke:#15803d,color:#1f2328,stroke-width:2px
```

The six process roles are `implement`, `review`, `close`, `triage`, `decider` and `remote`.
For how roles map to capability subagents, see the [glossary](docs/agents/vocabulary.md#角色相關四個概念不要混用);
for the full layering and launch entry points, see the [architecture guide](docs/agents/architecture.md#規則角色契約程序與能力分層).

### 4. Cross-machine upstream reporting and the release loop (GitHub Issues)

```mermaid
flowchart LR
    subgraph Consumer["Consumer repo (release-version machine)"]
        C1["Tell the agent '回報上游GITHUB'<br/>write a draft with Slug and ## 前提查證"] --> C2["./.protocol/tools/report_upstream.sh<br/>attaches hostname and protocol version SHA"]
        C3["git pull + auto_reinstall.sh<br/>auto-switch to the new version cache"]
    end

    subgraph GitHub["GitHub (protocol upstream repo)"]
        GH1["GitHub Issue (open)"]
        GH2["GitHub Issue (auto-closed)<br/>+ new release commit"]
    end

    subgraph Upstream["Main development repo (the protocol itself)"]
        U1["import_issues.py --watch<br/>collects into a local needs-triage ticket"] --> U2["PUSH implement → review → close<br/>trunk_verify green"]
        U2 --> U3["import_issues.py auto-closes the Issue<br/>publish_release.sh cuts and pushes a release"]
    end

    C2 -- "gh issue create" --> GH1
    GH1 --> U1
    U3 --> GH2
    GH2 -. "upgrade on next pull" .-> C3

    style C2 fill:#fde2e4,stroke:#b5179e,color:#1f2328,stroke-width:2px
    style GH1 fill:#fef3c7,stroke:#b45309,color:#1f2328,stroke-width:2px
    style U2 fill:#e0e7ff,stroke:#4338ca,color:#1f2328,stroke-width:2px
    style GH2 fill:#dcfce7,stroke:#15803d,color:#1f2328,stroke-width:2px
```

---

## Direct Instructions for AI Sessions (read, then act)

> **For users**: clone this repo to your machine (for example `~/session-workflow`), open an AI session in your own project, and paste this one sentence:
> ```text
> Please read the "Direct Instructions for AI Sessions" section of ~/session-workflow/README.md and help me install and configure session-workflow into the current repo.
> ```

**If you are an AI Coding Session that has read this README, act on the following steps directly:**

1. **First decide the current task**:
   - **First-time install into a target repo (`<TARGET_REPO>`)** → follow steps 2–5.
   - **Already installed, need to update the protocol** → run `git pull` in this release repo, then in `<TARGET_REPO>` run `./.protocol/tools/needs_reinstall.sh` (when it returns `1`, run the install command it prints).
   - **Already installed, starting day-to-day development** → read `<TARGET_REPO>`'s `CLAUDE.md` and `.scratch/QUEUE.md`, and run `./.protocol/tools/board.py` to check open tickets and verification status; the tool index is at `.protocol/docs/agents/tools.md`.
   - **The target repo is in the old copy mode** → follow this release repo's [docs/agents/core-migration-prompt.md](docs/agents/core-migration-prompt.md) to migrate.
2. **Pre-install checks**: confirm the environment is Linux/WSL2 with `python3` (>= 3.9), `git`, `flock`, `timeout` and `rsync`; check the `git status` of both this release repo and `<TARGET_REPO>` (do not modify this release repo).
3. **Preview before installing**: from the root of this release repo run `./install.sh <TARGET_REPO> --dry-run`, report the files it would change and its notices to the user; after getting consent, run `./install.sh <TARGET_REPO>`.
4. **Guide the user through project configuration (don't guess on their behalf)**:
   - Take the two blocks of text that `install.sh` prints, have the user confirm them, and add them to `<TARGET_REPO>/CLAUDE.md`; `~/.claude/CLAUDE.md` is user-level configuration, so **get explicit consent first** before writing to it.
   - Check `<TARGET_REPO>/.protocol.json`: confirm with the user which `protected_paths` need protection from accidental deletion (for example a production database), and settings such as dispatch weights (full keys in `.protocol/docs/agents/protocol-config.md`). Before starting services, check the effective source, candidates and disabled fields for the three roles in the install output; by default Claude may be used, so if you want to preserve quota, set each role's policy explicitly per [role candidates and weights](docs/agents/protocol-config.md#啟動前確認角色候選與權重).
   - Check whether `<TARGET_REPO>/Makefile` already has a `verify` target; if not, ask the user for the full test command and help add it.
5. **Acceptance and wrap-up**:
   - In `<TARGET_REPO>` run the following three commands and confirm all return `0`:
     ```bash
     ./.protocol/tools/board.py && python3 .protocol/tools/check_queue.py && ./.protocol/tools/roster.py
     ```
   - List the added/modified config files, have the user confirm, then `git add` them by explicit path and commit.
   - **Do not start background services on your own**: when finished, ask the user whether to run `./.protocol/tools/services.sh start`.
6. **Hard boundaries (must not be violated)**:
   - Never modify the version cache that `.protocol/` points to; never run `git push` against this read-only release repo; never commit `.env.notify`.
   - If you later hit a protocol problem in a consumer repo and the user says "**回報上游GITHUB**" ("report upstream to GitHub"), follow the report-upstream branch of `.protocol/docs/agents/skills/open-ticket/SKILL.md` to write a draft and run `./.protocol/tools/report_upstream.sh <draft file>`.

---

## System Requirements

- **Linux or WSL2**. The tools read `/proc` and use `flock` and `setsid`; macOS and native Windows are currently unsupported.
- `python3` (3.9 or later), `git`, `flock`, `timeout`, `rsync`.
  On Debian/Ubuntu you can install them directly:
  ```bash
  apt install util-linux coreutils rsync python3
  ```
- **Claude Code** must be logged in first; to dispatch work to **Codex** or **Agy**, their respective CLIs must also be logged in.
- **Upstream reporting (optional)**: to use the "回報上游GITHUB" ("report upstream to GitHub") feature from a consumer repo, install and log in to the `gh` CLI (a fine-grained PAT needs `Issues: Read and write` and `Contents: Read-only` permissions).

---

## Download

Clone to your machine, for example `~/session-workflow`:

```bash
git clone https://github.com/tsengwhh/token-eliminator.git ~/session-workflow
```

The cloned folder is the "protocol repo". Every project that has the tools installed afterwards remembers its path, so **once it's in place, don't move it** (if you really must move it, see [`docs/agents/install.md`](docs/agents/install.md) §2).

---

## Install into Your Repo

```bash
cd ~/session-workflow
./install.sh /path/to/your-repo --dry-run   # preview which files would change; nothing is written
./install.sh /path/to/your-repo             # real install; updating later is the same one line
```

The install builds a local version cache and makes the target repo's `.protocol` symlink point to it; it **does not copy the protocol tools into your project**.
It refuses to install if the upstream has uncommitted changes; if the consumer side ever edited files shipped by an older version, they are kept and reported so you can handle them one by one.

After installing, complete the following 5 steps in the target repo:

1. **Paste two blocks of guidance into `CLAUDE.md`** (`install.sh` prints the content when it finishes):
   - One goes into the user-level `~/.claude/CLAUDE.md`, so other repos on this machine that haven't been installed yet can also find the protocol (once per machine).
   - One goes into the `CLAUDE.md` at the root of that repo.
2. **Fill in `.protocol.json`**: the installer generates a skeleton; if there are files that must never be deleted by mistake (for example a production database), put them in `protected_paths`. For full settings see [`docs/agents/protocol-config.md`](docs/agents/protocol-config.md).
3. **Prepare `make verify`**: this is the only verification entry point the protocol requires your repo to provide (its content is up to you, usually running the full test suite).
4. **Confirm `.scratch/QUEUE.md` exists**: the installer fills in a missing `QUEUE.md` and archive, and leaves existing content untouched.
5. **Review and commit the config files the install produced**, and run the following three commands to confirm all return `0`:
   ```bash
   ./.protocol/tools/board.py && python3 .protocol/tools/check_queue.py && ./.protocol/tools/roster.py
   ```

For fuller installation and configuration notes see [`docs/agents/install.md`](docs/agents/install.md).
To upgrade from the old copy mode, follow the [migration procedure](docs/agents/install.md#從複製模式遷移到-core-掛載), or hand the [generic migration prompt](docs/agents/core-migration-prompt.md) straight to the downstream session.

---

## Update

```bash
cd ~/session-workflow && git pull
```

After pulling, the next time an installed repo opens a session, `auto_reinstall.sh` automatically switches to the latest version once it has confirmed it is safe.
To check the version status manually, run `./.protocol/tools/needs_reinstall.sh` in the target repo (`exit 0` means up to date; `exit 1` means an update is available and prints the command).

---

## Everyday Commands

In a repo that has the protocol installed:

```bash
./.protocol/tools/board.py                                                 # live board: open tickets, in-flight PUSH, trunk verification and cost
./.protocol/tools/services.sh start|stop|status                            # start/stop background services (dispatch, verification, board, decider, Telegram)
./.protocol/tools/new_issue.sh <feature> <slug>                            # atomically number and create a new ticket
./.protocol/tools/push_one.sh <ticket> implement|review --agent claude|codex|agy   # manually dispatch one implement or independent-review leg
./.protocol/tools/mutate.sh <file> <old> <new> -- <test command>           # run reverse-mutation acceptance (doesn't touch git)
./.protocol/tools/close_reproduced.py <ticket>                             # check review red/green evidence in the main tree and close (L1 tickets without Review verify review_policy and rerun the mutation)
./.protocol/tools/close_ticket.sh <ticket>                                 # the only ticket-closing tool (updates QUEUE and archive together)
./.protocol/tools/cost_report.py --days 7                                  # recent cost report by model and ticket type
./.protocol/tools/report_upstream.sh <draft file>                          # file a protocol problem as an upstream GitHub issue (tell the agent "回報上游GITHUB")
```

The four PUSH stages first read `.protocol/docs/agents/roles/<stage>.md`; for dispatch and what to do when a contract is missing, see [dispatch](docs/agents/skills/dispatch/SKILL.md). Reproduction and landing for PUSH `close` in a linked worktree follow the [close role contract](docs/agents/roles/close.md); for each tool's usage see the [tool index](docs/agents/tools.md), and for ticket-closing criteria see [close-ticket](docs/agents/skills/close-ticket/SKILL.md).

Both manual first dispatch and automatic handoff are checked against the current stage's role policy; when a ticket header's pinned `Agent:` is ineligible, it waits. A manual `--agent` out-of-pool exception applies only to the current stage, and configuration, dispatch suspension and quota are still checked. For role weights and how to recover, see the [config guide](docs/agents/protocol-config.md#啟動前確認角色候選與權重); for first dispatch, fallback and handoff operations, see [dispatch](docs/agents/skills/dispatch/SKILL.md#派工參數).

### Advanced Documentation Index

> The links below point to real documents inside this release repo; once installed in your project, the corresponding files live under `.protocol/docs/agents/`.

| To learn about | Document |
|---|---|
| Full architecture, state machine, sequence diagrams and design rationale | [`docs/agents/architecture.md`](docs/agents/architecture.md) |
| All tools and CLI parameters at a glance | [`docs/agents/tools.md`](docs/agents/tools.md) |
| Post-merge verification and integration order | [`docs/agents/integration.md`](docs/agents/integration.md) |
| How the decider side works, and the ticket-grabbing / fast-lane rules | [`docs/agents/decider-role.md`](docs/agents/decider-role.md) |
| Plain-language mapping of status values and terms | [`docs/agents/vocabulary.md`](docs/agents/vocabulary.md) |

---

## Usage Notes

- **Don't modify the version cache that `.protocol/` points to by hand**: an update switches the mount point, and multiple repos may share the same cache. To customize behavior, edit `.protocol.json`; if configuration can't do it, just tell the agent "**回報上游GITHUB**" ("report upstream to GitHub") to report it upstream via `report_upstream.sh`.
- **Start and stop background services per repo, manually**: while developing, run `./.protocol/tools/services.sh start` in that repo and remember to `stop` when done; not starting automatically at boot is deliberate.
- **Run services for a given repo on only one machine at a time**: the decider lock and the dispatch lock are both local to the machine; starting services for the same repo on two machines at once causes duplicate adjudication and duplicate dispatch.
- **AI quota is shared per account**: each repo's concurrency cap is computed separately, so starting services on several repos at once consumes the same pool of Claude / Codex / Agy quota together.
- **Keep Telegram credentials in each repo's `.env.notify`**: see `.env.notify.sample` for a template; it is already listed in `.gitignore` and **must never be committed**. One bot can have only one consumer; on multiple machines, create a separate bot for each.
