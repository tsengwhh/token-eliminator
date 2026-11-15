#!/usr/bin/env bash
#: role: lib
# Dev-side pytest parallelism, one knob (`session-workflow/issues/514`): legs
# (`push_one.sh`) and `integrate.sh`'s related run share this machine with the
# lowest-priority trunk verifier, so the default scales with the core count
# instead of a fixed `-n 4`.

# pytest_par <python> <core_root>: print the effective pytest args.
#   `push_pytest_addopts` set (even "")  -> printed as-is ("" prints nothing)
#   unset                                -> `-n max(1, cores // 3)`
# `PROTOCOL_CPU_COUNT` replaces the detected core count. Non-zero if the
# config cannot be read. `get` prints a newline for "" and nothing for an
# unset key, so the trailing `x` is what tells them apart.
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
