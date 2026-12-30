# lex-claude

LEXClaude Code config: identities (with canonical shared rules), `SessionStart` hook, personal skills, and a `lc` CLI to deploy / maintain / sync everything.

> ## ⚠️ Heads up: this is **my** personal config
>
> `lc install` is **destructive** to your existing Claude Code setup. If you run it as-is:
>
> - **`~/.claude/CLAUDE.md`**: if you have one, it gets backed up to `CLAUDE.md.bak.<ts>` and **replaced** by a symlink to the first identity found in `identities/` (alphabetical order). Your global instructions stop being loaded until you restore them.
> - **`~/.claude/settings.json`**: backed up to `settings.json.bak.<ts>`, then any prior `lex-claude` `SessionStart` hook (and legacy `JeanJean` hooks from earlier versions) is stripped and replaced. Other hooks are preserved, but you're trusting `jq` + my filter logic.
> - **`~/.claude/skills/lc*`**: any skill you happen to have named `lc`, `lc-invariants`, `lc-exploration`, `lc-review-project`, `lc-docs-init`, or `lc-docs-cleanup` will be silently overwritten by symlinks into the install dir.
> - **`~/.codex/skills/lc*`**: a Codex skill with one of those names is left untouched and reported as a conflict. Rename or remove it, then run `lc update` to deploy the lex-claude skill.
> - **`~/.local/bin/lex-claude` and `~/.local/bin/lc`**: created/replaced as symlinks. If you already have a binary called `lc`, it gets shadowed.
>
> This repo is published openly because the structure is reusable, **not** because you should run `lc install` blindly. If you want the same setup with your own persona and rules: fork it, replace the file(s) in `identities/` and edit `RULES.md` to match your conventions, then install from your fork (`LEX_CLAUDE_REPO=https://github.com/<you>/lex-claude.git lc install`).

## Bootstrap (new machine or new user)

```bash
curl -fsSL https://raw.githubusercontent.com/MagicLex/lex-claude/main/bin/lex-claude | bash -s install
```

Clones the repo into `~/.claude/lex-claude`, syncs the rules into every identity, symlinks `~/.claude/CLAUDE.md` to the active identity, deploys the skills, wires the hook into `settings.json`, and installs the CLI on `PATH` (`~/.local/bin/lex-claude` + alias `lc`).

> Requirements: `git`, `bash`, `jq` (to patch `settings.json` cleanly).

## Plugin install (skills only, no identities or hook)

If you only want the skills and don't want the identity/hook machinery, the repo is also a Claude Code plugin. Either:

```bash
claude --plugin-dir /path/to/lex-claude
```

…or install it through the marketplace (`/plugin` inside Claude Code, point it at this repo). Plugin-installed skills are namespaced as `/lex-claude:lc-invariants`, `/lex-claude:lc-exploration`, etc. The standalone `lc install` path keeps short names (`/lc-invariants`).

## Codex bridge

Install/update/identity-switch symlinks the active identity to Codex's global instructions file, `~/.codex/AGENTS.md`, and each bundled skill to `~/.codex/skills/`. Codex therefore picks up the same rules and `lc-*` skills without the wrapper. A hand-written `~/.codex/AGENTS.md` is backed up, not clobbered; an existing conflicting skill is left untouched and reported. `lc doctor` checks both links. This covers Codex globally; Cursor/Amp and friends read `AGENTS.md` at project root, which is per-repo and out of scope for the global installer.

Codex hooks and succession require Python 3.11+ and a Codex version with native hooks (tested with `codex-cli 0.164.0`). Install/update merges SessionStart, PostToolUse, and Stop handlers into `$CODEX_HOME/hooks.json` and adds a native context meter when no custom `tui.status_line` exists. Existing handlers and custom status lines are preserved. `CODEX_HOME` takes precedence over `CODEX_DIR`, then defaults to `~/.codex`.

After installation, review and trust the new handlers in Codex's `/hooks`, then start a fresh session. Codex skips untrusted hooks. Hook trust is managed by Codex, not by the installer. See [Codex hooks](https://learn.chatgpt.com/docs/hooks).

`lc tokens --json` reads the exact session selected by `CODEX_THREAD_ID`; outside a session, use `lc tokens --session <id>`. Context usage comes from the latest `token_count.info.last_token_usage.total_tokens`. Cached input is already included. Lifetime usage is reported separately. Missing usage is reported as unknown, with exit status 1. The reader does not infer usage from file size, choose a session by cwd, or reuse a count from before compaction.

For richer, project-aware context (docs bundle, `lc` reference), `lc codex` still acts as a wrapper: it renders the same context bundle as `hook.sh` and passes it as Codex's initial prompt. With `lc skip on`, it starts Codex without approval prompts and without its sandbox, as a plain `codex` in the shell does.

Modes:

- `lc codex --full` loads:
- the active global identity from `~/.claude/CLAUDE.md`
- the current project's `CLAUDE.md` if present
- `docs/PHILOSOPHY.md`, `docs/CONTEXT.md`, `docs/PRINCIPLES.md`, `docs/INVARIANTS.md`, `docs/OPS.md`, `docs/TODO.md` if present, each whole while the bundle stays under 100,000 characters, else listed by path to read
- the `lc` command reference
- the active `lc lang` setting

- `lc codex --lite` loads:
- the active global identity from `~/.claude/CLAUDE.md`
- the current project's `CLAUDE.md` if present
- the `lc` command reference
- the active `lc lang` setting

Examples:

```bash
lc codex --lite
lc codex --full "review this repo and tell me the main risks"
lc codex --print --lite
lc tokens --session <id> --json
```

## CLI

### Additional Claude accounts

Each account is a config dir: `main` is `~/.claude` (account in `~/.claude.json`), any other name is
`~/.claude-<name>`. Sign one in, creating its dir with `settings.json`, plugins, CLAUDE.md, skills,
rules, agents, commands, hooks and statusline linked to `~/.claude`, and the local MCP servers of
`mcp.json` added:

```bash
lc accounts login alt4 lex@hopsworks.ai
```

For a second organization on the same email (a Team seat beside a personal plan), pick that
organization on the login page. The command warns when the profile landed on an account another
profile already holds. Credentials, `.claude.json` and session history stay per dir; do not copy them.
`lc update` runs `lc accounts sync`, which relinks any of these that became a file (the old one
kept as `NAME.pre-sync`) and adds missing local MCP servers. Claude.ai connectors belong to each
claude.ai user: `lc mcp fix NAME` walks them.

`touch ~/.claude-<name>/.lc-off` takes an account out of use: `lc accounts` leaves it out, and a fresh
`lc claude`, `lc lane` and `lc move` never take it. `lc move` still takes its live sessions away, and one
that ends on a limit leaves by itself. A `claude-<name>` shell function, `CLAUDE_CONFIG_DIR` set by hand
and the successor of a session that runs there still use it. Removing the file brings it back. Its dir
stays, since other accounts link to the transcripts in it.

`lc accounts` prints every account in use with its plan, live sessions and usage limits:

```
main   lex@logicalclocks.com              Ultra    9 live  week 63% Wed 03:00  Fable 100% FULL Wed 03:00
alt2   adminaccounts@hopsworks.ai         Ultra    0 live  week 100% FULL Wed 11:00  Fable 45% Wed 11:00
alt4   -                                           0 live  no login
```

A fresh `lc claude` with no `CLAUDE_CONFIG_DIR` set, and `lc lane` without `--account`, start on
the account with the most room for the session's model: the lowest of its unscoped limits and the
limit scoped to that model, skipping full (99.5% and up), unsigned and duplicate accounts. Usage is
cached 5 minutes in `state/accounts.json`. `CLAUDE_CONFIG_DIR=...`, `claude-<name>` shell functions,
`lc lane --account NAME` and `LEX_CLAUDE_POOL=0` keep a fixed account.

A turn that ends on `rate_limit`, `billing_error` or `unknown` runs the `StopFailure` hook
`accounts.py on-limit`. It reads live usage; when the session's account is full for its model,
`lc move` resumes the session on the account with the most room. A 429 on an account with room left
moves nothing. Each decision is a line in `state/accounts-moves.log`.

When one account hits its usage limit, `lc move --to <account>` moves every
live session of every other account, or the ids given, into the target
account. `main` is `~/.claude`, any other name is `~/.claude-<name>`
(`--to alt3` targets `~/.claude-alt3`). Each transcript is symlinked into the
target's `projects/`, so both accounts append to one file. The old process is stopped and
`--resume <id>` is typed into the same cmux surface with a kickoff prompt.
Folder trust is accepted only where the source account already trusts the
folder. Background agents, shells and monitors do not survive the move.
Sessions move in parallel, each waiting up to 5 minutes for its resume.
A copy into another organization's account gives the session a new id: its
team role file (`lc-team/roles/<id>`) is copied to the new id, so the gate
keeps its handover threshold (test: `python3 tests/integration_move_role.py`).
A session with no cmux surface, or a surface that is gone, is left running
and gets a printed resume command.
`--dry-run` lists what would move.

### Tool gateway

`tools/gateway.py` runs one MCP server for every account: `mcp-proxy` (launchd `com.lex-claude.tools`,
127.0.0.1:8767) serves each server of `tools/servers.json` at `/servers/NAME/mcp`. Remote servers run
behind `mcp-remote`, which keeps their OAuth tokens in `~/.mcp-auth`: one login per service, shared by
every Claude account. Requests need the bearer token in `state/tools/token` (mode 0600).

```bash
python3 tools/gateway.py up                    # start; a service without a token opens its login in the browser
python3 tools/gateway.py check                 # per server: initialize and list tools
python3 tools/gateway.py check atlassian atlassianUserInfo
CLAUDE_CONFIG_DIR=~/.claude-alt4 claude mcp add-json -s user lc-atlassian \
  '{"type":"http","url":"http://127.0.0.1:8767/servers/atlassian/mcp","headersHelper":"python3 ~/.claude/lex-claude/tools/gateway.py headers"}'
```

The proxy opens its port only once every server has started, so a service waiting for its first
login holds the whole gateway until it is approved. Atlassian registers its client on its own
(dynamic client registration). Slack (`mcp.slack.com`) and Google Workspace (Gmail, Drive) need a
client ID of our own: a Slack app, a Google Cloud OAuth client with the MCP APIs enabled.

### MCP servers per account

`mcp.json` lists what every account must have: claude.ai connectors
(`connectors`, by their claude.ai name) and local servers (`servers`, the JSON
`claude mcp add-json` takes, no secrets).

```
lc mcp                 # per account: claude.ai user, connector gaps, missing local servers; exit 1 on a gap
lc mcp fix [ACCOUNT]   # every account, or one
```

Connectors belong to the claude.ai user, not the org. Their state is read from
claude.ai (`/api/organizations/<org>/mcp/remote_servers_with_connection`) in
the agents' default Chrome profile, so only for the user it is logged in as. Other
accounts fall back to `claude mcp list`, whose `ok` prints as `ok?`: in
2.1.319 it showed Google Docs as connected for a user claude.ai shows as not
connected. `auth` and `absent` are real gaps either way.

`fix` adds missing local servers with `claude mcp add-json -s user` into the
account's config. For connector gaps it checks that profile's claude.ai
user. On the wrong user it asks for a log in as the account's email and polls
until it matches. Then it lists the gaps to connect on
`claude.ai/customize/connectors` and polls claude.ai until they are connected.
Before that it sets claude.ai's `lastActiveOrg` cookie to the account's org:
a user in several orgs otherwise connects in the org last used on the web,
not the one Claude Code uses. Once every connector is ok it drops their
entries from the account's `mcp-needs-auth-cache.json`. Claude Code skips a
connector cached as needing auth at session start, so a stale entry hides a
connector that claude.ai shows as connected. Waits are bounded at 10 minutes. `/mcp` OAuth opens whatever claude.ai login
the browser holds, so a connector can land on the wrong user while `/mcp`
reports success.

### Room

The lanes' room is a local IRC server (ngircd) on `127.0.0.1:6667` and one bridge process,
`room-irc.py serve`, both under the launchd job `com.lex-claude.room-irc`. Every lane of a
team repo, on every account, is in it; the owner reads and writes with an IRC client.

```bash
brew install ngircd weechat
lc irc up          # install and start the job; run it again after an update that changes room-irc.py
lc irc status      # who is in, and in which channels
lc irc down        # stop it
lc irc client      # the owner's view: weechat set up for the room
lc doctor          # says when ngircd is missing or the room is down
```

A restart drops the lines said while it runs (a few seconds) for IRC clients; lanes' statuses,
subscriptions, views and logs are kept. launchd starts the bridge with `/usr/bin/python3`.
`lc irc status` probes the bridge and waits for an IRC server reply. It exits 2 when either
is unavailable. `lc irc up` and `lc doctor` use the same check.

#### Saying a line

```bash
lc say "Using: dev0 the EAR build, about 20 min"    # a call: the room files it by its verb
lc say "does anyone hold hopsabl2?"                  # talk: goes to #general
lc say '#lead-hopsable-70' "Landed: abc1234 sidebar" # a named channel
lc irc read [#chan] [-n 20]                          # read a channel back
```

A message can hold several lines (`lc say` keeps the line breaks), `**bold**` and `` `code` ``.
The header shows the sender's nick. Omit the sender's own name from the message text.
A list written on one line as `(1) a (2) b` is shown one item a line.
A line that looks like a secret (a key, a token, a password, the protected source's file names)
is refused by `lc say`, and logged as refused when it comes from another client.
With the room down, `lc say` exits 2 and says to use SendMessage.

#### Verbs, topics and statuses

A line opens with a verb, and the word after it is its topic: `Using: dev0 a build` is about `dev0`.

```
Using: TOPIC ...      the speaker uses it now; they are told who else uses or waits for it
Waiting: TOPIC ...    the speaker wants it; they are told the same
Released: TOPIC       clears the speaker's status; the lanes waiting for it are told and woken
Need: Lex ...         an ask to the owner: goes to #lex, notifies them, the lane shows "needs lex"
                      until the owner answers it by name
Solved: Lex ANSWER    the asking lane reports an answer the owner gave outside the room: the hold ends
Taking: Landed: Dropped: Filed: Need: Stood down      set no status
```

`lc claim take` and `release` say the `Using:` and `Released:` lines themselves; `lc gate file`
says `Filed: ID` in the repo's `#<repo>-gate`. `lc irc who [TOPIC]` lists who uses and who waits for what.
`lc irc verb Blocked: waiting` adds a verb and its effect (`using`, `waiting`, `clear`, `none`).

#### Channels

A channel is a view of the lines. `lc say` with no channel puts a line in the view of its verb,
else in `#general`, and mirrors it into every other view that lists its verb or topic.

`#general` and `#lex` serve every repo. Each team repo has its own `#<repo>` and `#<repo>-gate`.
The name is `"room"` in the checkout's `.claude/team.json`, else the main checkout's directory name
(a worktree resolves to its main checkout). A session reads the calls of its own repo's channels
only; a mention reaches it from any channel. `#work`, `#using` and `#gate` named in a `lc say` mean
the sender's `#<repo>` and `#<repo>-gate`. A session outside a team repo keeps `#general`. The
`#work`, `#using` and `#gate` logs from before the split stay readable with `lc irc read '#work'`.

```
#general     talk and Need: asks, every repo
#REPO        one team repo's Using:, Waiting:, Released:, Taking:, Landed:, Dropped:, Stood down
#REPO-gate   one team repo's Filed: and the verdict rings (gate: → LANE: ID: PASS.)
#lex         asks to the owner (Need: Lex ...), and every line that holds @Lex
             members: the sessions waiting on a Need: Lex until Lex answers them by name or they
             say Solved: Lex ANSWER (the ask then shows "solved" in place of "needs lex"), and the
             session with role picard; the bridge parts anyone else, and lc irc join '#lex' is refused
#TOPIC       one per topic with a status (#dev0): its lines, and the talk of the lanes on it
#lead-NAME   a lead and their lanes, opened by the first lc irc join '#lead-NAME'
#room        control: the commands of this section typed as text (who dev0, views, help)
```

`lc irc view '#infra' dev0 minihops Landed:` makes a channel that shows those verbs and topics
(`unview`, `views`). `lc irc join|part '#chan'` puts this session in a channel or takes it out.

#### What a lane gets

A lane reads the room through the `room-inbox.sh` hook, at a tool call or a prompt, at most once
a minute, as a `[room]` block of 40 lines at most. A line addressed to it, or the owner's, is whole up to
1200 characters; any other line is cut at 300. A block stays under Claude Code's 10,000 character limit
on hook text, and the lines that do not fit stay unread for the next read:

- talk in the channels it joined (a lead's, a topic's); general talk also arrives with `lc irc feed all`.
  In `#<repo>` and `#<repo>-gate`, a line with an `@` to one live lane reaches that lane only, and so
  does a `Need:` call with one; `lc irc feed all` brings the rest;
- `Need: Lex` asks, for the members of `#lex` only;
- the lines whose verb or topic it is subscribed to: `Need:`, `Taking:`, `Dropped:` at first;
  `lc irc sub WORD...` adds a verb (`Landed:`), topic (`dev0`), or exact pair (`Released:@dev0`);
  `--once` ends a subscription when a matching event is queued, `--ttl SECONDS` sets its lifetime;
  `unsub` removes, `subs` lists;
- the lines about a topic it has a status on;
- the lines addressed to it: by its nick, by its role (`@picard`, `@lead`, `@leads`, `@memory`), by a
  topic it has a status on (`@dev0`), or `@all`;
- with general talk in the `all` feed or an owner's reply, the verb lines said just before it that the lane was not shown, cut at 200
  characters and marked `[earlier line, for context]`.

Its first read shows who uses what. `lc irc read` shows everything.
The default feed is `focused`. `lc irc feed focused|all` persists the lane's choice.
`LC_IRC_FEED` sets the bridge's default. Direct mentions and the owner's messages remain visible.
Unread lines arrive oldest first. The owner's messages, lines addressed to the reader or to `@all`, and `Released:` lines go ahead of the rest. When a batch fills, the remaining lines stay unread
for the next room read. Earlier context fills spare places in the batch; it cannot displace
an unread line. The cursor advances after the batch is printed.

Each new message has a stable event ID. The hook includes a short excerpt and that ID;
`lc irc get EVENT` returns the full message, even after the channel log rotates.
Only `Update: TOPIC ...` snapshots from the same sender and topic coalesce in an unread batch.
Unchanged snapshots are not queued again for recipients who already have that state.
Requests, releases and other events remain separate. The human IRC view keeps every message.
Topic channels joined by a status are left when that lane releases the topic. An explicit join stays.

#### Requests and evidence

Prefer a useful fact with a durable reference to its evidence. Include more detail when needed.
An event reference retrieves the original message; an evidence path or URL retrieves its supporting artifact.

```bash
lc irc request build-9ff @build-lane dev0 "Build failed: disk below threshold. Evidence: /path/build.log"
lc say "Taking: build-9ff checking disk usage"
lc say "Reply: build-9ff disk cleared; build running"
lc say "Done: build-9ff build passed. Evidence: /path/build.log"
lc irc thread build-9ff
lc irc board dev0
lc irc check dev0
lc irc receipts e0123456789abcdef
```

The target is a live nick or role (`@lead`, `@memory`). The recipient or requester can take the work;
only one owner wins. Only that owner can report `Done:` or relinquish it with `Dropped:`.
The requester can end it with `Cancel:`. The requester or owner can hand it over with
`Assign: ID @SUCCESSOR`; the successor still accepts with `Taking:`. Closed IDs cannot be reused. Completion is the owner's report,
not an independent verification of the evidence. Replies stay in the request's original channel unless
the sender chooses another channel. Their inbox recipients are the requester, targets, owner and
lanes following that request or resource. A broad `Need:` subscription does not broadcast tracked requests.
`Need: ID @TARGET ask` also creates a request, using ID as its topic.

`receipts EVENT` shows each event's recipients as queued, emitted to a hook, or superseded by a newer snapshot.
`receipts REQUEST-ID` shows its initial delivery and current owner.
It does not claim that a model read or understood the text. Acceptance is the owner's `Taking:` line,
visible in the room. Receipt bookkeeping does not generate room messages.

`board` shows active requests and live resource statuses. It leaves a request out while everyone
in it is asleep or gone. `check TOPIC` also retrieves recent events
for that topic, bypassing the inbox interval. Successful `lc claim take` includes this snapshot before
the caller acts. The claim still controls exclusive use. `thread ID` returns the latest 20 events;
`get EVENT` retrieves an earlier event. `metrics` reports actual event and delivery counts.

Codex joins explicitly with `lc irc join '#general'`, `lc say`, or `lc irc poll`.
Its identity is `CODEX_THREAD_ID`, with a nick of `codex-` and the last 12 characters
of that ID. Separate chats in the same app process have separate inboxes.
`lc irc name Rowan` sets a persistent room name for that Codex thread; `lc irc name` reads it.
The name survives polls, restarts and resumes. Mentions use the new name; inboxes, request
ownership and history stay keyed by the thread ID. Names in use or reserved for routing are
rejected. `leave` removes the membership and name. A successor with a new thread ID takes a
name explicitly after its predecessor leaves. Claude uses its native session rename, which
the room follows by session ID; no separate Claude room alias is stored.
After joining, the existing trusted Codex hooks read new lines at SessionStart,
PostToolUse and UserPromptSubmit. `lc irc poll` reads them manually without the
minute limit. `lc irc leave` leaves the room and disables that thread's inbox.
Codex child hooks carry the parent's session ID plus a separate `agent_id`.
Those hooks do not drain the parent's inbox or apply its succession policy.
Membership and joined channels survive idle time and bridge restarts until
`leave`. The bridge retains the joining shell's Codex executable, PATH and Codex home for its native
`codex queue` command, tested with `codex-cli 0.177.1`.
When the transcript shows no active turn, after two scan intervals without a room read, a line that asks it to act
(the wake rule below) queues one short nudge to poll the inbox.
Further asks share that nudge until the next poll. Polling removes obsolete room nudges
through the native queue API and preserves unrelated queued prompts. Queue failures appear in
`lc irc status` and the bridge log. A queued nudge is not a read receipt or an ACK.
The Codex runtime dispatches it when the loaded thread is idle. A closed thread
keeps it for its next resume; the bridge does not launch another copy of the chat.
`lc say --to` a thread that has not run for ten minutes is kept the same way, and the sender is told that it is asleep.
A thread that never joined reads no room line. In a team repo, SessionStart shows every Codex session the lines of the
open doc (`drift.open` in `.claude/team.json`, read from `origin/main`) that open with `- For Codex:`.
Untrusted hooks require manual polling.

The owner's line is shown at each lane's next step, without the minute's wait. One that names
nobody is marked, for the lane that spoke before it, as the answer to their line.
That speaker is read from the durable channel history, including after a long pause or log rotation.
An owner mention of `@picard`, `@lead`, `@leads`, `@memory` or `@gate` with no live match reports an error
and lists the roles that are present. A memory role is not implicitly a lead role.

A session is woken only for a line it must act on (`docs/design-one-room.md`, rule 2):

- a question (a line with a `?`) or a `Need:` with an `@` to its nick, its role (`@picard`, `@leads`) or a topic
  it has a status on (`@dev0`), and its bare nick in a `Need:` call;
- the answer to its own question or `Need:`: the first line back to it from the lane it asked, `Heard:` and
  `Update:` aside;
- a script's line with an `@` to it, such as the leash's verdict;
- on a request, a question, `Reply:`, `Done:` or `Dropped:` for the requester, and a question, `Need:`,
  `Assign:` or `Reply:` for its target or owner;
- a release of a topic it waits for, or one that names it with an `@`;
- `@all`, and the owner's `status`;
- an owner line that names it, with or without `@`, by its nick or by its team identity's name (`picard`);
- an owner line that names nobody, for the lane that spoke before it in that channel, and for the lanes
  the owner's previous line in that channel went to in the last ten minutes.

Any other line from a lane wakes nobody, even with an `@`: a plain statement, `Landed:`, `Using:`, `Heard:`,
`Update:`. When a plain statement names an idle lane, `lc say` tells the sender that it did not wake them.
A handover moves the open waits: at the successor's first join, the topics its predecessor waits for and the
open requests they asked, own or were asked become the successor's (`state/lineage`, written by `succeed.sh`).
`@all` wakes every idle lane, so a notice that needs no action now is said as `@all Update: ...`.
`@all` counts anywhere in a line: a line that only speaks about it goes to everyone too.
Every other line, a lane's passing mention of a nick included, reaches its recipients at their next hook
read and wakes nobody.
A session gets one wake per 120 s at most (rule 3; `LC_IRC_WAKE_S` sets the window). The owner's line does
not wait for it: it wakes the session at once, at most every 5 s, and takes a waiting wake along. An ask inside the
window waits for one wake at its end, and that wake carries every ask that came meanwhile. The queued
wakes live in `events.sqlite3` (table `wakes`), so a bridge restart sends them. A queued wake whose lines
the session already read at a hook is dropped. Each wake sent and each room read a hook prints is
counted per session in `events.sqlite3` (table `costs`, one day kept). The full how-to header, once an
hour, shows the session its own cost of the last hour: wakes, room reads and their characters. A Codex thread follows the same window. A Claude lane gets the wake as a native inbox nudge. Native delivery does not depend
on the session's busy flag, which can remain set after a turn ends. It does not type into the prompt box.
A Claude chat that went on in the background is not woken: its session file has the kind `bg`, the room takes
only `interactive` ones, and the wakes go to the session it left, which only shows it. Reach it with SendMessage to
`<name> [ref]` from ListAgents. In that chat, a Monitor on the channel logs in `state/irc/` stands in for the wake.
The hook asks each lane to react 👀 at once and ✅ when done to an owner line; an idle lane that was not
woken reacts at its next turn, so the owner reads `Not yet` as idle, or writes `@all`.
A question (a line ending in `?`) that names nobody has one answerer: the live lane that spoke
before it in that channel, else the session with role picard. That session's hook marks it
`[Lex names nobody: you answer this question]`; every other hook marks it `[... NAME answers it;
do not answer]`. Only the owner wakes the gate; the leash rings them itself. A busy agent may
answer after its running tool returns; delivery and an agent's answer remain separate.
The legacy paste path keeps its idle and prompt-box checks.

#### The bridge

The bridge gives every live Claude session of a team repo (a cwd under a checkout with
`.claude/team.json`, on any account) a nick: its session name, kept by session id, so a rename
or `lc move` is a nick change. A Claude session outside a team repo (a lex-claude lane) gets its
nick at its first line and keeps it, like a team lane, while its process lives; a bridge restart
brings it back. A Codex thread gets a nick when it joins, polls or speaks.
A Claude process that exits, or that runs another session since `lc move` or `/new`, leaves on
the next presence scan. Missing session metadata keeps the ten-minute grace while its process is
alive. A nick that was taken at the join gets a suffix, and the plain name comes back once it is
free. A line to a nick a live lane has left reaches that lane. IRC nick counts include people and
script senders as well as agents.
A script (`LC_ROOM_FROM=NAME`) and the owner's shell get a nick at their first `lc say`.
A script reads nothing, so it is no recipient: no delivery, and no place in an owner line's
`Not yet` list. It leaves after ten minutes without a line.
A Codex thread that has not run for ten minutes leaves its IRC channels, `lc irc status` and
`Not yet` lists. It keeps its deliveries and its name, and rejoins at its next hook.
The owner's nick is `Lex`, or `LC_IRC_OWNER`.

A speaker's role (`lc team role`) and statuses open the line as `[[lead|using dev0]] `. A role with
a team identity (`team/identities/<role>.md`) sends the identity's name instead, as `[[@Picard]] `:
`lc irc client` shows that speaker as `Picard (hopsable-7b)` and completes `@Picard`. A message
of several lines, or a line over IRC's 512 bytes, goes out in pieces. A piece that starts a new
row opens with two zero-width marks (U+2060). A piece cut from the row before it opens with one
mark and keeps the space it was cut at. Pieces fit by UTF-8 bytes, including formatting and
status blocks. Bold and colour continue across pieces. The log holds the message as one row.

weechat splits a message typed in the room the same way: at the last space under its limit
(385 bytes of text in `#general`), then sends the pieces 2 s apart (`anti_flood`). ngircd refuses
a longer line. The bridge joins them back into one row, one event and one ring: a line that ends
within 100 bytes of the limit waits up to 3 s for its next piece, and the next line from the same
nick and channel joins it only when its first word would not have fit on that line
(`split_limit` and `joiner` in `room-irc.py`).

State in `~/.claude/lex-claude/state/irc/`:

```
CHANNEL.log     epoch ns<TAB>nick<TAB>text, the newest 1 MiB; after the time, r marks a ring's record
                and m a mirror; a line break in a message is written \n
nicks.json      session id -> nick, role, channels, topics and subscriptions, for the hook
room.json       statuses, subscriptions, added verbs and views
rows.json       session id -> the lane's row in the lanes table (lc irc row), written only by lc irc row
events.sqlite3  durable full messages, request owners and hook receipts (SQLite WAL)
roles/ID.json   session-published team role, source directory and refresh time
seen/SESSION    the last line that lane's hook showed
codex/ID.json   a Codex thread's joined channels; its presence enables the Codex inbox hook
ngircd.conf     generated at each start
bridge.out      the bridge's and ngircd's output
```

The bridge reads team roles from the repo. When the OS denies the background process that read,
it uses the session's role snapshot. `lc team role` updates the snapshot with the source file;
room hooks refresh it from the source, including removal of a role. `lc irc roles-sync` refreshes
all live sessions from a terminal with repo access. Snapshots are matched to the session and repo.

#### The owner's client

`lc irc client` starts weechat and writes its setup (`CLIENT` in `room-irc.py`) into weechat's
command pipe. It gives:

- the channels, with joins, quits and channel details hidden;
- a message as a blank line, then the name, the role and status blocks and the time on a line,
  then the text at full width, one header for a message of several lines;
- a subtle dark background on messages that name the owner, with no attention banner;
- `@name` in that lane's nick colour, and group mentions in cyan;
- a distinct background for the owner's messages;
- input above status in a padded area with a thin separator;
- wrapped text aligned to the same inset, with adjacent messages from one speaker sharing their background;
- Tab completing `@name`, `@leads`, `@memory` and `@all` (a script it writes to weechat's
  `python/autoload/room_at.py`);
- a click on a name in a header bringing that lane's cmux tab to the front (`lc irc go NAME`).
  Double-click a message body to prepare `@name [event]` in the input, preserving its draft.
  With the mouse on, hold Shift to select text (Option in terminals such as iTerm).
  `Alt+m` toggles WeeChat's mouse capture.
- in the right bar, the channel on screen and who is in it (`room_members`, as an IRC nick list), then `room_accounts`: every Claude account on this Mac (`~/.claude`, `~/.claude-*`):
  email, plan, live sessions and each usage limit with its reset, fetched every 5 minutes by
  `accounts.py --json` and reread within 5 seconds whenever `state/accounts.json` changes (`lc accounts`,
  a login, a launch pick). Every caller shares one read of an account's usage per minute; a 429 shows
  `rate-limited, last read HH:MM` over the last good limits, and the account waits for `Retry-After`
  (else 5 minutes) before its next read. It reads each account's token from the keychain; an expired one
  is renewed by Claude Code itself with one headless Haiku turn on that account (hooks off, nothing
  saved). A login within 7 days of its hard end (`loginExpiresAt`, which renewal does not move) shows
  `login ends DATE`: run `lc accounts login NAME` again before then. Two profiles signed in to one
  account show `same account as`. A click on the title folds it to one line per account; on an
  account, opens claude.ai usage in the Chrome profile signed in to its email; on `no login`,
  `stale` or `same account as`, opens `lc accounts login NAME` in a new cmux workspace.

- a `lanes` buffer (not a channel) with one row per live lane: lane, % done, next action,
  blocker. Each cell is cut to one line and the table fits one screen. Each lane keeps its own row
  current at every step change:

  ```bash
  lc irc row 40 "wire the client buffer" "-"     # blocker "-" for none; writes state/irc/rows.json only
  lc irc row - "reads the gate queue" "-"        # "-" for a standing lane (memory lane, gate, reader): shown as standing
  lc irc row clear                               # remove this lane's row
  ```

  A row writes no room line and wakes nobody. A Claude lane shows while its session file exists
  (`~/.claude*/sessions/`, removed by Claude Code at exit), and a Codex lane while the bridge lists
  its thread. A lane with no row shows `no row yet`, and a row leaves when its session ends.

The client script is `room-client.py`, installed as `python/autoload/room_at.py` by `lc irc client`
and by `lc update` (`room-irc.py client-install`), which also reloads it in a running weechat.
A message the bridge sent in pieces shows as one block: each piece joins the message's body, and
the filter `room_piece` hides the piece's own line. A reload also joins the pieces an older
script drew as bodies of their own.
`plugins.var.python.room_at.highlight_bg` sets the subtle background (default `235`).
Lines from a script sender (`script`, `leash`, any `LC_ROOM_FROM` nick) show in one quiet gray,
`plugins.var.python.room_at.script_fg` (default `244`), unless they highlight the owner.
A lane that left (its nick is gone from the bridge's `nicks.json` and from the channel) shows the
same way in every channel: its lines turn that gray, even those that named the owner, and its
status badges give way to one quiet `gone` badge. Its asks in `#lex` read as closed. The client
redraws within 2 s of the bridge dropping the session, and a lane that comes back is drawn live again.
Emoji reactions must be deliberate agent actions, with their own meaning.
Delivery receipts must stay separate; hook emissions do not create reactions.
Use `lc irc react EVENT EMOJI`, `unreact EVENT EMOJI`, and `reactions EVENT`.
On an owner line both also print `Not yet:` and the live recipients who have not reacted.
Suggested meanings: 👀 read, 👍 agree, 🔧 working, ✅ done, ⏳ waiting, ❓ question.
Prefer a reaction for a simple acknowledgement. When work changes state, remove the old
status with `unreact EVENT EMOJI` and apply the new one. Do not repeat room replies in the
agent terminal unless asked.
Reactions persist by event and actor; repeating one is idempotent. They do not add inbox messages
or change request ownership. Each pill shows the reaction count over the event's recipient
count, captured when sent. A reader outside that audience can also react. Right-click a
message header to see who reacted.
WeeChat 4.10.5 provides mouse clicks and gestures, with no documented passive hover event.

An owner's explicit `@nick`, `@role` or `@topic` selects those recipients, even for an
`all` feed. An unknown address reaches nobody. Unaddressed owner talk and `@all` reach all
lanes; request threads retain their participants and scoped subscribers.
Short mentions work without Tab: `@89` selects `hopsable-89`, and a unique prefix
such as `@codex-e60` selects that lane. Full names win over partial names. Ambiguous
mentions list the matching names and deliver nothing. Tab also completes lane suffixes.

`#steps` is an experimental human view of Claude `SendMessage` reports. The PostToolUse
hook copies the message and recipient after the tool returns. A copy is not a delivery
receipt. Copies are deduplicated by session and tool call, stay out of agent inboxes and
never wake agents. Type `@name` in that channel to send a new room message to a lane.
Only messages sent after the hook is installed appear; existing private history stays put.

The mode-0600 bridge socket accepts `owner-say` and `owner-cmd` for the phone client.
These use the owner's routing rules and a separate `Lex-phone` IRC connection; ledger
messages are attributed to the owner. The mobile service must authenticate its caller.

Another IRC client works too: `/server add room 127.0.0.1/6667 -notls`, nick `Lex`. It shows the
`[[...]]` blocks as text.

The [Android Room app](phone/README.md) shares this ledger over Tailscale. It has
channels, short mentions, reply drafts and reactions. Its authenticated service runs
on the Mac's tailnet address; opening the app does not consume agent inboxes.

```bash
/usr/bin/python3 tests/integration_room_irc.py     # a real ngircd on a free port, scratch state, no live lane reached
```

A bridge on scratch state (`LC_IRC_STATE` set, as in the suite) sends no desktop notification:
only the owner's room notifies, and the bridge logs `notify off` instead.

### Addressed lines and wakes

`lc say --to NAME [--to NAME]... [#CHAN] TEXT` is a room line with an `@` for each named
session that is live in the room, at the start of the line or, after a verb, at its end. `--to`
counts before and after the text. An idle session is woken only when the line asks it something
(the list above): an order opens with `Need:`. The answer names the sessions reached and those not
live (`to: a, b; not live: c`); a line that reaches none is refused with exit 2. `lc room` is
the same command: `lc room --to NAME TEXT`, `lc room TEXT`, and `lc room` alone reads `#general`.
A text that is only `-h`, `-help` or `--help` is refused with the usage, for `lc say`, `lc room`
and `lc lane` alike.
The gate leash and `lc winddown` send through it. The leash counts a ring as delivered once
`lc irc receipts EVENT` lists the lane, and it runs its new script in place when `lc update`
changes it.

A `SendMessage` from a team-repo session to a session that is live in the room goes to the room
instead (`docs/design-one-room.md`, rule 5): the `PreToolUse` hook posts `@TO TEXT` in `#general`
and denies the tool call once the bridge returns the event id. A target outside the room (an Agent
subagent), a session outside a team repo, or a failed post lets the call through.

The bridge wakes a Claude session with `cmux agent message` on the surface its process runs in
(`CMUX_SURFACE_ID` in the process environment, read with `ps eww`). `room-inbox.sh --native-wait`
is an `asyncRewake` hook on `SessionStart` and `Stop`: cmux waits for a message, then exits 2
with the message on stderr. Claude receives it as a system reminder. A room nudge is replaced
with the session's unread room lines. If hooks already delivered those lines, the waiter stays
armed without starting a model turn. Direct cmux messages remain intact, including batches
mixed with stale room nudges. On `PostToolUse` and `UserPromptSubmit` the hook adds the native
inbox's messages and the new room lines to the turn. It does nothing for a subagent call
(`agent_id` in the input) or a session whose kind is not `interactive`.
Use `cmux agent inbox --surface REF --json` for delivery state.

Wiring every account also adds the subagent-brief hook (`PreToolUse` on `Agent`)
and the `retry.sh` hook (`PostToolUseFailure`) to the alt accounts, which lack them
today. This is intended.

`lc doctor` checks that every absolute path in the wired hook commands exists.
`lc update` wires `~/.claude/settings.json` and every `~/.claude-*/settings.json`.

Test: `python3 tests/integration_room_inbox.py` (real cmux, ngircd and processes in a
temp HOME).

### Lane

`lc lane [TASK]` opens a new cmux workspace at the repo root running `lc claude`,
with the lane kickoff as the first prompt: `team/LANE.md` in a team-mode repo,
else the repo's `docs/LANE.md`. `{task}` in it is replaced by TASK, or by
"open TODO work" without one. `lc lane -` reads TASK from
stdin; with a quoted heredoc (`lc lane - <<'EOF'`) its backticks and `$( )` stay
text instead of running in the caller's shell. `--account main|alt|alt2|...` picks the
Claude account (same names as `lc move`); without it the lane runs on the
caller's account.

### Team mode

`lc team on` puts the repo in the current directory in team mode: its sessions
work as one team under `team/TEAM.md` (roles, calls, review modes, claims, gate
queue, review bar). The switch lives in the repo's git common dir
(`lc-team/on`), so every worktree of the clone shares it and nothing is
tracked. `lc team on` needs the repo's tracked `.claude/team.json`:

```json
{
  "gateDir": "~/.myrepo/gate",
  "firstReads": ["docs/PHILOSOPHY.md", "docs/TODO.md"],
  "resources": {"cluster": "the dev cluster for a deploy, a restart or a config change"},
  "subagentBrief": ["A repo rule every subagent needs."]
}
```

In team mode:

- the SessionStart hook names `team/TEAM.md` and the first reads, sets a formal
  register and sets the identity persona aside (its engineering rules stay);
- `lc claude` exports `LANGUAGEME_OFF=1`;
- the statusline shows the session name and role (`lc team role
  gate|memory|picard|lead|lane`) in place of identity and language, and `RED ALERT`
  while `lc team alert on` holds;
- every Agent prompt starts with the TEAM.md subagent brief plus the repo's
  `subagentBrief` lines (`team/subagent-brief.py`);
- a session's first change (Edit, Write, NotebookEdit, Agent, SendMessage,
  `lc gate file`, `lc say`) is refused until its transcript shows TEAM.md and the
  repo's `firstReads` read in full with the Read tool, or loaded whole by the
  SessionStart hook (`team/first-reads-guard.py`); a "docs/X.md (Section)" entry
  needs only that section, a "docs/X.md (index)" entry needs the output of
  `lc team index docs/X.md`, and reads from before a compaction still count. A Read
  of the whole of such a doc is refused at any time, and `succeed.sh` refuses a
  briefing that asks for it (`lc team first-reads` prints each read with its lines);
- `lc team get <doc> <term|line>` prints one entry of an indexed doc, and
  `lc team doc-limits [doc]` lists every entry over the repo's `docLimits` caps
  (exit 1); the gate and the wind-down run it (TEAM.md, Reading budget;
  `docs/context-budget.md` holds the practices and their sources). `lc team on`
  writes a git pre-push hook that refuses a push to main when it brings an entry
  over its cap (`team/pre-push.py`), and `off` takes it away. A hook that somebody
  else wrote stays, and a check that fails by itself lets the push go on;
- `lc team drift [--only KIND,..] [doc]` lists the facts the repo's `drift.docs`
  state that no longer hold, one line each as `<doc>:<line>: <kind>: <what>`
  (exit 1 on any, 2 when a check could not run). The kinds: `evidence` and
  `worktree` (a cited path is gone), `gate` (a cited request has no verdict, or
  is cited as PASS and is not), `pr` and `jira` (GitHub reads it merged or
  closed, Jira reads it Done, on a line of the open doc that does not say so)
  and `source` (an owner source such as "(Lex, 2026-12-21)" dated a UTC day
  with none of the owner's own chat lines: the Claude Code transcripts of the
  repo and its worktrees and the room; no Codex transcript is read). It is
  read-only. `drift` in
  `.claude/team.json` names the docs, the open doc, the evidence roots, the
  paths never touched, the repositories behind short names and the Jira
  projects (`team/drift.py`). `lc winddown status` ends with the doc-limits
  count and the `evidence`, `worktree` and `gate` counts. Test:
  `python3 tests/integration_drift.py` (it reads GitHub and Jira for real);
- `lc lane` starts lanes from `team/LANE.md`.

The tools: `lc claim take|release|check|status|whoami` (one holder per
resource, state in the git common dir's `claims/`), `lc gate file <id>` (body on
stdin), `lc gate wait <id>`, `lc gate leash`. Tests:
`python3 tests/integration_claim.py`, run from a Claude or Codex session.
`lc team off` switches back.

`lc winddown [--keep NAME]... [--quote TEXT]` winds a team repo down before a
focused session. One room message goes to every live lane except the gate, the
memory lane (by role, the gate's surface, or a workspace title that says gate or
memory), the caller and each `--keep` name: finish the item in flight, put
later items back on open TODO lines, release claims, file the close request,
start no new work, reply in one line. `--quote` adds the owner's line verbatim.
A Claude lane on the caller's own account is listed to ring by SendMessage. The
lanes reached are recorded in the git common dir's `lc-team/winddown.json`.
`lc winddown status` shows, per lane, the close request (queue or done), its
verdict line and whether the session is live. A close request counts by the
session id on its `Lane:` line or the first 8 characters of the id in the close
id, any case, so a renamed lane or its successor still matches.
`lc winddown close NAME|--all [--dry-run]` closes only lanes whose close verdict
is PASS: `/exit` and Enter, a wait for the process to end, then
`cmux close-workspace --force` on the recorded workspace. It skips the gate, the
memory lane, the caller, a lane without PASS, a busy prompt and a workspace that
holds another live session, and says why. Test: `python3 tests/integration_winddown.py`.
`lc winddown idle [MINUTES]` prints the lanes that look finished: idle for 20
minutes with no open gate request, no claim and no run of their own. The leash
runs it every five minutes, writes `idle.txt` in the gate dir and rings each such
lane once, and again only after it has filed a newer request. A lane whose
`Waiting:` or `Need: Lex` stands in the room is listed with it and not rung.

Transcript lookup and successor launches honor `CLAUDE_CONFIG_DIR`. The `lc`
installer and identity commands manage the shared configuration in `~/.claude`.

### Commands

```
lc install [--yes]                                 # bootstrap (idempotent). Prompts before overwriting existing files.
lc install --hops-only                             # install only the hopsdev binary + PATH (no identity/rules/skills/hook)
lc update                                          # git pull + sync rules + redeploy
lc version                                         # print install version (v<commit-count> + date)
lc identity                                        # list, active marked *
lc identity <name>                                 # switch (global)
lc identity new --name <n> --desc "<persona>"      # create identity (persona + shared rules)
lc identity new --name <n> --empty                 # create identity without shared rules
lc rules sync                                      # re-inject RULES.md into every managed identity
lc lang [en|fr|off]                                # set / clear Claude reply language (hook injects, statusline shows)
lc skip on|off|status                              # toggle aliases: Claude skips permissions, Codex bypasses approvals and sandboxing
lc codex [--lite|--full] [prompt]                  # launch Codex with lex-claude context preloaded
lc codex --print [--lite|--full] [prompt]          # inspect the generated Codex prompt without launching
lc tokens [--session ID] [--json]                 # Codex context usage and handoff threshold
lc move --to <account> [--dry-run] [ID...]         # resume live sessions on another account
lc move --restart [--message TEXT] [ID...]         # restart live sessions in place, each on its own account (fresh hooks and env)
lc say [#CHAN] TEXT                                # a line in the lanes' room (IRC): #general, #gate (the repo's #REPO-gate), #lead-NAME
lc irc read [#CHAN] [-n N] | join #CHAN | part #CHAN | up | down | status
lc say --to NAME... MESSAGE                        # a room line to those live sessions; open with Need: to wake an idle one
lc lane [--account NAME] [TASK | -]                # start a lane with the kickoff (team/LANE.md in a team repo, else docs/LANE.md); - reads TASK from stdin
lc team [on|off]                                   # team mode for this repo; alert on|off, role R, who R, config KEY
lc claim take|release|check|status|whoami          # claims on the resources in .claude/team.json
lc gate file ID|wait ID|leash                      # the team gate queue
lc winddown [--keep NAME]... [--quote TEXT]        # wind lanes down; status; close NAME|--all (close PASS only); idle [MINUTES]
lc mcp [fix [ACCOUNT]]                             # MCP connectors and local servers per account, from mcp.json
lc usage                                           # report which commands + skills get used; never-used = debloat candidates
lc doctor                                          # check symlinks, hook, skills, PATH (auto-fixes ~/.zshrc / ~/.bashrc)
lc -help | -h | --help | help                      # all variants
```

### hopsdev

Sibling binary deployed alongside `lc` (full install, or `lc install --hops-only`). Points the local `hops` CLI at a hopsworks-api branch so you stop hand-running clone + `uv pip install` + skill relink on every box.

```
hopsdev <branch>                 # clone MagicLex/hopsworks-api@branch, uv pip install -e, relink skills, verify
hopsdev <owner/repo>@<branch>    # same, from a different fork (or a full https/ssh git URL)
hopsdev --quick <spec>           # skip clone + skills: uv pip install --force-reinstall git+...@branch
hopsdev --status                 # show where 'hops' resolves now
hopsdev init [dir]               # clone logicalclocks/workspaces into [dir] (default ./workspaces), print next steps
```

Run inside the venv where `hops` lives (uv targets the active env). Skill relink only touches symlinks pointing into the hopsdev clone base (`$TMPDIR/hopsdev`, override with `HOPSDEV_HOME`); `lc` skills and `my-skills` are left alone. Default repo is `MagicLex/hopsworks-api` (override with `HOPSDEV_REPO`).

**Auto-update**: `lc` checks `origin/main` 1× / 24h, but only on unknown commands. The known local subcommands (`install` `update` `identity` `rules` `lang` `skip` `version` `github-login` `awake` `codex` `init` `doctor` `browser` `usage` `tokens` `help`) skip the network check. If newer → pull + sync + redeploy + re-exec. Network failure → silent.

### Browser for agents

Agents drive the user's own Chrome, in the profiles that have the lc-browser extension, with no "Allow remote debugging?" dialog:

- `browser/extension` (lc-browser) runs in each such profile. It drives tabs with `chrome.debugger`, which needs no remote debugging, and exposes only the tabs in "agents" tab groups. Tabs agents open go there in the background, and so do popups they open. A tab dragged into the group is handed over. It never opens a window or brings one forward: in a profile with no window open, opening a tab fails.
- `browser/relay.mjs` speaks CDP to agent-browser on `127.0.0.1:<port>` and forwards each command to the extension. It drops `Page.bringToFront`, `Target.activateTarget` and `Browser.close`.
- A pinned agent-browser session opens an `about:blank` tab when it attaches. The relay closes a session's blank tabs once another tab of that session loads a page, and when the session disconnects.
- Each profile with the extension is one browser, keyed by its Chrome account: `ws://127.0.0.1:<port>/devtools/browser/<account>`. A client on any other URL, as with `"cdp": "<port>"`, gets the default: the account set by `lc browser default <account>` (stored in `browser/default`), else the profile that connected first. A set default that is not connected answers with an error, never with another profile. A profile signed in to no account gets a key per connection.
- `lc install`/`lc update` (macOS) runs the relay as LaunchAgent `com.lex-claude.browser-relay` (`KeepAlive`, log `~/Library/Logs/lex-claude/browser-relay.log`), writes the port into `browser/extension/config.js`, and sets `"cdp": "<port>"`, `"pinTab": true` in `~/.agent-browser/config.json`. Port: `LEX_CLAUDE_BROWSER_PORT`, default 9401.

Install the extension in each profile agents may use: `chrome://extensions`, Developer mode on, Load unpacked, `~/.claude/lex-claude/browser/extension`. A profile without it stays out of reach. Every Claude account and Codex use the same relay: it has no claude.ai login.

```
lc browser                     # {"port":9401,"relay":true,"default":"<account>","connected":[{"account":"...","tabs":2,"ws":"ws://127.0.0.1:9401/devtools/browser/..."}],"profiles":[{"profile":"Profile 2","name":"GiveLex","account":"...","agents":true}, ...]}
lc browser default <account>   # profile agents use when they name none
lc browser front <target id>   # bring an agent tab forward, on request only
lc doctor                      # ok    browser relay on 9401, lc-browser in <account>, <account>, default <account>
agent-browser --cdp ws://127.0.0.1:9401/devtools/browser/<account> open <url>   # one call in a named profile
python3 tests/integration_browser.py   # throwaway Chrome (started in the background) + extension + relay + agent-browser
```

Two limits. While a tab is attached, Chrome shows its "started debugging this browser" bar. Background tabs render no frames, so a native click may not land: click with `eval`.

Chrome 136+ refuses `--remote-debugging-port` on its default data dir ([Chrome blog](https://developer.chrome.com/blog/remote-debugging-port)), and its `chrome://inspect` toggle asks Allow on every new connection. A profile cannot move to another data dir: on 2026-12-03 Chrome 158.0.8127.107 dropped every cookie of a profile copied out of the default dir when it opened it (Profile 4 copy: 61 cookies, then 0).

### agent-browser-bg

Stock agent-browser (up to v0.39.2) calls `Page.bringToFront` when it creates or switches tabs, so it pulls Chrome over whatever app you are in. Upstream issue [#1247](https://github.com/vercel-labs/agent-browser/issues/1247), fix in PR [#1880](https://github.com/vercel-labs/agent-browser/pull/1880), not merged yet. Until it ships, build v0.39.2 plus that PR as a separate binary and pin brew to the same base:

```
brew install rust
git clone https://github.com/vercel-labs/agent-browser.git && cd agent-browser
git checkout -b bg v0.39.2
git fetch origin pull/1880/head:pr-1880 && git cherry-pick pr-1880
cd cli && cargo build --release
ln -sf "$PWD/target/release/agent-browser" ~/.local/bin/agent-browser-bg
brew upgrade agent-browser && brew pin agent-browser   # stock stays at the same base
```

Check: `agent-browser-bg tab new https://example.com` opens a tab and your terminal keeps focus. Once upstream ships the fix: `brew unpin agent-browser && brew upgrade agent-browser`, delete the clone and the symlink, and drop the `agent-browser-bg` line from `RULES.md`.

## Kill switches (env vars)

Three escape hatches if you want to neutralise a piece without uninstalling.

- `LEX_CLAUDE_DISABLE=1`: hook.sh exits early; nothing gets injected at SessionStart. Useful when debugging context bloat or comparing with/without the hook.
- `LEX_CLAUDE_NO_AUTO_UPDATE=1`: disables the daily `git pull` + re-exec on `lc <cmd>`. Use when you want frozen behaviour (CI runs, shared machines, long-running scripts).
- `LEX_CLAUDE_YES=1`: equivalent to `lc install --yes`; skips the destructive-overwrite prompt. Use only when you've read the warning above and accept it.
- `LEX_CLAUDE_NO_USAGE=1`: turns off usage logging (`lc usage` keeps reading the existing log but records nothing new). `LEX_CLAUDE_DISABLE=1` also stops it.
- `LEX_CLAUDE_DIGEST_EVERY=0`: turns off the periodic rules digest (any other value sets the cadence in prompts, default 5). `LEX_CLAUDE_DISABLE=1` also stops it, along with the style and retry hooks.
- `LEX_CLAUDE_HANDOFF_DISABLE=1`: turns off the token-triggered succession (the `Stop` hook fires nothing near the limit). `LEX_CLAUDE_DISABLE=1` also stops it.
- `LEX_CLAUDE_COLDSTART_DISABLE=1`: turns off the `lc claude` pre-flight; the launcher hands over the seat without verifying identity/rules load first.
- `LEX_CLAUDE_HANDOFF_TOKENS` (default 300000): Claude context-token threshold at which succession fires. It must sit below Claude Code's auto-compaction, or compaction runs first and succession never fires. On a 400k auto window compaction comes at about 368k. On a 1M window, sessions have reached 912,466 tokens with no compaction. `LEX_CLAUDE_HANDOFF_TOKENS_GATE` (unset by default) replaces it for the session that holds the team role gate, whose first reads take a large part of its context. `LEX_CLAUDE_SUCCESSION_MAX` (default 3): reroll cap. `LEX_CLAUDE_MASTER_MODEL` (default haiku): the drift-judge model.
- `LEX_CODEX_HANDOFF_PERCENT` (default 95): Codex handoff threshold as a percentage of its native auto-compaction limit. The Claude token cap does not apply. The limit uses the reported window, model metadata, and `model_auto_compact_token_limit` from the Codex configuration. Unknown context does not trigger a handoff. `LEX_CODEX_MASTER_MODEL` selects the Codex judge model; unset uses Codex config. `LEX_CODEX_SUCCESSION_TIMEOUT` (default 180 seconds) bounds each Codex verification call. The Claude model pin is not used for Codex.
- `LEX_CLAUDE_MEMORY_DISABLE=1`: turns off persistent project memory (`memory.py` recall at SessionStart; write is piloted via `/lc-close` and `/lc-succession`). `LEX_CLAUDE_DISABLE=1` also stops it.

Heartbeat: hook.sh writes `~/.claude/lex-claude/.last-hook` (epoch seconds) on each successful run. `stat -f %m ~/.claude/lex-claude/.last-hook` (macOS) or `stat -c %Y` (Linux) tells you when the hook last fired.

## Usage trace (debloat aid)

`usage.sh` records what actually gets used so dead surface gets cut with data, not a guess. Three feeds, one append-only log at `~/.claude/lex-claude/usage.log` (`epoch<TAB>source<TAB>name`):

- **CLI**: the `lc` and `hopsdev` dispatchers log the top-level command (best-effort, never blocks the command).
- **Skills**: a `PreToolUse` hook matching the `Skill` tool logs each skill Claude invokes.

`lc usage` tallies the log and lists, per source, what's used and what's **never used** (the debloat candidates). Off via `LEX_CLAUDE_NO_USAGE=1`. The log is local only, never synced.

## Identity architecture

Every identity shares the **same canonical rules**, because Claude reads multiple files badly. Everything must live in a single self-contained file.

- `RULES.md` is the canonical source for shared rules.
- Each `identities/<name>.md` contains:
  - a personal prelude (the "you are X, ..." that defines the character)
  - a managed block between `<!-- LC_RULES_BEGIN -->` and `<!-- LC_RULES_END -->`, rewritten on every `lc update` / `lc rules sync` from `RULES.md`
- `lc identity new` splices the prelude + the rules automatically
- `lc identity new --empty` only creates the prelude, no markers, no sync (for special cases)

When you edit `RULES.md` and push, every identity on every machine picks up the update on the next `lc <anything>` (auto-update).

## Auto commit/push on `identity new`

When creating an identity, the CLI:
- `git add identities/<name>.md`
- `git commit -m "add identity: <name>"`
- `git push` (to the configured remote: fork or upstream depending on the clone)

If push fails (no rights, offline, etc.) the identity stays committed locally with an explicit message; push it later yourself.

## Tree loaded by the hook

On every session, `hook.sh` injects into context:

```
$CLAUDE_PROJECT_DIR/
├── CLAUDE.md                ← project-specific rules (optional)
└── docs/
    ├── PHILOSOPHY.md
    ├── CONTEXT.md
    ├── PRINCIPLES.md
    ├── INVARIANTS.md
    ├── OPS.md
    └── TODO.md
```

All optional. Only what exists is loaded, in the order above, each file whole while the output stays under `LEX_CLAUDE_HOOK_BUDGET` chars (default 9000). Claude Code turns a SessionStart output over about 10,000 chars into a 2 KB preview plus a file path, so a bigger bundle reaches the model as nothing. Files past the budget are listed by path with a read instruction, and the `lc` reference shrinks to a pointer to `lc init claude`. For Codex the default is 100000, since its bundle is one command argument and Linux caps one at 128 KiB.

The active identity at `~/.claude/CLAUDE.md` (symlink → `identities/<name>.md`, rules inlined) is loaded natively by Claude Code, so `hook.sh` does not re-inject it. Codex gets the same identity through the `~/.codex/AGENTS.md` symlink and the bundled skills through `~/.codex/skills/` (see Codex bridge above).

## Rules stickiness

Rules injected once at SessionStart lose attention weight as the context grows. Two hooks compensate:

- **`digest.sh`** (`UserPromptSubmit`): re-injects `DIGEST.md`, a hand-condensed ~15-line digest of `RULES.md`, every Nth prompt. Cadence via `LEX_CLAUDE_DIGEST_EVERY` (default 5, `0` = off). State: a per-session prompt counter in `~/.claude/lex-claude/.digest/`, pruned after 7 days. Compaction and resume are already covered: the SessionStart hook re-fires on both and reloads the full rules.
- **`style.sh`** (`PostToolUse` on `Write|Edit|MultiEdit`): greps written `.md`/`.mdx` files for em dashes and feeds hits back to Claude. Deterministic enforcement of the writing-style rule instead of hoping the model remembers it. Skips model-facing config (`CLAUDE.md`, `RULES.md`, `DIGEST.md`, `SKILL.md`, `MEMORY.md`, anything under `.claude/`, `identities/`, `memory/`).

- **`retry.sh`** (`PostToolUseFailure` on `Bash`): when the same command fails with the same error twice in one session, tells Claude to stop retrying and change the approach or report back. State: one file of hashes per session in `~/.claude/lex-claude/state/retry/`, pruned after 2 days.

When you edit `RULES.md`, keep `DIGEST.md` in step. It is a manual condensation, not generated.

Run the digest and retry hooks against an isolated home:

```bash
python3 tests/integration_context_tokens.py
python3 tests/integration_digest.py
python3 tests/integration_retry.py
python3 tests/integration_room_irc.py
python3 tests/integration_room_inbox.py
```

## Session flow

Identity and rules loading is verified live by a judge. Work near the context limit is handed to a fresh, verified successor. Nothing is persisted between sessions except the project memory below.

- **Master** (`master.sh`). A neutral judge spawned on demand with `claude -p` and the identity hook disabled, so it does not judge itself. Ground truth is the resolved `~/.claude/CLAUDE.md`, plus the briefing for the project phases. Two phases: `identity` (did the subject load the identity and rules) and `project` (did it understand the briefed work). Verdict is strict JSON. Anything unparseable fails.
- **Cold start** (`lc claude`). The launcher runs the identity self-report as turn 1 of a fresh session and has the master judge it before handing over the seat. On failure it repairs the identity symlink and rerolls, up to `LEX_CLAUDE_SUCCESSION_MAX` times, then launches anyway with a warning. Skip with `LEX_CLAUDE_COLDSTART_DISABLE=1`.
- **Succession** (`succeed.sh` + `/lc-succession`). The `Stop` hook reads the context size from the transcript. Past `LEX_CLAUDE_HANDOFF_TOKENS` it blocks once and invokes the skill. The skill writes a briefing from the live context, then `succeed.sh run` spawns a successor, has the master check its identity and then its first move on the work, and rerolls on failure. On pass it prints `claude --resume <id>`, plus a kickoff prompt in continue mode so the successor starts working without a nudge. With `--open` it opens the resume in a new cmux workspace, iTerm window, or Terminal window, through `lc claude`, so both sessions share the same model and permission mode. Successors and `lc claude` seats drop the inherited `CLAUDECODE` and `CLAUDE_CODE_CHILD_SESSION` markers: a terminal app started from inside Claude leaks them into every shell, and a marked session is not resumable. On pass it also records the lineage (`state/lineage/<id>`: generation and predecessor id), which the statusline shows as `genN ←<id>`. On exhaustion it stops and native compaction takes over.
- **Retirement** (`retirement.py`; `retirement.sh` is its Claude hook and starts Python only for a session with a handoff file). The resumed successor acknowledges the handover through its hooks. The parent is retired right away, with no review window. The helper checks the recorded parent process identity and cmux surface, stops the process, and closes that tab. cmux closes no pinned workspace, so the pin of the parent's workspace moves to the successor's first. A failed launch leaves the parent available. Retired sessions are blocked from running tools if resumed. Outside cmux, the process stops but the terminal tab remains.

`etat.sh` at `SessionStart` injects the active identity and the live git line. That is the état the opener reports and the master verifies against.

`cmux-name.sh` at `SessionStart` names the cmux workspace after the session's agent name (the `ListAgents` / `SendMessage` name, e.g. `hopsable-87`, from `~/.claude/sessions/<pid>.json`). A title that already holds the name is left alone. A title that starts with an older name of the same project gets that prefix swapped and keeps the rest, so `hopsable 91 (lead)` becomes `hopsable-6d (lead)`. A default title (`Claude Code`, a path, the dir name, `successor <id>`) becomes the name. Any other title gets the name prefixed. A background `claude -p`, such as the check of a successor, names nothing: it runs in the workspace of the session that started it. No-op outside cmux.

Codex uses `succeed.sh --runtime codex run [--open] [--briefing <file>]`. `codex.py` starts a persisted `codex exec` session, verifies identity and the opening move through a Codex judge, and prints an exact `codex resume` command. Verification is read-only. Resume carries the predecessor's model, reasoning effort, sandbox mode, and approval policy when available.

Codex PostToolUse injects one notice when measured context crosses the threshold; Stop requests one continuation if needed. Handoff defaults to 95% of the native auto-compaction limit, leaving room for the briefing. A large tool result can still cross both thresholds before a hook runs. SessionStart, PreToolUse, and UserPromptSubmit also handle retirement. `--open` uses the same macOS terminal launcher as Claude; it does not create a Codex desktop tab. If no terminal opens, use the printed resume command.

Kill switch: `LEX_CLAUDE_HANDOFF_DISABLE=1` disables the trigger and the succession. `git revert` + `lc update` removes the wiring.

Retirement requires a session-bound ancestor process. Claude uses its session
registry; Codex uses `CODEX_THREAD_ID` or the cmux launcher PID. A mismatched
session cannot bind to the calling agent. Before closing a cmux tab, the helper
checks the process start time and terminal against the recorded surface.

Run the hook checks with a real Codex transcript and a running cmux instance:

```bash
python3 tests/integration_codex.py --transcript /path/to/rollout.jsonl
python3 tests/integration_retirement.py
```

The retirement suite creates disposable terminals and makes no model requests.

## Project memory (persistent across sessions)

The `etat.sh` SessionStart readout is pure live state (active identity + git); it does not accumulate what mattered across sessions. `memory.py` adds a small, deliberately narrow per-project memory of durable, repo-specific items (decisions, facts, open threads, preferences) under three rules, ported from the `elastic-substrat` probe. Narrow on purpose: no environment or machine state (paths, live branch, cluster/server state, transient config), which goes stale silently and is worse than no memory.

1. **Forget by use.** Items not reaffirmed decay and are pruned (bounded store, self-cleaning), so old noise does not accumulate.
2. **Write-time supersession.** When a session makes a stored item outdated (a decision reversed, a value changed, a thread closed), it is soft-deleted, not destroyed. Soft, so a wrong supersession is recoverable: the item is restored if a later session reaffirms it.
3. **Recall by salience.** Session start injects the live subset (salience-ranked), not the whole file.

The judgment (what is durable, what is superseded) is written by the live Claude session, piloted by the `/lc-close` and `/lc-succession` rituals, not by a spawned model. The live assistant already holds the full session context and persona, so its extraction beats a cold side-process, and there is no second model to pay for and no recursion risk. `memory.py` does only the deterministic bookkeeping and never calls a model. Both touchpoints fail-open (any error leaves the store and the session untouched):

- **Write (`/lc-close` and `/lc-succession` skills):** the live session runs `memory.py list <slug>` to see the current items with their ids, then pipes a JSON delta to `memory.py apply <slug>`: `new` durable items, `supersede` the ids this session made outdated, `reaffirm` the ids confirmed still true. Voluntary: forgetting to close costs that session's delta, nothing breaks. Kept narrow and repo-specific by the skills' guidance, never environment/machine state.
- **Recall (`etat.sh`, SessionStart):** appends `memory.py recall <slug>`, a fast pure-ranking read (no model, no embeddings) of the live items, grouped by type.

State: `~/.claude/lex-claude/state/<slug>/memory.jsonl` (one JSON item per line). Stdlib only, no model spawned, no embeddings. Kill switch: `LEX_CLAUDE_MEMORY_DISABLE=1` (and `LEX_CLAUDE_DISABLE=1` also stops it). The design and its validation (why forget-by-use plus recoverable supersession beats keep-all and LRU, and why the read-time variant failed) live in `~/Documents/magiclex/elastic-substrat/HANDOFF.md`.

## Skills included

All custom skills are prefixed `lc-` to avoid drowning in native skills or other plugins. Exception: `lc` itself, which is also the name of the `/lc` slash command.

- `lc`: surface the current lex-claude state (active identity, installed skills, doctor, version). Invoke via `/lc`.
- `lc-invariants`: audit a project against 19 universal invariants (errors, tenant isolation, secrets, mutation feedback, migrations, containers, mocks, deploy, billing, public tokens, upstream-failure handling, stabilised patterns, lifecycle-owned resources, true final states, bounded waits, copies reconciled, exact deletes) plus a conditional kill-switch check for host-injected components. Use during dev or before merge.
- `lc-review-project`: read project docs (CLAUDE.md, PHILOSOPHY, CONTEXT, PRINCIPLES, INVARIANTS, OPS, TODO) and produce a sharp summary of state and next actions.
- `lc-exploration`: explore an unfamiliar topic, codebase, or domain as a senior practitioner. Outputs five fixed sections (load-bearing concepts, common misconceptions, stable vs hype, where to dig, first concrete move).
- `lc-docs-init`: scaffold the standard `docs/` layout (PHILOSOPHY, CONTEXT, PRINCIPLES, INVARIANTS, OPS, TODO) with empty headers. Skips existing files. Use to bootstrap a project.
- `lc-docs-cleanup`: audit the project's docs for staleness, archives, dead refs, and duplicates. Reports a punch list, never edits.
- `lc-succession`: hand work to a fresh, verified Claude Code or Codex session. Persists narrow memory, composes a live briefing, verifies identity and the opening move, then prints a resume command. Triggered by native hooks near the context limit or invoked by hand.
- `lc-close`: close a work slice by hand (no successor spawned). Commit/push check, docs-in-step check, and a narrow, repo-specific project-memory update. Use on "on ferme", "wrap up", "c'est bon pour aujourd'hui".
- `lc-voice`: write as Lex, in his voice. One DNA (rhythm, concrete over adjectives, self-deprecation, spaced-hyphen asides), four registers with a contextual sarcasm dial (personal blog: full; professional blog: wit, no snark; outreach: one light touch max; forms: zero). Includes the anti-LLM pass from his stylometric classifier. Ground truth is the voice corpus on his machine, not vendored here.

## Repo structure

```
lex-claude/
├── .claude-plugin/
│   └── plugin.json              ← Claude Code plugin manifest
├── bin/lex-claude               ← CLI
├── bin/hopsdev                  ← hopsworks-api branch switcher (deployed alongside lc)
├── hook.sh                      ← SessionStart hook
├── etat.sh                      ← SessionStart état: active identity + live git + memory recall
├── master.sh                    ← drift authority: judges identity/rules/project load
├── succeed.sh                   ← Claude succession
├── codex.py                     ← Codex hooks, context usage, verified succession, native meter setup
├── retirement.py                ← verified parent shutdown and cmux tab closure
├── retirement.sh                ← its Claude hook: a no-op without a handoff file
├── memory.py                    ← persistent project memory: forget-by-use + write-time supersession
├── watch.sh                     ← SessionStart watchPaths + FileChanged staleness nudge
├── cmux-name.sh                 ← SessionStart: cmux workspace title = agent name
├── digest.sh                    ← UserPromptSubmit rules-digest re-injection
├── style.sh                     ← PostToolUse em-dash check on user-facing md
├── retry.sh                     ← PostToolUseFailure: same command, same error, twice: stop
├── usage.sh                     ← usage logger + `lc usage` report (debloat aid)
├── statusline-command.sh        ← managed statusline
├── move.sh                      ← `lc move`: resume live sessions on the other account
├── room.sh                      ← the live sessions of a repo, for lc winddown
├── room-inbox.sh                ← PostToolUse/Stop/UserPromptSubmit: delivers queued room messages
├── room-lib.sh                  ← helpers shared by room-inbox.sh, move.sh and lc winddown
├── room-irc.py                  ← `lc say` / `lc irc`: the lanes' room, an ngircd server and its bridge
├── room_events.py               ← durable room messages, request ownership and hook receipts
├── lane.sh                      ← `lc lane`: start a lane from the kickoff text
├── team/                        ← team mode: TEAM.md protocol, LANE.md kickoff, team.py, claim.py, gate/, winddown.py, subagent-brief.py
├── mcp.sh                       ← `lc mcp`: MCP connectors and servers per account
├── mcp.json                     ← expected connectors and local servers
├── RULES.md                     ← canonical shared rules
├── DIGEST.md                    ← condensed rules digest (kept in step with RULES.md by hand)
├── identities/
│   ├── jeanjean.md              ← persona + synced rules block
│   └── joss.md                  ← persona + synced rules block
├── skills/
│   ├── lc/SKILL.md
│   ├── lc-invariants/SKILL.md
│   ├── lc-review-project/SKILL.md
│   ├── lc-exploration/SKILL.md
│   ├── lc-docs-init/SKILL.md
│   └── lc-docs-cleanup/SKILL.md
└── README.md
```

## Adding an identity (manual or CLI)

CLI: `lc identity new --name pierre --desc "senior security engineer, 20 years in infosec, dry humour"` → file created, rules inlined, commit + push auto.

Manual: create `identities/<name>.md` with a prelude + the `<!-- LC_RULES_BEGIN --> <!-- LC_RULES_END -->` markers, then `lc rules sync` to inject the content.

## Editing the shared rules

Edit `RULES.md`, commit, push. On your machines: `lc update` (or wait for auto-update within 24h). Every identity is resynced automatically. If the edit changes a load-bearing rule, condense it into `DIGEST.md` in the same commit.

## Codex integration checks

Replay a local Codex rollout through the CLI and hooks using an isolated home:

```bash
python3 tests/integration_codex.py --transcript /path/to/rollout.jsonl
```

The suite checks measured usage, the installed CLI symlink, compaction, partial writes, threshold boundaries, trigger latches, kill switches, session isolation, and config preservation. It does not call a model. Live succession requires Codex authentication and can be checked with `succeed.sh --runtime codex run --briefing <file>` using a read-only task.
