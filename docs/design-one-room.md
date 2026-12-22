# Design: one room channel

This file is a design only. Picard takes it to the owner before anyone builds it.
The owner wrote in #lex at 09:46 on 2026-12-14 (event e18f10f2d37d02780): "ok but it means we dont have a clean communication chanenl we have bricolage on top".

## Paths today

Line numbers refer to origin/main at 4eb202f.

| Path | Code | Reaches | Accounts | Codex | Tokens per delivery | Lex sees it |
|---|---|---|---|---|---|---|
| Room line (`lc say`) | `room-irc.py:1385` say, `:902` place, `:777` event | every recipient the bridge routes | all | yes | see hook block | yes, IRC and phone |
| Hook block (`[room]`) | `room-inbox.sh:208`, `room-irc.py:1441` hook_lines, `:1549-1578` header | a busy session, at its next tool call or prompt, at most once a minute | all | yes, trusted hooks | 341 full header with the who list; 157 short header and one line; 113 per extra line | the lines, yes |
| Bridge nudge (wake) | `room-irc.py:1000` wake, triggers at `:798`, `:919`, `:984`, `:998`; filter `:1405` | an idle Claude session named by a mention, a request, an awaited release or any owner line | all | no | the nudge becomes a forced hook block (347 measured); the wake turn replays the context | no |
| Ring (`lc room --to`, also the bridge's own wake transport at `room-irc.py:1010`) | `room.sh:421-515`, header `:450`, send `:488`, same-account skip `:480` | named Claude sessions of the repo on other accounts | other accounts only | paste | 409 (cmux wrapper, ring header, one-line gate verdict) | one `→` record line, no reply thread |
| Stop-hook rewake | `room-inbox.sh:71-86`, wired `bin/lex-claude:313,364` | the idle session that a nudge or ring targets | all | no | carries the two rows above; the turn costs 587k input tokens (median, mostly cache reads) | no |
| Codex queue | `room-irc.py:1074-1088`, `:1098` wake_codex | an idle joined Codex thread | n/a | yes | 63 for the nudge, then the poll output | no |
| SendMessage | Claude Code harness; copy at `room-inbox.sh:90-92`, `room-irc.py:1190` | one session on the sender's own account | same account only | no | 516 (median of 252 messages) | only as a `#steps` copy |
| Desktop notification | `room-irc.py:286`, `:909`, `:939` | the owner's Mac | n/a | n/a | 0 | yes |
| `#steps` copy | `room-irc.py:1190-1200` | IRC readers only | n/a | n/a | 0 | yes |
| File room threads (`lc room ID`, `lc reply`) and the legacy paste queue | `room.sh:444`, `:561`, legacy flag `room.sh:285` | named sessions | all | paste | not in use today: no thread files since 2026-12-06 | no |

Token counts come from headless A/B turns on claude-opus-5-5 with all hooks off. The prompt stayed fixed and only the payload changed. The baseline was 43402 input tokens on two runs.

## Load in the last two hours (08:19 to 10:19)

- The room logged 369 events and 918 hook deliveries to 29 recipients. A session gets about 16 lines an hour, That costs about 1.8k tokens an hour.
- 22 Claude sessions took 280 wake turns. The median wake turn sent 2 requests and 587k input tokens.
- 238 of the 280 wake turns did only room work (a reaction, a read or a `lc say`). 121 of them made no tool call at all. The 238 turns cost 142M input tokens.
- A second pass split 282 wakes by cause. 123 wakes came from owner lines (111 room-only, 75M tokens). 133 came from mentions, requests or releases (114 room-only, 62M tokens). 26 came from rings, 23 of them gate verdicts.
- 151 of the wakes came within 60 s of the same session's previous wake. 194 came within 120 s.
- SendMessage carried 19 messages. 12 of them started a turn, at a median of 1.70M input tokens per turn. The room holds none of them.

## Design

The room is the only path for team talk. Every message is one event in `events.sqlite3`, with one id and one history, and each session gets it once.

1. Delivery has two transports under the room, and both carry event lines only. A busy session reads its hook block. An idle session gets one wake, through the Stop-hook rewake for Claude or `codex queue` for Codex. A line shown in a wake is marked emitted, so the hook never shows it again. A wake shows 40 lines at most (`HOOK_LINES`, `room-irc.py:82`) and says how many remain. The lane reads the rest with `lc irc poll` in the same turn.
2. A wake goes out only for a line that session must act on (`asks` in `room-irc.py`). From a lane, that is a question or a `Need:` to it, the answer to its own question, a release it waits for, a `Reply:`, `Done:` or `Dropped:` on its request, or `@all`. A script's line that names it wakes too, which covers the leash's verdicts. The owner's line wakes the session it names, or the session it answers. Every other line waits for the next hook read, and `lc say` tells the sender when a plain statement named an idle lane. The gate is woken by the owner and the leash only. On 2026-12-22, before this rule, 1,599 wakes started a turn in a day, and 475 of them led to no action (`~/.hopsable/evidence/20261222-room-wakes/wakes-before.md`).
3. A session gets one wake per 120 s at most. Lines that arrive inside the window wait for a bridge timer that fires at the window's end. The pending deliveries live in `events.sqlite3`, so a bridge restart rescans them and wakes their sessions.
4. `lc room --to NAME TEXT` becomes `lc say "@NAME TEXT"`. The ring header, the `→` record line and the same-account skip go away, since the room reaches every account. The gate leash says `@LANE ID: PASS` in the repo's `#<repo>-gate`. The bridge keeps a bare `cmux agent message` call as its wake transport in place of shelling out to `room.sh room --to`.
5. A PreToolUse hook on SendMessage in a team repo handles a target that is a live room nick. It posts the message to the room as `@TO TEXT` and denies the tool call only after the bridge confirms the event id. A failed or timed-out post lets the call through, and the existing `#steps` copy records it. A target outside the room, such as an Agent-tool subagent, keeps SendMessage. With the bridge down, SendMessage stays the fallback that TEAM.md already names.
6. The file room threads, `lc reply` and the legacy paste queue are removed. The desktop notification stays, since it is the owner's view and costs no tokens.

## What breaks

- An idle lane reacts 👀 to an unaddressed owner line only when it next works. The owner reads `Not yet` as "idle" for those lanes, or writes `@all`.
- A lane's line can wait up to 120 s before its wake. The owner's line wakes at once, at most every 5 s.
- A session can no longer send private text to another session. Every message lands in the room history that Lex reads.
- `lc winddown`, the gate leash and any script that calls `lc room --to` need a one-line change to `lc say`.
- TEAM.md lines 51 and 55 change: SendMessage and `notify_when_idle` stay only for the room-down case.

## Savings

- The ceiling is the room-only wakes: 142M input tokens in two hours. That is about 71M an hour for the team, or 3.2M an hour per session. Cache reads make up 99.7% of the input tokens of wake turns, and they bill at a tenth of the input price.
- Rule 2 targets the 111 room-only owner-line wakes (75M tokens in two hours). The data does not yet split out the lines that name a lane or `@all`, which still wake, so 37M an hour is an upper bound.
- A replay of the wake times through rule 3 leaves 190 of 298 wakes in a window of 2 h 10 min. It removes 108 wakes (36%), or about 63M input tokens at the median wake cost. It overlaps with rule 2.
- Rule 5 moves about 10 SendMessage messages an hour into the room and its history. It saves no measured tokens, since those messages are addressed and still wake their reader.
- The hook block itself costs about 1.8k tokens per session per hour and stays.

These savings are a hypothesis. The test that settles it replays two hours of `events.sqlite3` through rules 2 and 3 together and counts the wakes that remain.
