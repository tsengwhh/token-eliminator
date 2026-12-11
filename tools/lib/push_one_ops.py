#!/usr/bin/env python3
#: role: lib
"""Consolidated preflight and postflight operations for `tools/push_one.sh`."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import argparse, errno, fcntl, importlib, io, json, os, shlex, signal, subprocess, time, uuid
from contextlib import redirect_stderr
from dataclasses import asdict, dataclass
from datetime import datetime

import legs_tsv
import repo_scope
import ticket_header
from push_one_salvage import salvage_wip
from push_one_models import decide_level_choice, effort_config_key, model_config_key, decide_models

from push_one_postflight import (parse_runner_output, finished_record, decide_chain_gate,
                                decide_after, decide_chain_agent, decide_fast_fail,
                                decide_exit, chain_overrides)


@dataclass(frozen=True)
class GateDecision:
    code: int = 0
    messages: tuple[str, ...] = ()
    rule: str = ''


def _emit_gate(decision: GateDecision) -> int:
    _err(*decision.messages)
    if decision.rule:
        import rule_hit
        rule_hit.record('push_one.sh', decision.rule)
    return decision.code


def _err(*lines: str) -> None:
    for line in lines:
        print(line, file=sys.stderr)


def _die(message: str, code: int = 1) -> int:
    print(message, file=sys.stderr)
    return code


def _git_show_master(repo: Path, ticket: str) -> str:
    try:
        proc = subprocess.run(
            ['git', '-C', str(repo), 'show', f'master:{ticket}'],
            capture_output=True, text=True, check=False, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    return proc.stdout if proc.returncode == 0 else ''


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def _parse_int(raw: object, default: int) -> int:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _config_stat(repo: Path) -> tuple:
    import protocol_config

    def stat(path: Path) -> tuple | None:
        try:
            st = path.stat()
            return (path, st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    return (stat(repo / '.protocol.json'), stat(protocol_config.local_config_path()))


def _read_level_choice(key: str, protocol_config, level: str) -> tuple[bool, str]:
    old_argv = sys.argv
    try:
        sys.argv = [getattr(protocol_config, '__file__', 'protocol_config.py'), 'get', key, level]
        try:
            importlib.reload(protocol_config)
        except SystemExit as exc:
            if exc.code not in (None, 0):
                return False, ''
        doc = protocol_config._document()
    except protocol_config.ConfigError as exc:
        _err(f'protocol_config.py: {exc}')
        return False, ''
    finally:
        sys.argv = old_argv

    ok, chosen, error = decide_level_choice(doc.get(key), key, level)
    if error:
        _err(error)
    return ok, chosen


def _check_max_concurrent(protocol_config, chain_leg: int) -> tuple[int | None, str | None]:
    env_raw = os.environ.get('CLAUDE_PUSH_MAX_CONCURRENT', '')
    if env_raw:
        max_concurrent = _parse_int(env_raw, 0)
        if chain_leg <= 1:
            baseline = 3
            try:
                cfg_val = protocol_config._document().get('max_concurrent')
                if cfg_val is not None and not isinstance(cfg_val, bool) and str(cfg_val).strip():
                    baseline = int(str(cfg_val).strip())
            except Exception:
                pass
            try:
                env_int: int | None = int(env_raw)
            except ValueError:
                env_int = None
            if env_int is not None and env_int > baseline:
                import board_model
                sat_pct, sat_n = board_model.cap_saturation_pct(baseline, now=time.time())
                wait_pct, wait_n = board_model.verify_wait_pct()
                fmt = lambda p, n: f'{p:.1f}%（{n} 筆）' if p is not None else f'資料不足（{n} 筆）'
                _err(
                    f'[push] CLAUDE_PUSH_MAX_CONCURRENT={env_raw} 把上限從 {baseline} 調高了——issues/171 的放行條件：',
                    f'  ① 併發 {baseline} 的時間佔比 ≥ 30%',
                    '  ② verify_wait 佔比仍 < 5%',
                    '  兩個都成立才調，而且一次調一格再重量。當下量到的值：',
                    f'    ① {fmt(sat_pct, sat_n)}',
                    f'    ② {fmt(wait_pct, wait_n)}',
                    '  這不是擋下來——覆寫照跑，只是把這兩個數字印出來。',
                )
        return max_concurrent, None
    try:
        doc = protocol_config._document()
    except protocol_config.ConfigError as exc:
        _err(f'protocol_config.py: {exc}')
        return None, 'protocol 設定檔無法讀取；不能安全決定並行上限。'
    return decide_max_concurrent(doc.get('max_concurrent')), None


def decide_max_concurrent(raw: object) -> int:
    if raw is not None and not isinstance(raw, bool) and str(raw).strip():
        return _parse_int(raw, 3)
    return 3


def decide_agent_request(args: argparse.Namespace, ticket_agent: str, source: str,
                         driver_child: bool) -> tuple[int, str, bool, str, str, str]:
    agent = args.agent
    agent_given = bool(args.agent_given)
    agent_source = source or ('manual' if agent_given else 'auto')
    if (driver_child or args.chain_leg > 1) and agent_source == 'manual':
        agent_source = 'auto'
    agent_reason = '票頭 Agent:' if agent_source == 'header' else 'push_agent_weights / role policy'
    if not agent_given and ticket_agent:
        agent, agent_given, agent_source, agent_reason = ticket_agent, True, 'header', '票頭 Agent:'
    elif agent_given and ticket_agent and agent != ticket_agent and not args.override_agent:
        return 9, '', False, '', '', f'refused: --agent {agent} 與票頭 Agent: {ticket_agent} 不符；明說要覆寫：--override-agent（退出碼 9）'
    return 0, agent, agent_given, agent_source, agent_reason, ''


def _resolve_agent(protocol_config, args: argparse.Namespace, ticket_agent: str,
                   working_model: str) -> tuple[int, str, str, bool, str]:
    rc, agent, agent_given, agent_source, agent_reason, error = decide_agent_request(
        args, ticket_agent, os.environ.get('PROTOCOL_PUSH_AGENT_SOURCE', ''),
        os.environ.get('CLAUDE_PUSH_DRIVER_CHILD', '0') == '1')
    if rc:
        _err(error)
        return rc, '', '', False, ''
    launch_model = args.model or working_model
    manual = agent_source == 'manual'
    if manual:
        _err(f'[push] 人工 --agent 例外只授權當前 {args.stage} 階段越池；仍檢查配置、pause、quota。')
    import agent_pick
    role = args.stage if args.stage in ('implement', 'review') else 'decider'
    policy = protocol_config.resolve_role_policies()[role]
    header_outside_pool = (
        agent_source == 'header' and not policy.error
        and agent in agent_pick.PUSH_SUPPORTED and agent not in policy.candidates
    )
    preferred = None if header_outside_pool else (agent if agent_given else None)
    picked, reasons = agent_pick.launch_choice(args.stage, preferred, manual=manual, model=launch_model)
    if not picked:
        pick_json = json.dumps({'agent': picked, 'reasons': reasons, 'policy': asdict(policy)}, ensure_ascii=False)
        _err(f'{pick_json}\n沒有可用的 agent（退出碼 10）；保留票等待。')
        return 10, '', '', manual, launch_model
    if header_outside_pool:
        _err(f'[push] 票頭 Agent: {agent} 不在 {args.stage} 池，改依政策選 {picked}')
        agent_reason = 'push_agent_weights / role policy'
    p_dict = asdict(policy)
    agent_reason += f'；角色={p_dict["role"]}；來源={p_dict["source"]}；候選={",".join(p_dict["candidates"])}'
    _err(f'[push] {agent_reason}；agent={picked}')
    return 0, picked, agent_reason, manual, launch_model


def _check_premise(args: argparse.Namespace, repo: Path) -> tuple[int, int]:
    if args.stage != 'implement':
        return 0, 0
    import premise_gate
    old_argv = sys.argv
    try:
        sys.argv = ['premise_gate.py', str(repo / args.ticket)]
        with redirect_stderr(io.StringIO()):
            gate_rc = premise_gate.main()
    except SystemExit as exc:
        gate_rc = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = old_argv
    rc, record, messages = decide_premise(args.ticket, gate_rc, bool(args.premise_unchecked_given), bool(args.dry_run))
    _err(*messages)
    return rc, record


def decide_premise(ticket: str, gate_rc: int, unchecked: bool,
                   dry_run: bool) -> tuple[int, int, tuple[str, ...]]:
    if gate_rc == 0:
        return 0, 0, ()
    if unchecked:
        return 0, 1, ()
    skip_note = (
        '  明說要跳過：--premise-unchecked <理由>（--dry-run 之下這個理由不會被寫入或 commit）'
        if dry_run else
        '  明說要跳過：--premise-unchecked <理由>（理由會逐字寫進票）'
    )
    messages = (
        f'refused: {Path(ticket).name} 沒有 `## 前提查證` 那一節。',
        '  這張票主張「某個東西不存在／沒有人做這件事」時，那個主張要有人跟著呼叫鏈走過一遍。',
        '  `session-workflow/issues/188`：兩棒 $8.8 做了一個已經存在的東西，',
        '  而它的證據是一個 19 行 wrapper 的 grep。',
        '  查證完把過程寫進那一節；真的不需要查證就寫一行說為什麼。',
        skip_note,
        '  退出碼 5。4 是停損閘門、3 是併發上限、2 是同一票同一階段已經有人在跑，9 是 --agent 與票頭不符，五件事不一樣。',
    )
    return 5, 0, messages


def record_premise_unchecked(repo: Path, ticket: str, reason: str,
                             dry_run: bool, timestamp: str) -> int:
    if dry_run:
        _err(f'[push] --dry-run：--premise-unchecked 的理由不會被寫入或 commit：{ticket}')
        return 0
    with (repo / ticket).open('a') as handle:
        handle.write(f'\n## 前提查證（{timestamp}，--premise-unchecked）\n\n{reason}\n')
    for action, command in (
        ('add', ['add', '--', ticket]),
        ('commit', ['commit', '-q', '-m', f'docs({ticket}): record --premise-unchecked reason', '--', ticket]),
    ):
        if subprocess.run(['git', '-C', str(repo), *command], check=False).returncode:
            return _die(f'寫不進 --premise-unchecked 的理由：git {action} 失敗')
    _err(f'[push] --premise-unchecked：理由已寫入並 commit：{ticket}')
    return 0


def _resolve_models(protocol_config, args: argparse.Namespace, agent: str,
                    committed_level: str, committed_model: str) -> tuple[int, dict[str, str]]:
    choice = (True, '')
    key = model_config_key(args.stage, agent, args.model, committed_model)
    if key == 'claude_implement_model':
        choice = _read_level_choice('claude_implement_model', protocol_config, committed_level)
    elif key == 'claude_review_model':
        choice = _read_level_choice('claude_review_model', protocol_config, committed_level)
    elif key == 'agy_implement_model':
        choice = _read_level_choice('agy_implement_model', protocol_config, committed_level)
    elif effort_config_key(args.stage, agent, args.effort):
        choice = _read_level_choice('codex_implement_effort', protocol_config, committed_level)
    if not choice[0] and (key == 'agy_implement_model' or effort_config_key(args.stage, agent, args.effort)):
        return _die(f'protocol 設定檔無法讀取 {key or "codex_implement_effort"}。'), {}
    claude_effort: object = None
    if agent == 'claude' and args.stage in ('implement', 'review') and not args.effort:
        claude_effort = protocol_config.configured('claude_effort', None)
    rc, values, error = decide_models(args, agent, committed_level, committed_model, choice,
                                      claude_effort=claude_effort)
    if error:
        _err(error)
    if rc:
        return rc, values
    if agent == 'codex' and (args.model or values['EFFECTIVE_EFFORT']):
        proc = subprocess.run([sys.executable, str(_tools_dir / 'internal' / 'codex_catalog.py'), args.model, values['EFFECTIVE_EFFORT']], check=False)
        if proc.returncode != 0:
            return _die('codex 派工參數預檢未通過'), {}
    return 0, values


def _check_self_lock(lock_path: Path, ticket: str, stage: str) -> int:
    try:
        if not lock_path.exists():
            return 0
    except OSError:
        return 0
    try:
        handle = lock_path.open('a')
    except OSError:
        return _die(f'開不了鎖檔：{lock_path}')
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                _err(
                    f'這張票的這個階段已經有一個 session 在跑：{ticket}（{stage}）',
                    f'  鎖：{lock_path}',
                    '  兩個 session 做同一個階段會各自 commit，而第二個的 merge 是它變成不可回復的地方。',
                    f'  要看誰在跑：fuser -v {lock_path}',
                )
                return 2
            return _die(f'開不了鎖檔：{lock_path}')
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()
    return 0


def decide_concurrency(known: bool, other_runs: tuple[tuple[str, str, int | None], ...],
                       max_concurrent: int) -> GateDecision:
    if max_concurrent > 0:
        if not known:
            return GateDecision(3, (
                f'[push] 數不出在跑的棒數（狀態目錄讀不到）——保守視為已達併發上限（上限 {max_concurrent}），不派這一棒。',
                '  退出碼 3。2 是「同一票同一階段已經有人在跑」，兩件事不一樣。',
            ))
        if len(other_runs) >= max_concurrent:
            messages = [f'[push] 併發上限到了：已經有 {len(other_runs)} 棒在跑（上限 {max_concurrent}）——不派這一棒。', '  在跑的是：']
            messages.extend(f'    {ticket} / {stage}（pid {pid}）'
                            for ticket, stage, pid in other_runs if ticket)
            messages.extend((
                '  等一棒結束再跑，或 CLAUDE_PUSH_MAX_CONCURRENT=<N> 覆寫（0 = 不限）。',
                '  退出碼 3。2 是「同一票同一階段已經有人在跑」，兩件事不一樣。',
            ))
            return GateDecision(3, tuple(messages))

    return GateDecision()


def decide_touches(ticket: str, stage: str, hit: tuple[str, str, str] | None,
                   override: bool) -> GateDecision:
    if hit is None:
        return GateDecision()
    other_t, a, b = hit
    if override:
        return GateDecision(0, (f'[push] --override-touches：與在飛的 {other_t} 有 Touches 重疊（{a} ~ {b}），仍強制派工：{ticket} / {stage}',))
    else:
        return GateDecision(6, (
            f'[push] Touches 重疊：{ticket} 的 {a} 與在飛的 {other_t} 的 {b} 撞到——不派這一棒：{ticket} / {stage}',
            '  等那一棒結束，或改票的 Touches:；要硬派：加 --override-touches。',
            '  退出碼 6。5 是缺前提查證、4 是撞牆停損、3 是併發上限、2 是同一票同一階段已經有人在跑，五件事不一樣。',
        ))


def decide_hits(ticket: str, stage: str, reached: bool, hits: int,
                max_hits: int, override: bool) -> GateDecision:
    if reached:
        if override:
            return GateDecision(0, (f'[push] --override-hits：Hits: {hits}（上限 {max_hits}）已達停損，仍強制派工：{ticket} / {stage}',), 'leg-hit-cap:overridden')
        else:
            return GateDecision(4, (
                f'[push] 停損：這張票這個階段已經連續撞牆 {hits} 次（上限 {max_hits}）——不派這一棒：{ticket} / {stage}',
                '  要放行：先確認範圍已經改變，把票的 header 改成 Hits: 0 再派（同 issues/168 的 _REARM_NOTE）；',
                '  或明說要硬派：加 --override-hits。',
                '  退出碼 4。3 是併發上限、2 是同一票同一階段已經有人在跑，三件事不一樣。',
            ), 'leg-hit-cap')
    return GateDecision()


def _check_concurrency_touches_hits(protocol_config, repo: Path, lock_path: Path,
                                    args: argparse.Namespace, max_concurrent: int,
                                    committed_text: str) -> int:
    if args.chain_leg > 1:
        return 0
    import run_state
    state = run_state.in_flight(repo)
    caller_lock = lock_path.resolve()
    other_runs = [run for run in state.runs if run.lock.resolve() != caller_lock] if state.known else []

    decision = decide_concurrency(state.known, tuple((r.ticket, r.stage, r.holder_pid) for r in other_runs), max_concurrent)
    if _emit_gate(decision):
        return decision.code

    if not state.known:
        _err('[push] 數不出在跑的棒（探針失敗）——這一棒不套用 Touches 比對。')
    else:
        try:
            import touches
            mine = touches.declared(repo, args.ticket)
            if mine:
                limit = 1 if protocol_config.touches_mode() == 'strict' else 2
                active = [
                    (run.ticket, theirs)
                    for run in other_runs
                    if run.ticket and run.ticket != args.ticket and (theirs := touches.declared(repo, run.ticket))
                ]
                hit = touches.overlap_violation(mine, active, limit)
                if hit is not None:
                    decision = decide_touches(args.ticket, args.stage, hit, bool(args.override_touches))
                    if _emit_gate(decision):
                        return decision.code
        except Exception:
            _err('[push] Touches 比對失敗（探針失敗）——這一棒不套用 Touches 比對。')

    try:
        import push_driver
        header = push_driver._parse_header(committed_text) if committed_text else {}
        hits = push_driver._hits(header) if 'Hits' in header else push_driver.board_model.leg_hit_streak(args.ticket, args.stage)
        reached = push_driver._leg_hit_limit_reached(args.ticket, args.stage, header)
        max_hits = push_driver.board_model.MAX_LEG_HITS
    except Exception:
        _err('[push] 判斷不出撞牆次數（探針失敗）——這一棒不套用停損閘門。')
        return 0

    return _emit_gate(decide_hits(args.ticket, args.stage, reached, hits, max_hits, bool(args.override_hits)))


def _compute_pytest_par(protocol_config) -> tuple[bool, str]:
    try:
        doc = protocol_config._document()
    except protocol_config.ConfigError:
        return False, ''
    raw = doc.get('push_pytest_addopts')
    if isinstance(raw, (str, int, float)) and not isinstance(raw, bool):
        return True, decide_pytest_par(raw, 1)
    cores_env = os.environ.get('PROTOCOL_CPU_COUNT', '')
    cores = _parse_int(cores_env, 1) if cores_env else (os.cpu_count() or 1)
    return True, decide_pytest_par(doc.get('push_pytest_addopts'), cores)


def decide_pytest_par(raw: object, cores: int) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return str(raw)
    return f'-n {max(1, cores // 3)}'


def cmd_preflight(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    os.environ['PROTOCOL_REPO_ROOT'] = str(repo)
    scope_id = repo_scope.repo_scope_id(repo)
    state_dir = Path(args.state_dir) if args.state_dir else Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp') / f'claude-push-one-{scope_id}'
    os.environ['CLAUDE_PUSH_STATE_DIR'] = str(state_dir)

    import protocol_config
    max_concurrent, err = _check_max_concurrent(protocol_config, args.chain_leg)
    if err is not None:
        return _die(err)
    assert max_concurrent is not None

    committed_text = _git_show_master(repo, args.ticket)
    working_text = _read_text(repo / args.ticket)

    if ticket_header.field(committed_text, 'After'):
        import push_driver
        waiting = push_driver._waiting_on_after(args.ticket, push_driver._parse_header(committed_text))
        if waiting:
            _err(f'push_driver: {args.ticket} 等 {Path(waiting).name.split("-", 1)[0]} 落地')
            return 1

    ticket_agent = ticket_header.field(working_text, 'Agent') or ''
    working_model = ticket_header.field(working_text, 'Model') or ''
    cfg_before = _config_stat(repo)
    rc, agent, agent_reason, manual, launch_model = _resolve_agent(protocol_config, args, ticket_agent, working_model)
    if rc != 0:
        return rc

    rc, premise_needs_record = _check_premise(args, repo)
    if rc != 0:
        return rc

    committed_level = ticket_header.field(committed_text, 'Level') or ''
    committed_model = ticket_header.field(committed_text, 'Model') or ''
    rc, models = _resolve_models(protocol_config, args, agent, committed_level, committed_model)
    if rc != 0:
        return rc

    slug = f'{args.ticket}-{args.stage}'.replace('/', '-').replace('.', '-')
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return _die(f'建不出狀態目錄：{state_dir}')
    lock_path = state_dir / f'{slug}.lock'

    rc = _check_self_lock(lock_path, args.ticket, args.stage)
    if rc != 0:
        return rc

    rc = _check_concurrency_touches_hits(protocol_config, repo, lock_path, args, max_concurrent, committed_text)
    if rc != 0:
        return rc

    ok, pytest_par = _compute_pytest_par(protocol_config)
    if not ok:
        return _die('protocol 設定檔無法讀取（push_pytest_addopts）。')

    if _config_stat(repo) != cfg_before:
        import agent_pick
        recheck, _ = agent_pick.launch_choice(args.stage, agent, manual=manual, model=launch_model)
        if not recheck:
            _err('[push] 啟動前政策已變更或 agent 不可用，保留票等待（退出碼 10）。')
            return 10

    assignments = {
        'STATE_DIR': str(state_dir),
        'MAX_CONCURRENT': str(max_concurrent), 'AGENT': agent,
        'AGENT_REASON': agent_reason,
        'CLAUDE_SESSION_ID': str(uuid.uuid4()) if agent == 'claude' else '',
        'SLUG': slug, 'LOCK': str(lock_path), 'PYTEST_PAR': pytest_par,
        'PREMISE_NEEDS_RECORD': str(premise_needs_record),
        **models,
    }
    for key, val in assignments.items():
        print(f'{key}={shlex.quote(val)}')
    return 0


def _proc_status_field(pid: int, prefix: str) -> str | None:
    try:
        for line in Path(f'/proc/{pid}/status').read_text(encoding='utf-8', errors='replace').splitlines():
            if line.startswith(prefix):
                parts = line.split(None, 1)
                return parts[1].strip() if len(parts) == 2 else ''
    except OSError:
        return None
    return ''


def _kill_all(pids: list[int], sig: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def reap_leg_processes(parent_pid: int, run_id: str) -> None:
    spare: set[int] = set()
    for start in (os.getpid(), parent_pid):
        p: int | None = start
        while p is not None and p > 1 and p not in spare:
            spare.add(p)
            raw_ppid = _proc_status_field(p, 'PPid:')
            p = int(raw_ppid) if raw_ppid and raw_ppid.isdigit() else None

    needle = f'CLAUDE_PUSH_RUN={run_id}'.encode('utf-8')
    victims: list[int] = []
    names: list[str] = []
    try:
        with os.scandir('/proc') as entries:
            for entry in entries:
                if not entry.name.isdigit() or int(entry.name) in spare:
                    continue
                pid = int(entry.name)
                try:
                    raw = Path(f'/proc/{pid}/environ').read_bytes()
                except OSError:
                    continue
                if needle not in raw.split(b'\x00'):
                    continue
                victims.append(pid)
                names.append(f'{pid}/{_read_text(Path(f"/proc/{pid}/comm")).strip()}')
    except OSError:
        return

    if not victims:
        return
    _err(f'[push] 收掉這一棒留下的 {len(victims)} 個行程：{" ".join(names)}')
    _kill_all(victims, signal.SIGTERM)
    for _ in range(25):
        if not any((st := _proc_status_field(pid, 'State:')) is not None and not st.startswith('Z') for pid in victims):
            return
        time.sleep(0.2)
    _kill_all(victims, signal.SIGKILL)


def _append_text(path: Path, text: str) -> bool:
    try:
        with path.open('a', encoding='utf-8') as handle:
            handle.write(text)
        return True
    except OSError:
        return False


def _emit_stdout(data: bytes) -> None:
    if data:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def _parse_and_emit_runner_out(runner_out: Path, rc: int) -> tuple[bool, dict]:
    try:
        raw = runner_out.read_bytes() if runner_out.exists() else b''
    except OSError:
        raw = b''
    early, payload, stdout = parse_runner_output(raw, rc)
    _emit_stdout(stdout)
    return early, payload


def _record_finished(args: argparse.Namespace, payload: dict, committed_status: str) -> None:
    state_dir = Path(args.state_dir)
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    run_key = args.run_id.replace('/', '-').replace('.', '-')
    waitfile = state_dir / f'{run_key}.verifywait'
    verify_wait = 0
    if waitfile.is_file():
        try:
            verify_wait = int(sum(float(l.split()[0]) for l in _read_text(waitfile).splitlines() if l.split()))
        except ValueError:
            verify_wait = 0

    import push_agent_policy
    import run_state
    same_agent = push_agent_policy.same_agent_as_implement(
        args.ticket, args.agent, run_state.push_records(state_dir)
    )
    line, messages = finished_record(args, payload, committed_status, verify_wait,
                                     datetime.now().astimezone().isoformat(timespec='seconds'),
                                     same_agent=same_agent)
    _err(*messages)
    _append_text(state_dir / f'{run_key}.record', line)
    legs_file = legs_tsv.legs_path(Path(args.repo).resolve())
    try:
        legs_file.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        _err(f'[push] 無法建立持久成本記錄目錄 {legs_file.parent}，這一棒的樣本不會被存起來')
        return
    if not _append_text(legs_file, line):
        _err(f'[push] 無法寫入持久成本記錄 {legs_file}，這一棒的樣本不會被存起來')


def cmd_postflight(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    os.environ['PROTOCOL_REPO_ROOT'] = str(repo)
    os.environ['CLAUDE_PUSH_STATE_DIR'] = args.state_dir
    out_env = Path(args.out_env)

    def _write_env(values: dict[str, str]) -> None:
        out_env.write_text(''.join(f'{k}={shlex.quote(v)}\n' for k, v in values.items()), encoding='utf-8')

    reap_leg_processes(args.parent_pid, args.run_id)

    early_exit, payload = _parse_and_emit_runner_out(Path(args.runner_out), args.rc)
    if early_exit:
        _write_env({'POSTFLIGHT_EARLY_EXIT': '1', 'RC': '1'})
        return 0

    committed_text = _git_show_master(repo, args.ticket)
    committed_status = (ticket_header.field(committed_text, 'Status') or '').lower()
    _record_finished(args, payload, committed_status)

    rc = args.rc
    _err(f'[push] 結束，exit={rc}，牆鐘 {args.wall} 秒')
    rc, messages = decide_exit(rc)
    _err(*messages)

    next_owner = (ticket_header.field(committed_text, 'Owner') or '').lower()
    next_stage = (ticket_header.field(committed_text, 'Stage') or '').lower()
    raw_bounces = (ticket_header.field(committed_text, 'Bounces') or '').lower()
    bounces = int(raw_bounces) if raw_bounces.isdigit() else 0

    result = {
        'POSTFLIGHT_EARLY_EXIT': '0', 'RC': str(rc), 'SHOULD_RUN_DRIVER': '0',
        'RELEASE_LOCK_FOR_DRIVER': '1', 'SHOULD_CHAIN': '0',
        'NEXT_STAGE': next_stage, 'NEXT_AGENT': '', 'NEXT_AGENT_SOURCE': 'auto',
    }

    def _finish(**updates: str) -> int:
        result.update(updates)
        _write_env(result)
        return 0

    unmerged = 0
    if next_owner == 'push' and next_stage == args.stage:
        try:
            proc = subprocess.run(['git', '-C', str(repo), 'rev-list', '--count', f'master..{args.branch}'], capture_output=True, text=True, check=False, timeout=10)
            raw_cnt = proc.stdout.strip() if proc.returncode == 0 else ''
            unmerged = int(raw_cnt) if raw_cnt.isdigit() else 0
        except (OSError, subprocess.SubprocessError):
            pass

    decision = decide_chain_gate(args, next_owner, next_stage, bounces, unmerged)
    if decision is not None:
        _err(*decision.messages)
        return _finish(SHOULD_RUN_DRIVER=str(int(decision.driver)),
                       RELEASE_LOCK_FOR_DRIVER=str(int(decision.release_lock)))

    if ticket_header.field(committed_text, 'After'):
        import push_driver
        waiting = push_driver._waiting_on_after(args.ticket, push_driver._parse_header(committed_text))
        decision = decide_after(args.ticket, waiting)
        if decision is not None:
            _err(*decision.messages)
            return _finish()

    _err(f'[push] 交棒：{next_stage} → 第 {args.chain_leg + 1} 棒')
    next_ticket_agent = ticket_header.field(_read_text(repo / args.ticket), 'Agent') or ''
    picked = ''
    if not next_ticket_agent and next_stage == 'review':
        import agent_pick
        try:
            picked, _ = agent_pick.choose(stage='review', exclude=(args.agent,))
        except Exception:
            pass
    decision = decide_chain_agent(next_stage, args.agent, next_ticket_agent, picked or '')
    if not decision.chain:
        _err(*decision.messages)
        return _finish()

    if next_stage == 'implement':
        try:
            import push_driver
            failing = push_driver.fast_fail_agent(args.ticket, push_driver.read_push_records(Path(args.state_dir))) or ''
        except Exception:
            failing = ''
        stopped = decide_fast_fail(failing, decision.agent)
        if stopped is not None:
            _err(*stopped.messages)
            return _finish(SHOULD_RUN_DRIVER='1')

    model, effort = chain_overrides(args.agent, decision.agent, args.chain_model, args.chain_effort)
    return _finish(SHOULD_CHAIN='1', NEXT_AGENT=decision.agent, NEXT_AGENT_SOURCE=decision.source,
                   NEXT_MODEL=model, NEXT_EFFORT=effort)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    record = sub.add_parser('record-premise')
    for name in ('--repo', '--ticket', '--reason', '--timestamp'):
        record.add_argument(name, required=True)
    record.add_argument('--dry-run', type=int, required=True)
    pre = sub.add_parser('preflight')
    for name in ('--repo', '--ticket', '--stage', '--agent'):
        pre.add_argument(name, required=True)
    for name in ('--agent-given', '--override-agent', '--dry-run', '--override-hits', '--override-touches', '--premise-unchecked-given'):
        pre.add_argument(name, type=int, default=0)
    pre.add_argument('--chain-leg', type=int, default=1)
    for name in ('--model', '--effort', '--state-dir'):
        pre.add_argument(name, default='')

    salv = sub.add_parser('salvage')
    for name in ('--repo', '--branch', '--reason', '--run-id'):
        salv.add_argument(name, required=True)

    post = sub.add_parser('postflight')
    for name in ('--repo', '--ticket', '--stage', '--agent', '--run-id', '--state-dir', '--runner-out', '--branch', '--self-script', '--out-env'):
        post.add_argument(name, required=True)
    for name in ('--rc', '--wall', '--chain-leg', '--max-chain-legs', '--parent-pid'):
        post.add_argument(name, type=int, required=True)
    for name in ('--terminal-reason', '--runner-model', '--effective-model', '--chain-model', '--chain-effort'):
        post.add_argument(name, default='')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == 'record-premise':
        return record_premise_unchecked(Path(args.repo), args.ticket, args.reason, bool(args.dry_run), args.timestamp)
    if args.cmd == 'salvage':
        print(salvage_wip(args.repo, args.branch, args.reason, args.run_id))
        return 0
    return cmd_preflight(args) if args.cmd == 'preflight' else cmd_postflight(args)


if __name__ == '__main__':
    raise SystemExit(main())
