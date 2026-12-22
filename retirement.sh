#!/usr/bin/env bash
# The Claude hook of retirement.py. It runs before every tool call of every session, and only a session with a
# handoff file can get an answer, so Python starts for such a session only.
in=$(cat)
dir="$HOME/.claude/lex-claude/state/.succession/retirement/claude"
id_field='"session_id" *: *"([0-9A-Fa-f-]+)"'
if [[ $in =~ $id_field ]]; then
  id=$(printf '%s' "${BASH_REMATCH[1]}" | tr 'A-F' 'a-f')
  [ -e "$dir/$id.parent" ] || [ -e "$dir/$id.json" ] || exit 0
fi
exec python3 "$(dirname "$0")/retirement.py" hook claude <<< "$in"
