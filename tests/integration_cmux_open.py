#!/usr/bin/env python3
"""A tab that cmux-open.sh opens runs its command while an oh-my-zsh update is due. Needs a running cmux and oh-my-zsh.
The update is made due by UPDATE_ZSH_DAYS=0, and the tab does not take the focus. It closes at the end."""
import json, os, pathlib, subprocess, tempfile, time

ROOT = pathlib.Path(__file__).resolve().parent.parent
with tempfile.TemporaryDirectory() as tmp:
    script = (ROOT / "cmux-open.sh").read_text()
    assert script.count("--focus true") == 1
    opener, launch, out = (pathlib.Path(tmp) / n for n in ("open.sh", "probe.launch", "out"))
    opener.write_text(script.replace("--focus true", "--focus false --env UPDATE_ZSH_DAYS=0"))
    # The same two shells as a lane: the tab's own, then the launcher's zsh -lic.
    launch.write_text(f"#!/bin/bash\nexec /bin/zsh -lic 'echo $DISABLE_AUTO_UPDATE > {out}'\n")
    launch.chmod(0o755)
    made = json.loads(subprocess.run(["bash", str(opener), str(ROOT), "test cmux-open", "closes itself", str(launch)],
                                     env={**os.environ, "CMUX_QUIET": "1"}, capture_output=True, text=True, check=True).stdout)
    try:
        for _ in range(40):
            if out.exists() and out.read_text():
                break
            time.sleep(0.5)
        assert out.exists(), "the command never ran: the tab's shell waits for an answer"
        assert out.read_text().strip() == "true", out.read_text()
    finally:
        subprocess.run(["cmux", "workspace", "close", made["workspace_ref"], "--force"], capture_output=True)
print("ok: the command ran with an update due")
