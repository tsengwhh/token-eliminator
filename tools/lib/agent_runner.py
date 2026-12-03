#!/usr/bin/env python3
#: role: lib
"""Unified agent runner for claude, codex, and agy turns."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == 'tools')
for _tool_slot in (_tools_dir, _tools_dir / 'lib', _tools_dir / 'internal'):
    if str(_tool_slot) not in sys.path:
        sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import argparse
import json
import os
import re
import signal
import subprocess
import tempfile
from typing import Any, NamedTuple


TOKEN_FIELDS = (
    'input_tokens',
    'cached_input_tokens',
    'cache_write_input_tokens',
    'output_tokens',
)
CONTEXT_FIELDS = (
    'prefix_first_turn',
    'ctx_last_turn',
    'cache_read_per_turn',
    'tool_result_tokens_est',
    'prefix_x_turns',
)
USAGE_FIELDS = (*TOKEN_FIELDS, *CONTEXT_FIELDS)


class HooksError(RuntimeError):
    """Raised when preparing agent guard hooks fails."""


class RunRequest(NamedTuple):
    agent: str
    prompt: str
    cwd: Path | str
    env: dict[str, str] | None = None
    model: str | None = None
    effort: str | None = None
    wall_seconds: int | float | str | None = None
    budget_usd: float | str | None = None
    tools: str | None = None
    session_id: str | None = None
    resume: bool = False
    permission_mode: str | None = None
    settings: str | None = None
    output_format: str | None = None
    output_file: Path | str | None = None
    probe: bool = True
    soft_hooks_write: bool = False


class RunResult(NamedTuple):
    exit_code: int
    output_path: Path | None
    usage: dict[str, Any] | None
    cost_usd: float | None
    session_id: str | None


def _env_get(req: RunRequest, key: str, default: str) -> str:
    env = req.env if req.env is not None else os.environ
    value = env.get(key)
    return value if value else default


def _default_usage() -> dict[str, Any]:
    fields: dict[str, Any] = dict.fromkeys(USAGE_FIELDS, '?')
    fields['total_cost_usd'] = None
    fields['cost_source'] = 'estimate'
    fields['model_actual'] = ''
    return fields


def _read_last_json_payload(path: Path) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    try:
        with path.open(encoding='utf-8', errors='replace') as handle:
            documents = [json.loads(line) for line in handle if line.strip()]
        if documents and isinstance(documents[-1], dict):
            payload = documents[-1]
        usage = next(
            (item.get('usage') for item in reversed(documents)
             if isinstance(item, dict) and isinstance(item.get('usage'), dict)),
            None,
        )
        if usage is not None:
            payload = dict(payload)
            payload['usage'] = usage
    except Exception:
        try:
            with path.open(encoding='utf-8', errors='replace') as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                payload = loaded
        except Exception:
            payload = {}
    return payload if isinstance(payload, dict) else {}


def _classify_reason(agent: str, payload: dict[str, Any], usage: dict[str, Any], exit_code: int) -> tuple[str, str]:
    if exit_code == 124:
        return 'timeout', ''
    agy_error = agent == 'agy' and payload.get('status') == 'ERROR'
    failed = exit_code != 0 or payload.get('is_error') is True or agy_error
    error_value = payload.get('error')
    if isinstance(error_value, dict):
        error_value = error_value.get('message')
    error_text = ' '.join(str(value or '') for value in (payload.get('result'), error_value)).lower()
    subtype = payload.get('subtype', 'unknown')
    if agent == 'codex' and 'subtype' not in payload and payload.get('type') == 'turn.completed' and exit_code == 0:
        subtype = 'success'
    if agent == 'agy' and payload.get('status') == 'SUCCESS' and exit_code == 0:
        subtype = 'success'
    resets_at = ''
    if payload.get('api_error_status') == 429 or (
        failed and any(word in error_text for word in (
            'rate_limit', 'rate limit', 'spend limit', 'usage limit', 'out of credits', 'quota exceeded',
        ))
    ):
        reason = 'rate_limit'
        found = re.search(
            r'resets\s+(\d{1,2}(?::\d{2})?\s*[ap]m\s*\([^)]+\))',
            ' '.join(str(payload.get(key) or '') for key in ('result', 'error')),
            re.IGNORECASE,
        )
        resets_at = found.group(1) if found else ''
    elif subtype != 'error_max_budget_usd' and (
        (exit_code != 0 and usage.get('output_tokens') == 0)
        or payload.get('is_error') is True
        or agy_error
    ):
        reason = 'api_error'
    elif subtype == 'error_max_budget_usd':
        reason = 'budget_exhausted'
    else:
        reason = str(subtype)
    return reason, resets_at


def _extract_reasoning_tokens(usage: dict[str, Any]) -> Any:
    output_details = usage.get('output_tokens_details')
    if not isinstance(output_details, dict):
        output_details = {}
    return output_details.get(
        'thinking_tokens',
        usage.get('reasoning_output_tokens', usage.get('thinking_tokens', '?')),
    )


class ClaudeAdapter:
    needs_probe = False

    def argv(self, req: RunRequest) -> list[str]:
        cmd = [_env_get(req, 'CLAUDE_BIN', 'claude'), '-p', req.prompt]
        if req.session_id:
            cmd.extend(['--resume' if req.resume else '--session-id', req.session_id])
        if req.model:
            cmd.extend(['--model', req.model])
        if req.effort:
            cmd.extend(['--effort', req.effort])
        if req.permission_mode:
            cmd.extend(['--permission-mode', req.permission_mode])
        if req.settings:
            cmd.extend(['--settings', req.settings])
        if req.output_format:
            cmd.extend(['--output-format', req.output_format])
        if req.tools:
            cmd.extend(['--tools', req.tools])
        cmd.extend(['--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}'])
        if req.budget_usd is not None and str(req.budget_usd) != '':
            cmd.extend(['--max-budget-usd', str(req.budget_usd)])
        return cmd

    def describe_gate(self, cwd: Path | str) -> str | None:
        return None

    def prepare(self, cwd: Path | str, *, soft_write: bool = False) -> None:
        return None

    def verify(self, probe: Path | None, exit_code: int) -> int:
        return exit_code

    def parse_usage(self, output_path: Path | str) -> dict[str, Any]:
        transcript = Path(output_path)
        summary = subprocess.run(
            [sys.executable, str(_tools_dir / 'context_profile.py'), '--summary', str(transcript)],
            capture_output=True,
            text=True,
        )
        if summary.returncode or not summary.stdout.strip():
            raise ValueError('context_profile.py --summary 失敗或沒有輸出')
        context_fields = dict(field.split('=', 1) for field in summary.stdout.strip().split('\t'))
        from record_decider import sum_usage
        from token_prices import estimate_usd

        usage = sum_usage(transcript)
        fields = _default_usage()
        fields.update({
            'input_tokens': usage['input_tokens'],
            'cached_input_tokens': usage['cache_read_input_tokens'],
            'cache_write_input_tokens': usage['cache_creation_input_tokens'],
            'output_tokens': usage['output_tokens'],
        })
        fields.update(context_fields)
        fields['model_actual'] = usage['model'] or ''
        fields['total_cost_usd'] = estimate_usd(
            usage['model'],
            input_tokens=usage['input_tokens'],
            cached_input_tokens=usage['cache_read_input_tokens'],
            cache_write_input_tokens=usage['cache_write_5m'],
            cache_write_1h_input_tokens=usage['cache_write_1h'],
            output_tokens=usage['output_tokens'],
            input_includes_cached=False,
        )
        return fields

    def parse_json_output(
        self,
        output_path: Path | str,
        *,
        home: Path | None = None,
        model_hint: str = '',
        exit_code: int = 0,
    ) -> tuple[dict[str, Any], str | None]:
        payload = _read_last_json_payload(Path(output_path))
        usage = payload.get('usage')
        if not isinstance(usage, dict):
            usage = {}
        fields = _default_usage()
        fields['cost_source'] = 'cli'
        fields['model'] = payload.get('model') or model_hint or 'cli-default'
        fields['num_turns'] = payload.get('num_turns', '?')
        fields['input_tokens'] = usage.get('input_tokens', '?')
        fields['cached_input_tokens'] = usage.get(
            'cache_read_input_tokens',
            usage.get('cached_input_tokens', usage.get('cache_read_tokens', '?')),
        )
        fields['cache_write_input_tokens'] = usage.get(
            'cache_creation_input_tokens',
            usage.get('cache_write_input_tokens', '?'),
        )
        fields['output_tokens'] = usage.get('output_tokens', '?')
        fields['reasoning_output_tokens'] = _extract_reasoning_tokens(usage)
        raw_cost = payload.get('total_cost_usd')
        if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool):
            fields['total_cost_usd'] = raw_cost
        else:
            fields['total_cost_usd'] = None

        model_usage = payload.get('modelUsage')
        model_actual = ''
        model_usage_field = ''
        if isinstance(model_usage, dict):
            model_actual = ','.join(str(key) for key in model_usage)

            def _cost(entry: Any) -> float | None:
                value = entry.get('costUSD') if isinstance(entry, dict) else None
                return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

            ranked = sorted(
                ((str(key), _cost(value)) for key, value in model_usage.items()),
                key=lambda pair: -(pair[1] if pair[1] is not None else -1.0),
            )
            model_usage_field = ','.join(
                f"{key}:{'?' if cost is None else cost}" for key, cost in ranked
            )
        fields['model_actual'] = model_actual
        fields['model_usage'] = model_usage_field

        reason, resets_at = _classify_reason('claude', payload, usage, exit_code)
        fields['reason'] = reason
        fields['resets_at'] = resets_at

        payload_sid = str(payload.get('session_id') or '') or None
        ctx_reason = ''
        if not payload_sid:
            ctx_reason = 'payload 沒有 session_id'
        else:
            projects_dir = (home or Path.home()) / '.claude/projects'
            transcript = next(projects_dir.glob(f'*/{payload_sid}.jsonl'), None)
            if transcript is None:
                ctx_reason = f'找不到 transcript（session_id={payload_sid}）'
            else:
                summary = subprocess.run(
                    [sys.executable, str(_tools_dir / 'context_profile.py'), '--summary', str(transcript)],
                    capture_output=True,
                    text=True,
                )
                if summary.returncode or not summary.stdout.strip():
                    ctx_reason = 'context_profile.py --summary 沒有輸出'
                else:
                    context_fields = dict(field.split('=', 1) for field in summary.stdout.strip().split('\t'))
                    fields.update(context_fields)
        fields['ctx_reason'] = ctx_reason
        return fields, payload_sid


class AgyAdapter:
    needs_probe = True

    def argv(self, req: RunRequest) -> list[str]:
        cmd = [
            _env_get(req, 'AGY_BIN', 'agy'),
            '--dangerously-skip-permissions',
            '--output-format', 'json',
        ]
        if req.model:
            cmd.extend(['--model', req.model])
        if req.effort:
            cmd.extend(['--effort', req.effort])
        cmd.append(f'-p={req.prompt}')
        return cmd

    def describe_gate(self, cwd: Path | str) -> str:
        return f'閘門：{cwd}/.agents/hooks.json（真跑時現生，dry-run 不寫檔）——PreToolUse/Stop → agy_hook_adapter.py'

    def prepare(self, cwd: Path | str, *, soft_write: bool = False) -> None:
        work_dir = Path(cwd)
        hook_dir = work_dir / '.agents'
        hook_file = hook_dir / 'hooks.json'
        prefix = '[push]' if os.environ.get('CLAUDE_PUSH_TICKET') else '[decider-turn]'
        adapter_cmd = f'python3 {_tools_dir / "hooks" / "agy_hook_adapter.py"}'
        hooks_payload = {
            'protocol-guards': {
                'PreToolUse': [{
                    'matcher': 'run_command',
                    'hooks': [{'type': 'command', 'command': f'{adapter_cmd} pre', 'timeout': 15}],
                }],
                'Stop': [{
                    'hooks': [{'type': 'command', 'command': f'{adapter_cmd} stop', 'timeout': 15}],
                }],
            },
        }
        try:
            hook_dir.mkdir(parents=True, exist_ok=True)
            hook_file.write_text(json.dumps(hooks_payload, separators=(',', ':')) + '\n', encoding='utf-8')
            git_res = subprocess.run(
                ['git', '-C', str(work_dir), 'rev-parse', '--path-format=absolute', '--git-path', 'info/exclude'],
                capture_output=True,
                text=True,
                check=True,
            )
            exclude_str = git_res.stdout.strip()
            if not exclude_str:
                raise OSError('empty exclude path')
            exclude = Path(exclude_str)
            exclude.parent.mkdir(parents=True, exist_ok=True)
            existing = exclude.read_text(encoding='utf-8').splitlines() if exclude.exists() else []
            if '.agents/' not in existing:
                with exclude.open('a', encoding='utf-8') as handle:
                    handle.write('.agents/\n')
        except (OSError, subprocess.CalledProcessError) as exc:
            if soft_write:
                print(f'{prefix} agy 閘門：無法寫入 hooks 或 exclude，這一 turn 沒有閘門', file=sys.stderr)
                return
            raise HooksError(f'{prefix} agy 閘門：無法寫入 hooks 或 exclude，這一 turn 沒有閘門') from exc

    def verify(self, probe: Path | None, exit_code: int) -> int:
        if probe is not None and not Path(probe).exists():
            print('agy 的 Stop hook 沒有觸發，這一 turn 沒有閘門', file=sys.stderr)
            if exit_code == 0:
                return 5
        return exit_code

    def parse_usage(
        self,
        output_path: Path | str,
        *,
        model_hint: str | None = None,
        subtract_cached: bool = True,
        exit_code: int = 0,
    ) -> dict[str, Any]:
        payload = json.loads(Path(output_path).read_text(encoding='utf-8'))
        usage = payload['usage']
        if not isinstance(usage, dict):
            usage = {}
        cached_raw = usage.get(
            'cache_read_input_tokens',
            usage.get('cached_input_tokens', usage.get('cache_read_tokens', 0 if subtract_cached else '?')),
        )
        raw_in = usage.get('input_tokens')
        raw_out = usage.get('output_tokens')
        if subtract_cached:
            input_tokens: Any = max(0, usage['input_tokens'] - cached_raw)
            output_tokens: Any = usage['output_tokens']
            cache_write: Any = 0
        else:
            input_tokens = raw_in if raw_in is not None else '?'
            output_tokens = raw_out if raw_out is not None else '?'
            cache_write = usage.get('cache_creation_input_tokens', usage.get('cache_write_input_tokens', '?'))
        fields = _default_usage()
        fields.update(
            input_tokens=input_tokens,
            cached_input_tokens=cached_raw,
            cache_write_input_tokens=cache_write,
            output_tokens=output_tokens,
            reasoning_output_tokens=_extract_reasoning_tokens(usage),
            num_turns=payload.get('num_turns', '?'),
        )
        from token_prices import estimate_usd

        model_actual = payload.get('model') or model_hint or os.environ.get('DECIDER_AGY_MODEL', 'gemini-4-neon-medium')
        fields['model'] = payload.get('model') or model_hint or 'cli-default'
        fields['model_actual'] = model_actual
        fields['model_usage'] = ''
        fields['total_cost_usd'] = estimate_usd(
            model_actual,
            input_tokens=fields['input_tokens'],
            cached_input_tokens=cached_raw,
            cache_write_input_tokens=0,
            output_tokens=fields['output_tokens'],
            input_includes_cached=False,
        )
        reason, resets_at = _classify_reason('agy', payload, usage, exit_code)
        fields['reason'] = reason
        fields['resets_at'] = resets_at
        fields['ctx_reason'] = 'agent 不是 claude'
        return fields


class CodexAdapter:
    needs_probe = True

    def argv(self, req: RunRequest) -> list[str]:
        cmd = [
            _env_get(req, 'CODEX_BIN', 'codex'),
            'exec', '--json', '-C', str(req.cwd),
            '--dangerously-bypass-approvals-and-sandbox',
            '--dangerously-bypass-hook-trust', '--disable', 'plugins',
        ]
        if req.model:
            cmd.extend(['-m', req.model])
        if req.effort:
            cmd.extend(['-c', f'model_reasoning_effort={req.effort}'])
        cmd.append(req.prompt)
        return cmd

    def describe_gate(self, cwd: Path | str) -> str:
        return (
            f'閘門：{cwd}/.codex/hooks.json（真跑時現生，dry-run 不寫檔）'
            '——PreToolUse: kill_guard.sh, pipeline_guard.sh, push_suite_guard.sh；'
            'Stop: codex_stop_dispatch.sh → push_stop_gate.sh'
        )

    def prepare(self, cwd: Path | str, *, soft_write: bool = False) -> None:
        work_dir = Path(cwd).resolve()
        git_res = subprocess.run(
            ['git', '-C', str(work_dir), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
            capture_output=True,
            text=True,
        )
        if git_res.returncode == 0 and git_res.stdout.strip():
            repo = Path(git_res.stdout.strip()).parent.resolve()
        else:
            repo = work_dir
        hooks_script = _tools_dir / 'lib' / 'codex_hooks.sh'
        hook_env = dict(os.environ, REPO=str(repo))
        res = subprocess.run(
            ['bash', '-c', 'source "$1" && write_codex_hooks_json', '_', str(hooks_script)],
            env=hook_env,
        )
        if res.returncode == 2 or (res.returncode != 0 and not soft_write):
            raise HooksError('')
        if work_dir != repo:
            codex_dir = work_dir / '.codex'
            try:
                if not codex_dir.is_dir():
                    codex_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                if not soft_write:
                    raise HooksError(f'[decider-turn] codex 閘門：無法建立 {codex_dir}，這一 turn 沒有閘門') from exc

    def verify(self, probe: Path | None, exit_code: int) -> int:
        if probe is not None and not Path(probe).exists():
            print('codex 的 Stop hook 沒有觸發，這一 turn 沒有閘門（issues/274）', file=sys.stderr)
            if exit_code == 0:
                return 5
        return exit_code

    def parse_usage(
        self,
        output_path: Path | str,
        *,
        model_hint: str | None = None,
        fallback_configured_model: bool = True,
        exit_code: int = 0,
    ) -> dict[str, Any]:
        usage = None
        last_doc: dict[str, Any] = {}
        path = Path(output_path)
        with path.open(encoding='utf-8', errors='replace') as handle:
            for line in handle:
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue
                if isinstance(doc, dict):
                    last_doc = doc
                    if doc.get('type') == 'turn.completed' and isinstance(doc.get('usage'), dict):
                        usage = doc['usage']
        if usage is None:
            if fallback_configured_model:
                raise ValueError('找不到帶 usage 的 turn.completed')
            usage = last_doc.get('usage') if isinstance(last_doc.get('usage'), dict) else {}
        fields = _default_usage()
        for name in TOKEN_FIELDS:
            fields[name] = usage.get(name, '?')
        fields['reasoning_output_tokens'] = _extract_reasoning_tokens(usage)
        fields['num_turns'] = last_doc.get('num_turns', '?')
        fields['model'] = last_doc.get('model') or model_hint or 'cli-default'
        import codex_session
        from token_prices import estimate_usd

        thread = codex_session.thread_id(path)
        rollout = codex_session.rollout_model(thread) if thread else None
        model = rollout or (codex_session.configured_model() if fallback_configured_model else None)
        fields['model_actual'] = model or ''
        fields['model_usage'] = f'{rollout}:?' if rollout else ''
        fields['total_cost_usd'] = estimate_usd(
            model,
            input_tokens=fields['input_tokens'],
            cached_input_tokens=fields['cached_input_tokens'],
            cache_write_input_tokens=fields['cache_write_input_tokens'],
            output_tokens=fields['output_tokens'],
            input_includes_cached=True,
        )
        reason, resets_at = _classify_reason('codex', last_doc, usage, exit_code)
        fields['reason'] = reason
        fields['resets_at'] = resets_at
        fields['ctx_reason'] = 'agent 不是 claude'
        return fields


ADAPTERS: dict[str, type[ClaudeAdapter | AgyAdapter | CodexAdapter]] = {
    'claude': ClaudeAdapter,
    'agy': AgyAdapter,
    'codex': CodexAdapter,
}


def get_adapter(agent: str) -> ClaudeAdapter | AgyAdapter | CodexAdapter:
    adapter_cls = ADAPTERS.get(agent)
    if adapter_cls is None:
        raise ValueError(f'尚未支援的 agent：{agent}')
    return adapter_cls()


def run(req: RunRequest) -> RunResult:
    adapter = get_adapter(req.agent)
    child_env = dict(os.environ) if req.env is None else dict(req.env)
    is_push = bool(child_env.get('CLAUDE_PUSH_TICKET'))
    adapter.prepare(req.cwd, soft_write=req.soft_hooks_write)

    probe: Path | None = None
    owns_probe = False
    if adapter.needs_probe and req.probe:
        existing_probe = child_env.get('DECIDER_TURN_PROBE')
        if existing_probe:
            probe = Path(existing_probe)
        else:
            fd, probe_name = tempfile.mkstemp(prefix='agent-runner-probe-')
            os.close(fd)
            probe = Path(probe_name)
            probe.unlink(missing_ok=True)
            child_env['DECIDER_TURN_PROBE'] = str(probe)
            owns_probe = True

    if req.output_file is not None:
        output_path = Path(req.output_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        out_handle = output_path.open('wb')
    else:
        fd, out_name = tempfile.mkstemp(prefix='agent-runner-out-')
        output_path = Path(out_name)
        out_handle = os.fdopen(fd, 'wb')

    cmd = adapter.argv(req)
    claude_json_mode = (
        req.agent == 'claude'
        and '--output-format' in cmd
        and cmd.index('--output-format') + 1 < len(cmd)
        and cmd[cmd.index('--output-format') + 1] == 'json'
    )
    if req.wall_seconds is not None and str(req.wall_seconds) != '':
        timeout_prefix = (
            ['timeout', '--signal=TERM', '--kill-after=5', str(req.wall_seconds)]
            if is_push
            else ['timeout', str(req.wall_seconds)]
        )
        launch_cmd = [*timeout_prefix, *cmd]
    else:
        launch_cmd = cmd
    try:
        with out_handle:
            proc: subprocess.Popen[bytes] | None = None
            prev_sigterm = signal.getsignal(signal.SIGTERM)

            def _forward_sigterm(_signum: int, _frame: Any) -> None:
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass

            try:
                signal.signal(signal.SIGTERM, _forward_sigterm)
                proc = subprocess.Popen(
                    launch_cmd,
                    cwd=str(req.cwd),
                    env=child_env,
                    stdin=subprocess.DEVNULL,
                    stdout=out_handle,
                )
                raw_rc = proc.wait()
                if raw_rc < 0:
                    raw_rc = 128 - raw_rc
            except OSError as launch_error:
                print(f'[agent-runner] 無法啟動子行程：{launch_error}', file=sys.stderr)
                raw_rc = 127 if isinstance(launch_error, FileNotFoundError) else 126
            finally:
                signal.signal(signal.SIGTERM, prev_sigterm)
        exit_code = adapter.verify(probe, raw_rc)
    finally:
        if owns_probe and probe is not None:
            probe.unlink(missing_ok=True)

    usage: dict[str, Any] | None = None
    cost_usd: float | None = None
    result_session_id = req.session_id
    try:
        if req.agent == 'claude':
            home = Path(child_env.get('HOME') or Path.home())
            if claude_json_mode:
                usage, payload_sid = adapter.parse_json_output(
                    output_path,
                    home=home,
                    model_hint=req.model or '',
                    exit_code=exit_code,
                )
                if payload_sid is not None:
                    result_session_id = payload_sid
            else:
                if not req.session_id:
                    raise ValueError('找不到 transcript（session_id=）')
                transcript = next((home / '.claude/projects').glob(f'*/{req.session_id}.jsonl'), None)
                if transcript is None:
                    raise ValueError(f'找不到 transcript（session_id={req.session_id}）')
                usage = adapter.parse_usage(transcript)
        elif req.agent == 'agy':
            usage = adapter.parse_usage(
                output_path,
                model_hint=req.model,
                subtract_cached=not is_push,
                exit_code=exit_code,
            )
        else:
            usage = adapter.parse_usage(
                output_path,
                model_hint=req.model,
                fallback_configured_model=not is_push,
                exit_code=exit_code,
            )
        raw_cost = usage.get('total_cost_usd') if usage else None
        cost_usd = raw_cost if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool) else None
    except Exception as exc:
        reason = ' '.join(str(exc).splitlines())
        if child_env.get('DECIDER_TURN') == '1' or not is_push:
            print(f'[decider-turn] 無法量測用量：{reason}', file=sys.stderr)
        else:
            print(f'[push-runner] 無法量測用量（agent={req.agent}）：{reason}', file=sys.stderr)

    return RunResult(
        exit_code=exit_code,
        output_path=output_path,
        usage=usage,
        cost_usd=cost_usd,
        session_id=result_session_id,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='agent_runner.py')
    sub = parser.add_subparsers(dest='command', required=True)
    run_cmd = sub.add_parser('run')
    run_cmd.add_argument('--agent', required=True)
    run_cmd.add_argument('--cwd', required=True)
    run_cmd.add_argument('--prompt-file')
    run_cmd.add_argument('--model')
    run_cmd.add_argument('--effort')
    run_cmd.add_argument('--wall')
    run_cmd.add_argument('--budget')
    run_cmd.add_argument('--tools')
    run_cmd.add_argument('--session-id')
    run_cmd.add_argument('--resume', action='store_true')
    run_cmd.add_argument('--permission-mode')
    run_cmd.add_argument('--settings')
    run_cmd.add_argument('--output-format')
    run_cmd.add_argument('--output-file')
    run_cmd.add_argument('--no-probe', action='store_true')
    run_cmd.add_argument('--soft-hooks-write', action='store_true')
    run_cmd.add_argument('--dry-run', action='store_true')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command != 'run':
        return 2
    if args.dry_run:
        prompt = '<prompt>'
    elif args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding='utf-8')
    else:
        print('run 需要 --prompt-file', file=sys.stderr)
        return 2
    req = RunRequest(
        agent=args.agent,
        prompt=prompt,
        cwd=args.cwd,
        env=dict(os.environ),
        model=args.model,
        effort=args.effort,
        wall_seconds=args.wall,
        budget_usd=args.budget,
        tools=args.tools,
        session_id=args.session_id,
        resume=args.resume,
        permission_mode=args.permission_mode,
        settings=args.settings,
        output_format=args.output_format,
        output_file=args.output_file,
        probe=not args.no_probe,
        soft_hooks_write=args.soft_hooks_write,
    )
    if args.dry_run:
        try:
            adapter = get_adapter(req.agent)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        cmd_str = ' '.join(adapter.argv(req))
        print(f'指令：{cmd_str} < /dev/null')
        gate = adapter.describe_gate(req.cwd)
        if gate:
            print(gate)
        return 0
    try:
        result = run(req)
    except HooksError as exc:
        if str(exc):
            print(str(exc), file=sys.stderr)
        return 5
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    padded_newline = False
    try:
        data = result.output_path.read_bytes() if result.output_path and result.output_path.exists() else b''
        if data:
            sys.stdout.buffer.write(data)
            if not data.endswith(b'\n'):
                sys.stdout.buffer.write(b'\n')
                padded_newline = True
        payload = {
            'exit_code': result.exit_code,
            'output_path': str(result.output_path) if result.output_path is not None else None,
            'usage': result.usage,
            'cost_usd': result.cost_usd,
            'session_id': result.session_id,
            'stdout_padded_newline': padded_newline,
        }
        sys.stdout.buffer.write(f'RESULT {json.dumps(payload, ensure_ascii=False)}\n'.encode('utf-8'))
        sys.stdout.buffer.flush()
    finally:
        if result.output_path is not None and req.output_file is None:
            result.output_path.unlink(missing_ok=True)
    return result.exit_code


if __name__ == '__main__':
    raise SystemExit(main())
