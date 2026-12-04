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
from dataclasses import asdict
from datetime import datetime

import legs_tsv
import repo_scope
import ticket_header

AGY_CLAUDE_MODELS = frozenset({
    'claude-opus-5-5-low', 'claude-opus-5-5-medium', 'claude-opus-5-5-high',
    'claude-sonnet-5-5-low', 'claude-sonnet-5-5-medium', 'claude-sonnet-5-5-high',
})
CLAUDE_ALIASES = frozenset({'sonnet', 'opus', 'haiku', 'fable'})
RESERVED_EXITS = frozenset({2, 3, 4, 5, 6, 9, 10, 11})
AGENT_FAILED_EXIT = 12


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


def _config_stat(repo: Path) -> tuple[int, int] | None:
    try:
        st = (repo / '.protocol.json').stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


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

    value = doc.get(key)
    if isinstance(value, dict):
        normalised: dict[str, str] = {}
        for name, val in value.items():
            if not isinstance(name, str) or not name.strip() or not isinstance(val, str):
                _err(f'protocol_config.py: {key} 的 Level 物件每個鍵須為非空字串、每個值須為字串，收到：{name!r}: {val!r}')
                return False, ''
            normalised[name.strip().upper()] = val.strip()
        wanted = level.strip().upper()
        chosen = normalised.get(wanted, '') if wanted else ''
        if wanted not in normalised:
            chosen = normalised.get('DEFAULT', '')
        return True, chosen
    if value is not None and not isinstance(value, str):
        _err(f'protocol_config.py: {key} 必須是字串或 Level 物件，收到：{type(value).__name__}')
        return False, ''
    return True, value or ''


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
    val = doc.get('max_concurrent')
    if val is not None and not isinstance(val, bool) and str(val).strip():
        return _parse_int(val, 3), None
    return 3, None


def _resolve_agent(protocol_config, args: argparse.Namespace, ticket_agent: str,
                   working_model: str) -> tuple[int, str, str, bool, str]:
    agent = args.agent
    agent_given = bool(args.agent_given)
    agent_source = os.environ.get('PROTOCOL_PUSH_AGENT_SOURCE', '') or ('manual' if agent_given else 'auto')
    if (os.environ.get('CLAUDE_PUSH_DRIVER_CHILD', '0') == '1' or args.chain_leg > 1) and agent_source == 'manual':
        agent_source = 'auto'
    agent_reason = '票頭 Agent:' if agent_source == 'header' else 'push_agent_weights / role policy'
    if not agent_given and ticket_agent:
        agent, agent_given, agent_source, agent_reason = ticket_agent, True, 'header', '票頭 Agent:'
    elif agent_given and ticket_agent and agent != ticket_agent and not args.override_agent:
        _err(f'refused: --agent {agent} 與票頭 Agent: {ticket_agent} 不符；明說要覆寫：--override-agent（退出碼 9）')
        return 9, '', '', False, ''
    launch_model = args.model or working_model
    manual = agent_source == 'manual'
    if manual:
        _err(f'[push] 人工 --agent 例外只授權當前 {args.stage} 階段越池；仍檢查配置、pause、quota。')
    import agent_pick
    role = args.stage if args.stage in ('implement', 'review') else 'decider'
    policy = protocol_config.resolve_role_policies()[role]
    picked, reasons = agent_pick.launch_choice(args.stage, agent if agent_given else None, manual=manual, model=launch_model)
    if not picked:
        pick_json = json.dumps({'agent': picked, 'reasons': reasons, 'policy': asdict(policy)}, ensure_ascii=False)
        _err(f'{pick_json}\n沒有可用的 agent（退出碼 10）；保留票等待。')
        return 10, '', '', manual, launch_model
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
    if gate_rc == 0:
        return 0, 0
    if args.premise_unchecked_given:
        return 0, 1
    skip_note = (
        '  明說要跳過：--premise-unchecked <理由>（--dry-run 之下這個理由不會被寫入或 commit）'
        if args.dry_run else
        '  明說要跳過：--premise-unchecked <理由>（理由會逐字寫進票）'
    )
    _err(
        f'refused: {Path(args.ticket).name} 沒有 `## 前提查證` 那一節。',
        '  這張票主張「某個東西不存在／沒有人做這件事」時，那個主張要有人跟著呼叫鏈走過一遍。',
        '  `session-workflow/issues/188`：兩棒 $8.8 做了一個已經存在的東西，',
        '  而它的證據是一個 19 行 wrapper 的 grep。',
        '  查證完把過程寫進那一節；真的不需要查證就寫一行說為什麼。',
        skip_note,
        '  退出碼 5。4 是停損閘門、3 是併發上限、2 是同一票同一階段已經有人在跑，9 是 --agent 與票頭不符，五件事不一樣。',
    )
    return 5, 0


def _resolve_models(protocol_config, args: argparse.Namespace, agent: str,
                    committed_level: str, committed_model: str) -> tuple[int, dict[str, str]]:
    stage, model, effort = args.stage, args.model, args.effort
    default_model = 'sonnet' if stage == 'implement' else 'opus'
    header_model = ''
    level = committed_level if (agent == 'claude' and not model and stage in ('implement', 'review')) else ''

    if stage == 'implement' and not model:
        if agent == 'claude' and level.upper() in ('L0', 'L1'):
            default_model = 'claude-haiku-5-5'
        header_model = committed_model
        if header_model and agent == 'agy':
            if not (header_model.startswith(('gemini-', 'gpt-oss-')) or header_model in AGY_CLAUDE_MODELS):
                return _die(f'票頭 Model: 不是 agy 的模型，收到：{header_model}（--agent agy 接受 gemini-*、gpt-oss-*、claude-opus-5-5-*、claude-sonnet-5-5-*）'), {}
        elif header_model and not header_model.startswith('claude-'):
            if header_model in CLAUDE_ALIASES:
                return _die(f'票頭 Model: 只接受完整名稱，收到別名：{header_model}。別名會隨 CLI 版本漂移（haiku 目前是 4-5），請寫完整名稱，例如 claude-haiku-5-5（session-workflow/issues/238）'), {}
            return _die(f'票頭 Model: 不認得，收到：{header_model}（票頭只接受 claude- 開頭的完整模型名稱，例如 claude-haiku-5-5）'), {}
        if agent == 'claude' and not header_model:
            ok, cfg = _read_level_choice('claude_implement_model', protocol_config, level)
            if not ok:
                return _die('protocol 設定檔無法讀取 claude_implement_model。'), {}
            if cfg:
                if not (cfg in CLAUDE_ALIASES or cfg.startswith('claude-')):
                    return _die(f'不認得的 claude_implement_model 值，收到：{cfg}（認得的別名是 sonnet／opus／haiku／fable，或 claude- 開頭的完整模型名稱）'), {}
                default_model = cfg

    if stage == 'review' and not model and agent == 'claude':
        ok, cfg = _read_level_choice('claude_review_model', protocol_config, level)
        if not ok:
            return _die('protocol 設定檔無法讀取 claude_review_model。'), {}
        if cfg:
            if not (cfg in CLAUDE_ALIASES or cfg.startswith('claude-')):
                return _die(f'不認得的 claude_review_model 值，收到：{cfg}（認得的別名是 sonnet／opus／haiku／fable，或 claude- 開頭的完整模型名稱）'), {}
            default_model = cfg

    if effort and agent not in ('codex', 'agy'):
        return _die(f'--effort 只給 codex 或 agy 用；claude 沒有這個旗標，收到：--effort {effort}'), {}

    codex_model = agy_model = ''
    if agent == 'agy':
        if model and model not in AGY_CLAUDE_MODELS and (model in CLAUDE_ALIASES or model.startswith('claude-')):
            return _die(f'--agent agy 不能用 claude 的模型：{model}（agy 請給 gemini-*／gpt-oss-*，或 claude-opus-5-5-*／claude-sonnet-5-5-*）'), {}
        agy_model = model or header_model or 'gemini-4-neon-medium'
        effective_model = agy_model
    elif agent == 'codex':
        if model and (model in CLAUDE_ALIASES or model.startswith('claude-')):
            return _die(f'--agent codex 不能用 claude 的模型：{model}（這是 claude 的模型；codex 請給 codex 的模型名稱，或不給而交給 ~/.codex/config.toml）'), {}
        if model or effort:
            proc = subprocess.run([sys.executable, str(_tools_dir / 'internal' / 'codex_catalog.py'), model, effort], check=False)
            if proc.returncode != 0:
                return _die('codex 派工參數預檢未通過'), {}
        codex_model, effective_model = model, default_model
    elif model:
        if not (model in CLAUDE_ALIASES or model.startswith('claude-')):
            return _die(f'不認得的 --model 值，收到：{model}（認得的別名是 sonnet／opus／haiku／fable，或 claude- 開頭的完整模型名稱）'), {}
        effective_model = model
    else:
        effective_model = header_model or default_model

    runner_model = effective_model if agent == 'claude' else (agy_model if agent == 'agy' else codex_model)
    return 0, {
        'DEFAULT_MODEL': default_model, 'HEADER_MODEL': header_model,
        'EFFECTIVE_MODEL': effective_model, 'AGY_MODEL': agy_model,
        'CODEX_MODEL': codex_model, 'RUNNER_MODEL': runner_model,
    }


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


def _check_concurrency_touches_hits(protocol_config, repo: Path, lock_path: Path,
                                    args: argparse.Namespace, max_concurrent: int,
                                    committed_text: str) -> int:
    if args.chain_leg > 1:
        return 0
    import run_state
    state = run_state.in_flight(repo)
    caller_lock = lock_path.resolve()
    other_runs = [run for run in state.runs if run.lock.resolve() != caller_lock] if state.known else []

    if max_concurrent > 0:
        if not state.known:
            _err(
                f'[push] 數不出在跑的棒數（狀態目錄讀不到）——保守視為已達併發上限（上限 {max_concurrent}），不派這一棒。',
                '  退出碼 3。2 是「同一票同一階段已經有人在跑」，兩件事不一樣。',
            )
            return 3
        if len(other_runs) >= max_concurrent:
            _err(f'[push] 併發上限到了：已經有 {len(other_runs)} 棒在跑（上限 {max_concurrent}）——不派這一棒。', '  在跑的是：')
            for run in other_runs:
                if run.ticket:
                    _err(f'    {run.ticket} / {run.stage}（pid {run.holder_pid}）')
            _err(
                '  等一棒結束再跑，或 CLAUDE_PUSH_MAX_CONCURRENT=<N> 覆寫（0 = 不限）。',
                '  退出碼 3。2 是「同一票同一階段已經有人在跑」，兩件事不一樣。',
            )
            return 3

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
                    other_t, a, b = hit
                    if args.override_touches:
                        _err(f'[push] --override-touches：與在飛的 {other_t} 有 Touches 重疊（{a} ~ {b}），仍強制派工：{args.ticket} / {args.stage}')
                    else:
                        _err(
                            f'[push] Touches 重疊：{args.ticket} 的 {a} 與在飛的 {other_t} 的 {b} 撞到——不派這一棒：{args.ticket} / {args.stage}',
                            '  等那一棒結束，或改票的 Touches:；要硬派：加 --override-touches。',
                            '  退出碼 6。5 是缺前提查證、4 是撞牆停損、3 是併發上限、2 是同一票同一階段已經有人在跑，五件事不一樣。',
                        )
                        return 6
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

    if reached:
        import rule_hit
        if args.override_hits:
            _err(f'[push] --override-hits：Hits: {hits}（上限 {max_hits}）已達停損，仍強制派工：{args.ticket} / {args.stage}')
            rule_hit.record('push_one.sh', 'leg-hit-cap:overridden')
        else:
            _err(
                f'[push] 停損：這張票這個階段已經連續撞牆 {hits} 次（上限 {max_hits}）——不派這一棒：{args.ticket} / {args.stage}',
                '  要放行：先確認範圍已經改變，把票的 header 改成 Hits: 0 再派（同 issues/168 的 _REARM_NOTE）；',
                '  或明說要硬派：加 --override-hits。',
                '  退出碼 4。3 是併發上限、2 是同一票同一階段已經有人在跑，三件事不一樣。',
            )
            rule_hit.record('push_one.sh', 'leg-hit-cap')
            return 4
    return 0


def _compute_pytest_par(protocol_config) -> tuple[bool, str]:
    try:
        doc = protocol_config._document()
    except protocol_config.ConfigError:
        return False, ''
    raw = doc.get('push_pytest_addopts')
    if isinstance(raw, str):
        return True, raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return True, str(raw)
    cores_env = os.environ.get('PROTOCOL_CPU_COUNT', '')
    cores = _parse_int(cores_env, 1) if cores_env else (os.cpu_count() or 1)
    return True, f'-n {max(1, cores // 3)}'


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
    last_line = raw.rstrip(b'\n').rsplit(b'\n', 1)[-1] if raw else b''
    if rc == 5 and not last_line.startswith(b'RESULT '):
        _emit_stdout(raw)
        return True, {}
    payload: dict = {}
    if last_line.startswith(b'RESULT '):
        body, result_bytes = (b'', raw) if raw.startswith(b'RESULT ') else (raw[:(idx := raw.rfind(b'\nRESULT ')) + 1], raw[idx + 1:])
        try:
            loaded = json.loads(result_bytes[len(b'RESULT '):].decode('utf-8'))
            if isinstance(loaded, dict):
                payload = loaded
            if payload.get('stdout_padded_newline') and body.endswith(b'\n'):
                body = body[:-1]
        except Exception:
            payload = {}
        _emit_stdout(body)
    else:
        _emit_stdout(raw)
    return False, payload


def _record_finished(args: argparse.Namespace, payload: dict, committed_status: str) -> None:
    state_dir = Path(args.state_dir)
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    usage = payload.get('usage') if isinstance(payload.get('usage'), dict) else {}
    cost_usd = payload.get('cost_usd')
    cost_value = '?' if cost_usd is None else cost_usd
    cost_source = usage.get('cost_source') or ('cli' if args.agent == 'claude' else 'estimate')
    model = usage.get('model') or args.runner_model or 'cli-default'
    model_actual = usage.get('model_actual', '')
    fields = '\t'.join((
        f'model={model}', f"num_turns={usage.get('num_turns', '?')}",
        f'total_cost_usd={cost_value}', f"input_tokens={usage.get('input_tokens', '?')}",
        f"cached_input_tokens={usage.get('cached_input_tokens', '?')}",
        f"cache_write_input_tokens={usage.get('cache_write_input_tokens', '?')}",
        f"output_tokens={usage.get('output_tokens', '?')}",
        f"reasoning_output_tokens={usage.get('reasoning_output_tokens', '?')}",
        f"reason={usage.get('reason', 'unknown')}", f'model_actual={model_actual}',
        f"model_usage={usage.get('model_usage', '')}", f"resets_at={usage.get('resets_at', '')}",
    ))
    ctx_keys = ('prefix_first_turn', 'ctx_last_turn', 'cache_read_per_turn', 'tool_result_tokens_est', 'prefix_x_turns')
    ctx_fields = '\t'.join(f'{k}={usage.get(k, "?")}' for k in ctx_keys)
    ctx_reason = usage.get('ctx_reason')
    if ctx_reason is None:
        ctx_reason = 'agent 不是 claude' if args.agent != 'claude' else 'payload 沒有 session_id'
    if ctx_reason:
        _err(f'[push] 這一棒沒有 context profile：{ctx_reason}')
    if args.agent == 'claude' and model_actual:
        eff = args.effective_model
        if not (eff.startswith('claude-') and str(model_actual).startswith(eff)):
            _err(f'[push] 要求 model={eff}，實際跑的是 {model_actual}')

    terminal_field = f'terminal_reason={args.terminal_reason}' if args.terminal_reason else ''
    verdict_map = {'needs-close': 'verdict=pass', 'ready-for-agent': 'verdict=bounce', 'needs-triage': 'verdict=escalate'}
    verdict_field = verdict_map.get(committed_status, 'verdict=unknown') if args.stage == 'review' else ''

    run_key = args.run_id.replace('/', '-').replace('.', '-')
    waitfile = state_dir / f'{run_key}.verifywait'
    verify_wait = 0
    if waitfile.is_file():
        try:
            verify_wait = int(sum(float(l.split()[0]) for l in _read_text(waitfile).splitlines() if l.split()))
        except ValueError:
            verify_wait = 0

    stamp = datetime.now().astimezone().isoformat(timespec='seconds')
    line = (
        f'{stamp}\t{args.ticket}\t{args.stage}\tfinished\trun={args.run_id}\t'
        f'exit={args.rc}\twall={args.wall}\tverify_wait={verify_wait}\tagent={args.agent}\t'
        f'{terminal_field}\t{fields}\t{verdict_field}\t{ctx_fields}\tcost_source={cost_source}\n'
    )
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
    if rc in RESERVED_EXITS:
        _err(f'[push] agent 子行程 exit {rc} 與 push_one 保留碼撞號，改以 exit {AGENT_FAILED_EXIT} 回報')
        rc = AGENT_FAILED_EXIT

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

    if next_owner == 'push' and next_stage == args.stage:
        try:
            proc = subprocess.run(['git', '-C', str(repo), 'rev-list', '--count', f'master..{args.branch}'], capture_output=True, text=True, check=False, timeout=10)
            raw_cnt = proc.stdout.strip() if proc.returncode == 0 else ''
            unmerged = int(raw_cnt) if raw_cnt.isdigit() else 0
        except (OSError, subprocess.SubprocessError):
            unmerged = 0
        if unmerged > 0:
            _err(f'[push] 這一棒的改動沒有併回 master（{args.branch} 領先 {unmerged} 個 commit）——不從頭再跑，交給派工器帶著這個 branch 接續。')
            return _finish(SHOULD_RUN_DRIVER='1')

    if next_owner != 'push':
        if next_owner:
            _err(f'[push] 鏈到此為止：下一棒是 {next_owner}（不是 push），不接。')
        return _finish(SHOULD_RUN_DRIVER='1')

    if next_stage == 'implement':
        if bounces >= 2:
            _err(f'[push] 鏈到此為止：這個階段已經退回 {bounces} 次（上限 1）——這代表票問錯了問題，不接下一棒，需要裁決。')
            return _finish(SHOULD_RUN_DRIVER='1')
    elif next_stage != 'review':
        _err(f'[push] 鏈到此為止：Stage 現在是 {next_stage or "（讀不到）"}，沒有對應的下一棒。')
        return _finish(SHOULD_RUN_DRIVER='1')

    if args.chain_leg >= args.max_chain_legs:
        _err(
            f'[push] 鏈的上限到了（{args.chain_leg} 棒，MAX_CHAIN_LEGS={args.max_chain_legs}）——停在這裡，不接下一棒。',
            f'  票現在是 Owner: {next_owner} / Stage: {next_stage}，要接就手動跑：',
            f'  {args.self_script} {args.ticket} {next_stage}',
        )
        return _finish(SHOULD_RUN_DRIVER='1', RELEASE_LOCK_FOR_DRIVER='0')

    if ticket_header.field(committed_text, 'After'):
        import push_driver
        waiting = push_driver._waiting_on_after(args.ticket, push_driver._parse_header(committed_text))
        if waiting:
            _err(f'push_driver: {args.ticket} 等 {Path(waiting).name.split("-", 1)[0]} 落地')
            return _finish()

    _err(f'[push] 交棒：{next_stage} → 第 {args.chain_leg + 1} 棒')
    next_ticket_agent = ticket_header.field(_read_text(repo / args.ticket), 'Agent') or ''
    next_agent_source = 'auto'
    if next_ticket_agent:
        next_agent, next_agent_source = next_ticket_agent, 'header'
    elif next_stage == 'review':
        import agent_pick
        try:
            picked, _ = agent_pick.choose(stage='review', exclude=(args.agent,))
            next_agent = picked or ''
        except Exception:
            next_agent = ''
        if not next_agent:
            _err('[push] review 沒有可用的 agent，停止交棒、保留票等待。')
            return _finish()
    else:
        next_agent = args.agent

    if next_stage == 'implement':
        try:
            import push_driver
            failing = push_driver.fast_fail_agent(args.ticket, push_driver.read_push_records(Path(args.state_dir))) or ''
        except Exception:
            failing = ''
        if failing and failing == next_agent:
            _err(f'[push] 鏈到此為止：{failing} 在這張票連續速敗（0 token），不再沿用，交給派工器重選。')
            return _finish(SHOULD_RUN_DRIVER='1')

    return _finish(SHOULD_CHAIN='1', NEXT_AGENT=next_agent, NEXT_AGENT_SOURCE=next_agent_source)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    pre = sub.add_parser('preflight')
    for name in ('--repo', '--ticket', '--stage', '--agent'):
        pre.add_argument(name, required=True)
    for name in ('--agent-given', '--override-agent', '--dry-run', '--override-hits', '--override-touches', '--premise-unchecked-given'):
        pre.add_argument(name, type=int, default=0)
    pre.add_argument('--chain-leg', type=int, default=1)
    for name in ('--model', '--effort', '--state-dir'):
        pre.add_argument(name, default='')

    post = sub.add_parser('postflight')
    for name in ('--repo', '--ticket', '--stage', '--agent', '--run-id', '--state-dir', '--runner-out', '--branch', '--self-script', '--out-env'):
        post.add_argument(name, required=True)
    for name in ('--rc', '--wall', '--chain-leg', '--max-chain-legs', '--parent-pid'):
        post.add_argument(name, type=int, required=True)
    for name in ('--terminal-reason', '--runner-model', '--effective-model'):
        post.add_argument(name, default='')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return cmd_preflight(args) if args.cmd == 'preflight' else cmd_postflight(args)


if __name__ == '__main__':
    raise SystemExit(main())
