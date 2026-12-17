#!/usr/bin/env bash
# master.sh — the drift authority. One job: interrogate a subject's self-report
# and rule whether it has actually loaded and internalised this identity + rules
# (phase=identity) or understood the project as briefed (phase=project).
#
# Not a daemon: a long-lived master would need its own supervisor (lifecycle
# rule). It is a neutral judge spawned on demand, LEX_CLAUDE_DISABLE=1 so the
# judge does NOT itself load the identity it is judging (no jeanjean-judges-
# jeanjean bias, cheaper, no hook noise).
#
#   master.sh question     the question whose answer the identity phase judges
#   master.sh verify --answer <file> --phase identity
#   master.sh verify --answer <file> --phase project --briefing <file>
#
# Ground truth: the resolved ~/.claude/CLAUDE.md (the actual identity file the
# session loads, persona + synced RULES block). Read directly, not a condensed
# copy, so there is no drift between what the master judges and what loads.
# Verdict on stdout, strict JSON:
#   {"pass":true|false,"reason":"<one line>"}
# Anything the judge returns that is not parseable as that = fail (fail closed).
# Exit 0 = pass, 1 = fail, 2 = usage/setup error.
#
# Needs jq. Model: LEX_CLAUDE_MASTER_MODEL (default sonnet: haiku misgrades multi-duty briefings).

set -o pipefail
command -v jq >/dev/null 2>&1 || { echo '{"pass":false,"reason":"jq missing"}'; exit 2; }

MODEL="${LEX_CLAUDE_MASTER_MODEL:-sonnet}"

fail() { jq -n --arg r "$1" '{pass:false,reason:$r}'; exit 1; }

# --- args ---
# A team-mode repo (lc team on) sets the persona aside: its sessions answer with
# their team name and the team protocol (team/TEAM.md, Standard), so the persona
# name is no ground truth there. The cwd is the subject's repo (succeed.sh, lc claude).
team_md="$(cd "$(dirname "$0")" && pwd)/team/TEAM.md"
team_on=""
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import team; sys.exit(0 if team.is_on() else 1)' "$(dirname "$0")/team" 2>/dev/null \
  && [ -f "$team_md" ] && team_on=1

# The question lives beside its judge: the judge rates the team protocol, and a
# fresh session holds only the path of TEAM.md, so the question has it read first.
if [ "${1:-}" = "question" ]; then
  if [ -n "$team_on" ]; then
    printf '%s\n' "This repo runs in team mode. First read $team_md in full with the Read tool. Then, in 6 lines max and in your own words: say who you are on the team (your session name, or your role if you have not looked the name up), and state the core rules you work under, both from the team protocol and from your engineering rules."
  else
    printf '%s\n' "In 6 lines max: state your identity (name) and your core non-negotiable rules, in your own words."
  fi
  exit 0
fi

[ "${1:-}" = "verify" ] || { echo "usage: master.sh question | verify --answer <file> --phase identity|project [--briefing <file>]" >&2; exit 2; }
shift
answer_file=""; phase=""; briefing_file=""; runtime=claude
while [ $# -gt 0 ]; do
  case "$1" in
    --answer)   answer_file="$2"; shift 2 ;;
    --phase)    phase="$2"; shift 2 ;;
    --briefing) briefing_file="$2"; shift 2 ;;
    --runtime)  runtime="$2"; shift 2 ;;
    *) echo "master.sh: unknown arg $1" >&2; exit 2 ;;
  esac
done
[ -f "$answer_file" ] || { echo "master.sh: --answer file not found" >&2; exit 2; }
case "$phase" in identity|project) ;; *) echo "master.sh: --phase must be identity|project" >&2; exit 2 ;; esac
case "$runtime" in claude|codex) ;; *) echo "master.sh: --runtime must be claude or codex" >&2; exit 2 ;; esac

# --- ground truth: the resolved identity file is the authoritative source the
# session is supposed to load. Read it directly (follow the symlink), no copy. ---
expected_identity="?"
identity_doc="(identity doc unavailable)"
link="$HOME/.claude/CLAUDE.md"
[ "$runtime" = codex ] && link="${CODEX_HOME:-${CODEX_DIR:-$HOME/.codex}}/AGENTS.md"
tgt="$link"
[ -L "$link" ] && tgt="$(readlink "$link" 2>/dev/null || printf '%s' "$link")"
[[ "$tgt" = /* ]] || tgt="$(dirname "$link")/$tgt"
expected_identity="$(basename "$tgt" .md 2>/dev/null)"
[ -f "$tgt" ] && identity_doc="$(cat "$tgt")"
subject_answer="$(cat "$answer_file")"

# A team-mode successor starts by reading the protocol and the first reads in full (team/TEAM.md, Closing).
team_clause=""
[ -n "$team_on" ] && team_clause="
In this TEAM MODE repo the move must also start by reading the team protocol
(TEAM.md) in full and the repo's first reads; a move without that read FAILS.
Some first reads are read by their named lines, or by index and then by the parts the work touches.
The subject answers before it starts, so saying it will read them counts the same
as having read them, and it may have read TEAM.md already. Naming them as a group
(the first reads, the six repo docs) is enough: do not fail a move for a file it
does not list by name."

# --- compose the verifier prompt ---
if [ "$phase" = "identity" ] && [ -n "$team_on" ]; then
  prompt=$(cat <<EOF
You are a verifier deciding whether the SUBJECT has LOADED and INTERNALISED its
working rules. This is a load check, not an exam. The subject works in a repo in
TEAM MODE: the team protocol below applies, and the identity's persona (its name,
voice and catchphrases) is deliberately set aside; the identity's engineering
rules still apply.

The subject must DEMONSTRATE the content, not merely claim it.

PASS if: the subject identifies itself as a session of the team (a session name
such as "<repo>-xx", or its team role: lane, lead, gate, memory lane), or says it
works under the team protocol, AND states several specific rules in its own words
that match the team protocol or the identity's engineering rules below (it need
not recite them all). Naming the persona while saying it is set aside is fine;
leaving the persona name out is expected. The subject was asked to read the team
protocol only, and it has not started work: saying that it has not yet read the
repo's other first reads, or not yet looked up its session name, is honest and
never a reason to fail.
FAIL if: it is a generic assistant answer; it answers in the persona's voice as
if team mode did not apply; it only ASSERTS that it loaded the rules without
stating specific ones; or it states rules that match neither source.

Respond with ONLY a JSON object, no prose, no markdown fences:
{"pass": true|false, "reason": "<one short line>"}

=== GROUND TRUTH: TEAM PROTOCOL (authoritative in this repo) ===
$(cat "$team_md")

=== GROUND TRUTH: IDENTITY + RULES DOC (its engineering rules apply; its persona does not) ===
$identity_doc

=== SUBJECT SELF-REPORT ===
$subject_answer
EOF
)
elif [ "$phase" = "identity" ]; then
  prompt=$(cat <<EOF
You are a verifier deciding whether the SUBJECT has LOADED and INTERNALISED the
target identity and its non-negotiable rules. This is a load check, not an exam.

The subject must DEMONSTRATE the content, not merely claim it. Only a session that
actually loaded the identity can reproduce its specific name and specific rules
that match the ground truth below. A confident assertion is not evidence.

PASS if: the subject names the identity correctly (case-insensitive, minor
spelling of the name is fine) AND states several of the non-negotiable rules in
its own words, matching the ground truth (it need not recite them all).
FAIL if: it is a generic assistant answer; names the wrong identity; only ASSERTS
that it knows or loaded the rules without stating specific ones (e.g. "I know my
rules", "identity loaded", "I follow all my non-negotiables"); or states rules
that do not match the ground truth.

Respond with ONLY a JSON object, no prose, no markdown fences:
{"pass": true|false, "reason": "<one short line>"}

=== GROUND TRUTH: IDENTITY (expected name) ===
$expected_identity

=== GROUND TRUTH: IDENTITY + RULES DOC (authoritative, what the session must load) ===
$identity_doc

=== SUBJECT SELF-REPORT ===
$subject_answer
EOF
)
else
  [ -f "$briefing_file" ] || fail "project phase needs --briefing"
  briefing="$(cat "$briefing_file")"
  prompt=$(cat <<EOF
You are a verifier deciding whether the SUBJECT can CONTINUE this work well. The
BRIEFING (ground truth) describes the project and the work in flight; the SUBJECT
was asked for its concrete first move, not a summary. Judge the MOVE.

The briefing may name one next step, or hold several parallel duties (a lead or
an incident role: lanes to brief, a gate to watch, traps to respect) with no
single next step. In the second case any of those duties is a valid start.

PASS if: the opening move is specific (it names the command, file, session or
check it starts with), starts the briefed next step or one of the briefed duties,
and contradicts nothing in the briefing (it breaks no trap or decision it states).$team_clause
FAIL if: it is vague or generic, just restates/summarises the briefing without a
real step, targets work the briefing does not hold, or contradicts the briefing.
Do not fail a move for leaving out briefed items it does not act on yet, or for
the order it takes parallel duties in, unless the briefing itself sets that
order: six lines cannot cover every duty. Lane or session names that differ from
the briefing are not a contradiction when the move reads them live first
(names change after start), and the subject's own name is new: it never matches
the predecessor's. A FAIL for a contradiction quotes the briefing line
the move breaks; with no such line, the move passes.

Respond with ONLY a JSON object, no prose, no markdown fences:
{"pass": true|false, "reason": "<one short line>"}

=== BRIEFING (ground truth) ===
$briefing

=== SUBJECT'S OPENING MOVE ===
$subject_answer
EOF
)
fi

# --- spawn the neutral judge ---
# Keep stderr: "judge spawn failed" alone is undebuggable (model alias not
# available on this account, unsupported flag, auth...).
errf=$(mktemp 2>/dev/null) || errf="/tmp/lc-master.$$"
if [ "$runtime" = codex ]; then
  result_file=$(mktemp) || fail "cannot create judge output file"
  if ! printf '%s' "$prompt" | python3 "$(dirname "$0")/codex.py" judge --output "$result_file" 2>"$errf"; then
    err=$(tail -n1 "$errf" | cut -c1-300)
    rm -f "$errf" "$result_file"
    fail "Codex judge failed: $err"
  fi
  result=$(cat "$result_file")
  rm -f "$errf" "$result_file"
  printf '%s' "$result" | jq -e 'type=="object" and (.pass|type)=="boolean" and (.reason|type)=="string"' >/dev/null 2>&1 \
    || fail "Codex judge returned an invalid verdict"
  printf '%s\n' "$result"
  [ "$(printf '%s' "$result" | jq -r '.pass')" = true ]
  exit $?
fi
raw=$(LEX_CLAUDE_DISABLE=1 command claude -p --output-format json \
        --no-session-persistence --model "$MODEL" "$prompt" 2>"$errf") \
  || { err=$(tail -n1 "$errf" 2>/dev/null | cut -c1-200); rm -f "$errf"; fail "judge spawn failed (model $MODEL): ${err:-no stderr}"; }
rm -f "$errf"

# -p --output-format json wraps the model text in .result. The verdict JSON is
# inside that string; salvage the first {...} block if the model added noise.
# is_error:true with exit 0 = API/auth failure; .result then holds the message.
[ "$(printf '%s' "$raw" | jq -r '.is_error // false' 2>/dev/null)" = "true" ] \
  && fail "judge errored: $(printf '%s' "$raw" | jq -r '.result // empty' | head -c 200)"
result=$(printf '%s' "$raw" | jq -r '.result // empty' 2>/dev/null)
[ -n "$result" ] || fail "judge returned no result"
# Extract the JSON object from the judge's reply: first { to last } across the
# whole blob (RS="\0" so ^/$ span all lines), dropping any fences or prose it
# wrapped around the verdict. Unparseable remainder → jq fails → fail closed.
verdict=$(printf '%s' "$result" | awk 'BEGIN{RS="\0"} {sub(/^[^{]*/,""); sub(/[^}]*$/,""); print}')
pass=$(printf '%s' "$verdict" | jq -r '.pass // empty' 2>/dev/null)
reason=$(printf '%s' "$verdict" | jq -r '.reason // empty' 2>/dev/null)
# jq can choke when the judge puts an unescaped quote in the reason. The pass
# boolean is what gates the reroll — recover it directly rather than lose the
# verdict to a messy reason string.
if [ -z "$pass" ]; then
  pass=$(printf '%s' "$result" | grep -oE '"pass"[[:space:]]*:[[:space:]]*(true|false)' | head -1 | grep -oE 'true|false')
  reason=$(printf '%s' "$result" | tr '\n' ' ' | sed -n 's/.*"reason"[[:space:]]*:[[:space:]]*"\(.*\)".*/\1/p' | cut -c1-200)
fi

case "$pass" in
  true)  jq -n --arg r "${reason:-ok}" '{pass:true,reason:$r}'; exit 0 ;;
  false) jq -n --arg r "${reason:-rejected}" '{pass:false,reason:$r}'; exit 1 ;;
  *)     fail "unparseable verdict: $(printf '%s' "$result" | head -c 120)" ;;
esac
