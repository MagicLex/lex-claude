#!/usr/bin/env python3
"""One local MCP tool server for every Claude account on this Mac.

  gateway.py up | down | status     install and start, or stop, the launchd job; status checks the port
  gateway.py headers                 the Authorization header as JSON, for Claude Code's headersHelper
  gateway.py check [NAME [TOOL [JSON]]]
                                    per server: initialize and list its tools; with TOOL, call it

mcp-proxy serves each server of servers.json at http://127.0.0.1:PORT/servers/NAME/mcp. Remote
servers run behind mcp-remote, which keeps their OAuth tokens in ~/.mcp-auth: one login per service
for all accounts. The first start of a server that needs a login opens it in the browser.
"""
import json
import os
import secrets
import subprocess
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("LC_TOOLS_PORT", "8767"))
LABEL = "com.lex-claude.tools"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
STATE = os.path.expanduser("~/.claude/lex-claude/state/tools")
PROXY = "mcp-proxy@0.15.2"
# Any local process can reach 127.0.0.1: the token keeps the upstream logins to Claude sessions.
TOKEN_FILE = f"{STATE}/token"


def token():
    if not os.path.exists(TOKEN_FILE):
        os.makedirs(STATE, exist_ok=True)
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, secrets.token_urlsafe(32).encode())
        os.close(fd)
    return open(TOKEN_FILE).read().strip()


def servers():
    return json.load(open(f"{HERE}/servers.json"))["mcpServers"]


def url(name):
    return f"http://127.0.0.1:{PORT}/servers/{name}/mcp"


def up():
    os.makedirs(STATE, exist_ok=True)
    path = os.pathsep.join(dict.fromkeys([os.path.dirname(p) for p in (
        subprocess.run(["which", "uvx", "npx"], capture_output=True, text=True).stdout.split())] + ["/usr/bin", "/bin"]))
    args = [subprocess.run(["which", "uvx"], capture_output=True, text=True).stdout.strip(), PROXY,
            "--host", "127.0.0.1", "--port", str(PORT), "--pass-environment", "--auth-bearer-token", token(),
            "--named-server-config", f"{HERE}/servers.json"]
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array>{''.join(f'<string>{a}</string>' for a in args)}</array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string><key>HOME</key><string>{os.path.expanduser('~')}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{STATE}/gateway.log</string>
  <key>StandardErrorPath</key><string>{STATE}/gateway.log</string>
</dict></plist>
"""
    with open(PLIST, "w") as f:
        f.write(plist)
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", PLIST], check=True)
    print(f"tools: up on 127.0.0.1:{PORT}, log {STATE}/gateway.log")


def down():
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    print("tools: down")


def rpc(endpoint, session, method, params=None, rid=1):
    body = {"jsonrpc": "2.0", "method": method}
    if rid is not None:
        body["id"] = rid
    if params is not None:
        body["params"] = params
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "Authorization": f"Bearer {token()}"}
    if session:
        headers["Mcp-Session-Id"] = session
    req = urllib.request.Request(endpoint, data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=120) as r:
        sid = r.headers.get("Mcp-Session-Id") or session
        raw = r.read().decode()
    if rid is None:
        return sid, None
    # Streamable HTTP answers with JSON or with an SSE stream whose data lines carry the response.
    for chunk in [raw] + [l[5:].strip() for l in raw.splitlines() if l.startswith("data:")]:
        try:
            msg = json.loads(chunk)
        except ValueError:
            continue
        if msg.get("id") == rid:
            if "error" in msg:
                raise RuntimeError(msg["error"])
            return sid, msg["result"]
    raise RuntimeError(f"no response to {method}: {raw[:300]}")


def connect(name):
    sid, init = rpc(url(name), None, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                     "clientInfo": {"name": "lc-tools-check", "version": "1"}})
    rpc(url(name), sid, "notifications/initialized", rid=None)
    return sid, init


def check(name=None, tool=None, args="{}"):
    rc = 0
    for n in [name] if name else servers():
        try:
            sid, init = connect(n)
            _, listed = rpc(url(n), sid, "tools/list", {}, rid=2)
            tools = [t["name"] for t in listed.get("tools", [])]
            print(f"{n}: ok, {init.get('serverInfo', {}).get('name')}, {len(tools)} tools: {', '.join(tools[:8])}{' ...' if len(tools) > 8 else ''}")
            if tool:
                _, out = rpc(url(n), sid, "tools/call", {"name": tool, "arguments": json.loads(args)}, rid=3)
                text = " ".join(c.get("text", "") for c in out.get("content", []))
                print(f"{n}.{tool}: {'error' if out.get('isError') else 'ok'}: {text[:400]}")
                rc |= bool(out.get("isError"))
        except (urllib.error.URLError, RuntimeError, OSError, ValueError) as e:
            print(f"{n}: FAIL {e}")
            rc = 1
    return rc


def main():
    a = sys.argv[1:]
    if a == ["up"]:
        up()
    elif a == ["down"]:
        down()
    elif a == ["status"]:
        sys.exit(subprocess.run(["lsof", "-nP", f"-iTCP:{PORT}", "-sTCP:LISTEN"]).returncode)
    elif a == ["headers"]:
        print(json.dumps({"Authorization": f"Bearer {token()}"}))
    elif a[:1] == ["check"]:
        sys.exit(check(*a[1:4]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
