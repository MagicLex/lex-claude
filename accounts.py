#!/usr/bin/env python3
"""Claude accounts on this Mac and their usage, as JSON: one row per config dir.

main is ~/.claude (its account in ~/.claude.json), every other is ~/.claude-<name>. Usage comes from
the claude.ai OAuth usage endpoint with the token Claude Code keeps in the login keychain. The token
is only read, never refreshed: a refresh rotates it under the running sessions. An expired token
shows as "stale" until a session on that account runs again.
"""
import concurrent.futures
import glob
import hashlib
import json
import os
import subprocess
import urllib.error
import urllib.request

HOME = os.path.expanduser("~")
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"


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
    out = {"name": name, "live": live_sessions(config_dir)}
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
            "blocked": (l.get("percent") or 0) >= 100,
        }
        for l in u.get("limits") or []
    ]
    if u.get("five_hour"):
        out["limits"].insert(0, {"label": "5h", "percent": u["five_hour"].get("utilization"), "resets_at": u["five_hour"].get("resets_at"), "blocked": False})
    return out


def main():
    with concurrent.futures.ThreadPoolExecutor() as pool:
        rows = list(pool.map(row, profiles()))
    first = {}
    for r in rows:
        if r.get("org"):
            if r["org"] in first:
                r["same_as"] = first[r["org"]]
            else:
                first[r["org"]] = r["name"]
    print(json.dumps(rows))


if __name__ == "__main__":
    main()
