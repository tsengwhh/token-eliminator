#!/usr/bin/env python3
#: role: internal
"""Best-effort preflight of explicit Codex dispatch options."""

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import math
import os
from pathlib import Path
import subprocess
import sys
import tomllib

from codex_quota import app_server_request


def configured_model():
    try:
        with (Path.home() / '.codex/config.toml').open('rb') as stream:
            model = tomllib.load(stream).get('model')
        return model if isinstance(model, str) else None
    except (OSError, ValueError):
        return None


def preflight(model, effort):
    try:
        timeout = float(os.environ.get('CODEX_QUOTA_TIMEOUT', '20'))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('timeout 必須是正有限秒數')
        pages = app_server_request('model/list', timeout, {'includeHidden': True}, paginate=True)
        models = [item for page in pages for item in page['data']]
        by_id = {item['id']: item for item in models}
        target = model or configured_model() or next(
            (item['id'] for item in models if item.get('isDefault')), None)
        supported = ([item['reasoningEffort'] for item in
                      by_id[target]['supportedReasoningEfforts']]
                     if target in by_id else None)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(f'[push] 警告：codex catalog 讀不到（{type(exc).__name__}），照常派工', file=sys.stderr)
        return 0
    if model and model not in by_id:
        print(f'不認得的 --model 值：{model}（catalog：{"／".join(by_id)}）', file=sys.stderr)
        return 1
    if effort and supported is not None and effort not in supported:
        print(f'--model {target} 不支援 --effort {effort}（支援：{"／".join(supported)}）', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(preflight(*sys.argv[1:]))
