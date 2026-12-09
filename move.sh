#!/usr/bin/env bash
# Move live Claude Code sessions to another account, in their own cmux
# surfaces, so work survives one account hitting its usage limit.
#
#   move.sh --to main|alt|alt2|... [--dry-run] [--message TEXT] [<session-id>...]
#   move.sh --restart [--dry-run] [--message TEXT] [<session-id>...]
#
# Accounts: main is ~/.claude, <name> is ~/.claude-<name>. Sources are every
# other account. --restart resumes each session on its own account instead, in
# place, so a fresh process loads changed hooks, config and environment. It
# restarts only idle sessions (the session file's status) and skips a busy one;
# a session named by id may also read "shell" (its turn ended, a background
# shell of its own runs). A session holding the team role gate or memory
# restarts only when named by id.
# --message replaces the kickoff prompt the resumed session gets.
#
# Per session: link its transcript into the target account's projects dir (a
# symlink, so both accounts append to one file and the move can be reversed),
# stop the old process (its shell stays), then type the resume command into the
# same surface. Without ids, every live session of every other account moves.
# Sessions with no cmux surface are left running and get a printed resume line.
#
# Background agents, shells and monitors die with the old process; the kickoff
# prompt tells the resumed session to relaunch what it still needs.
set -euo pipefail

MAIN_DIR="$HOME/.claude"
ALT_DIR="${LEX_CLAUDE_ALT_DIR:-$HOME/.claude-alt}"
KICK="Moved to the other Claude account: the previous one hit its usage limit. Background agents, shells and monitors from before the move did not survive. Check which ones are still needed, relaunch them, then carry on with the work."

die() { echo "move: $*" >&2; exit 1; }

# A session copied into another organization's account loses its name: Claude
# Code 2.1.340 replaces it with the copied transcript's title one to three
# minutes after the resume, over --name. This waiter, started detached per
# moved session, types /rename once the lane is idle with an empty prompt.
#   move.sh __rename SURFACE PID NAME CONFIG_DIR
if [ "${1:-}" = __rename ]; then
  . "$(dirname "$0")/room-lib.sh"
  s=$2 pid=$3 name=$4 dir=$5
  for _ in $(seq 1 240); do
    kill -0 "$pid" 2>/dev/null || exit 0
    f="$dir/sessions/$pid.json"
    cur=$(jq -r '.name // empty' "$f" 2>/dev/null) || cur=""
    if [ -n "$cur" ] && [ "$cur" != "$name" ] && [ "$(jq -r '.status // empty' "$f")" = idle ] && prompt_free "$s"; then
      cmux send --surface "$s" "/rename $name" >/dev/null && cmux send-key --surface "$s" Enter >/dev/null
      sleep 5
      [ "$(jq -r '.name // empty' "$f" 2>/dev/null)" = "$name" ] && exit 0
    fi
    sleep 5
  done
  exit 0
fi

# Answer one choice of a dialog: move the cursor with key $3 to the line
# matching $2, then Enter. --force: cmux refuses keys to a surface that shows a dialog.
pick() {
  local s=$1 want=$2 key=$3 n
  for n in 0 1 2 3; do
    cmux read-screen --surface "$s" --lines 12 2>/dev/null | grep -q "❯ $want" && { cmux send-key --force --surface "$s" Enter >/dev/null; return 0; }
    cmux send-key --force --surface "$s" "$key" >/dev/null
  done
  return 1
}

to="" dry=0 restart=0 msg="" ids=()
while [ $# -gt 0 ]; do
  case "$1" in
    --to) to="${2:-}"; shift 2 ;;
    --restart) restart=1; shift ;;
    --message) msg="${2:-}"; [ -n "$msg" ] || die "--message needs text"; shift 2 ;;
    --dry-run) dry=1; shift ;;
    -*) die "unknown flag $1" ;;
    *) ids+=("$(printf '%s' "$1" | tr 'a-z' 'A-Z')"); shift ;;
  esac
done
acct_dir() { case "$1" in main) echo "$MAIN_DIR" ;; alt) echo "$ALT_DIR" ;; *) echo "$HOME/.claude-$1" ;; esac; }
# Unset, not set to ~/.claude: credentials are keyed on the config dir, so an
# explicit default path would not find the main login.
launch_for() { if [ "$1" = "$MAIN_DIR" ]; then echo "env -u CLAUDE_CONFIG_DIR lex-claude claude"; else echo "CLAUDE_CONFIG_DIR=$1 lex-claude claude"; fi; }
if [ "$restart" = 1 ]; then
  [ -z "$to" ] || die "--restart keeps each session on its own account: no --to"
  dst=""
  KICK="Restarted in place so a fresh process loads the changed hooks and environment. Background agents, shells and monitors from before did not survive: relaunch what is still needed, run your lc claim take again for each claim you hold, then carry on."
else
  case "$to" in
    "") die "usage: move.sh --to main|alt|alt2|... | --restart [--dry-run] [--message TEXT] [<session-id>...]" ;;
    main) dst="$MAIN_DIR" ;;
    *) dst=$(acct_dir "$to") ;;
  esac
  [ -d "$dst" ] || die "$dst missing; set up the account first (README: Additional Claude accounts)"
fi
[ -z "$msg" ] || KICK=$msg
command -v jq >/dev/null || die "jq missing"
command -v cmux >/dev/null || die "cmux missing: no surface to resume in"
. "$(dirname "$0")/room-lib.sh"

slug() { printf '%s' "$1" | sed 's#[^A-Za-z0-9]#-#g'; }

# This script's own ancestors: never stop the session that runs the move.
self=" "; p=$$
while [ "${p:-0}" -gt 1 ]; do self="$self$p "; p=$(ps -o ppid= -p "$p" | tr -d ' '); done

# pid -> surface ref, from cmux's process table. JSON, not --format tsv:
# cmux 0.65.1 TSV drops the process rows. Its process rows also come back
# empty for minutes at a time; the surface's tty stays, so it is the fallback.
top=$(cmux --json top --all --processes 2>/dev/null || true)
surfaces=$(printf '%s' "$top" | jq -r '.. | objects
  | select((.ref? // "") | startswith("surface:")) | .ref as $s
  | .processes[]? | .. | objects | select(.kind? == "process") | "\(.pid) \($s)"')
ttys=$(printf '%s' "$top" | jq -r '.. | objects | select((.ref? // "") | startswith("surface:")) | select(.tty? != null) | "\(.tty) \(.ref)"')
surface_of() {
  local s t
  s=$(printf '%s\n' "$surfaces" | awk -v p="$1" '$1==p {print $2; exit}')
  [ -n "$s" ] || { t=$(ps -o tty= -p "$1" 2>/dev/null | tr -d ' '); [ -z "$t" ] || s=$(printf '%s\n' "$ttys" | awk -v t="$t" '$1==t {print $2; exit}'); }
  printf '%s' "$s"
}

trusted() {  # trusted <config-dir> <cwd>: the cwd or a parent accepted the trust dialog
  local json="$1/.claude.json"; [ "$1" = "$MAIN_DIR" ] && json="$HOME/.claude.json"
  [ -f "$json" ] || return 1
  jq -e --arg d "$2" '[.projects // {} | to_entries[] | select(.value.hasTrustDialogAccepted == true)
    | .key as $k | select($d == $k or ($d | startswith($k + "/")))] | length > 0' "$json" >/dev/null 2>&1
}

srcs=()
for d in "$MAIN_DIR" "$ALT_DIR" "$HOME"/.claude-*; do
  [ -d "$d/sessions" ] && [ "$d" != "${dst:-}" ] || continue
  case " ${srcs[*]-} " in *" $d "*) ;; *) srcs+=("$d") ;; esac
done

moved=0
for f in $(for d in "${srcs[@]-}"; do ls "$d"/sessions/*.json 2>/dev/null; done); do
  [ -f "$f" ] || continue
  # Claude Code can leave a stray byte after a rewrite; skip that file, keep moving the rest.
  jq -e . "$f" >/dev/null 2>&1 || { echo "skip $f: not valid JSON, run again once it is rewritten"; continue; }
  src="${f%/sessions/*}"
  if [ "$restart" = 1 ]; then tgt=$src; else tgt=$dst; fi
  launch=$(launch_for "$tgt")
  pid=$(jq -r '.pid // empty' "$f"); id=$(jq -r '.sessionId // empty' "$f" | tr 'a-z' 'A-Z')
  cwd=$(jq -r '.cwd // empty' "$f"); name=$(jq -r '.name // "?"' "$f")
  [ -n "$pid" ] && [ -n "$id" ] && [ -n "$cwd" ] && kill -0 "$pid" 2>/dev/null || continue
  case "$self" in *" $pid "*) continue ;; esac
  if [ ${#ids[@]} -gt 0 ]; then
    case " ${ids[*]} " in *" $id "*) ;; *) continue ;; esac
  fi
  pdir="$src/projects/$(slug "$cwd")"
  jsonl=$(ls "$pdir" 2>/dev/null | grep -ix "$id.jsonl" | head -1) || true
  [ -n "$jsonl" ] || { echo "skip $name: no transcript under $pdir"; continue; }
  sid="${jsonl%.jsonl}"   # on-disk case, as --resume expects
  status=$(jq -r '.status // "?"' "$f")
  if [ "$restart" = 1 ]; then
    # A restart ends the process: a busy one would lose its tool call and subagents part-way.
    # "shell": the turn ended but a background shell of its own still runs; restarted only when named by id.
    named=0; case " ${ids[*]-} " in *" $id "*) named=1 ;; esac
    case "$status:$named" in idle:*|shell:1) ;; *) echo "skip $name: $status"; continue ;; esac
    common=$(git -C "$cwd" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
    role=$(cat "$common/lc-team/roles/$id" 2>/dev/null || true)
    case "$role" in gate|memory)
      [ "$named" = 1 ] || { echo "skip $name: team role $role, restarted only by id"; continue; } ;;
    esac
  fi
  surface=$(surface_of "$pid")
  if [ -z "$surface" ]; then
    echo "skip $name: no cmux surface. Stop it, then run in $cwd: $launch --resume $sid"
    continue
  fi
  if [ "$dry" = 1 ]; then echo "would $([ "$restart" = 1 ] && echo restart || echo move) $name ($sid, $status) on $surface"; continue; fi

  tdir="$tgt/projects/$(slug "$cwd")"; mkdir -p "$tdir"
  [ -e "$tdir/$jsonl" ] || ln -s "$pdir/$jsonl" "$tdir/$jsonl"
  [ ! -d "$pdir/$sid" ] || [ -e "$tdir/$sid" ] || ln -s "$pdir/$sid" "$tdir/$sid"
  # Not gated on the target's own trust: Claude Code 2.1.316 still prompted for
  # a folder whose parent the target had accepted.
  accept=0; trusted "$src" "$cwd" && accept=1

  # Read again right before the kill: the session may have taken a new turn since.
  if [ "$restart" = 1 ]; then
    case "$(jq -r '.status // "?"' "$f"):$named" in idle:*|shell:1) ;; *) echo "skip $name: busy again"; continue ;; esac
  fi
  kill -TERM "$pid" 2>/dev/null || true
  for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid"; sleep 1; fi

  # Without --name the resumed session is named after its first prompt, and lc claim whoami then gives no lane.
  nameflag=""; [ "$name" = "?" ] || nameflag="--name $(printf '%q' "$name") "
  cmux send --surface "$surface" "$launch --resume $sid $nameflag$(printf '%q' "$KICK")" >/dev/null
  cmux send-key --surface "$surface" Enter >/dev/null

  # The target account asks for folder trust once per project. Accept it only
  # when the source account already trusts that folder.
  ok=0 copied=0
  for _ in $(seq 1 45); do
    screen=$(cmux read-screen --surface "$surface" --lines 40 2>/dev/null || true)
    if [ "$accept" = 1 ] && printf '%s' "$screen" | grep -q "Yes, I trust this folder"; then
      cmux send-key --surface "$surface" Down >/dev/null
      cmux send-key --surface "$surface" Enter >/dev/null
      accept=0
    fi
    # A target account in another organization asks to copy the session in.
    if printf '%s' "$screen" | grep -q "Copy this session to"; then
      pick "$surface" Continue Up || true; sleep 2; continue
    elif printf '%s' "$screen" | grep -q "This session belongs to another account"; then
      pick "$surface" "Copy to" Down && copied=1; sleep 2; continue
    fi
    # A restart is done once a new live pid serves the session; the old file may linger.
    # A copied session runs under a new id, so its input box is the sign it is up.
    # Either way the box must show: the dialogs can come after the session file.
    if { [ "$copied" = 1 ] || (for s in "$tgt"/sessions/*.json; do [ "$(jq -r '.sessionId // empty' "$s" 2>/dev/null | tr 'a-z' 'A-Z')" = "$id" ] && p2=$(jq -r '.pid // empty' "$s") && [ "$p2" != "$pid" ] && kill -0 "$p2" 2>/dev/null && exit 0; done; exit 1); } && prompt_free "$surface"; then ok=1; break; fi
    sleep 2
  done
  if [ "$copied" = 1 ] && [ "$name" != "?" ]; then
    t=$(printf '%s\n' "$ttys" | awk -v s="$surface" '$2==s {print $1; exit}')
    p2=$(ps -t "$t" -o pid=,comm= 2>/dev/null | awk '$2 ~ /claude$/ {print $1; exit}')
    [ -z "$p2" ] || nohup "$0" __rename "$surface" "$p2" "$name" "$tgt" >/dev/null 2>&1 &
  fi
  if [ "$ok" = 1 ]; then echo "$([ "$restart" = 1 ] && echo restarted || echo moved) $name ($sid$([ "$copied" = 1 ] && echo ", copied: new session id") ) on $surface"; moved=$((moved+1))
  else echo "FAIL $name ($sid): not running under $tgt after 90s; check $surface"; fi
done
[ "$dry" = 1 ] || echo "$moved session(s) $([ "$restart" = 1 ] && echo restarted || echo "moved to $to")."
