#!/usr/bin/env bash
# Ring live Claude and Codex sessions of a repo from one terminal. The room
# itself is the IRC server of room-irc.py: a message with no --to is a line in
# #general (lc say), and every ring leaves one line there, or in #gate.
#
#   room.sh room                     the last lines of #general
#   room.sh room ID                  print the thread of an old room ID
#   room.sh room MESSAGE             a line in #general
#   room.sh room --to NAME... [--] MESSAGE   ring those lanes
#   room.sh room --in ID [--to NAME]... [--wait MIN] [--] MESSAGE   follow-up in an old room
#   room.sh reply ID TEXT            answer an old room ID; any other ID: a line in #general
#   room.sh lanes                    live sessions of this repo, one name per line
#   room.sh prune                    delete rooms older than KEEP_DAYS now
#   room.sh __live | __lanes         live sessions, all or this repo's minus the caller (live format); lc winddown reads them
#   room.sh __sender                 the sender name a room message from here carries
#   room.sh __deliver SESSION_ID     the waiter room.sh starts itself
#   room.sh __queue SESSION_ID SURFACE   queue stdin for a lane and start its waiter (the tests use it)
#   room.sh __start SESSION_ID       start the lane's waiter (the Stop hook calls it)
#
# Claude rings use the native cmux inbox and asyncRewake hooks. They never type
# into the prompt. Codex terminal rings use a paste. The legacy file queue and
# guarded paste are available with ROOM_DIR/.legacy; old queued files still drain.
# Sessions are addressed by their lane name, or a Codex workspace title. A Claude
# sender skips sessions on its own account, which use SendMessage.
#
# Files per old room ID in ROOM_DIR, kept until the prune, lines "time<TAB>name<TAB>text":
#   ID.log  lane replies only
#   ID.lex  what was sent, name "SENDER > lane, lane" (SENDER is Lex, or the lane that sent)
#   ID.to   names of the lanes the room reached, one per line
#   ID.sid  "name<TAB>session ID" of those lanes, to find them after lc move renames them
# A new room deletes rooms whose ID date is older than KEEP_DAYS, at most once a day.
#
# A paste into a Claude lane that is running a tool call can cancel that call.
# A lane that is `busy` and has its room-inbox.sh hook armed gets the message in
# ROOM_DIR/inbox/SID/ instead, and one detached waiter per lane (room.sh
# __deliver SID) pastes the queue once the lane is idle or its transcript has been
# still for ROOM_STALL_S seconds. The hook delivers the queue sooner, at the next
# tool call or prompt, and at turn end it starts the waiter. Every paste first reads
# the lane's screen (prompt_free in room-lib.sh): text in the input box, a dialog
# or a menu means no paste, and the message is queued. A file ROOM_DIR/.noqueue
# pastes everything at once, with no screen check.
set -euo pipefail

ROOM_DIR="${LEX_CLAUDE_ROOM_DIR:-$HOME/.claude/lex-claude/state/room}"
LINEAGE_DIR="${LEX_CLAUDE_LINEAGE_DIR:-$HOME/.claude/lex-claude/state/lineage}"
KEEP_DAYS="${LEX_CLAUDE_ROOM_KEEP_DAYS:-7}"
INBOX_DIR="$ROOM_DIR/inbox"
STALL_S="${ROOM_STALL_S:-900}"
PASTE_TRIES="${ROOM_PASTE_TRIES:-8}"
LOG_MAX_B="${ROOM_LOG_MAX_B:-1048576}"
SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
SELF="$SELF_DIR/$(basename "$0")"
. "$SELF_DIR/room-lib.sh"

die() { echo "room: $*" >&2; exit 1; }

# Print each line as a bold name and time, then the text wrapped and indented,
# with the name the lane repeated dropped.
show() {
  local w b="" r=""; w=$(tput cols 2>/dev/null || echo 100); [ "$w" -gt 100 ] && w=100
  [ -t 1 ] && { b=$(tput bold); r=$(tput sgr0); }
  local t n x
  # Logs written before v67 hold "time name: text".
  sed -E $'/\t/!s/^([0-9:]{8}) ([^:]+): /\\1\t\\2\t/' | while IFS=$'\t' read -r t n x; do
    x=${x#"$n"}; x=${x#[:,]}; x=${x# }
    printf '%s%s%s  %s\n' "$b" "$n" "$r" "$t"
    printf '%s\n' "$x" | fold -s -w $((w - 2)) | sed 's/^/  /'
    echo
  done
}
command -v jq >/dev/null || die "jq missing"

# Delete the rooms whose ID date is before today minus KEEP_DAYS.
# A room ID starts with its creation date, YYYYMMDD, so no file is stat'ed.
prune() {
  local cutoff; cutoff=$(date -v-"${KEEP_DAYS}"d +%Y%m%d)
  [ -d "$ROOM_DIR" ] || return 0
  (cd "$ROOM_DIR" && ls | awk -v c="$cutoff" '/^[0-9]{8}-[0-9]{6}-/ && substr($0, 1, 8) < c' | xargs rm -f)
  prune_inboxes
  prune_log
  touch "$ROOM_DIR/.pruned"
}

# Keep waiter.log under LOG_MAX_B: past it, the newest half of the lines stay.
prune_log() {
  local f="$ROOM_DIR/waiter.log" size
  [ -f "$f" ] || return 0
  size=$(wc -c < "$f" | tr -d ' ')
  [ "$size" -gt "$LOG_MAX_B" ] || return 0
  tail -c $((LOG_MAX_B / 2)) "$f" | tail -n +2 > "$f.tmp" && mv "$f.tmp" "$f"
}

# Remove the inbox dir of a session that no live session file names (ids
# folded) once nothing in it was touched for KEEP_DAYS and no message is left.
# The inbox root and .noqueue stay.
prune_inboxes() {
  [ -d "$INBOX_DIR" ] || return 0
  local live d k f
  live=$(for f in $(session_files); do jq -r '(.sessionId // "") | ascii_downcase' "$f" 2>/dev/null; done)
  for d in "$INBOX_DIR"/*/; do
    [ -d "$d" ] || continue
    k=$(basename "$d")
    printf '%s\n' "$live" | grep -qxF -- "$k" && continue
    [ -z "$(find "$d" -name '*.msg*' 2>/dev/null | head -n1)" ] || continue
    waiter_alive "${d%/}" && continue
    [ -z "$(find "$d" -mtime -"$KEEP_DAYS" 2>/dev/null | head -n1)" ] || continue
    rm -rf "${d%/}"
  done
}

# The thread of a room: Lex's lines and the replies, in time order.
thread() {
  local f; for f in "$ROOM_DIR/$1.lex" "$ROOM_DIR/$1.log"; do [ -f "$f" ] || : > "$f"; done
  sort -s -t $'\t' -k1,1 "$ROOM_DIR/$1.lex" "$ROOM_DIR/$1.log"
}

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

# "name<TAB>session ID" of the live lane in LANES (live format) that holds
# session SID: the session itself, or a successor that took it over through
# lc-succession (lineage/<id> = "gen<TAB>predecessor-id").
holder() {
  local name pid cwd surface sid p n
  while IFS=$'\t' read -r name pid cwd surface sid; do
    p=$sid n=0
    while [ -n "$p" ] && [ "$n" -lt 50 ]; do
      [ "$p" = "$1" ] && { printf '%s\t%s\n' "$name" "$sid"; return 0; }
      p=$(cut -f2 "$LINEAGE_DIR/$p" 2>/dev/null || true); n=$((n+1))
    done
  done <<< "$2"
  return 0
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

# Config dir (~/.claude, ~/.claude-alt, ...) of the Claude lane this command
# runs under, empty for Lex, a script or Codex.
my_account() {
  local p=$$ f
  while [ "${p:-0}" -gt 1 ]; do
    for f in "$HOME"/.claude/sessions/"$p".json "$HOME"/.claude-*/sessions/"$p".json; do
      [ -f "$f" ] && { dirname "$(dirname "$f")"; return; }
    done
    p=$(ps -o ppid= -p "$p" | tr -d ' ')
  done
}

# "file<TAB>pid<TAB>status<TAB>kind" of the live Claude session SID (any case),
# else nothing. The session moves between accounts with lc move, so every
# account's session files are read each time.
session_of() {
  local files; files=$(session_files)
  [ -n "$files" ] || return 0
  # One jq per file: a half-written file fails alone.
  local f pid status kind
  for f in $files; do
    IFS=$'\t' read -r pid status kind < <(jq -r --arg s "$(sid_key "$1")" 'select((.sessionId // "" | ascii_downcase) == $s)
      | [(.pid // ""), (.status // ""), (.kind // "")] | @tsv' "$f" 2>/dev/null) || continue
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && { printf '%s\t%s\t%s\t%s\n' "$f" "$pid" "$status" "$kind"; break; }
  done
  return 0
}

inbox_of() { printf '%s/%s' "$INBOX_DIR" "$(sid_key "$1")"; }

# The paste times of a lane, epoch ms, the last 20 (the room guard in
# room-inbox.sh matches a cancel against any of them).
stamp_add() {
  local f; f="$(inbox_of "$1")/.pasted"
  mkdir -p "$(dirname "$f")" && printf '%s\n' "$2" >> "$f"
  [ "$(wc -l < "$f")" -le 40 ] || { tail -n 20 "$f" > "$f.tmp" && mv "$f.tmp" "$f"; }
}
stamp_del() {
  local f; f="$(inbox_of "$1")/.pasted"
  [ -f "$f" ] || return 0
  grep -vxF -- "$2" "$f" > "$f.tmp" || true
  mv "$f.tmp" "$f"
}

# Paste TEXT into SURFACE. For a Claude lane (SID) the time is stamped before the
# paste, because the cancel it may cause lands within ms, and unstamped again if
# the paste fails. On failure cmux's message is in $err.
# A Claude lane's input box is read first (prompt_free): the paste is refused
# with status 2 when the box holds text, a dialog or a menu. .noqueue, the
# switch that restores today's behaviour, skips that read.
paste_to() {
  local surface=$1 sid=$2 text=$3 stamp=""
  if [ -n "$sid" ] && [ ! -f "$ROOM_DIR/.noqueue" ] && ! prompt_free "$surface"; then
    err="prompt busy ($prompt_why)"; return 2
  fi
  if [ -n "$sid" ]; then stamp=$(now_ms); stamp_add "$sid" "$stamp"; fi
  if err=$(printf '%s' "$text" | cmux paste --surface "$surface" --submit - 2>&1 >/dev/null); then return 0; fi
  [ -z "$stamp" ] || stamp_del "$sid" "$stamp"
  return 1
}

# Claude uses the native inbox. Legacy mode keeps the guarded queue/paste path.
mode_for() {
  [ -f "$ROOM_DIR/.noqueue" ] && { echo paste; return; }
  [ -n "$1" ] || { echo paste; return; }
  [ -f "$ROOM_DIR/.legacy" ] || { echo native; return; }
  local status; status=$(session_of "$1" | cut -f3)
  if [ "$status" = busy ] && [ -f "$(inbox_of "$1")/.armed" ]; then echo queue; else echo paste; fi
}

# Write TEXT to the lane's inbox (tmp name, then rename, so a reader never sees
# half a file) and make sure one waiter runs for it.
queue_msg() {
  local sid=$1 surface=$2 text=$3 d f
  d=$(inbox_of "$sid")
  mkdir -p "$d" || return 1
  printf '%s' "$surface" > "$d/.surface.tmp" && mv "$d/.surface.tmp" "$d/.surface" || return 1
  f="$(now_ns)-$id-$$.msg"
  printf '%s' "$text" > "$d/.tmp-$f" && mv "$d/.tmp-$f" "$d/$f" || return 1
  start_waiter "$sid"
}

# One waiter per lane: the lock is the directory inbox/SID/.waiter (mkdir is
# atomic) holding the waiter's PID and start time. The waiter is started detached
# in its own session; macOS has no setsid binary, so python does it.
start_waiter() {
  local d lock; d=$(inbox_of "$1"); lock="$d/.waiter"
  if ! mkdir "$lock" 2>/dev/null; then
    waiter_alive "$d" && return 0
    rm -rf "$lock"
    mkdir "$lock" 2>/dev/null || return 0
  fi
  prune_log
  python3 -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' \
    bash "$SELF" __deliver "$1" </dev/null >>"$ROOM_DIR/waiter.log" 2>&1 &
}

# The waiter: for as long as files are queued for lane SID, paste them in one
# batch when the lane is free, and say each decision in waiter.log.
deliver_loop() {
  local sid=$1 d lock info status acct transcript mtime age files f n batch text surface fails=0 gone=0 hold=0 noted="" at_bound="" pnote="" pbusy_at="" rc now_s
  d=$(inbox_of "$sid"); lock="$d/.waiter"
  wlog() { printf '%s %s %s\n' "$(date '+%F %T')" "${sid:0:8}" "$*"; }
  [ -d "$lock" ] || { wlog "no lock, exit"; return 0; }
  proc_start $$ > "$lock/start"; echo $$ > "$lock/pid"
  # Files queued by a hook for a lane that was never sent to directly have no
  # surface: they go at the lane's next prompt.
  [ -s "$d/.surface" ] || { wlog "no surface, exit"; rm -rf "$lock"; return 0; }
  while :; do
    [ "$(cat "$lock/pid" 2>/dev/null)" = "$$" ] || { wlog "lock lost, exit"; return 0; }
    files=$(ls "$d"/*.msg 2>/dev/null | sort || true)
    if [ -z "$files" ]; then
      # Release, then read once more: a file queued while this waiter still held
      # the lock saw it held and started none.
      [ -z "${ROOM_RELEASE_PAUSE_S:-}" ] || sleep "$ROOM_RELEASE_PAUSE_S"   # holds the window open for the test
      rm -rf "$lock"
      files=$(ls "$d"/*.msg 2>/dev/null || true)
      [ -n "$files" ] || { wlog "inbox empty, exit"; return 0; }
      mkdir "$lock" 2>/dev/null || { wlog "queue refilled, another waiter holds the lock, exit"; return 0; }
      proc_start $$ > "$lock/start"; echo $$ > "$lock/pid"
      continue
    fi
    info=$(session_of "$sid")
    if [ -z "$info" ]; then
      gone=$((gone+1))
      if [ "$gone" -ge 3 ]; then
        wlog "lane gone, left $(printf '%s\n' "$files" | wc -l | tr -d ' ') queued for its successor"
        rm -rf "$lock"; return 0
      fi
      sleep 1; continue
    fi
    gone=0
    status=$(printf '%s' "$info" | cut -f3)
    at_bound=""
    if [ "$status" = busy ]; then
      acct=$(dirname "$(dirname "$(printf '%s' "$info" | cut -f1)")")
      transcript=$(find "$acct/projects" -maxdepth 2 -iname "$(sid_key "$sid").jsonl" 2>/dev/null | head -n1 || true)
      if [ -z "$transcript" ]; then
        [ -n "$noted" ] || wlog "busy, no transcript found, waiting for a hook"; noted=1
        sleep 1; continue
      fi
      mtime=$(mtime_s "$transcript") || mtime=""
      [ -n "$mtime" ] || { sleep 1; continue; }
      age=$(( $(date +%s) - mtime ))
      if [ "$age" -lt "$STALL_S" ]; then sleep 1; continue; fi
      at_bound="busy with a transcript still for ${age}s"
    fi
    if [ "$hold" -gt 0 ]; then hold=$((hold-1)); sleep 1; continue; fi
    surface=$(cat "$d/.surface" 2>/dev/null || true)
    # The bound covers the status only, never the box: every paste needs an
    # empty box. At the stall bound, or after STALL_S of a box that stays in use,
    # the waiter gives up and the files stay in inbox/ for the lane's next hook.
    if ! prompt_free "$surface"; then
      [ -n "$pnote" ] || wlog "prompt busy ($prompt_why)"; pnote=1
      now_s=$(date +%s); [ -n "$pbusy_at" ] || pbusy_at=$now_s
      if [ -n "$at_bound" ] || [ $((now_s - pbusy_at)) -ge "$STALL_S" ]; then
        wlog "gave up, prompt busy at the bound${at_bound:+ ($at_bound)}, left $(printf '%s\n' "$files" | wc -l | tr -d ' ') queued"
        rm -rf "$lock"; return 0
      fi
      sleep 1; continue
    fi
    pnote=""; pbusy_at=""
    [ -z "$at_bound" ] || wlog "$at_bound, pasting"
    mkdir -p "$d/.pasting"
    batch=""; text=""; n=0
    for f in $(printf '%s\n' "$files" | head -n 10); do
      [ -z "${ROOM_CLAIM_PAUSE_S:-}" ] || sleep "$ROOM_CLAIM_PAUSE_S"   # holds the list-to-claim window open for the test
      mv "$f" "$d/.pasting/" 2>/dev/null || continue
      f="$d/.pasting/$(basename "$f")"
      touch "$f"
      [ -s "$f" ] || { rm -f "$f"; continue; }
      batch="$batch$f"$'\n'; n=$((n+1))
      text="${text:+$text

}$(cat "$f")"
    done
    [ "$n" -gt 0 ] || { sleep 1; continue; }
    wlog "claimed $n"
    rc=0; paste_to "$surface" "$sid" "$text" || rc=$?
    if [ "$rc" = 0 ]; then
      printf '%s' "$batch" | while IFS= read -r f; do rm -f "$f"; done
      wlog "pasted $n"
      fails=0; noted=""
      sleep 2   # the lane's status flips to busy a moment after the paste
    elif [ "$rc" = 2 ]; then
      # The box filled between the check and the paste.
      printf '%s' "$batch" | while IFS= read -r f; do [ -n "$f" ] && mv "$f" "$d/" 2>/dev/null; done
      wlog "prompt busy at the paste, put back $n"
      if [ -n "$at_bound" ]; then wlog "gave up, prompt busy at the bound ($at_bound), left $n queued"; rm -rf "$lock"; return 0; fi
    else
      printf '%s' "$batch" | while IFS= read -r f; do [ -n "$f" ] && mv "$f" "$d/" 2>/dev/null; done
      fails=$((fails+1)); hold=$(( fails < 6 ? (1 << fails) : 30 ))
      wlog "put back $n, paste failed ($(printf "%s" "${err:-no surface}" | tr "\n" " ")), retry in ${hold}s"
      # A surface that refuses this often is gone. The files stay for the lane's
      # hook, and the next send starts a new waiter.
      if [ "$fails" -ge "$PASTE_TRIES" ]; then wlog "gave up after $fails failed pastes, left the queue"; rm -rf "$lock"; return 0; fi
    fi
    sleep 1
  done
}

cmd_say() {
  local to=() wait_min=5 id=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --to) to+=("${2:?--to needs a name}"); shift 2 ;;
      --wait) wait_min="${2:-}"; shift 2; case "$wait_min" in ''|*[!0-9]*) die "--wait needs minutes" ;; esac ;;
      --in) id="${2:?--in needs a room ID}"; shift 2 ;;
      --) shift; break ;;
      -*) die "unknown flag $1" ;;
      *) break ;;
    esac
  done
  local msg="$*"
  [ -n "$msg" ] || die "usage: lc room [--to NAME]... [--wait MIN] [--in ID] [--] MESSAGE"

  local root="" head name from acct; from=$(sender); acct=$(my_account)
  if [ -n "$id" ]; then
    # A follow-up goes by name to lanes the room reached, wherever they run now.
    [ -f "$ROOM_DIR/$id.log" ] || die "no room message $id"
    if [ ${#to[@]} -eq 0 ]; then
      [ -s "$ROOM_DIR/$id.to" ] || die "room $id has no recorded lanes, name them with --to"
      while read -r name; do to+=("$name"); done < "$ROOM_DIR/$id.to"
    fi
    head="[room $id] Follow-up from $from in room $id. Not typed in this chat. Answer in one line through a shell command: lc reply $id \"<answer>\". Never answer in this chat: replies are read with lc room, not here."
  else
    # No lane named: the message is a line in #general, read by every lane there.
    [ ${#to[@]} -gt 0 ] || exec python3 "$SELF_DIR/room-irc.py" say "$msg"
    local root; root=$(git rev-parse --show-toplevel 2>/dev/null) || die "run inside a git repo"
    id=$(date +%Y%m%d-%H%M%S)-$$
    head="[room $id] Ring from $from to this session in $(basename "$root"). Not typed in this chat. Act on it only if it concerns your work. Any answer goes in one line through a shell command: lc say \"<answer>\". Your nick is already in the header; omit your own name from the text. Never answer in this chat: answers are read in the room (lc irc read), not here."
    mkdir -p "$ROOM_DIR"
    [ -n "$(find "$ROOM_DIR/.pruned" -mtime -1 2>/dev/null)" ] || prune
  fi

  local mode why sent=0 failed=0 sent_names="" failed_names="" sids="" pid cwd surface sid err payload lanes new=1 want="" t now gone_sids="" same=""
  [ -n "$root" ] || new=0
  if [ "$new" = 1 ]; then lanes=$(repo_lanes) || exit 1; else lanes=$(others) || exit 1; fi
  [ ${#to[@]} -eq 0 ] || want=$(printf '%s\n' "${to[@]}")
  # A lane the room recorded with a session ID is found by that ID, or by its
  # successor's, under whatever name it has now. Never by the bare name: lc move
  # renames lanes and can hand an old name to another lane. A recorded lane with
  # no live holder keeps its old name and is reported as not live.
  if [ "$new" = 0 ] && [ -n "$want" ] && [ -f "$ROOM_DIR/$id.sid" ]; then
    want=$(printf '%s\n' "$want" | while IFS= read -r t; do
      sid=$(awk -F'\t' -v n="$t" '$1==n {print $2; exit}' "$ROOM_DIR/$id.sid")
      if [ -z "$sid" ]; then printf '%s\n' "$t"; continue; fi
      now=$(holder "$sid" "$lanes" | cut -f1)
      printf '%s\n' "${now:-$t}"
    done)
    # The old name of a gone lane must not match a live lane that took it.
    gone_sids=$(printf '%s\n' "$want" | while IFS= read -r t; do
      sid=$(awk -F'\t' -v n="$t" '$1==n {print $2; exit}' "$ROOM_DIR/$id.sid")
      [ -z "$sid" ] || [ -n "$(holder "$sid" "$lanes")" ] || printf '%s\n' "$t"
    done)
  fi
  while IFS=$'\t' read -r name pid cwd surface sid; do
    [ -n "$pid" ] || continue
    [ -z "$want" ] || printf '%s\n' "$want" | grep -qxF -- "$name" || continue
    [ -z "$gone_sids" ] || ! printf '%s\n' "$gone_sids" | grep -qxF -- "$name" || continue
    # A Claude lane on the sender's own account is reached with SendMessage.
    if [ -n "$acct" ] && [ -f "$acct/sessions/$pid.json" ]; then same+="$name"$'\n'; continue; fi
    [ -n "$surface" ] || { echo "skip $name: no cmux surface"; failed_names+="$name"$'\n'; continue; }
    payload=$(printf '%s\n\n%s' "$head" "$msg")
    mode=$(mode_for "$sid"); why=busy
    # A lane whose box holds text, a dialog or a menu is queued, not pasted into.
    if [ "$mode" = paste ] && [ -n "$sid" ] && [ ! -f "$ROOM_DIR/.noqueue" ] && ! prompt_free "$surface"; then mode=queue; why="prompt busy"; fi
    if [ "$mode" = native ]; then
      if err=$(cmux agent message "$surface" --from "$from" -- "$payload" 2>&1); then
        echo "queued for $name (native bus): awaiting agent receipt."
        sent_names+="$name"$'\n'; sids+="$name"$'\t'"$sid"$'\n'; sent=$((sent+1))
      else
        echo "FAIL $name ($surface): $err"; failed=$((failed+1)); failed_names+="$name"$'\n'
      fi
    elif [ "$mode" = queue ] && queue_msg "$sid" "$surface" "$payload"; then
      echo "queued for $name ($why): not delivered yet; the lane's next tool call, turn end or prompt delivers it. For an idle lane, ring it by SendMessage."
      sent_names+="$name"$'\n'; sids+="$name"$'\t'"$sid"$'\n'; sent=$((sent+1))
    elif paste_to "$surface" "$sid" "$payload"; then
      sent_names+="$name"$'\n'; sids+="$name"$'\t'"$sid"$'\n'; sent=$((sent+1))
    else
      echo "FAIL $name ($surface): $err"; failed=$((failed+1)); failed_names+="$name"$'\n'
    fi
  done <<< "$lanes"

  [ -z "$same" ] || echo "same account, use SendMessage instead: $(printf '%s' "$same" | awk 'NF {printf "%s%s", (n++ ? ", " : ""), $0}')"
  if [ "$new" = 1 ] && [ "$sent" -eq 0 ]; then echo "sent to nobody. $failed failed."; return 0; fi
  # Names can hold spaces (a Codex lane is named by its workspace title), so
  # lists are one name per line in files and ", "-joined on screen.
  local joined; joined=$(printf '%s' "$sent_names" | awk 'NF {printf "%s%s", (n++ ? ", " : ""), $0}')
  if [ "$new" = 1 ]; then
    # A ring's record is one line in the room: #gate for the leash's verdict and
    # queue rings, else #general. The bridge sets LC_ROOM_NOLOG for its own wakes.
    # A gate ring is said by "gate", without its "Entry in <verdicts file>" tail.
    local chan="#general" who="$from" line; line=$(printf '%s' "$msg" | tr '\n\t' '  ')
    case "$line" in gate:*) chan="#gate" who=gate; line=${line#gate: }; line=${line%% Entry in *} ;; esac
    [ -n "${LC_ROOM_NOLOG:-}" ] || [ "$sent" -eq 0 ] || LC_ROOM_FROM="$who" python3 "$SELF_DIR/room-irc.py" ring "$chan" "→ $joined: $line" </dev/null >/dev/null \
      || echo "room: the ring was delivered, its line in $chan was not written" >&2
  elif [ -f "$ROOM_DIR/$id.sid" ]; then
    # Write renamed lanes and successors back, so the room shows who holds
    # each lane now.
    local renamed; renamed=$(while IFS=$'\t' read -r t sid; do
      now=""; [ -z "$sid" ] || now=$(holder "$sid" "$lanes")
      if [ -n "$now" ]; then printf '%s\n' "$now"; else printf '%s\t%s\n' "$t" "$sid"; fi
    done < "$ROOM_DIR/$id.sid")
    printf '%s\n' "$renamed" > "$ROOM_DIR/$id.sid"
    printf '%s\n' "$renamed" | cut -f1 > "$ROOM_DIR/$id.to"
  fi
  [ "$new" = 1 ] || [ "$sent" -eq 0 ] || printf '%s\t%s > %s\t%s\n' "$(date +%H:%M:%S)" "$from" "$joined" "$(printf '%s' "$msg" | tr '\n\t' '  ')" >> "$ROOM_DIR/$id.lex"
  # A named lane that is no longer live (closed, or retired by a successor) is
  # said, not dropped silently.
  local gone; gone=$(printf '%s\n' "$want" | while IFS= read -r t; do
    if [ -n "$t" ] && ! printf '%s%s%s' "$sent_names" "$failed_names" "$same" | grep -qxF -- "$t"; then printf '%s\n' "$t"; fi
  done | awk 'NF {printf "%s%s", (n++ ? ", " : ""), $0}')
  [ -z "$gone" ] || echo "not live: $gone"
  echo "sent to ${joined:-nobody}. $failed failed. id $id"
  echo
  # A ring has no thread to wait on: its answers are lines in the room.
  [ "$new" = 0 ] && [ "$wait_min" -gt 0 ] && [ "$sent" -gt 0 ] || return 0

  # Bounded wait: print each reply as it lands, stop when every reached lane
  # answered since this message. A busy lane answers only after its current turn.
  local deadline=$(( $(date +%s) + wait_min * 60 )) seen n missing
  seen=$(wc -l < "$ROOM_DIR/$id.log" | tr -d ' ')
  local start=$seen
  echo "waiting up to $wait_min min. Ctrl-C stops the wait only; later replies: lc room $id"
  echo
  answered() { tail -n +"$((start+1))" "$ROOM_DIR/$id.log" | cut -f2 | sort -u | grep -cxF -f <(printf '%s' "$sent_names") || true; }
  while [ "$(date +%s)" -lt "$deadline" ]; do
    n=$(wc -l < "$ROOM_DIR/$id.log" | tr -d ' ')
    [ "$n" -gt "$seen" ] && { tail -n +"$((seen+1))" "$ROOM_DIR/$id.log" | head -n "$((n-seen))" | show; seen=$n; }
    [ "$(answered)" -ge "$sent" ] && return 0
    sleep 3
  done
  missing=$(printf '%s' "$sent_names" | while IFS= read -r n; do
    tail -n +"$((start+1))" "$ROOM_DIR/$id.log" | cut -f2 | grep -qxF -- "$n" || printf '%s\n' "$n"
  done | awk 'NF {printf "%s%s", (n++ ? ", " : ""), $0}')
  echo "no answer within $wait_min min from $missing. Later replies: lc room $id"
}

cmd_reply() {
  local id="${1:-}"; shift || true
  [ -n "$id" ] && [ $# -gt 0 ] || die "usage: lc reply ID TEXT"
  # A ring has no thread: its answer is a line in #general.
  [ -f "$ROOM_DIR/$id.log" ] || exec python3 "$SELF_DIR/room-irc.py" say "#general" "$*"
  # One line per reply: the asker counts lines.
  printf '%s\t%s\t%s\n' "$(date +%H:%M:%S)" "$(my_session)" "$(printf '%s' "$*" | tr '\n\t' '  ')" >> "$ROOM_DIR/$id.log"
}

# Anything that starts like a room ID counts as one, so a mistyped ID or a
# file name (ID.log) fails as "no room" instead of going out as a message.
is_id() { [[ $1 =~ ^[0-9]{8}-[0-9]{6}- ]]; }

# lc room: no argument (or "") prints the last lines of #general, one room ID
# prints that thread, anything else sends a message.
cmd_room() {
  local id=""
  # An empty message (lc room "") opens the view like no argument.
  [ $# -eq 1 ] && [ -z "$1" ] && shift
  if [ $# -gt 1 ] || { [ $# -eq 1 ] && ! is_id "$1"; }; then cmd_say "$@"; return; fi
  id="${1:-}"
  [ -z "$id" ] || [ -f "$ROOM_DIR/$id.log" ] || die "no room $id"
  if [ -n "$id" ]; then thread "$id" | show; else exec python3 "$SELF_DIR/room-irc.py" read; fi
}

case "${1:-}" in
  reply) shift; cmd_reply "$@" ;;
  room) shift; cmd_room "$@" ;;
  lanes) others_names=$(repo_lanes) || exit 1; printf '%s\n' "$others_names" | cut -f1 | sed '/^$/d' ;;
  prune) prune ;;
  __live) live ;;
  __lanes) repo_lanes ;;
  __sender) sender ;;
  __queue) id=queue; queue_msg "${2:?usage: room.sh __queue SESSION_ID SURFACE < TEXT}" "${3:?surface}" "$(cat)" ;;
  __start) start_waiter "${2:?usage: room.sh __start SESSION_ID}" ;;
  __deliver) deliver_loop "${2:?usage: room.sh __deliver SESSION_ID}" ;;
  *) die "usage: room.sh room|reply|lanes|prune ..." ;;
esac
