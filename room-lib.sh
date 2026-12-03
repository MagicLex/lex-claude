# Helpers shared by room.sh and room-inbox.sh. Sourced, never run.

# Session ids come in both cases (session files, lineage, transcripts, hooks).
# Every directory and lookup keyed by an id uses the folded form.
sid_key() { printf '%s' "$1" | tr 'A-Z' 'a-z'; }

# BSD date has no %N, so the clock comes from python.
now_ms() { python3 -c 'import time; print(int(time.time() * 1000))'; }
now_ns() { python3 -c 'import time; print(time.time_ns())'; }

mtime_s() { case "$(uname -s)" in Darwin) stat -f %m "$1" ;; *) stat -c %Y "$1" ;; esac 2>/dev/null; }

# Start time of a process. A PID the system reuses has another one.
# lstart follows LC_TIME, so the writer and the reader of a lock must both ask in C.
proc_start() { LC_ALL=C ps -o lstart= -p "$1" 2>/dev/null | sed 's/^ *//; s/ *$//'; }

# True while the waiter that holds inbox dir $1 runs. The lock is a directory
# with the waiter's PID and start time. A lock with no PID yet is a waiter that
# is starting, for one minute.
waiter_alive() {
  local lock="$1/.waiter" pid start
  [ -d "$lock" ] || return 1
  pid=$(cat "$lock/pid" 2>/dev/null) || pid=""
  if [ -z "$pid" ]; then [ -n "$(find "$lock" -maxdepth 0 -mmin -1 2>/dev/null)" ]; return; fi
  kill -0 "$pid" 2>/dev/null || return 1
  start=$(cat "$lock/start" 2>/dev/null) || start=""
  [ -n "$start" ] && [ "$(proc_start "$pid")" = "$start" ]
}
