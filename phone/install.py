#!/usr/bin/env python3
"""Install the Room APK and private settings on an authorized ADB device."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import plistlib
import secrets
import subprocess
import sys
from urllib.parse import urlsplit

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--device", required=True)
parser.add_argument("--endpoint", help="Defaults to this Mac's tailnet address on port 8766")
parser.add_argument("--token-file", type=Path, default=Path.home() / ".claude/lex-claude/state/phone/token")
parser.add_argument("--service", action="store_true", help="Install or replace the local LaunchAgent")
parser.add_argument("--pin-shortcut", action="store_true", help="Ask the launcher to add Room to the home screen")
parser.add_argument("--debug", action="store_true", help="Enable WebView inspection for this local install")
args = parser.parse_args()
root = Path(__file__).resolve().parent
if not args.endpoint:
    tailnet = json.loads(subprocess.check_output(["tailscale", "status", "--json"], timeout=10))
    host = next(ip for ip in tailnet["Self"]["TailscaleIPs"] if ipaddress.ip_address(ip).version == 4)
    args.endpoint = f"http://{host}:8766"
address = urlsplit(args.endpoint)
if address.scheme != "http" or not address.hostname or ipaddress.ip_address(address.hostname) not in ipaddress.ip_network("100.64.0.0/10") or not address.port or address.path not in ("", "/") or address.username or address.query or address.fragment:
    parser.error("--endpoint must be http://TAILNET_IPV4:PORT")
args.token_file = args.token_file.resolve()
args.token_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
if not args.token_file.exists():
    fd = os.open(args.token_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(secrets.token_urlsafe(48))
if args.service:
    label = "com.lex-claude.room-phone"
    plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    log = args.token_file.parent / "server.log"
    settings = {"Label": label, "ProgramArguments": [sys.executable, str(root / "server.py"),
        "--bind", address.hostname, "--port", str(address.port), "--token-file", str(args.token_file)],
        "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 5,
        "StandardOutPath": str(log), "StandardErrorPath": str(log)}
    plist.parent.mkdir(parents=True, exist_ok=True)
    with plist.open("wb") as out:
        plistlib.dump(settings, out)
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)], check=True)
adb = ["adb", "-s", args.device]
subprocess.run(adb + ["install", "--no-incremental", "-r", str(root / "build/room.apk")], check=True)
subprocess.run(adb + ["shell", "am", "force-stop", "com.lex.room"], check=True)
subprocess.run(adb + ["shell", "run-as", "com.lex.room", "mkdir", "-p", "files"], check=True)
config = json.dumps({"endpoint": args.endpoint.rstrip("/"), "token": args.token_file.read_text().strip(), "debug": args.debug})
subprocess.run(adb + ["shell", "run-as", "com.lex.room", "sh", "-c", "'cat > files/room.json && chmod 600 files/room.json'"], input=config.encode(), check=True)
launch = ["shell", "am", "start", "-n", "com.lex.room/.RoomActivity"]
if args.pin_shortcut:
    launch += ["--ez", "room_pin", "true"]
subprocess.run(adb + launch, check=True, stdout=subprocess.DEVNULL)
print("Room installed and opened. Private settings provisioned through ADB.")
