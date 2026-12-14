# Helpers shared by room-inbox.sh, move.sh and lc winddown. Sourced, never run.

# Session ids come in both cases (session files, lineage, transcripts, hooks).
# Every directory and lookup keyed by an id uses the folded form.
sid_key() { printf '%s' "$1" | tr 'A-Z' 'a-z'; }

mtime_s() { case "$(uname -s)" in Darwin) stat -f %m "$1" ;; *) stat -c %Y "$1" ;; esac 2>/dev/null; }

# Whether the Claude Code input box of cmux surface $1 is empty and ready for a
# paste. Reads the last 40 lines; the box is the LAST pair of full-width rule
# lines (footer lines follow it). Free only when exactly one line sits between
# the rules and it is the prompt glyph and spaces, and the footer shows no vim
# NORMAL or VISUAL marker. Any text after the glyph counts as typed, a greyed
# suggestion included: read-screen returns plain text and cannot tell them apart.
# A failed read is not free. On return prompt_why holds the reason.
prompt_why=""
prompt_free() {
  local screen
  if ! screen=$(cmux read-screen --surface "$1" --lines 40 2>/dev/null) || [ -z "$screen" ]; then
    prompt_why="screen unreadable"; return 1
  fi
  if prompt_why=$(SCREEN="$screen" python3 - <<'PY'
import os, re, sys

lines = os.environ["SCREEN"].splitlines()
# A named session shows its name inside the top rule: "──── hopsable-40 ─".
rules = [i for i, l in enumerate(lines) if l.count("─") >= 20 and re.fullmatch(r"─+( .* ─+)?", l.rstrip())]
if len(rules) < 2:
    print("no input box on the screen")
    sys.exit(1)
top, bottom = rules[-2], rules[-1]
if bottom - top != 2:
    print("the box is not one line (a dialog, a menu or several lines)")
    sys.exit(1)
box = lines[top + 1]
if not box.startswith("❯") or box[1:].strip():
    print("text in the box")
    sys.exit(1)
if re.search(r"--\s*(NORMAL|VISUAL)[A-Z ]*--", "\n".join(lines[bottom + 1:])):
    print("vim is not in insert mode")
    sys.exit(1)
PY
  ); then prompt_why=""; return 0; fi
  return 1
}
