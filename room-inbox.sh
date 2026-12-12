#!/usr/bin/env bash
# Native cmux inbox and legacy room queue hooks. --native-wait runs as an
# asyncRewake hook on SessionStart/Stop; cmux exits 2 with the incoming message.
# PostToolUse, Stop and UserPromptSubmit hook: hand a lane the room messages
# that room.sh queued while its turn ran (room.sh queues only for a busy lane,
# because a paste into a running tool call can cancel it).
#
# PostToolUse and UserPromptSubmit print them as additionalContext. Stop prints
# nothing (a Stop block shows as a hook error): it moves the lane's predecessors'
# files into its own inbox and, when the inbox holds files, starts the lane's
# waiter, which pastes them once the lane is idle and its input box is empty.
#
# Claim: mv into inbox/<sid>/.taken/ (one rename wins, so two hooks never
# deliver one file twice). After the output is written the file is renamed
# <name>.shown. A later run deletes shown files older than 60 s and puts unshown
# ones older than 60 s back, so a hook killed after its claim loses nothing.
# The lane's predecessors (state/lineage) are drained the same way, plus the
# .pasting/ files of a waiter that is gone.
#
# On UserPromptSubmit it also adds the room guard: a room paste that cancelled
# a tool call is named as such, so the lane does not take it for the owner's Esc.
# Kill switch: LEX_CLAUDE_DISABLE=1. Needs jq; a silent no-op without.

[ "${LEX_CLAUDE_DISABLE:-}" = "1" ] && exit 0
command -v jq >/dev/null 2>&1 || exit 0
export LC_ALL=C
SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
. "$SELF_DIR/room-lib.sh"

STATE_ROOT="$HOME/.claude/lex-claude/state"
ROOM_DIR="${LEX_CLAUDE_ROOM_DIR:-$STATE_ROOT/room}"
LINEAGE_DIR="${LEX_CLAUDE_LINEAGE_DIR:-$STATE_ROOT/lineage}"
RETIRED_DIR="$STATE_ROOT/.succession/retirement/claude"
INBOX="$ROOM_DIR/inbox"
BATCH=10
STALE_S=60

in=$(cat)
IFS=$'\t' read -r event orig agent transcript < <(printf '%s' "$in" | jq -r '[.hook_event_name // "-", .session_id // "-", .agent_id // "-", .transcript_path // "-"] | @tsv' 2>/dev/null) || exit 0
case "$event" in SessionStart|PostToolUse|Stop|UserPromptSubmit) ;; *) exit 0 ;; esac
[ "$agent" = "-" ] || exit 0
[ "$orig" != "-" ] || exit 0
sid=$(sid_key "$orig")
case "$sid" in ""|*[!a-z0-9._-]*) exit 0 ;; esac

# The file DIR/ID+SUFFIX of a state dir, whatever case the id was saved in.
ci_file() {
  local n
  for n in "$1/$2$3" "$1/$(sid_key "$2")$3" "$1/$(printf '%s' "$2" | tr 'a-z' 'A-Z')$3"; do
    [ -f "$n" ] && { printf '%s\n' "$n"; return 0; }
  done
  return 1
}

# A retired session's Stop ends it ({"continue": false}): nothing is claimed,
# the files wait for the successor.
if r=$(ci_file "$RETIRED_DIR" "$orig" .json) && jq -e '.ready == true' "$r" >/dev/null 2>&1; then exit 0; fi

# Only an interactive session: a headless `claude -p --resume` never claims.
# One jq per file: a half-written session file must not hide the others.
interactive=""
for f in "$HOME"/.claude/sessions/*.json "$HOME"/.claude-*/sessions/*.json; do
  [ -f "$f" ] || continue
  jq -r --arg s "$sid" 'select((.sessionId // "" | ascii_downcase) == $s) | .kind // ""' "$f" 2>/dev/null | grep -qx interactive && { interactive=1; native_pid=$(jq -r '.pid' "$f"); break; }
done
[ -n "$interactive" ] || exit 0

mkdir -p "$INBOX/$sid" 2>/dev/null || exit 0
touch "$INBOX/$sid/.armed" 2>/dev/null

if [ "${1:-}" = --native-wait ]; then
  [ -n "${CMUX_SURFACE_ID:-}" ] && [ "${CMUX_CLAUDE_HEADLESS:-}" != 1 ] && [ "${CMUX_CLAUDE_HOOKS_DISABLED:-}" != 1 ] || exit 0
  command -v cmux >/dev/null 2>&1 || exit 0
  export CMUX_CLAUDE_PID="$native_pid"
  wake=$(mktemp "$INBOX/$sid/.wake.XXXXXX") || exit 0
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
[ "$event" != SessionStart ] || exit 0

if [ "$event" = PostToolUse ] && [ "$(printf '%s' "$in" | jq -r '.tool_name // ""')" = SendMessage ]; then
  python3 "$SELF_DIR/room-irc.py" observe <<< "$in" >/dev/null 2>&1 || true
fi

# The session ids this lane holds the inbox of: its own, then each predecessor.
chain="$sid"; p="$sid"; n=0
while [ "$n" -lt 10 ]; do
  l=$(ci_file "$LINEAGE_DIR" "$p" "") || break
  p=$(sid_key "$(cut -f2 "$l" 2>/dev/null)")
  case "$p" in ""|*[!a-z0-9._-]*) break ;; esac
  case " $chain " in *" $p "*) break ;; esac
  chain="$chain $p"; n=$((n+1))
done

claimed=""   # newline list of files now in a .taken/
text=""
count=0
now=$(date +%s)

# Keep one source's .taken/ and .pasting/ tidy.
tidy() {
  local d="$INBOX/$1" f age
  [ -d "$d" ] || return 0
  if [ -d "$d/.taken" ]; then
    for f in "$d"/.taken/*; do
      [ -f "$f" ] || continue
      age=$((now - $(mtime_s "$f" || echo "$now")))
      [ "$age" -gt "$STALE_S" ] || continue
      case "$f" in *.shown) rm -f "$f" ;; *) mv "$f" "$d/" 2>/dev/null || true ;; esac
    done
  fi
  if [ -d "$d/.pasting" ] && ! waiter_alive "$d"; then
    for f in "$d"/.pasting/*; do [ -f "$f" ] && { mv "$f" "$d/" 2>/dev/null || true; }; done
  fi
}

# Claim one source's pending files.
drain() {
  local d="$INBOX/$1" f
  [ -d "$d" ] || return 0
  for f in "$d"/*.msg; do
    [ -f "$f" ] || continue
    [ "$count" -lt "$BATCH" ] || break
    mkdir -p "$d/.taken" 2>/dev/null || break
    mv "$f" "$d/.taken/" 2>/dev/null || continue
    f="$d/.taken/$(basename "$f")"
    touch "$f" 2>/dev/null
    [ -s "$f" ] || { rm -f "$f"; continue; }
    text="${text:+$text

}$(cat "$f" 2>/dev/null)"
    claimed="$claimed$f"$'\n'
    count=$((count+1))
  done
}

# The turn end: the transcript's last cancelled tool call, against the paste
# times room.sh stamped in .pasted. Prints the matching stamp, else nothing.
guard_stamp() {
  python3 - "$transcript" "$INBOX/$sid/.pasted" <<'PY'
import datetime, json, sys
transcript, stamps = sys.argv[1], sys.argv[2]
try:
    with open(transcript, "rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - 262144))
        rows = fh.read().decode(errors="replace").splitlines()[-50:]
    pasted = [int(x) for x in open(stamps).read().split()]
except OSError:
    sys.exit(0)
at = None
for row in rows:
    if "[Request interrupted by user for tool use]" not in row:
        continue
    try:
        ts = json.loads(row)["timestamp"]
        at = int(datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)
    except (ValueError, KeyError, TypeError):
        continue
for s in pasted:
    if at is not None and s <= at <= s + 2000:
        print(s)
        break
PY
}

for s in $chain; do tidy "$s"; done

if [ "$event" = Stop ]; then
  for s in $chain; do
    [ "$s" = "$sid" ] && continue
    for f in "$INBOX/$s"/*.msg; do [ -f "$f" ] && { mv "$f" "$INBOX/$sid/" 2>/dev/null || true; }; done
  done
  for f in "$INBOX/$sid"/*.msg; do
    [ -f "$f" ] || continue
    bash "$SELF_DIR/room.sh" __start "$sid" </dev/null >/dev/null 2>&1 || true
    break
  done
  exit 0
fi

for s in $chain; do drain "$s"; done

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

guard=""
if [ "$event" = UserPromptSubmit ] && [ -n "$transcript" ] && [ "$transcript" != "-" ]; then
  prompt=$(printf '%s' "$in" | jq -r '.prompt // ""' 2>/dev/null)
  case "$prompt" in
    "[room "*)
      stamp=$(guard_stamp 2>/dev/null) || stamp=""
      [ -z "$stamp" ] || guard="Room guard: the cancel just before this message came from its delivery at $(python3 -c 'import datetime,sys; print(datetime.datetime.fromtimestamp(int(sys.argv[1])/1000).strftime("%H:%M:%S.%f")[:-3])' "$stamp"), not from the owner. The cancelled command may be half-run: read its state, then finish or undo it."
      ;;
  esac
fi

out="$text"
[ -z "$guard" ] || out="${out:+$out

}$guard"
[ -n "$out" ] || exit 0

case "$event" in
  PostToolUse|UserPromptSubmit) jq -n --arg e "$event" --arg c "$out" '{hookSpecificOutput: {hookEventName: $e, additionalContext: $c}}' ;;
  *) exit 0 ;;
esac

# Marked only after the output is written: a hook killed before this leaves
# unshown files, which the next run puts back.
printf '%s' "$claimed" | while IFS= read -r f; do [ -n "$f" ] && mv "$f" "$f.shown" 2>/dev/null; done
exit 0
