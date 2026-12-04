#!/usr/bin/env bash
#: role: lib

AGENT_SOURCE="${PROTOCOL_PUSH_AGENT_SOURCE:-}"
[ -n "$AGENT_SOURCE" ] || { if [ "$AGENT_GIVEN" -eq 1 ]; then AGENT_SOURCE=manual; else AGENT_SOURCE=auto; fi; }
if [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" = 1 ] || [ "$CHAIN_LEG" -gt 1 ]; then
    [ "$AGENT_SOURCE" != manual ] || AGENT_SOURCE=auto
fi
AGENT_REASON='push_agent_weights / role policy'
[ "$AGENT_SOURCE" != header ] || AGENT_REASON='票頭 Agent:'
if [ "$AGENT_GIVEN" -eq 0 ] && [ -n "$TICKET_AGENT" ]; then
    AGENT="$TICKET_AGENT"; AGENT_GIVEN=1; AGENT_SOURCE=header
    AGENT_REASON='票頭 Agent:'
elif [ "$AGENT_GIVEN" -eq 1 ] && [ -n "$TICKET_AGENT" ] && [ "$AGENT" != "$TICKET_AGENT" ] && [ "$OVERRIDE_AGENT" -eq 0 ]; then
    printf 'refused: --agent %s 與票頭 Agent: %s 不符；明說要覆寫：--override-agent（退出碼 9）\n' "$AGENT" "$TICKET_AGENT" >&2
    exit 9
fi
LAUNCH_MODEL="$MODEL"
[ -n "$LAUNCH_MODEL" ] || LAUNCH_MODEL="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/ticket_header.py" get Model < "$REPO/$TICKET")"
POLICY_ARGS=(--stage "$STAGE" --launch --json --launch-model "$LAUNCH_MODEL")
[ "$AGENT_GIVEN" -eq 0 ] || POLICY_ARGS+=(--preferred "$AGENT")
if [ "$AGENT_SOURCE" = manual ]; then
    POLICY_ARGS+=(--manual)
    printf '[push] 人工 --agent 例外只授權當前 %s 階段越池；仍檢查配置、pause、quota。\n' "$STAGE" >&2
fi
PICK_JSON="$("$PY" "$PROTOCOL_CORE_ROOT/tools/agent_pick.py" "${POLICY_ARGS[@]}")"
if [ "$?" -ne 0 ]; then
    printf '%s\n沒有可用的 agent（退出碼 10）；保留票等待。\n' "$PICK_JSON" >&2
    exit 10
fi
AGENT="$("$PY" -c 'import json,sys; print(json.loads(sys.argv[1])["agent"])' "$PICK_JSON")"
AGENT_REASON+="；$("$PY" -c 'import json,sys; p=json.loads(sys.argv[1])["policy"]; print("角色="+p["role"]+"；來源="+p["source"]+"；候選="+",".join(p["candidates"]))' "$PICK_JSON")"
printf '[push] %s；agent=%s\n' "$AGENT_REASON" "$AGENT" >&2
POLICY_ARGS=(--stage "$STAGE" --launch --json --preferred "$AGENT" --launch-model "$LAUNCH_MODEL")
[ "$AGENT_SOURCE" != manual ] || POLICY_ARGS+=(--manual)
