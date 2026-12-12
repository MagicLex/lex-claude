#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
SDK="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-$HOME/Library/Android/sdk}}"
TOOLS="$SDK/build-tools/${ROOM_ANDROID_BUILD_TOOLS:-36.1.0}"
PLATFORM="$SDK/platforms/${ROOM_ANDROID_PLATFORM:-android-36}/android.jar"
OUT="$PWD/build"
KEY_DIR="${ROOM_PHONE_KEY_DIR:-$HOME/.claude/lex-claude/state/phone}"
mkdir -p "$OUT/classes" "$OUT/dex" "$KEY_DIR"
chmod 700 "$KEY_DIR"
if [ ! -f "$KEY_DIR/signing.p12" ]; then
  python3 - "$KEY_DIR/signing.pass" <<'PY'
import os, secrets, sys
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as f: f.write(secrets.token_urlsafe(32))
PY
  keytool -genkeypair -keystore "$KEY_DIR/signing.p12" -storetype PKCS12 -storepass:file "$KEY_DIR/signing.pass" -alias room -keyalg RSA -keysize 3072 -validity 3650 -dname "CN=Room local app" >/dev/null
  chmod 600 "$KEY_DIR/signing.p12"
fi
"$TOOLS/aapt2" compile --dir android/res -o "$OUT/resources.zip"
"$TOOLS/aapt2" link -o "$OUT/unsigned.apk" --manifest android/AndroidManifest.xml -I "$PLATFORM" "$OUT/resources.zip"
javac --release 8 -classpath "$PLATFORM" -d "$OUT/classes" android/src/com/lex/room/RoomActivity.java
"$TOOLS/d8" --lib "$PLATFORM" --min-api 26 --output "$OUT/dex" "$OUT"/classes/com/lex/room/*.class
(cd "$OUT/dex" && zip -q "$OUT/unsigned.apk" classes.dex)
"$TOOLS/zipalign" -f -p 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"
"$TOOLS/apksigner" sign --ks "$KEY_DIR/signing.p12" --ks-pass "file:$KEY_DIR/signing.pass" --out "$OUT/room.apk" "$OUT/aligned.apk"
"$TOOLS/apksigner" verify "$OUT/room.apk"
printf 'Built %s\n' "$OUT/room.apk"
