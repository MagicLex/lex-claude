#!/usr/bin/env bash
# The live Claude and Codex sessions of a repo, for lc winddown. The room itself
# is room-irc.py: lc say, lc say --to NAME, lc irc read.
#
#   room.sh lanes                    live sessions of this repo, one name per line
#   room.sh __live | __lanes         live sessions, all or this repo's minus the caller (live format)
#   room.sh __sender                 the sender name a room message from here carries
set -euo pipefail

SELF_DIR="$(cd "$(dirname "$0")" && pwd)"

die() { echo "room: $*" >&2; exit 1; }

# Every account's session files: main is ~/.claude, others ~/.claude-<name>.
session_files() { ls "$HOME"/.claude/sessions/*.json "$HOME"/.claude-*/sessions/*.json 2>/dev/null || true; }

# Name of the session this command runs under: the Claude session name, else
# the title of the cmux workspace it runs in (Codex), else "a terminal".
my_session() {
  local p=$$ f
  while [ "${p:-0}" -gt 1 ]; do
    for f in "$HOME"/.claude/sessions/"$p".json "$HOME"/.claude-*/sessions/"$p".json; do
      [ -f "$f" ] && { jq -r '.name // empty' "$f" 2>/dev/null || echo "a lane"; return; }
    done
    p=$(ps -o ppid= -p "$p" | tr -d ' ')
  done
  local t; t=$(cmux --json tree --all 2>/dev/null | jq -r '.caller.workspace_ref as $w
    | .windows[].workspaces[] | select(.ref == $w) | .title' 2>/dev/null) || true
  echo "${t:-a terminal}"
}

# "name<TAB>pid<TAB>cwd<TAB>surface<TAB>session ID" for every live interactive
# Claude session and every Codex process in cmux. Surface is empty outside
# cmux, the session ID for Codex.
live() {
  command -v cmux >/dev/null || die "cmux missing"
  local procs surfaces codex titles top f pid cwd name kind surface
  # JSON, not --format tsv: cmux 0.65.1 TSV drops the process rows.
  # cmux top now and then answers with no process rows for a few seconds.
  local try
  for try in 1 2 3 4 5; do
    top=$(cmux --json top --all --processes) || die "cmux top failed"
    procs=$(printf '%s\n' "$top" | jq -r '.. | objects
      | select((.ref? // "") | startswith("surface:")) | .ref as $s
      | .processes[]? | .. | objects | select(.kind? == "process") | "\(.pid)\t\($s)\t\(.name)"')
    [ -n "$procs" ] && break
    sleep 2
  done
  [ -n "$procs" ] || die "cmux top listed no processes after 5 tries, nothing to map sessions to"
  surfaces=$(printf '%s\n' "$procs" | awk -F'\t' '{print $1" "$2}')
  codex=$(printf '%s\n' "$procs" | awk -F'\t' '$3=="codex" {print $1" "$2}' | sort -u)
  titles=$(cmux --json tree --all | jq -r '.windows[].workspaces[] | .title as $t
    | .. | objects | select((.ref? // "") | startswith("surface:")) | "\(.ref)\t\($t)"')
  for f in $(session_files); do
    IFS=$'\t' read -r pid cwd name kind sid < <(jq -r '[.pid // "", .cwd // "", .name // "?", .kind // "", .sessionId // ""] | @tsv' "$f" 2>/dev/null || true)
    [ -n "$pid" ] && [ "$kind" = interactive ] && kill -0 "$pid" 2>/dev/null || continue
    printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$pid" "$cwd" "$(printf '%s\n' "$surfaces" | awk -v p="$pid" '$1==p {print $2; exit}')" "$sid"
  done
  while read -r pid surface; do
    [ -n "$pid" ] || continue
    cwd=$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')
    name=$(printf '%s\n' "$titles" | awk -F'\t' -v s="$surface" '$1==s {print $2; exit}')
    printf '%s\t%s\t%s\t%s\t\n' "${name:-codex-$pid}" "$pid" "$cwd" "$surface"
  done <<< "$codex"
}

# live, minus the session this command runs under.
others() {
  local self=" " p=$$ lanes
  while [ "${p:-0}" -gt 1 ]; do self="$self$p "; p=$(ps -o ppid= -p "$p" | tr -d ' '); done
  lanes=$(live) || exit 1
  printf '%s\n' "$lanes" | awk -F'\t' -v self="$self" 'NF && index(self, " "$2" ")==0'
}

# others, limited to the repo at $PWD and its worktrees.
repo_lanes() {
  local roots lanes
  roots=$(git worktree list --porcelain 2>/dev/null | sed -n 's/^worktree //p') || true
  [ -n "$roots" ] || die "run inside a git repo"
  lanes=$(others) || exit 1
  # Roots go through the environment: BSD awk rejects a newline in -v.
  printf '%s\n' "$lanes" | ROOTS="$roots" awk -F'\t' 'BEGIN {n = split(ENVIRON["ROOTS"], r, "\n")}
    NF { for (i = 1; i <= n; i++) if ($3 == r[i] || index($3, r[i] "/") == 1) { print; next } }'
}

# Who sends: LC_ROOM_FROM when a script names itself, else the Claude or Codex
# lane this command runs under, else Lex at a terminal. A detached loop (no lane
# above it, no terminal on stdin) is "a script", never Lex.
sender() {
  [ -n "${LC_ROOM_FROM:-}" ] && { printf '%s\n' "$LC_ROOM_FROM"; return; }
  local p=$$ f
  while [ "${p:-0}" -gt 1 ]; do
    for f in "$HOME"/.claude/sessions/"$p".json "$HOME"/.claude-*/sessions/"$p".json; do
      [ -f "$f" ] && { jq -r '.name // "a lane"' "$f" 2>/dev/null || echo "a lane"; return; }
    done
    [ "$(ps -o comm= -p "$p" | sed 's|.*/||')" = codex ] && { my_session; return; }
    p=$(ps -o ppid= -p "$p" | tr -d ' ')
  done
  if [ -t 0 ]; then echo Lex; else echo "a script"; fi
}

case "${1:-}" in
  lanes) others_names=$(repo_lanes) || exit 1; printf '%s\n' "$others_names" | cut -f1 | sed '/^$/d' ;;
  __live) live ;;
  __lanes) repo_lanes ;;
  __sender) sender ;;
  *) die "usage: room.sh lanes|__live|__lanes|__sender" ;;
esac
