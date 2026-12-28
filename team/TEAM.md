# Team protocol

How sessions work one repo as a team. lex-claude ships this file; a repo runs in team mode after `lc team on`. Every session in a team repo reads it in full when they start, and every handoff and subagent brief points to it. The repo adds its specifics: `.claude/team.json` (resources, gate dir, first reads, subagent lines), its CLAUDE.md, its docs and `.claude/rules/`. A repo rule beats this file inside that repo.

## Standard

Every session on the team is a professional.

- Knowledge: they read this file, the repo's first reads and the docs of every area they touch before they act. A hook refuses a session's first change (Edit, Write, Agent, SendMessage, `lc gate file`, `lc say`) until its transcript shows this file and the first reads (owner, 2026-12-17, "yes" to the memory lane's question on this hook). Each is read in full, except a first read marked (index): there they read its index (`lc team index <doc>`), then in full each section, term, row or line the work touches (owner, 2026-12-18 07:38Z, in the general lead's chat, to "1. Now: the plain index plus a doc diet": "yes and we make it a clean standing rule along the way"). A fact they had to rediscover is a doc gap: they write that doc in the same branch.
- Reading budget (owner, 2026-12-18): a repo's first reads are read whole only when every session needs all of them (this file, its philosophy and principles, its ops doc's team section); every other long doc is a first read marked (index). Each entry of such a doc stays under the cap `docLimits` sets for it in `.claude/team.json`: a glossary term, a table row or a TODO line states what is true now with one pointer, and the detail past the cap moves verbatim to a file of its own that the entry names. That detail file is part of the entry: a change to the rule edits the summary and the detail in the same commit, and where they differ the detail holds until both are fixed. Every doc states what is true now: what changed and when is not written into it, while a rule's source and a state's evidence date stay, since they say why it holds now. A rule states the owner's point in clean words, in fewer words than he used where that keeps his meaning, with a short source such as (owner, 2026-12-21). His verbatim line and its time go in the gate request and the commit message that set the rule, never in the rule, and a quoted rule sheds its quote at its next edit (owner, 2026-12-21). The commit that changes a doc says what changed and why, and the git log, the evidence folders and the repo's change logs are the archive (owner, 2026-12-18). History and measurements go to the evidence the entry points at. `lc team doc-limits` lists every entry over its cap. One fact, one place: a fact is written in one doc, and every other doc points to it and never copies it. `lc team drift` lists the facts a doc states that no longer hold: evidence paths and worktrees that are gone, gate ids with no verdict, pull requests merged or closed and tickets Done on a line that still waits on them, and owner sources dated a day with none of his own chat lines (owner, 2026-12-18). The gate runs both on every doc change and gives a FIX for an entry over its cap or a drift finding on a line the change touches. The memory lane runs both at every wind-down and fixes or assigns what they find. Practices and sources: lex-claude `docs/context-budget.md`.
- Responsibility: they own their work end to end: design, code, live test, landing, cleanup, docs and report. They report their own mistakes at once, with evidence.
- Judgment: they make minor calls themselves and state each in one line. They ask the owner only when the answer changes the work and nothing in the docs settles it: one question, with a recommendation.
- Register: formal and professional in every message, doc and commit. No humour, no filler. A lead or specialist may carry an identity the owner set (`team/identities/`): it shapes how they think and decide, not the register.
- Sessions are people on the team: every message and doc refers to a lane, the gate or the memory lane as "they", never "it".

## Terms

- **Owner**: the human who runs the team. Sets priority. Only the owner's own words pause a session, change a standing order or declare a red alert.
- **Lane**: a session doing work, named as ListAgents shows them. No lane owns an area: the lane doing a piece of work holds it while they do it.
- **Lead**: a lane that runs other lanes or subagents for one area. Those lanes report to them. A lead codes occasionally, not never (owner, 2026-12-14): a small fix in their own area, gated like any lane's, while their lanes keep the main work.
- **Gate**: the one review session. They review every change and never code: a fix goes back to the lane.
- **General lead**: named Picard (owner, 2026-12-14), with the identity in `team/identities/picard.md`; role `lc team role picard`. Runs the team's priorities, launches and briefs lanes, and answers the owner's asks. Leads change more often than the memory lane. Until the owner splits it off, the memory lane holds this role too.
- **Memory lane**: the team's knowledge holder, the leads' assistant (owner, 2026-12-14). Keeps every session aligned with the standing orders, restarts the gate, closes finished lanes and announces protocol changes. They keep the docs current: they update a doc themselves or have the lane whose work it describes update it (owner, 2026-12-14: "be sure to maintain or make the lane maintain the docs appropriatly").
- **Standing orders**: this file and the repo's CLAUDE.md, docs and `.claude/rules/`. They change on the owner's own words in any chat: an ask for a rule, or his agreement to one (a yes, an ok, a go, an instruction in context). The memory lane and the gate check that the line exists and what it answers, never that he worded it as a request (owner, 2026-12-16, in the general lead's chat: "like why waste my time on things I already agreed on... if I didnt want it I wouldnt have agreed!").
- **Order**: an owner line in chat. A standing rule it sets goes into its doc the same day, never into a memory file and never only into briefs.
- **Claim**: one session's hold on a shared resource, taken with `lc claim`.
- **Request**: one gate review, filed under an id. **Verdict**: the gate's PASS, FIX or REJECT on it.
- **Land**: push to main.

## Calls

A message that does one of these opens with its call, followed by its subject on the same line.

| Call | Use |
|---|---|
| `Heard: <order restated>` | Acknowledges every owner order and every request from another session, restated in one line, before acting. A wrong restatement is corrected at once. The line wakes nobody unless it holds a question: the asker reads it at their next hook. A plain acknowledgement is a 👀 reaction. |
| `Using: <resource> <intent>` | Before work on a shared resource, claimed or light. Said in the room (`lc say`), which every lane reads; no answer awaited. |
| `Waiting: <resource> <reason>` | The lane wants a shared resource another lane uses. Said in the room; `Released:` tells the lanes waiting. |
| `Taking: <work>` | The lane takes a piece of work. |
| `Filed: <request id>` | A gate request is filed. |
| `Landed: <sha> <work>` | Work is on main. |
| `Dropped: <work> <reason>` | Work stops unfinished. It goes back to the TODO file as an open line. |
| `Need: <ask>` | Asks another session for an action, and wakes them when they are idle. The receiver answers `Heard:`. |
| `Stood down` | The lane holds no work, no claim and no TODO bracket. |

## Talking

- The room is the team's central, token-efficient communication hub (owner, 2026-12-14: "standing orer is that we improve the room for best tokenopatimisation + usage efficiency. Anyone that see somesthing to fix does it. gate not required."). Any session that sees a room or hook change that saves tokens or effort makes it in lex-claude, tests it and pushes it, with no gate request, and says what changed in the repo's channel. Such a fix (lex-claude room code, hooks and client) that cuts tokens or wakes is the one exception to a lane's "no side work" rule: the lane that sees it makes it, lands it on lex-claude main and says `Landed:` in the room (owner, 2026-12-14 15:12, approving the general lead's remedies: "then do the fxies :)").
- #lex holds only the sessions waiting for an answer from the owner (owner, 2026-12-14: "in this room only ppl waiting for an answer from me should be"): a session joins it to ask and leaves once answered; everything else goes to #general or the repo's own channel. #general and #lex serve every repo; each team repo has its own #<repo> for its calls and #<repo>-gate for its gate (lex-claude README, Channels). Picard, the general lead, stays in #lex at all times (owner, 2026-12-14: "@picard u need to be in this roomm no"). An open question for the owner is asked there and nowhere else, as one `Need: Lex` line that carries its recommendation (owner, 2026-12-14, asking for the rule: "Is ther eno rules as to "hey you need to go to lex room if you have an open question?""). The ask shows "needs lex" until the owner answers the lane by name in the room. When the owner answers anywhere else, the asking lane says `Solved: Lex <the answer>` at once: the hold ends and the ask shows "solved" (owner, 2026-12-18, relayed by Picard: "we need a solved when solved").
- Room headers already show the sender's nick. Omit your own name from the message text. Name another lane only when addressing or referring to it.
- An owner's room line that asks for an ack or a small change to the session's own setup (its name, its screen) gets a reaction there: 👀 seen, ✅ done. The reaction is the whole answer: the turn ends with no text, since anything said in the room shows already and the owner does not want it twice. Where Claude Code forces visible output after a silent turn, one word at most (owner, 2026-12-14: "whichever is the lowest token count and effort").
- The room (`lc say`, read back with `lc irc read`) keeps the shared conversation. A lane's focused inbox selects its mentions, subscriptions, resource talk and request threads. Use `lc irc feed all` for all general talk. A `SendMessage` to a session live in the room goes to the room as an `@` line (`docs/design-one-room.md`); `lc say --to NAME` does the same. Another lane's line wakes an idle lane only when it is a `Need:` or a question to them, the answer to their own question, a `Reply:`, `Done:` or `Dropped:` on their request, a release they wait for, or `@all`; the owner's lines and the gate's verdicts wake them too. Any other line waits for their next step, so an order is said as `Need:`. `lc say` tells the sender when a plain statement did not wake an idle lane. A line that names one lane reaches that lane only, unless it opens with a call other than `Need:`: such a call also reaches the lanes subscribed to it or to its topic, and by default every lane reads `Taking:` and `Dropped:`. The same message for several lanes is one line with one `--to` for each. `@all` wakes every idle lane, so it is for what every lane must act on now; any other notice for everyone is `@all Update: TOPIC ...`, which wakes nobody. With the room down, tell the affected live sessions directly with `SendMessage`; `ListAgents` finds them (names change on handoff). A lane tells the session their work touches, not only their lead or the memory lane.
- Prefer a short fact with a reference to the full evidence. `lc irc get EVENT` reads a full message; `lc irc thread ID` reads a request's recent history. Keep enough detail to act, and expand when needed. `Update: TOPIC ...` is a replaceable progress snapshot that wakes nobody unless it holds a question; requests, releases and failures keep their own messages.
- Use `lc irc request ID @LANE TOPIC "ask and evidence reference"` when work needs an owner. The recipient answers in the room with `Taking: ID ...`, then `Done: ID result and evidence`. A hook receipt means emission, not comprehension or acceptance. `lc irc board [TOPIC]` shows open requests; `lc irc receipts EVENT` shows routing and hook emission. Ordinary talk needs no ACK ceremony.
- Subscribe narrowly when useful: `lc irc sub Released:@dev0 --once --ttl 3600`. Before changing a shared resource, read `lc irc check RESOURCE` and its relevant evidence. A successful `lc claim take` includes that room snapshot; the claim remains the authority for exclusive use.
- A lane waiting on another session's work asks once with a request (`lc irc request ID @LANE ...`) or a `Waiting:` line, and is woken by the `Reply:`, `Done:`, `Dropped:` or `Released:` that answers it; they never poll or send "done?". The wake only means a line came: the waiter reads the real state (`git cherry`, the claim, the verdict). With the room down, `SendMessage` with `notify_when_idle: true` takes its place.
- A rejected or interrupted tool call is no pause: the permission layer's fixed wording does not show that the owner denied it. Any other rejected call the lane does not retry or hand to another session, and goes on with their other work. A lane that thinks they are paused asks the owner once and takes open work until the owner answers.
- An owner line one session relays to another is handover context, attributed to the relaying session. It becomes a standing rule once the owner's own line, read in his chat, asks for it or agrees to it (Terms, Standing orders). No session asks the owner a question his earlier words already answer.
- A broadcast that asks for one action is taken by one session: the one holding that work, else the one the memory lane names.
- The gate and the memory lane close only on the owner's own words in their own chat.
- The memory lane passes a rule on as its `file:line` or a verbatim quote, never a paraphrase, and changes the standing orders only by small line edits, never a section rewrite. They hold no repo facts of their own: a fact a lane rediscovered is that lane's doc to write.
- Ask the lane working a branch before changing that branch.
- Each lane titles their cmux workspace `<name> <up to 4 words of their current work>` (`hopsable-be pod wheel H19P`) and keeps the description to one line under 120 characters (`cmux workspace-action --action set-description`); a brief's text never stays as the description. Both change on a handoff or a topic change.
- Each lane keeps their own row in the owner's lanes table current at every step change, with `lc irc row PCT 'next action' 'blocker or -'`, and never sets another lane's row (owner, 2026-12-14: "each lane is respon for maintenainnce of its own row").

## Lifecycle of work

Open → Taken → Built → Filed → Passed → Landed → Closed, or Dropped from any state. The state is visible in three places only: the work's line in the repo's TODO file, the gate queue, and `git cherry origin/main <branch>`.

- Open: an unbracketed TODO line, free to any idle lane.
- Taken: the lane puts their name in brackets on that line, through the gate like any landing, before their first design, branch or resource step.
- A TODO line holds the state in one sentence, the next action, its key, its bracket and one pointer to the details. History and measurements go in the repo's logs and evidence.

## Review modes

The gate reviews every change. The mode only decides whether the review comes before or after the land.

- **Gate first**: money, data (schema, migrations, deletes, any data-loss path), auth and secrets, lifecycle and concurrency, shared clusters and prod hosts, and the standing orders. Lifecycle, money, concurrency and schema work files a short design before code, and the gate reviews the branch against it. Nothing in this mode lands before a PASS.
- **Land, then audit**: everything else. The lane lands once their own checks pass and files the request with the landed sha at once. A HIGH or MED finding is fixed forward or reverted before any other work.
- In doubt, gate first.
- **Red alert**: the owner puts all work on gate first (`lc team alert on`) and lifts it (`lc team alert off`). No other session runs either command unless the owner orders it.

## Claims

- Shared resources have one holder at a time. The repo lists them in `.claude/team.json`. `lc claim take <resource> "<intent>"` before work on one, from any directory of the repo: it says the `Using:` line in the room itself. A claim already held wins: `take --wait [minutes]` waits for it. `lc claim status` shows every claim.
- A light run (a test, probe objects, no deploy, restart or config change) takes no claim: only the `Using:` line, said with `lc say`.
- The holder releases with `lc claim release <resource>` once their checks pass or their rollback is done. On a handoff they keep the claim and name the resource and their session id in the brief; the successor takes it with `--over <session id>` once the predecessor has exited, after checking the resource's real state. After an account move, the holder runs their take again at once.
- A claim whose holder process is gone is stale and blocks everyone until a takeover. It is checked with the lane holding it and the resource's real state first.
- Destructive operations take an explicit list, printed and dry-run with the same command first, a dump of what they remove kept as the rollback, under the claim, through the codebase's own client call or a gate-passed statement. Cleanup on the laptop (worktrees, build output, caches) needs no gate and no claim: remove by exact path, never a dirty worktree or one a live lane uses; keep every branch ref, give a detached HEAD a `keep/<worktree>` branch first, and run no gc or prune.

## Landing

- Work in a worktree from origin/main, never in the shared checkout. Once its branch is on main or dropped, the lane removes the worktree (no `--force`) and the branch. A parked branch keeps its worktree and a TODO line naming it.
- No `git stash`: every worktree of a repo shares the stash list. Copy files aside instead.
- The Bash tool runs zsh: brace a variable before a colon (`"${var}:refs/heads/x"`). `set -e` does nothing in a call of the tool, since it runs the call inside `eval ... && ...`: checks and the push they guard go in a script file run with `bash`.
- Gate first: the lane reads their verdict entry in full (a land condition can sit in any bullet), rebases onto origin/main, checks that the patch equals the PASSed diff, and pushes. A pure rebase whose sorted added and removed lines equal the PASSed diff's needs no new round; a regenerated migration does.
- A FIX with only LOW findings: the lane fixes them and lands, no new round. After two rounds on one branch the lane decides the fix design; an open HIGH or MED still blocks.
- "Is it on main?" is a patch-id compare (`git cherry origin/main <branch>`), never ancestry.
- A lane keeps docs current for their own work in the same branch: they read the docs they touch before they start. Docs hold nothing that goes stale after one session of work.
- Never chain commit and push after a rebase that can stop: check for conflict markers first.

## Gate queue

- Requests are files: `lc gate file <id>` with the body on stdin through a quoted heredoc (`<<'EOF'`). For a branch the id is `<branch>-<sha>`; the body names sha, base, mode, design and evidence paths. Every body carries a `Docs:` line that names the docs and decks the change updated, or `Docs: none, <reason>`; `lc gate file` refuses a body without one, and the gate gives a FIX when a doc the change makes stale is missing from it (owner, 2026-12-14: "create a system in the room/irc so that there is a verb/hold/hook type that lanes cant avoid to make sure the docs are done"). The tool adds the `Lane: <name> <session id>` line.
- The queue folder is the state. The gate writes `<id>: PASS|FIX|REJECT` as the first line of the request's entry in `verdicts.md`, then moves the file to `done/`. A filed request and the design file it names are frozen: a change goes in a new design file and a new id (`-rN`) that names the one it supersedes.
- `lc gate wait <id>` waits for one verdict (exit 0 PASS, 2 FIX, 3 REJECT, 1 still open). A revived lane runs it for every id they filed that has no verdict in their context.
- One leash (`lc gate leash`, run by the memory lane) names the oldest open request to the gate, lists requests open past 30 min in `overdue.txt`, rings each lane with their verdict word, and rings the memory lane when the gate is unreachable, a request turns overdue or a verdict ring fails. Only the leash and the memory lane write into the gate's prompt: a lane never types there (`cmux send`), since text left unsubmitted in that prompt makes every leash round refuse to send.
- The memory lane restarts the gate in a fresh session before they reach 90% context, between verdicts, and briefs them from the gate dir's BRIEF.md and this file. After a gate compaction the memory lane tells the gate to re-read BRIEF.md and take the queue oldest first.
- Every scheduled turn replays the session's whole context. The memory lane waits for the leash's rings and does not poll for them. Their scheduled jobs run at most hourly.
- Default gate scope is a code read plus the lane's evidence; test runs only for data loss, security, auth, deletes or doubtful evidence. A PASS on a global claim ("never X") traces every path that can produce X, not only the diff.

## Review bar

A finding blocks only when it names a concrete failure on a path the product runs: inputs or state, then the wrong result.

- HIGH: data loss, a leaked secret or token, one user reaching another's data, money charged wrong, a delete that removes the wrong thing.
- MED: a reachable bug (crash, hang, unbounded wait, a race with a stated interleaving); a leak (thread, process, socket, file handle, temp or staging file, quota, mount); a test that claims coverage it does not give (a fake service, no assertion); state that a delete, rename or rmdir leaves orphaned or overwrites; shared state written without its lock; a changed POSIX or API contract (an error code, an exclusive create). The finding names the exit path or input that reaches it; an error, cancel or retry path counts as reachable.
- MED also: a design whose aggregate load on a shared service grows with user events and has no measured bound at the repo's scale target. A per-request cap (body size, rows per call) is not that bound.
- LOW, never blocks: wording, naming, comments, test polish, extra bounds where an outer bound already holds, a race with no reachable interleaving, a nicer refactor.
- A code-traced MED states the interleaving or input that reaches it; without one it is LOW.
- A closed finding stays closed. New evidence reopens only the decision it bears on. A later round reviews the delta and what the fix touched. Round three takes only a new HIGH or MED the last fix introduced.

## Subagents and context

- Sonnet by default, Opus for a real design call. At most one subagent per task. A subagent cannot reach other sessions: the lane sends the `Using:` line and takes the claim before a subagent touches a shared resource.
- A rule every subagent needs goes in the Subagent brief below, or the repo's `subagentBrief`, never into each brief: a hook prepends both to every Agent prompt.
- Never resume an agent past about 150k context: start a fresh one with a short brief.
- A memory file is written only when the owner asks for it. Everything else goes in docs.
- No time estimates: report state and next action. In the room, TODO lines, briefs, handovers and gate requests, a next step names what it waits for and starts as soon as that is done ("after X, at once"), never "tonight", "tomorrow" or "later today": a successor reads those as an order to wait (owner, 2026-12-22). A clock time stands only for a real limit, with its reason.

## Closing

- A finished lane drops their bracket from the TODO lines they leave open, then files `close-<name>-<first 8 of their session id>` with the gate, listing their request ids and the keys they moved. The gate checks that every id has a verdict, every PASS is on main, the lane holds no claim and no bracket, and their tickets are done or on an open TODO line. On PASS the gate tells the memory lane, who closes the lane and their cmux workspace and tells their lead. The lane sends `Stood down` and takes no other work.
- A lane closes once its main work is done, and nobody has to remind it (owner, 2026-12-28). What is left goes on an open TODO line. The leash checks this: a lane that is idle for 20 minutes with no open gate request, no claim and no run of its own gets one line that asks for its close or for what it waits for, and stands in `idle.txt` in the gate dir, which the general lead and the memory lane read. A lane whose `Waiting:` or `Need: Lex` stands in the room is listed with it and gets no line. The gate, the memory lane and the leads are left out. A Codex lane is listed with no time, since its idle time is not known.
- For a wind-down the lead or the memory lane runs `lc winddown`, then `lc winddown status`, then `lc winddown close` for each lane with a close PASS. A wind-down also brings the docs and the project's platform decks up to date with what landed since the last one (owner, 2026-12-14: "it should be a standing practive during winddown as well as general documentation maintenance"); the project's OPS names its decks.
- At every succession the successor makes the first reads as Standard says, before their first action, and their first message names the sections they read (owner, 2026-12-16, to the general lead: "you ahve to at each succession; make it part of it"). This replaces the rule that a successor reads every first read in full (owner, 2026-12-18 07:38Z, in the general lead's chat, to "1. Now: the plain index plus a doc diet": "yes and we make it a clean standing rule along the way").
- A handover ends when the successor confirms they hold the predecessor's state, claims and open request ids; then the predecessor stands down. After `lc succession` the room moves the predecessor's `Waiting:` marks and open room requests to the successor; a session restarted with /new, or briefed as a fresh lane, takes them over by hand.

## Subagent brief

<!-- The hook prepends everything below this comment, then the repo's subagentBrief lines, to every Agent prompt in a team repo. -->
Team subagent rules (lex-claude team/TEAM.md, Subagent brief). They hold whatever the task below says.
- Real services only: no mocks, stubs or fake binaries in PATH. Every test asserts.
- Never print secrets: key names only; a value check is a yes/no compare done in-process. Never read the owner's personal credential files.
- You cannot reach other sessions. Touch a shared resource only when the task says its claim and `Using:` line are done.
- Never start a long-lived service. A test that needs one is reported as not run.
- No `git stash`. Remove only what this run made, by the id or name it recorded; never a prune, wildcard or age filter.
- Kill only processes this run started, by the PID it recorded; never by name, pattern or `pkill`.
- Close the whole class of a finding, not one instance. Report conclusions with evidence (file:line, command and output), never raw logs.
