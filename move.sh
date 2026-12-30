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
# moved session, types /rename once the lane's turn has ended (status idle, or
# shell while a background shell of its own runs) with an empty prompt. The
# kickoff's turn can run for an hour, so the waiter lives as long as the process.
# It ends after 20 minutes when the name was never replaced, and after 5 tries.
#   move.sh __rename SURFACE PID NAME CONFIG_DIR
if [ "${1:-}" = __rename ]; then
  . "$(dirname "$0")/room-lib.sh"
  s=$2 pid=$3 name=$4 dir=$5 rounds=0 tries=0
  f="$dir/sessions/$pid.json"
  while kill -0 "$pid" 2>/dev/null && [ "$tries" -lt 5 ]; do
    cur=$(jq -r '.name // empty' "$f" 2>/dev/null) || cur=""
    if [ -z "$cur" ] || [ "$cur" = "$name" ]; then
      rounds=$((rounds+1)); [ "$rounds" -lt 240 ] || exit 0
    elif [[ "$(jq -r '.status // empty' "$f" 2>/dev/null)" =~ ^(idle|shell)$ ]] && prompt_free "$s"; then
      tries=$((tries+1))
      { cmux send --surface "$s" "/rename $name" && cmux send-key --surface "$s" Enter; } >/dev/null || true
      sleep 5
      [ "$(jq -r '.name // empty' "$f" 2>/dev/null)" = "$name" ] && exit 0
    fi
    sleep 5
  done
  exit 0
fi

# A copy into another organization's account gives the session a new id. The
# team role (gate, memory, picard) is stored by session id, so it follows the
# session here: without it the gate hands over at the default token threshold.
#   move.sh __carry_role OLD_ID NEW_ID CWD
if [ "${1:-}" = __carry_role ]; then
  roles="$(git -C "$4" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)/lc-team/roles" || exit 0
  old=$(printf %s "$2" | tr 'a-z' 'A-Z') new=$(printf %s "$3" | tr 'a-z' 'A-Z')
  if [ -f "$roles/$old" ] && [ -n "$new" ] && [ "$old" != "$new" ]; then cp "$roles/$old" "$roles/$new"; fi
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
  [ ! -e "$dst/.lc-off" ] || die "account $to is out of use ($dst/.lc-off)"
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

tty_of() { printf '%s\n' "$ttys" | awk -v s="$1" '$2==s {print $1; exit}'; }
claude_on() { [ -n "$1" ] && ps -t "$1" -o pid=,comm= 2>/dev/null | awk '$2 ~ /claude$/ {print $1; exit}'; }

# One session, start to end. Runs as its own background job, so it never
# exits the script: every failure prints one line and returns.
move_one() {
  local f=$1 src tgt launch pid id cwd name pdir jsonl sid status named common role surface tdir accept nameflag ok copied screen t p2
  src="${f%/sessions/*}"
  if [ "$restart" = 1 ]; then tgt=$src; else tgt=$dst; fi
  launch=$(launch_for "$tgt")
  # The file can vanish between the listing and the read: the session ended.
  pid=$(jq -r '.pid // empty' "$f" 2>/dev/null) || return 0
  id=$(jq -r '.sessionId // empty' "$f" 2>/dev/null | tr 'a-z' 'A-Z') || return 0
  cwd=$(jq -r '.cwd // empty' "$f" 2>/dev/null) || return 0
  name=$(jq -r '.name // "?"' "$f" 2>/dev/null) || return 0
  [ -n "$pid" ] && [ -n "$id" ] && [ -n "$cwd" ] && kill -0 "$pid" 2>/dev/null || return 0
  case "$self" in *" $pid "*) return 0 ;; esac
  if [ ${#ids[@]} -gt 0 ]; then
    case " ${ids[*]} " in *" $id "*) ;; *) return 0 ;; esac
  fi
  pdir="$src/projects/$(slug "$cwd")"
  jsonl=$(ls "$pdir" 2>/dev/null | grep -ix "$id.jsonl" | head -1) || true
  [ -n "$jsonl" ] || { echo "skip $name: no transcript under $pdir"; return 0; }
  sid="${jsonl%.jsonl}"   # on-disk case, as --resume expects
  status=$(jq -r '.status // "?"' "$f" 2>/dev/null) || status="?"
  named=0; case " ${ids[*]-} " in *" $id "*) named=1 ;; esac
  if [ "$restart" = 1 ]; then
    # A restart ends the process: a busy one would lose its tool call and subagents part-way.
    # "shell": the turn ended but a background shell of its own still runs; restarted only when named by id.
    case "$status:$named" in idle:*|shell:1) ;; *) echo "skip $name: $status"; return 0 ;; esac
    common=$(git -C "$cwd" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
    role=$(cat "$common/lc-team/roles/$id" 2>/dev/null || true)
    case "$role" in gate|memory)
      [ "$named" = 1 ] || { echo "skip $name: team role $role, restarted only by id"; return 0; } ;;
    esac
  fi
  surface=$(surface_of "$pid")
  if [ -z "$surface" ]; then
    echo "skip $name: no cmux surface. Stop it, then run in $cwd: $launch --resume $sid"
    return 0
  fi
  if [ "$dry" = 1 ]; then echo "would $([ "$restart" = 1 ] && echo restart || echo move) $name ($sid, $status) on $surface"; return 0; fi
  # Check the surface before the kill: a stopped session with no surface to resume in is lost.
  cmux read-screen --surface "$surface" --lines 1 >/dev/null 2>&1 || {
    echo "skip $name: $surface not found. Stop it, then run in $cwd: $launch --resume $sid"; return 0; }

  tdir="$tgt/projects/$(slug "$cwd")"; mkdir -p "$tdir"
  [ -e "$tdir/$jsonl" ] || ln -s "$pdir/$jsonl" "$tdir/$jsonl"
  [ ! -d "$pdir/$sid" ] || [ -e "$tdir/$sid" ] || ln -s "$pdir/$sid" "$tdir/$sid"
  # Not gated on the target's own trust: Claude Code 2.1.316 still prompted for
  # a folder whose parent the target had accepted.
  accept=0; trusted "$src" "$cwd" && accept=1

  # Read again right before the kill: the session may have taken a new turn since.
  if [ "$restart" = 1 ]; then
    case "$(jq -r '.status // "?"' "$f" 2>/dev/null):$named" in idle:*|shell:1) ;; *) echo "skip $name: busy again"; return 0 ;; esac
  fi
  kill -TERM "$pid" 2>/dev/null || true
  for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid"; sleep 1; fi

  # Without --name the resumed session is named after its first prompt, and lc claim whoami then gives no lane.
  nameflag=""; [ "$name" = "?" ] || nameflag="--name $(printf '%q' "$name") "
  if ! { cmux send --force --surface "$surface" "$launch --resume $sid $nameflag$(printf '%q' "$KICK")" >/dev/null &&
         cmux send-key --force --surface "$surface" Enter >/dev/null; }; then
    echo "FAIL $name ($sid): stopped, resume not typed. Run in $cwd: $launch --resume $sid"; return 0
  fi

  # The target account asks for folder trust once per project. Accept it only
  # when the source account already trusts that folder. A large transcript
  # takes minutes to load: wait up to 5 minutes.
  t=$(tty_of "$surface")
  ok=0 copied=0
  for _ in $(seq 1 150); do
    screen=$(cmux read-screen --surface "$surface" --lines 40 2>/dev/null || true)
    if [ "$accept" = 1 ] && printf '%s' "$screen" | grep -q "Yes, I trust this folder"; then
      cmux send-key --force --surface "$surface" Down >/dev/null
      cmux send-key --force --surface "$surface" Enter >/dev/null
      accept=0
    fi
    # A target account in another organization asks to copy the session in.
    if printf '%s' "$screen" | grep -q "Copy this session to"; then
      pick "$surface" Continue Up || true; sleep 2; continue
    elif printf '%s' "$screen" | grep -q "This session belongs to another account"; then
      pick "$surface" "Copy to" Down && copied=1; sleep 2; continue
    fi
    printf '%s' "$screen" | grep -q "Copied to " && copied=1
    # Up once a new claude process runs on the surface's tty with its input box
    # showing (the dialogs can come after the process). Without a tty, a session
    # file of the target account under this id stands in.
    if [ -n "$t" ]; then p2=$(claude_on "$t")
    else p2=$(for s in "$tgt"/sessions/*.json; do [ "$(jq -r '.sessionId // empty' "$s" 2>/dev/null | tr 'a-z' 'A-Z')" = "$id" ] && jq -r '.pid // empty' "$s" 2>/dev/null; done | head -1)
    fi
    if [ -n "$p2" ] && [ "$p2" != "$pid" ] && kill -0 "$p2" 2>/dev/null && prompt_free "$surface"; then ok=1; break; fi
    sleep 2
  done
  if [ "$copied" = 1 ] && [ "$name" != "?" ] && [ -n "${p2:-}" ]; then
    nohup "$0" __rename "$surface" "$p2" "$name" "$tgt" >/dev/null 2>&1 &
  fi
  if [ "$copied" = 1 ] && [ -n "${p2:-}" ]; then
    new=""
    for _ in $(seq 1 10); do
      new=$(jq -r '.sessionId // empty' "$tgt/sessions/$p2.json" 2>/dev/null) || new=""
      [ -z "$new" ] || break; sleep 1
    done
    [ -z "$new" ] || "$0" __carry_role "$id" "$new" "$cwd"
  fi
  if [ "$ok" = 1 ]; then echo "$([ "$restart" = 1 ] && echo restarted || echo moved) $name ($sid$([ "$copied" = 1 ] && echo ", copied: new session id")) on $surface"
  else echo "FAIL $name ($sid): no live session on $surface after 5 minutes; check it"; fi
}

files=$(for d in "${srcs[@]-}"; do ls "$d"/sessions/*.json 2>/dev/null; done || true)
jobs_out=$(mktemp -d)
i=0
for f in $files; do
  [ -f "$f" ] || continue
  # Claude Code can leave a stray byte after a rewrite; skip that file, keep moving the rest.
  jq -e . "$f" >/dev/null 2>&1 || { echo "skip $f: not valid JSON, run again once it is rewritten"; continue; }
  if [ "$dry" = 1 ]; then move_one "$f"; continue; fi
  # Each session moves in its own job: a slow resume does not hold the others back.
  i=$((i+1)); (move_one "$f" | tee "$jobs_out/$i") &
done
wait
if [ "$dry" = 0 ]; then
  moved=$(cat "$jobs_out"/* 2>/dev/null | grep -cE '^(moved|restarted) ' || true)
  echo "$moved session(s) $([ "$restart" = 1 ] && echo restarted || echo "moved to $to")."
fi
rm -rf "$jobs_out"
