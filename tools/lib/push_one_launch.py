#!/usr/bin/env python3
#: role: lib
"""Pure PUSH prompt and runner assembly; filesystem checks stay at the boundary."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

from pathlib import Path
from collections.abc import Mapping


ROLE_PATHS = {
    'implement': 'docs/agents/roles/implement.md',
    'review': 'docs/agents/roles/review.md',
    'close': 'docs/agents/roles/close.md',
    'triage': 'docs/agents/roles/triage.md',
}
READING_ITEMS = {'implement': ['### ① 路由', '### 「驗證的 commit」與「改動的 commit」要分開寫', '### Resolution 不可以承諾未來的驗證'],
 'review': ['### ① 路由',
            '### ② 審票的最低動作',
            '### 「驗證的 commit」與「改動的 commit」要分開寫',
            '### 審票者可以改「純註解、零行為變更」的一行',
            '### 審票通過 ≠ 可以關',
            '### ③ 分流',
            '## 審票者自己改了東西的時候'],
 'close': ['### 裁決端關票時要做的三件事', '### 審票通過 ≠ 可以關', '### ③ 分流'],
 'triage': ['### ① 路由', '### ③ 分流']}
PROMPT_TEMPLATE = '''__MARKER__

  票：__TICKET__
  階段：__STAGE__

先讀並遵守本階段角色契約（唯一真相來源）：`__ROLE_CONTRACT__`。
__STAGE_NOTE__

冷啟動入口照 .scratch/QUEUE.md 的「冷啟動接手」段走；票只讀 header、`## 問題`、`## 前提查證`（如果有）、所有 `## Decision`、
所有 `## 已否證`（如果有）、最後一次 `## Resolution`／`## Review`，以及驗收條件與「明確不要做的」。
CLAUDE.md 照舊整份讀。`.protocol/docs/agents/cross-session-decisions.md` 只讀以下標題開頭的節：

__READING__

**沒有人會給你提示或答案。**

開 worktree 時用指定 branch：

    __BRANCH__

worktree 目錄（平的，不要巢狀）：

    __WORKTREE_DIR__
__PREVIOUS_BRANCH_NOTE__
不要等做完才 commit；一有最小成果就先在自己的 branch 上小步 commit（`session-workflow/issues/71`）。
交棒時只整合一次：`.protocol/tools/integrate.sh --post-merge <你的 worktree> -- <覆蓋測試指令>`。
不要跑 `make verify`、`make test` 或不帶測試路徑的 pytest；全套由背景驗證者跑。
整合細節照 `.protocol/docs/agents/integration.md`。

第一次 commit 時，在票檔最後一行 `Actor:` 之後新增；票頭還沒有 `Actor:` 行時，才接在 `Stage:` 行之後：

    Actor: __RUN__

`Actor:` 是 append-only，既有行保留；沒有 commit 的 run 不留 Actor。

__CLOSE_AUTHORITY_NOTE__'''
SETTINGS = '{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"bash .protocol/tools/hooks/push_stop_gate.sh","timeout":15}]}]}}'


def role_contract(core: Path, stage: str) -> Path:
    return core / ROLE_PATHS[stage]


def build_prompt(*, repo: str, ticket: str, stage: str, run_id: str,
                 slug: str, marker: str, previous_branch: str = '',
                 same_agent: str = '', premise_note: str = '') -> str:
    stage_note = ''
    if stage == 'implement':
        stage_note = '遇落差的通知指令：__REPO__/.protocol/tools/notify.sh "<票號> 需要裁決：<一句話>"'
    elif stage == 'review':
        stage_note = '交接用 `## Review（…）`，依 skill 的 `Bounces` 與 `needs-close` 入口路由。'
        if same_agent:
            stage_note += f'\n本棒與這張票最新的 implement 棒是同一個 CLI（{same_agent}）：在 ## Review（…）第一段結論之後寫獨立一行 同模型審：是。'
    if premise_note:
        stage_note = f'{stage_note}\n{premise_note}' if stage_note else premise_note
    previous = (f'\n**前一棒在「{previous_branch}」上留了未完成的進度，讀它的 log 然後接著做，不要從頭開始。**'
                f'\n若它最後一個 commit 的主旨以 `wip(killed):` 開頭，那是前一棒被收掉時自動存下的半成品，可能沒跑過測試、可能是紅的，先檢查再接著做。'
                if previous_branch else '')
    authority = ('這一棒可以把這張票結案，但不可改產品碼；有只列不裁就路由 needs-triage / decider / close。'
                 if stage == 'close' else '你不可以把這張票結案；只走本階段契約的交接出口。')
    replacements = {
        '__MARKER__': marker, '__STAGE_NOTE__': stage_note,
        '__TICKET__': ticket, '__STAGE__': stage, '__RUN__': run_id,
        '__ROLE_CONTRACT__': '.protocol/' + ROLE_PATHS[stage],
        '__READING__': '\n'.join('  - ' + item for item in READING_ITEMS[stage]),
        '__REPO__': repo, '__BRANCH__': f'push/{slug}/{run_id}',
        '__WORKTREE_DIR__': f'.worktrees/{run_id}',
        '__PREVIOUS_BRANCH_NOTE__': previous, '__CLOSE_AUTHORITY_NOTE__': authority,
    }
    prompt = PROMPT_TEMPLATE
    for old, new in replacements.items():
        prompt = prompt.replace(old, new)
    return prompt


def runner_args(*, repo: str, agent: str, model: str, effort: str,
                wall: str, session: str, budget: str, tools: str) -> list[str]:
    args = ['run', '--agent', agent, '--cwd', repo, '--wall', wall,
            '--no-probe', '--soft-hooks-write']
    if model:
        args += ['--model', model]
    if effort:
        args += ['--effort', effort]
    if agent == 'claude':
        args += ['--session-id', session, '--budget', budget,
                 '--permission-mode', 'bypassPermissions', '--settings', SETTINGS,
                 '--output-format', 'json', '--tools', tools]
    return args


def launch_environment(*, env: Mapping[str, str], repo: str, ticket: str,
                       stage: str, run_id: str, slug: str, base: str,
                       state_dir: str, pytest_par: str, has_xdist: bool) -> dict[str, str]:
    values = {
        'CLAUDE_PUSH_RUN': run_id, 'CLAUDE_PUSH_TICKET': ticket,
        'CLAUDE_PUSH_STAGE': stage, 'CLAUDE_PUSH_BASE': base,
        'CLAUDE_PUSH_STATE_DIR': state_dir,
        'CLAUDE_PUSH_BRANCH': f'push/{slug}/{run_id}',
        'CLAUDE_PUSH_WORKTREE_DIR': f'.worktrees/{run_id}', 'SESSION_ROLE': 'implementer',
    }
    if pytest_par and has_xdist:
        prior = env.get('PYTEST_ADDOPTS', '')
        values['PYTEST_ADDOPTS'] = (prior + ' ' if prior else '') + pytest_par
    return values


WALL_DEFAULTS = {'claude': '1800', 'codex': '1800', 'agy': '1800'}


def wall_config() -> object:
    """Raw .protocol.json agent_wall_clock_seconds (None when unset)."""
    import protocol_config
    return protocol_config.configured('agent_wall_clock_seconds', None)


def wall_seconds(agent: str, fallback: str, env: Mapping[str, str], config: object = None) -> str:
    """env var -> .protocol.json agent_wall_clock_seconds[agent] -> built-in default.

    `fallback` is the raw agy env value (may be empty = unset)."""
    if config is not None:
        ok = isinstance(config, dict) and set(config) <= set(WALL_DEFAULTS) and all(
            type(v) is int and v > 0 for v in config.values())
        if not ok:
            raise ValueError(f'agent_wall_clock_seconds invalid: {config!r}')
    key = {'claude': 'CLAUDE_PUSH_CLAUDE_WALL_CLOCK_TIMEOUT_SECONDS',
           'codex': 'CLAUDE_PUSH_CODEX_WALL_CLOCK_TIMEOUT_SECONDS'}.get(agent)
    raw = env.get(key) if key else fallback
    if raw:
        return raw
    configured = (config or {}).get(agent)
    return str(configured) if configured is not None else WALL_DEFAULTS.get(agent, '900')


STALL_DEFAULTS = {'claude': '660', 'codex': '660', 'agy': '660'}


def stall_config() -> object:
    """Raw .protocol.json agent_stall_seconds (None when unset)."""
    import protocol_config
    return protocol_config.configured('agent_stall_seconds', None)


def stall_seconds(agent: str, env: Mapping[str, str], config: object = None) -> str:
    """env var -> .protocol.json agent_stall_seconds[agent] -> built-in default."""
    if config is not None:
        ok = isinstance(config, dict) and set(config) <= set(STALL_DEFAULTS) and all(
            type(v) is int and v > 0 for v in config.values())
        if not ok:
            raise ValueError(f'agent_stall_seconds invalid: {config!r}')
    raw = env.get('CLAUDE_PUSH_STALL_SECONDS')
    if raw:
        return raw
    configured = (config or {}).get(agent)
    return str(configured) if configured is not None else STALL_DEFAULTS.get(agent, '660')



def main(argv: list[str] | None = None) -> int:
    """Internal shell bridge: observe files once and emit quoted shell values."""
    import argparse
    import os
    import shlex
    import subprocess
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('core', 'repo', 'ticket', 'stage', 'run-id', 'slug'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--agent', default='')
    args = parser.parse_args(argv)
    core = Path(args.core)
    contract = role_contract(core, args.stage)
    if not contract.is_file() or not os.access(contract, os.R_OK):
        print(f'[push] 角色契約不存在或不可讀：{contract}', file=sys.stderr)
        return 2
    marker = subprocess.run(['cat', str(core / 'tools/internal/push_prompt_marker.txt')],
                            stdout=subprocess.PIPE, check=False).stdout.decode().rstrip('\n')
    same_agent = ''
    if args.stage == 'review' and args.agent:
        import push_agent_policy
        import run_state
        if push_agent_policy.same_agent_as_implement(args.ticket, args.agent, run_state.push_records()):
            same_agent = args.agent
    premise_note = ''
    repo_path = Path(args.repo)
    try:
        ticket_text = (repo_path / args.ticket).read_text(encoding='utf-8', errors='replace')
    except OSError:
        ticket_text = ''
    if ticket_text:
        import premise_drift
        import touches
        sha, n, _ = premise_drift.drift(repo_path, ticket_text, touches.declared(repo_path, args.ticket))
        if n > 0:
            premise_note = f'前提查證 {sha} 之後 Touches 被改過 {n} 次，引用行號前先重讀。'
    prompt = build_prompt(repo=args.repo, ticket=args.ticket, stage=args.stage,
                          run_id=args.run_id, slug=args.slug, marker=marker,
                          previous_branch=os.environ.get('CLAUDE_PUSH_PREVIOUS_BRANCH', ''),
                          same_agent=same_agent, premise_note=premise_note)
    print('PROMPT=' + shlex.quote(prompt))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
