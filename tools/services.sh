#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/services.sh [--all] start|stop|status [<service>...]
#: role: cli
set -euo pipefail
exec python3 -S "$PROTOCOL_CORE_ROOT/tools/lib/services_ops.py" "$PROTOCOL_REPO_ROOT" "$@"
