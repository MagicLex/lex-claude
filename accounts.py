#!/usr/bin/env python3
"""Claude accounts on this Mac and their usage.

  accounts.py              a table: account, plan, live sessions, limits and resets
  accounts.py --json       one JSON row per config dir, also cached in state/accounts.json
  accounts.py login NAME [EMAIL]
                           sign profile NAME in (main, alt, alt2, ...), creating ~/.claude-NAME first
  accounts.py login-tab NAME   the same login in a new cmux workspace (the weechat bar's click)
  accounts.py sync [NAME...]  link each alt's settings, plugins, skills, rules, agents, commands, hooks
                           and statusline to ~/.claude and add missing local MCP servers (lc update runs it)
  accounts.py on-limit     StopFailure hook: a session whose account is full for its model moves to
                           the account with the most room (lc move); logged in state/accounts-moves.log
  accounts.py open NAME    claude.ai usage for NAME in the Chrome profile signed in to its email
  accounts.py pick MODEL [--fresh] [--not NAME]
                           the account with the most room for MODEL ("main" or the alt name), from a
                           cache under 5 minutes old unless --fresh; exit 1 when every account is full

main is ~/.claude (its account in ~/.claude.json), every other is ~/.claude-<name>. Usage comes from
the claude.ai OAuth usage endpoint with the token Claude Code keeps in the login keychain. An expired
token is renewed by Claude Code itself: one headless Haiku turn on that account, hooks off, nothing
saved, which writes the keychain item its sessions read. Every login also has a hard end that renewal
does not move (`loginExpiresAt` of `claude auth status`); past it, `lc accounts login NAME` again.
"""
import calendar
import concurrent.futures
import glob
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

HOME = os.path.expanduser("~")
# The real binary: a terminal's claude shim (cmux) on PATH may wrap it in its own session setup.
CLAUDE = next((os.path.join(d, "claude") for d in os.environ.get("PATH", "").split(os.pathsep)
               if "cmux-cli-shims" not in d and os.access(os.path.join(d, "claude"), os.X_OK)),
              f"{HOME}/.local/bin/claude")
LOGIN_WARN_DAYS = 7
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CHROME_STATE = f"{HOME}/Library/Application Support/Google/Chrome/Local State"
USAGE_PAGE = "https://claude.ai/settings/usage"
CACHE = f"{HOME}/.claude/lex-claude/state/accounts.json"
CACHE_TTL = 300
# One read of an account's usage per MIN_READ s, whoever asks (the bar, every weechat reload, lc accounts,
# pick, on-limit). After a 429 the account waits for Retry-After, else RATE_WAIT s, and keeps its last
# good limits with their time (read_at).
MIN_READ = 60
RATE_WAIT = 300
MOVES_LOG = f"{HOME}/.claude/lex-claude/state/accounts-moves.log"
# Above this a limit is treated as reached: the endpoint rounds, and a seat started at 99.9% stops within a turn.
FULL = 99.5


def profiles():
    # Claude Code locks a config dir by making <dir>.lock beside it.
    # An account taken out of use keeps its dir, since other accounts link to its transcripts: `.lc-off` in it hides it.
    dirs = [d for d in glob.glob(f"{HOME}/.claude-*")
            if os.path.isdir(d) and not d.endswith(".lock") and not os.path.exists(f"{d}/.lc-off")]
    out = [("main", f"{HOME}/.claude", f"{HOME}/.claude.json")]
    for d in sorted(dirs, key=lambda d: (len(d), d)):
        out.append((os.path.basename(d)[len(".claude-"):], d, f"{d}/.claude.json"))
    return out


def live_sessions(config_dir):
    count = 0
    for f in glob.glob(f"{config_dir}/sessions/*.json"):
        try:
            os.kill(int(os.path.basename(f).split(".")[0]), 0)
            count += 1
        except (ValueError, ProcessLookupError, PermissionError):
            pass
    return count


def credentials(name, config_dir):
    # Claude Code names the keychain item after the first 8 hex of sha256(config dir); ~/.claude has no suffix.
    service = "Claude Code-credentials"
    if name != "main":
        service += "-" + hashlib.sha256(config_dir.encode()).hexdigest()[:8]
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-w"], capture_output=True, text=True)
    if r.returncode:
        return None
    try:
        return json.loads(r.stdout)["claudeAiOauth"]
    except (ValueError, KeyError):
        return None


def usage(token):
    req = urllib.request.Request(USAGE_URL, headers={"Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def row(profile, prev=None):
    name, config_dir, account_file = profile
    out = {"name": name, "dir": config_dir, "live": live_sessions(config_dir)}
    try:
        account = json.load(open(account_file)).get("oauthAccount") or {}
    except (OSError, ValueError):
        account = {}
    out["email"] = account.get("emailAddress")
    out["plan"] = account.get("planDisplayName") or (account.get("organizationType") or "").removeprefix("claude_").capitalize()
    # One login is an account in an organization: Team seats share the organization, not the account.
    out["org"] = account.get("organizationUuid") and f"{account.get('accountUuid')}/{account.get('organizationUuid')}"
    env = dict(os.environ)
    env.pop("CLAUDE_CONFIG_DIR", None)
    if name != "main":
        env["CLAUDE_CONFIG_DIR"] = config_dir
    creds = credentials(name, config_dir)
    if creds and creds.get("expiresAt", 0) / 1000 < time.time() + 300:
        subprocess.run([CLAUDE, "-p", "--model", "haiku", "--no-session-persistence", "--settings",
                        '{"disableAllHooks":true}', "--tools", "", "--", "Reply with the word ok."],
                       env=env, capture_output=True, timeout=120)
        creds = credentials(name, config_dir)
    try:
        status = json.loads(subprocess.run([CLAUDE, "auth", "status"], env=env, capture_output=True,
                                           text=True, timeout=60).stdout)
        out["login_ends"] = status.get("loginExpiresAt")
    except (ValueError, subprocess.TimeoutExpired):
        pass
    if not creds or not out["email"]:
        out["error"] = "no login"
        return out
    try:
        u = usage(creds["accessToken"])
    except urllib.error.HTTPError as e:
        out["error"] = "stale" if e.code == 401 else "rate-limited" if e.code == 429 else f"http {e.code}"
        if e.code == 429:
            wait = (e.headers.get("Retry-After") or "").strip()
            out["retry_at"] = time.time() + (int(wait) if wait.isdigit() else RATE_WAIT)
            if prev and prev.get("limits"):
                out["limits"], out["read_at"] = prev["limits"], prev.get("read_at")
        return out
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        out["error"] = f"unreachable: {e}"
        return out
    out["read_at"] = time.time()
    out["limits"] = [
        {
            "label": ((l.get("scope") or {}).get("model") or {}).get("display_name") or {"weekly_all": "week", "session": "5h"}.get(l.get("kind"), l.get("kind")),
            "scoped": bool((l.get("scope") or {}).get("model")),
            "percent": l.get("percent_precise", l.get("percent")),
            "resets_at": l.get("resets_at"),
            "blocked": (l.get("percent_precise", l.get("percent")) or 0) >= FULL,
        }
        for l in u.get("limits") or []
    ]
    return out


def fetch():
    try:
        prev = {r["name"]: r for r in json.load(open(CACHE))}
    except (OSError, ValueError, KeyError, TypeError):
        prev = {}
    now = time.time()

    def one(profile):
        p = prev.get(profile[0])
        if p and (now < p.get("retry_at", 0) or now - (p.get("read_at") or 0) < MIN_READ):
            return {**p, "live": live_sessions(profile[1])}
        return row(profile, p)

    with concurrent.futures.ThreadPoolExecutor() as pool:
        rows = list(pool.map(one, profiles()))
    first = {}
    for r in rows:
        if r.get("org"):
            if r["org"] in first:
                r["same_as"] = first[r["org"]]
            else:
                first[r["org"]] = r["name"]
    tmp = f"{CACHE}.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(rows, f)
    os.replace(tmp, CACHE)
    return rows


def applicable(r, model):
    # Limits with no model scope (week, 5h) bind every model; a scoped one only its own model.
    return [l["percent"] or 0 for l in r.get("limits", [])
            if not l.get("scoped") or l["label"].lower() in model.lower()]


def best(rows, model, skip=""):
    org = {r["name"]: r.get("org") for r in rows}.get(skip)
    found = None
    for r in rows:
        # A rate-limited account keeps its last good limits and stays a candidate.
        if (r.get("error") and not r.get("limits")) or r.get("same_as") or r["name"] == skip or (org and r.get("org") == org):
            continue
        limits = applicable(r, model)
        if any(p >= FULL for p in limits):
            continue
        score = (max(limits, default=0), r["live"])
        if found is None or score < found[0]:
            found = (score, r["name"])
    return found and found[1]


def pick(model, fresh=False, skip=""):
    try:
        rows = json.load(open(CACHE)) if not fresh and time.time() - os.path.getmtime(CACHE) < CACHE_TTL else fetch()
    except (OSError, ValueError):
        rows = fetch()
    # The stored rows can be older than a .lc-off.
    used = {p[0] for p in profiles()}
    name = best([r for r in rows if r["name"] in used], model, skip)
    if not name:
        return 1
    print(name)
    return 0


def transcript_model(path):
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 400_000))
            tail = f.read().decode(errors="replace").splitlines()
    except (OSError, TypeError):
        return ""
    for line in reversed(tail):
        if '"model"' in line:
            try:
                model = (json.loads(line).get("message") or {}).get("model")
            except ValueError:
                continue
            if model and model != "<synthetic>":
                return model
    return ""


def on_limit():
    """StopFailure hook: move the session to the account with the most room once its own is full.

    The error type does not say whether a plan limit was hit, so the decision reads live usage:
    a 429 on an account with room left moves nothing."""
    hook = json.load(sys.stdin)
    cfg = os.environ.get("CLAUDE_CONFIG_DIR", "")
    name = "main" if not cfg or os.path.realpath(cfg) == os.path.realpath(f"{HOME}/.claude") else os.path.basename(cfg.rstrip("/"))[len(".claude-"):]
    model = transcript_model(hook.get("transcript_path"))
    rows = fetch()
    me = next((r for r in rows if r["name"] == name), None)
    # No row: the account is out of use, and its session leaves it whatever its limits say.
    full = me is None or any(p >= FULL for p in applicable(me, model))
    target = best(rows, model, skip=name) if full else None
    sid = hook.get("session_id", "")
    with open(MOVES_LOG, "a") as log:
        log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {sid} {name} {model or '-'} error={hook.get('error')} "
                  f"full={full} -> {target or 'stay'}\n")
        if target:
            here = os.path.dirname(os.path.abspath(__file__))
            # Detached: lc move stops this session's process, the hook's parent.
            subprocess.Popen(["bash", f"{here}/move.sh", "--to", target, sid], stdin=subprocess.DEVNULL,
                             stdout=log, stderr=log, start_new_session=True)
    return 0


# Shared with ~/.claude by symlink. Claude Code 2.1.346 writes settings.json through the link.
SHARED = ["CLAUDE.md", "settings.json", "plugins", "skills", "rules", "agents", "commands", "hooks", "statusline-command.sh"]


def sync(name):
    """Point an alt profile's shared items at ~/.claude and add the local MCP servers it lacks.
    A real file or dir in the way is kept beside it as NAME.pre-sync."""
    d = f"{HOME}/.claude-{name}"
    for item in SHARED:
        src, dst = f"{HOME}/.claude/{item}", f"{d}/{item}"
        if not os.path.exists(src) or (os.path.islink(dst) and os.path.realpath(dst) == os.path.realpath(src)):
            continue
        if os.path.lexists(dst):
            os.replace(dst, f"{dst}.pre-sync")
        os.symlink(src, dst)
        print(f"{name}: {item} -> ~/.claude/{item}")
    here = os.path.dirname(os.path.abspath(__file__))
    return subprocess.run(["bash", f"{here}/mcp.sh", "servers", name]).returncode


def login(name, email):
    env = dict(os.environ)
    env.pop("CLAUDE_CONFIG_DIR", None)
    if name != "main":
        d = f"{HOME}/.claude-{name}"
        if os.path.exists(f"{d}/.lc-off"):
            sys.exit(f"account {name} is out of use: remove {d}/.lc-off first")
        if not os.path.isdir(d):
            os.mkdir(d, 0o700)
            print(f"created {d}")
        env["CLAUDE_CONFIG_DIR"] = d
    cmd = ["claude", "auth", "login"] + (["--email", email] if email else [])
    if subprocess.run(cmd, env=env).returncode:
        return 1
    if name != "main":
        sync(name)
    rows = fetch()
    table(rows)
    me = next(r for r in rows if r["name"] == name)
    if me.get("same_as"):
        print(f"\n{name} is the same account as {me['same_as']}: log in again and pick the other organization.")
        return 1
    return 0


def chrome_profile(email):
    try:
        cache = json.load(open(CHROME_STATE))["profile"]["info_cache"]
    except (OSError, ValueError, KeyError):
        return None
    return next((d for d, p in cache.items() if email and p.get("user_name", "").lower() == email.lower()), None)


def open_usage(name):
    try:
        row = next(r for r in json.load(open(CACHE)) if r["name"] == name)
    except (OSError, ValueError, StopIteration):
        return 1
    profile = chrome_profile(row.get("email"))
    # No profile signed in to that email: Chrome's last used profile, where claude.ai may hold another account.
    args = [f"--profile-directory={profile}"] if profile else []
    return subprocess.run(["open", "-na", "Google Chrome", "--args", *args, USAGE_PAGE]).returncode


def login_tab(name):
    here = os.path.dirname(os.path.abspath(__file__))
    cmd = f"python3 {here}/accounts.py login {name}"
    return subprocess.run(["bash", f"{here}/cmux-open.sh", HOME, f"login {name}", f"Claude login for {name}", cmd],
                          stdout=subprocess.DEVNULL).returncode


def login_days(r):
    if not r.get("login_ends"):
        return None
    return (calendar.timegm(time.strptime(r["login_ends"][:19], "%Y-%m-%dT%H:%M:%S")) - time.time()) / 86400


def reset_text(iso):
    if not iso:
        return ""
    return time.strftime("%a %H:%M", time.localtime(calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))))


def problem(r):
    if r.get("error") == "rate-limited" and r.get("read_at"):
        return "rate-limited, last read " + time.strftime("%H:%M", time.localtime(r["read_at"]))
    return r.get("error")


def table(rows):
    for r in rows:
        head = f"{r['name']:<6} {r.get('email') or '-':<34} {r.get('plan') or '':<7} {r['live']:>2} live"
        notes = [problem(r)] if r.get("error") else []
        if login_days(r) is not None and login_days(r) < LOGIN_WARN_DAYS:
            notes.append(f"login ends {r['login_ends'][:10]}")
        if r.get("same_as"):
            notes.append(f"same account as {r['same_as']}")
        limits = "  ".join(f"{l['label']} {l['percent']:.0f}%{' FULL' if l['percent'] >= FULL else ''} {reset_text(l['resets_at'])}"
                           for l in r.get("limits", []))
        print(head + "  " + "  ".join(notes + [limits]).strip())


def main():
    args = sys.argv[1:]
    if args[:1] == ["pick"]:
        rest = args[1:]
        skip = rest[rest.index("--not") + 1] if "--not" in rest[:-1] else ""
        model = next((a for a in rest if not a.startswith("--") and a != skip), "")
        sys.exit(pick(model, "--fresh" in rest, skip))
    if args[:1] == ["login"]:
        if len(args) < 2:
            sys.exit("usage: lc accounts login NAME [EMAIL]")
        sys.exit(login(args[1], args[2] if len(args) > 2 else ""))
    if args[:1] == ["sync"]:
        names = args[1:] or [r[0] for r in profiles() if r[0] != "main"]
        sys.exit(max([sync(n) for n in names], default=0))
    if args == ["on-limit"]:
        sys.exit(on_limit())
    if args[:1] == ["open"] and len(args) == 2:
        sys.exit(open_usage(args[1]))
    if args[:1] == ["login-tab"] and len(args) == 2:
        sys.exit(login_tab(args[1]))
    if args[:1] == ["--json"]:
        print(json.dumps(fetch()))
    elif not args:
        table(fetch())
    else:
        sys.exit(f"unknown: {' '.join(args)}")


if __name__ == "__main__":
    main()
