#!/usr/bin/env python3
"""Claude accounts on this Mac and their usage.

  accounts.py              a table: account, plan, live sessions, limits and resets
  accounts.py --json       one JSON row per config dir, also cached in state/accounts.json
  accounts.py login NAME [EMAIL]
                           sign profile NAME in (main, alt, alt2, ...), creating ~/.claude-NAME first
  accounts.py login-tab NAME   the same login in a new cmux workspace (the weechat bar's click)
  accounts.py open NAME    claude.ai usage for NAME in the Chrome profile signed in to its email
  accounts.py pick MODEL [--fresh] [--not NAME]
                           the account with the most room for MODEL ("main" or the alt name), from a
                           cache under 5 minutes old unless --fresh; exit 1 when every account is full

main is ~/.claude (its account in ~/.claude.json), every other is ~/.claude-<name>. Usage comes from
the claude.ai OAuth usage endpoint with the token Claude Code keeps in the login keychain. The token
is only read, never refreshed: a refresh rotates it under the running sessions. An expired token
shows as "stale" until a session on that account runs again.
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
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CHROME_STATE = f"{HOME}/Library/Application Support/Google/Chrome/Local State"
USAGE_PAGE = "https://claude.ai/settings/usage"
CACHE = f"{HOME}/.claude/lex-claude/state/accounts.json"
CACHE_TTL = 300
# Above this a limit is treated as reached: the endpoint rounds, and a seat started at 99.9% stops within a turn.
FULL = 99.5


def profiles():
    dirs = [d for d in glob.glob(f"{HOME}/.claude-*") if os.path.isdir(d)]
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


def row(profile):
    name, config_dir, account_file = profile
    out = {"name": name, "dir": config_dir, "live": live_sessions(config_dir)}
    try:
        account = json.load(open(account_file)).get("oauthAccount") or {}
    except (OSError, ValueError):
        account = {}
    out["email"] = account.get("emailAddress")
    out["plan"] = account.get("planDisplayName") or account.get("organizationType")
    out["org"] = account.get("organizationUuid")
    creds = credentials(name, config_dir)
    if not creds or not out["email"]:
        out["error"] = "no login"
        return out
    try:
        u = usage(creds["accessToken"])
    except urllib.error.HTTPError as e:
        out["error"] = "stale" if e.code == 401 else f"http {e.code}"
        return out
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        out["error"] = f"unreachable: {e}"
        return out
    out["limits"] = [
        {
            "label": ((l.get("scope") or {}).get("model") or {}).get("display_name") or ("week" if l.get("kind") == "weekly_all" else l.get("kind")),
            "percent": l.get("percent_precise", l.get("percent")),
            "resets_at": l.get("resets_at"),
            "blocked": (l.get("percent_precise", l.get("percent")) or 0) >= FULL,
        }
        for l in u.get("limits") or []
    ]
    if u.get("five_hour"):
        out["limits"].insert(0, {"label": "5h", "percent": u["five_hour"].get("utilization"), "resets_at": u["five_hour"].get("resets_at"), "blocked": False})
    return out


def fetch():
    with concurrent.futures.ThreadPoolExecutor() as pool:
        rows = list(pool.map(row, profiles()))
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


def pick(model, fresh=False, skip=""):
    try:
        rows = json.load(open(CACHE)) if not fresh and time.time() - os.path.getmtime(CACHE) < CACHE_TTL else fetch()
    except (OSError, ValueError):
        rows = fetch()
    org = {r["name"]: r.get("org") for r in rows}.get(skip)
    best = None
    for r in rows:
        if r.get("error") or r.get("same_as") or r["name"] == skip or (org and r.get("org") == org):
            continue
        # Limits with no model scope (week, 5h) bind every model; a scoped one only its own model.
        applicable = [l["percent"] or 0 for l in r.get("limits", [])
                      if l["label"] in ("week", "5h", "weekly_all") or l["label"].lower() in model.lower()]
        if any(p >= FULL for p in applicable):
            continue
        score = (max(applicable, default=0), r["live"])
        if best is None or score < best[0]:
            best = (score, r)
    if not best:
        return 1
    print(best[1]["name"])
    return 0


# Shared with ~/.claude by symlink. settings.json is copied: Claude Code replaces a symlinked one on write.
SHARED = ["CLAUDE.md", "skills", "rules", "agents", "commands", "hooks", "statusline-command.sh"]


def login(name, email):
    env = dict(os.environ)
    env.pop("CLAUDE_CONFIG_DIR", None)
    if name != "main":
        d = f"{HOME}/.claude-{name}"
        if not os.path.isdir(d):
            os.mkdir(d, 0o700)
            for item in SHARED:
                if os.path.exists(f"{HOME}/.claude/{item}"):
                    os.symlink(f"{HOME}/.claude/{item}", f"{d}/{item}")
            subprocess.run(["cp", f"{HOME}/.claude/settings.json", f"{d}/settings.json"], check=True)
            print(f"created {d}")
        env["CLAUDE_CONFIG_DIR"] = d
    cmd = ["claude", "auth", "login"] + (["--email", email] if email else [])
    if subprocess.run(cmd, env=env).returncode:
        return 1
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


def reset_text(iso):
    if not iso:
        return ""
    return time.strftime("%a %H:%M", time.localtime(calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))))


def table(rows):
    for r in rows:
        head = f"{r['name']:<6} {r.get('email') or '-':<34} {r.get('plan') or '':<7} {r['live']:>2} live"
        notes = [r["error"]] if r.get("error") else []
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
