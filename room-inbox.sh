#!/usr/bin/env bash
# The room's Claude hooks (room-irc.py holds the room).
#
# --native-wait runs as an asyncRewake hook on SessionStart and Stop: cmux waits
# for a native inbox message, then exits 2 with it, which wakes an idle session.
# A room nudge is turned into the session's room lines (room-irc.py native-context).
#
# PostToolUse and UserPromptSubmit print, as additionalContext, the session's
# native cmux inbox messages and its new room lines (at most once a minute).
# PreToolUse on SendMessage sends a message to a session live in the room to the
# room instead (room-irc.py sendmessage); PostToolUse on SendMessage copies the
# message to #steps. Kill switch: LEX_CLAUDE_DISABLE=1. Needs jq; a silent no-op without.

[ "${LEX_CLAUDE_DISABLE:-}" = "1" ] && exit 0
command -v jq >/dev/null 2>&1 || exit 0
export LC_ALL=C
SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
. "$SELF_DIR/room-lib.sh"

STATE_ROOT="$HOME/.claude/lex-claude/state"

in=$(cat)
IFS=$'\t' read -r event orig agent < <(printf '%s' "$in" | jq -r '[.hook_event_name // "-", .session_id // "-", .agent_id // "-"] | @tsv' 2>/dev/null) || exit 0
case "$event" in SessionStart|PreToolUse|PostToolUse|Stop|UserPromptSubmit) ;; *) exit 0 ;; esac
[ "$agent" = "-" ] || exit 0
[ "$orig" != "-" ] || exit 0
sid=$(sid_key "$orig")
case "$sid" in ""|*[!a-z0-9._-]*) exit 0 ;; esac

# A SendMessage to a session live in the room goes to the room instead (room-irc.py sendmessage).
if [ "$event" = PreToolUse ]; then
  [ "$(printf '%s' "$in" | jq -r '.tool_name // ""')" = SendMessage ] || exit 0
  exec python3 "$SELF_DIR/room-irc.py" sendmessage <<< "$in"
fi

# Only an interactive session: a headless `claude -p --resume` reads nothing.
# One jq per file: a half-written session file must not hide the others.
interactive=""
for f in "$HOME"/.claude/sessions/*.json "$HOME"/.claude-*/sessions/*.json; do
  [ -f "$f" ] || continue
  jq -r --arg s "$sid" 'select((.sessionId // "" | ascii_downcase) == $s) | .kind // ""' "$f" 2>/dev/null | grep -qx interactive && { interactive=1; native_pid=$(jq -r '.pid' "$f"); break; }
done
[ -n "$interactive" ] || exit 0

if [ "${1:-}" = --native-wait ]; then
  [ -n "${CMUX_SURFACE_ID:-}" ] && [ "${CMUX_CLAUDE_HEADLESS:-}" != 1 ] && [ "${CMUX_CLAUDE_HOOKS_DISABLED:-}" != 1 ] || exit 0
  command -v cmux >/dev/null 2>&1 || exit 0
  export CMUX_CLAUDE_PID="$native_pid"
  wake=$(mktemp "${TMPDIR:-/tmp}/lc-room-wake.XXXXXX") || exit 0
  trap 'rm -f "$wake"' EXIT
  while true; do
    cmux hooks claude inbox-wait <<< "$in" > /dev/null 2> "$wake"
    status=$?
    native=$(cat "$wake")
    [ "$status" = 2 ] || { [ -z "$native" ] || printf '%s\n' "$native" >&2; exit "$status"; }
    filtered=$(python3 "$SELF_DIR/room-irc.py" native-context "$sid" <<< "$native" 2>/dev/null) || filtered="$native"
    # A stale room nudge leaves the native waiter armed without waking the model.
    [ -z "$filtered" ] || { printf '%s\n' "$filtered" >&2; exit 2; }
  done
fi
case "$event" in PostToolUse|UserPromptSubmit) ;; *) exit 0 ;; esac

if [ "$event" = PostToolUse ] && [ "$(printf '%s' "$in" | jq -r '.tool_name // ""')" = SendMessage ]; then
  python3 "$SELF_DIR/room-irc.py" observe <<< "$in" >/dev/null 2>&1 || true
fi

text=""
if [ -n "${CMUX_SURFACE_ID:-}" ] && [ "${CMUX_CLAUDE_HEADLESS:-}" != 1 ] && [ "${CMUX_CLAUDE_HOOKS_DISABLED:-}" != 1 ] && command -v cmux >/dev/null 2>&1; then
  native=$(cmux hooks claude inbox-drain <<< "$in" 2>/dev/null) || native=""
  if printf '%s' "$native" | jq -e 'type == "object"' >/dev/null 2>&1; then
    native=$(printf '%s' "$native" | jq -r '.hookSpecificOutput.additionalContext // empty')
    if [ -n "$native" ]; then
      filtered=$(python3 "$SELF_DIR/room-irc.py" native-context "$sid" <<< "$native" 2>/dev/null) && native="$filtered"
    fi
    [ -z "$native" ] || text="${text:+$text

}$native"
  fi
fi

# New lines of the lanes' room (room-irc.py), at most once a minute.
seen="$STATE_ROOT/irc/seen/$sid"
if [ -d "$STATE_ROOT/irc" ] && { [ ! -f "$seen" ] || [ $((now - $(mtime_s "$seen" || echo 0))) -ge 60 ]; }; then
  irc=$(python3 "$SELF_DIR/room-irc.py" hook "$sid" 2>/dev/null) || irc=""
  [ -z "$irc" ] || text="${text:+$text

}$irc"
fi

# New lines of the lanes' room (room-irc.py), at most once a minute.
now=$(date +%s)
seen="$STATE_ROOT/irc/seen/$sid"
if [ -d "$STATE_ROOT/irc" ] && { [ ! -f "$seen" ] || [ $((now - $(mtime_s "$seen" || echo 0))) -ge 60 ]; }; then
  irc=$(python3 "$SELF_DIR/room-irc.py" hook "$sid" 2>/dev/null) || irc=""
  [ -z "$irc" ] || text="${text:+$text

}$irc"
fi

[ -n "$text" ] || exit 0
jq -n --arg e "$event" --arg c "$text" '{hookSpecificOutput: {hookEventName: $e, additionalContext: $c}}'
