#!/usr/bin/env bash
#: role: lib

pytest_par() {
    local py="$1" core="$2" raw cores
    if [ -f "$core/tools/lib/protocol_config.py" ]; then
        raw="$("$py" "$core/tools/lib/protocol_config.py" get push_pytest_addopts; printf x)" || return 1
        raw="${raw%x}"
        if [ -n "$raw" ]; then
            printf '%s\n' "${raw%$'\n'}"
            return 0
        fi
    fi
    cores="${PROTOCOL_CPU_COUNT:-$("$py" -c 'import os; print(os.cpu_count() or 1)')}" || return 1
    printf -- '-n %s\n' "$(( cores / 3 > 1 ? cores / 3 : 1 ))"
}
