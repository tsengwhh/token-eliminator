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
        if req.tools:
            cmd.extend(['--tools', req.tools])
        cmd.extend(['--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}'])
        if req.budget_usd is not None and str(req.budget_usd) != '':
            cmd.extend(['--max-budget-usd', str(req.budget_usd)])
        return cmd

    def prepare(self, cwd: Path | str) -> None:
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
        cmd.append(f'-p={req.prompt}')
        return cmd

    def prepare(self, cwd: Path | str) -> None:
        work_dir = Path(cwd)
        hook_dir = work_dir / '.agents'
        hook_file = hook_dir / 'hooks.json'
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
            raise HooksError('[decider-turn] agy 閘門：無法寫入 hooks 或 exclude，這一 turn 沒有閘門') from exc

    def verify(self, probe: Path | None, exit_code: int) -> int:
        if probe is not None and not Path(probe).exists():
            print('agy 的 Stop hook 沒有觸發，這一 turn 沒有閘門', file=sys.stderr)
            if exit_code == 0:
                return 5
        return exit_code

    def parse_usage(self, output_path: Path | str) -> dict[str, Any]:
        payload = json.loads(Path(output_path).read_text(encoding='utf-8'))
        usage = payload['usage']
        cached = usage.get(
            'cache_read_input_tokens',
            usage.get('cached_input_tokens', usage.get('cache_read_tokens', 0)),
        )
        fields = _default_usage()
        fields.update(
            input_tokens=max(0, usage['input_tokens'] - cached),
            cached_input_tokens=cached,
            cache_write_input_tokens=0,
            output_tokens=usage['output_tokens'],
        )
        from token_prices import estimate_usd

        model_actual = payload.get('model') or os.environ.get('DECIDER_AGY_MODEL', 'gemini-4-neon-medium')
        fields['model_actual'] = model_actual
        fields['total_cost_usd'] = estimate_usd(
            model_actual,
            input_tokens=fields['input_tokens'],
            cached_input_tokens=cached,
            cache_write_input_tokens=0,
            output_tokens=fields['output_tokens'],
            input_includes_cached=False,
        )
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
        cmd.append(req.prompt)
        return cmd

    def prepare(self, cwd: Path | str) -> None:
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
        if res.returncode != 0:
            raise HooksError('')
        if work_dir != repo:
            codex_dir = work_dir / '.codex'
            try:
                if not codex_dir.is_dir():
                    codex_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HooksError(f'[decider-turn] codex 閘門：無法建立 {codex_dir}，這一 turn 沒有閘門') from exc

    def verify(self, probe: Path | None, exit_code: int) -> int:
        if probe is not None and not Path(probe).exists():
            print('codex 的 Stop hook 沒有觸發，這一 turn 沒有閘門（issues/274）', file=sys.stderr)
            if exit_code == 0:
                return 5
        return exit_code

    def parse_usage(self, output_path: Path | str) -> dict[str, Any]:
        usage = None
        path = Path(output_path)
        with path.open(encoding='utf-8', errors='replace') as handle:
            for line in handle:
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue
                if (
                    isinstance(doc, dict)
                    and doc.get('type') == 'turn.completed'
                    and isinstance(doc.get('usage'), dict)
                ):
                    usage = doc['usage']
        if usage is None:
            raise ValueError('找不到帶 usage 的 turn.completed')
        fields = _default_usage()
        for name in TOKEN_FIELDS:
            fields[name] = usage.get(name, '?')
        import codex_session
        from token_prices import estimate_usd

        thread = codex_session.thread_id(path)
        model = (codex_session.rollout_model(thread) if thread else None) or codex_session.configured_model()
        fields['model_actual'] = model or ''
        fields['total_cost_usd'] = estimate_usd(
            model,
            input_tokens=fields['input_tokens'],
            cached_input_tokens=fields['cached_input_tokens'],
            cache_write_input_tokens=fields['cache_write_input_tokens'],
            output_tokens=fields['output_tokens'],
            input_includes_cached=True,
        )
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
    adapter.prepare(req.cwd)

    probe: Path | None = None
    owns_probe = False
    if adapter.needs_probe:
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

    fd, out_name = tempfile.mkstemp(prefix='agent-runner-out-')
    output_path = Path(out_name)
    try:
        cmd = adapter.argv(req)
        if req.wall_seconds is not None and str(req.wall_seconds) != '':
            cmd = ['timeout', str(req.wall_seconds), *cmd]
        with os.fdopen(fd, 'wb') as out_handle:
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(req.cwd),
                    env=child_env,
                    stdin=subprocess.DEVNULL,
                    stdout=out_handle,
                )
                raw_rc = proc.returncode
            except OSError as launch_error:
                print(f'[agent-runner] 無法啟動子行程：{launch_error}', file=sys.stderr)
                raw_rc = 127 if isinstance(launch_error, FileNotFoundError) else 126
        exit_code = adapter.verify(probe, raw_rc)
    finally:
        if owns_probe and probe is not None:
            probe.unlink(missing_ok=True)

    usage: dict[str, Any] | None = None
    cost_usd: float | None = None
    try:
        if req.agent == 'claude':
            if not req.session_id:
                raise ValueError('找不到 transcript（session_id=）')
            home = Path(child_env.get('HOME') or Path.home())
            transcript = next((home / '.claude/projects').glob(f'*/{req.session_id}.jsonl'), None)
            if transcript is None:
                raise ValueError(f'找不到 transcript（session_id={req.session_id}）')
            usage = adapter.parse_usage(transcript)
        else:
            usage = adapter.parse_usage(output_path)
        raw_cost = usage.get('total_cost_usd') if usage else None
        cost_usd = raw_cost if isinstance(raw_cost, (int, float)) else None
    except Exception as exc:
        if child_env.get('DECIDER_TURN') == '1' or req.agent != 'claude':
            reason = ' '.join(str(exc).splitlines())
            print(f'[decider-turn] 無法量測用量：{reason}', file=sys.stderr)

    return RunResult(
        exit_code=exit_code,
        output_path=output_path,
        usage=usage,
        cost_usd=cost_usd,
        session_id=req.session_id,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='agent_runner.py')
    sub = parser.add_subparsers(dest='command', required=True)
    run_cmd = sub.add_parser('run')
    run_cmd.add_argument('--agent', required=True)
    run_cmd.add_argument('--cwd', required=True)
    run_cmd.add_argument('--prompt-file', required=True)
    run_cmd.add_argument('--model')
    run_cmd.add_argument('--effort')
    run_cmd.add_argument('--wall')
    run_cmd.add_argument('--budget')
    run_cmd.add_argument('--tools')
    run_cmd.add_argument('--session-id')
    run_cmd.add_argument('--resume', action='store_true')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command != 'run':
        return 2
    prompt = Path(args.prompt_file).read_text(encoding='utf-8')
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
    )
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
        if result.output_path is not None:
            result.output_path.unlink(missing_ok=True)
    return result.exit_code


if __name__ == '__main__':
    raise SystemExit(main())
