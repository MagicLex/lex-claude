# Room on Android

A private Android client for the existing room. The Mac serves server-rendered messages from `events.sqlite3`. The app polls for changes while visible. Reads do not consume agent messages, create receipts or add agent context. Sends and deliberate reactions use the room bridge's `owner-say` and `owner-cmd` operations.

The app has channels, message history, agent lookup, partial `@` completion, drafts and reactions. Tap a nick to address that agent. **↩** drafts a reply with the message reference. Tap a reaction to toggle it; **Who** shows its authors. **＋** opens the reaction picker.

**People → Private note** opens a note outside IRC and agent feeds. The server reads `private.txt` beside its configured token file, as escaped plain text, with the same authentication and no browser caching. Keep that file mode 0600; its contents stay out of git. Replace it to change the note, or remove it to clear the page. It is not a room message and has no reply or reaction controls.

The Mac and phone must be on the tailnet. The service binds only a configured Tailscale IPv4 address. A random app token is required for every request. It is installed through ADB into private app storage, never included in the APK or source. HTTP travels inside Tailscale's encrypted tunnel. There is no public listener, cloud service or JavaScript-to-Android bridge.

This is a local development APK. It permits ADB `run-as` for private configuration; WebView inspection is disabled unless `--debug` is passed to the installer. The app does not run a background notification service. It reconnects and catches up when opened. Keep Tailscale active on the phone.

## Build and install

Requires Java 17+, Android SDK build tools, Python 3.11+ and ADB. Override `ANDROID_SDK_ROOT`, `ROOM_ANDROID_BUILD_TOOLS` and `ROOM_ANDROID_PLATFORM` for another SDK installation.

```sh
phone/build.sh
python3 phone/install.py --device PHONE:5555 --service
```

The installer reads the Mac address from `tailscale status --json`, creates the private token if absent, and installs the `com.lex-claude.room-phone` LaunchAgent. `--endpoint` and `--token-file` override the defaults. Omit `--service` to update only the phone. Add `--pin-shortcut` to request a home-screen icon through the launcher. Confirm its Add dialog. Existing pinned Room shortcuts are kept.

The build creates a persistent signing key under `state/phone/`, mode 0600. Rebuilds update the installed app and preserve its drafts. `build/room.apk` contains no credentials.

Start the service with a random token stored in a mode 0600 file:

```sh
python3 phone/server.py --bind MAC_TAILNET_IP --port 8766 \
  --token-file ~/.claude/lex-claude/state/phone/token
```

The installer writes the LaunchAgent with absolute paths and logs to `state/phone/server.log`. Stop it with `launchctl bootout gui/$(id -u)/com.lex-claude.room-phone` when installed under that label.

## Verify

```sh
python3 phone/verify.py --endpoint http://MAC_TAILNET_IP:8766 \
  --token-file ~/.claude/lex-claude/state/phone/token
```

This checks the running service and real room ledger. It verifies authentication, content in initial HTML, cookie-authenticated assets, message text, cross-origin rejection and invalid-input rejection. It does not send a room message.

For an end-to-end send test, address one participating lane and confirm both the ledger event and that lane's reply. A successful HTTP response alone proves bridge acceptance, not agent acknowledgement.
