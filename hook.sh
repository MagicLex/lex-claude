#!/usr/bin/env bash
# SessionStart hook — loads global identity + project docs into context.
# Wire it via ~/.claude/settings.json (see README).
# Kill switch: LEX_CLAUDE_DISABLE=1 → exit early without touching context.
# Heartbeat: writes ~/.claude/lex-claude/.last-hook (epoch) on successful run, for outside observability.

[ "${LEX_CLAUDE_DISABLE:-}" = "1" ] && exit 0

SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
LEX_CLAUDE_CONTEXT_MODE="${LEX_CLAUDE_CONTEXT_MODE:-full}"

# After an auto-compaction Claude Code reruns SessionStart with source=compact and
# has already reloaded CLAUDE.md. A short rebrief replaces the full bundle: the
# summary can drop rules and live state, so the session rereads both from source.
source=""
sid=""
if [ ! -t 0 ]; then
  read -r source sid < <(python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("source") or "-", d.get("session_id") or "-")' 2>/dev/null)
fi
if [ "$source" = compact ]; then
  [ -f "$SELF_DIR/etat.sh" ] && bash "$SELF_DIR/etat.sh" start
  dir="${CLAUDE_PROJECT_DIR:-$PWD}"
  printf '\n===== rebrief after compaction =====\nThe summary can drop rules and state. Before the next step:\n'
  if python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import team; sys.exit(0 if team.is_on(sys.argv[2]) else 1)' "$SELF_DIR/team" "$dir" 2>/dev/null; then
    printf -- '- Reread %s in full, then %s, and the docs of the area you work in.\n' \
      "$SELF_DIR/team/TEAM.md" "$(cd "$dir" && python3 "$SELF_DIR/team/team.py" first-reads 2>/dev/null | paste -sd ';' - | sed 's/;/; /g')"
    printf -- '- Read live state from its source: `lc claim status`, `lc gate wait <id>` for each request you filed with no verdict in context, `git status` in your worktree.\n'
    role=$(cat "$(git -C "$dir" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)/lc-team/roles/$(printf %s "$sid" | tr a-z A-Z)" 2>/dev/null)
    [ "$role" = gate ] && printf -- '- As the gate: reread %s/BRIEF.md and its newest handover, then take the queue oldest first.\n' "$(cd "$dir" && python3 "$SELF_DIR/team/team.py" config gateDir 2>/dev/null)"
    printf -- '- Tell your lead any rule or state the summary lost. Register formal; your name is the one ListAgents shows.\n'
  else
    printf -- '- Reread the project docs your current work touches, in full.\n- Read live state (git status, running jobs) from its source, not from the summary.\n'
  fi
  printf '\n---\nOpen with one line: the état, then the next step.\n'
  sh -c 'date +%s > "$1"' sh "$HOME/.claude/lex-claude/.last-hook" 2>/dev/null || true
  exit 0
fi

# Global ~/.claude/CLAUDE.md is auto-loaded into context by Claude Code itself
# (the `claudeMd` system-reminder). Re-dumping it here only inflated the hook
# output past the truncation limit, which cut off the acknowledgement
# instruction at the bottom. Skip it; just name it so the ack can reference it.
if [ "${LEX_CLAUDE_RUNTIME:-claude}" = codex ]; then
  printf '\n===== global identity =====\nGlobal Codex AGENTS.md is already loaded in context.\n'
else
  printf '\n===== global identity =====\nGlobal ~/.claude/CLAUDE.md is already loaded in context (no need to re-read).\n'
fi

# Session état: active identity (verifiable fact) + live git. Injected before the
# docs so a truncated bundle still carries the state. Succession happens live
# near the token limit (succeed.sh).
ETAT_SH="$SELF_DIR/etat.sh"
[ -f "$ETAT_SH" ] && bash "$ETAT_SH" start

# Team mode (lc team on): the repo's sessions work as one team under team/TEAM.md.
TEAM_DIR="$SELF_DIR/team"
team_on=""
team_reads=""
if python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import team; sys.exit(0 if team.is_on(sys.argv[2]) else 1)' "$TEAM_DIR" "${CLAUDE_PROJECT_DIR:-$PWD}" 2>/dev/null; then
  team_on=1
  team_reads=$(cd "${CLAUDE_PROJECT_DIR:-$PWD}" && python3 "$TEAM_DIR/team.py" first-reads 2>/dev/null)
  alert=""
  [ -e "$(git -C "${CLAUDE_PROJECT_DIR:-$PWD}" rev-parse --path-format=absolute --git-common-dir)/lc-team/alert" ] \
    && alert=" RED ALERT is on: every change goes gate first until the owner lifts it."
  printf '\n===== team mode =====\nThis repo runs in team mode. Read %s in full now, then the repo'"'"'s first reads (%s). Each is read once: skip every one whose text this conversation already holds.%s\nRegister: formal and professional. The global identity'"'"'s persona, voice, name and catchphrases do not apply in this repo; its engineering rules do. Your name is the one ListAgents shows. No language drip.\n' \
    "$TEAM_DIR/TEAM.md" "$(printf '%s\n' "$team_reads" | paste -sd ';' - | sed 's/;/; /g')" "$alert"
fi

# Claude Code shows a SessionStart output over ~10,000 chars only as a 2 KB
# preview plus a file path, so an oversized bundle silently drops every doc.
# Each file goes in whole while it fits the budget; the rest are listed by path
# for the session to read when its work touches them.
# Codex takes the bundle as one command argument, which Linux caps at 128 KiB.
if [ "${LEX_CLAUDE_RUNTIME:-claude}" = codex ]; then BUDGET="${LEX_CLAUDE_HOOK_BUDGET:-100000}"; else BUDGET="${LEX_CLAUDE_HOOK_BUDGET:-9000}"; fi
case "$BUDGET" in *[!0-9]*|"") BUDGET=9000 ;; esac
used=600  # état, language and the closing lines
skipped=""

project_files="CLAUDE.md"
if [ "$LEX_CLAUDE_CONTEXT_MODE" != "lite" ]; then
  project_files="$project_files docs/PHILOSOPHY.md docs/PRINCIPLES.md docs/CONTEXT.md docs/INVARIANTS.md docs/OPS.md docs/TODO.md"
fi

for f in $project_files; do
  p="${CLAUDE_PROJECT_DIR:-$PWD}/$f"
  [ -f "$p" ] || continue
  size=$(wc -c < "$p" | tr -d ' ')
  if [ $((used + size + 40)) -le "$BUDGET" ]; then
    printf '\n===== %s =====\n' "$f"
    cat "$p"
    used=$((used + size + 40))
  else
    skipped="$skipped $f"
  fi
done

LEX_CLAUDE_CLI="$SELF_DIR/bin/lex-claude"
[ -x "$LEX_CLAUDE_CLI" ] || LEX_CLAUDE_CLI="$HOME/.claude/lex-claude/bin/lex-claude"
if [ -x "$LEX_CLAUDE_CLI" ]; then
  ref=$("$LEX_CLAUDE_CLI" init claude)
  if [ $((used + ${#ref} + 40)) -le "$BUDGET" ]; then
    printf '\n===== lex-claude commands (lc) =====\n%s\n' "$ref"
    used=$((used + ${#ref} + 40))
  else
    printf '\n===== lex-claude commands (lc) =====\nRun `lc init claude` for the lc command reference before using an lc command.\n'
  fi
fi

LEX_CLAUDE_LANG_FILE="$HOME/.claude/lex-claude/.lang"
if [ -f "$LEX_CLAUDE_LANG_FILE" ]; then
  lang=$(cat "$LEX_CLAUDE_LANG_FILE" 2>/dev/null | tr -d '[:space:]')
  case "$lang" in
    en) printf '\n===== language =====\nRespond in English.\n' ;;
    fr) printf '\n===== language =====\nRespond in French.\n' ;;
  esac
fi

if [ -n "$skipped" ]; then
  printf '\n===== docs to read now (too large for this hook) =====\n'
  for f in $skipped; do
    label=$(printf '%s\n' "$team_reads" | awk -v f="$f" '$1 == f { print; exit }')
    printf -- '- %s/%s\n' "${CLAUDE_PROJECT_DIR:-$PWD}" "${label:-$f}"
  done
  printf 'Read these now with the Read tool, each in full or only the part named, before your first change; skip every one whose text this conversation already holds. In a team repo the first-reads guard refuses a change until TEAM.md and the first reads are read.\n'
fi

# The ack is an état readout the user can falsify at a glance, not ceremony.
# identity/rules loading is verified live (the master + the
# `lc claude` pre-flight), and work is handed to a fresh, verified successor near
# the token limit rather than persisted to a drift-prone file.
if [ -n "$team_on" ]; then
  printf '\n---\nRules and docs above are loaded; do not recite them and do not list them back. Open with the état instead, formally: your session name and team role, the live git line (flag the identity block if it reads BROKEN / unmanaged / none), then the next step you propose, 3 lines max.\n'
else
  printf '\n---\nRules and docs above are loaded; do not recite them and do not list them back. Open with the état instead: name the active identity from the live block (flag it if it reads BROKEN / unmanaged / none) and the live git line, then the next step you propose, 3 lines max.\n'
fi

sh -c 'date +%s > "$1"' sh "$HOME/.claude/lex-claude/.last-hook" 2>/dev/null || true
