"""WeeChat room layout, mentions, completion and deliberate reactions."""

import calendar
import glob
from contextlib import closing
import os
import json
import re
import sqlite3
import time

import weechat as w

w.register("room_at", "lex-claude", "2", "MIT", "Room messages and reactions", "shutdown", "")
for key, value in {"highlight_bg": "235", "own_bg": "236", "owner_mention_bg": "237", "script_fg": "244", "state": os.path.expanduser("~/.claude/lex-claude/state/irc"),
                   "sessions": os.path.expanduser("~/.claude*/sessions/*.json")}.items():
    if not w.config_is_set_plugin(key):
        w.config_set_plugin(key, value)

continuations = {}
groups = {}
reactions = {}
originals = {}
speakers = {}  # line pointer -> (nick, stamp, pills) of a header, (nick, None, None) of a body or spacer row
pending_body = {}
last_body = {}  # (buffer, nick) -> the line pointer of that speaker's last message body
last_click = ("", 0.0)
MENTION = re.compile(r"(?<![\w@])@([A-Za-z0-9_-]+)")
MORE = "\u2060"
# The bridge cuts a long message into IRC pieces (room-irc.py, message_pieces). A piece after the
# first joins its message's body, and the filter hides the piece's own line.
PIECE_TAG = "room_piece"
w.command("", "/mute filter addreplace room_piece irc.room.* " + PIECE_TAG + " *")


def piece_text(text):
    """A piece's text as it joins the body: ROW (two marks) starts a row; MORE continues the row
    and carries the space it was cut at."""
    marks = len(text) - len(text.lstrip(MORE))
    return ("\n" if marks > 1 else "") + text[marks:]


def join_piece(key, text):
    """Join a piece to its speaker's last body. False when that body is unknown (it came before this script)."""
    ptr = last_body.get(key)
    if ptr not in originals:
        return False
    buffer, raw, shaded, _ = originals[ptr]
    originals[ptr] = (buffer, raw + piece_text(text), shaded, False)
    replace_line(buffer, ptr, body(buffer, *shown(ptr)))
    return True


def nick_names(buffer):
    result = {}
    rows = w.infolist_get("nicklist", buffer, "")
    while w.infolist_next(rows):
        if w.infolist_string(rows, "type") == "nick":
            name = w.infolist_string(rows, "name")
            result[name.lower()] = name
    w.infolist_free(rows)
    return result


scripts = {"nicks": {"script", "leash"}, "mtime": 0}


def is_script(nick):
    """A script sender (lc say from a script, LC_ROOM_FROM=NAME): the bridge keys it from-NAME in nicks.json."""
    path = os.path.join(w.config_get_plugin("state"), "nicks.json")
    try:
        mtime = os.path.getmtime(path)
        if mtime != scripts["mtime"]:
            with open(path) as f:
                scripts["nicks"] |= {v["nick"] for k, v in json.load(f).items() if k.startswith("from-") and v.get("nick")}
            scripts["mtime"] = mtime
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return nick in scripts["nicks"]


presence = {"live": None, "mtime": 0, "drawn": None}


def live_nicks():
    """The nicks the bridge holds (nicks.json): it removes a session there when its process ends.
    None when the file cannot be read, so no line is marked gone on a guess."""
    path = os.path.join(w.config_get_plugin("state"), "nicks.json")
    try:
        mtime = os.path.getmtime(path)
        if mtime != presence["mtime"]:
            with open(path) as f:
                presence["live"] = {v["nick"] for k, v in json.load(f).items()
                                    if not k.startswith("_") and isinstance(v, dict) and v.get("nick")}
            presence["mtime"] = mtime
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return presence["live"]


def gone_nicks(buffer, nicks):
    """Which of nicks are lanes that left: not held by the bridge and not in the channel.
    The owner, script senders and outside IRC clients are never gone."""
    live = live_nicks()
    if live is None:
        return set()
    owner = w.buffer_get_string(buffer, "localvar_nick")
    present = nick_names(buffer)
    return {n for n in nicks if n and n not in live and n.lower() not in present
            and n not in (owner, owner + "-phone") and not is_script(n)}


def shown(ptr, gone=None):
    """A tracked row's text and shading as displayed: a gone speaker's row in the quiet gray, its header
    with a single "gone" badge instead of its status badges."""
    buffer, text, shaded, title = originals[ptr]
    who = speakers.get(ptr)
    if who and shaded != "own" and who[0] in (gone_nicks(buffer, {who[0]}) if gone is None else gone):
        shaded = "gone"
        if title:
            text = header(*who, shaded) if who[1] is not None else color("default", shaded)
    return text, shaded


def labels():
    """Identity names of live sessions (Picard), from the bridge's nicks.json."""
    try:
        with open(os.path.join(w.config_get_plugin("state"), "nicks.json")) as f:
            return [v["label"] for v in json.load(f).values() if v.get("label")]
    except (OSError, ValueError, AttributeError):
        return []


def room_at(data, item, buffer, completion):
    names = list(nick_names(buffer).values())
    for name in [*names, *(n.partition("-")[2] for n in names if "-" in n), *labels(), "all", "leads", "memory"]:
        w.completion_list_add(completion, "@" + name, 0, w.WEECHAT_LIST_POS_SORT)
    return w.WEECHAT_RC_OK


def mention_name(value, names):
    value = value.lower()
    if value in names:
        return names[value]
    exact = [n for n in names.values() if n.lower().partition("-")[2] == value]
    partial = [n for n in names.values() if len(value) >= 2 and
               (n.lower().startswith(value) or n.lower().partition("-")[2].startswith(value))]
    found = exact or partial
    return found[0] if len(found) == 1 else ""


def color(name, shaded=False):
    # A script's line, and every line of a lane that left, is set in one quiet gray.
    if shaded in ("quiet", "gone"):
        return w.color(w.config_get_plugin("script_fg"))
    option = "own_bg" if shaded == "own" else "highlight_bg"
    return w.color(name + ("," + w.config_get_plugin(option) if shaded else ""))


def width(buffer):
    window = w.window_search_with_buffer(buffer)
    return max(1, w.window_get_integer(window, "win_chat_width") - 1) if window else 0


def pad(buffer, text, shaded):
    if not shaded or shaded in ("quiet", "gone"):
        return text
    size = w.strlen_screen(w.string_remove_color(text, ""))
    return text + color("default", shaded) + " " * max(0, width(buffer) - size)


def wrap(text, columns):
    if columns < 2:
        return [text]
    rows = []
    for line in text.split("\n"):
        while w.strlen_screen(line) > columns:
            count, cut = 0, 0
            for char in line:
                count += w.strlen_screen(char)
                if count > columns:
                    break
                cut += 1
            space = line.rfind(" ", 0, cut + 1)
            cut = space if space > 0 else max(1, cut)
            rows.append(line[:cut].rstrip())
            line = line[cut:].lstrip(" ")
        rows.append(line)
    return rows


def body(buffer, text, shaded, inset=True):
    base = color("default", shaded)
    # A highlighted message uses one quiet background, including formatting resets.
    if shaded:
        text = w.string_remove_color(text, "")
    names = nick_names(buffer)

    def mention(match):
        name = mention_name(match[1], names)
        if name:
            shade = w.info_get("nick_color_name", name)
        elif match[1].lower() in ("all", "picard", "lead", "leads", "memory", "gate"):
            shade = "cyan"
        else:
            return match[0]
        ink = w.color(shade + "," + w.config_get_plugin("owner_mention_bg")) if name and name == w.buffer_get_string(buffer, "localvar_nick") and shaded != "gone" else color(shade, shaded)
        return ink + match[0] + base

    if inset:
        text = w.string_remove_color(text, "")
    rows = wrap(text, max(1, width(buffer) - 4)) if inset else [text]
    result = "\n".join(pad(buffer, base + ("  " if inset else "") + MENTION.sub(mention, row), shaded) for row in rows)
    return result + ("\n" + pad(buffer, base + " ", shaded) if inset else "")


def header(nick, stamp, pills, shaded):
    base = color("default", shaded)
    pills = [pill for pill in pills.split("|") if pill]
    # "@Picard" is the speaker's identity name: the header reads "Picard (hopsable-7b)".
    shown = f"{pills.pop(0)[1:]} ({nick})" if pills and pills[0].startswith("@") else nick
    ink = w.color("black,cyan")
    if shaded == "gone":
        # Its statuses ended with the session: one quiet badge says so.
        pills, ink = ["gone"], w.color(w.config_get_plugin("script_fg") + ",236")
    badges = " ".join(ink + " " + pill + " " + w.color("reset") + base for pill in pills)
    return (color("default", shaded) + "  " + color(w.info_get("nick_color_name", nick), shaded) + w.color("bold") + shown
            + w.color("reset") + base + ("  " + badges if badges else "")
            + "  " + color("darkgray", shaded) + time.strftime("%H:%M", time.localtime(stamp)))


def last_data(buffer):
    lines = w.hdata_pointer(w.hdata_get("buffer"), buffer, "own_lines")
    line = w.hdata_pointer(w.hdata_get("lines"), lines, "last_line")
    return w.hdata_pointer(w.hdata_get("line"), line, "data") if line else ""


def track(buffer, pointer, nick, text, stamp, title, shaded, pills=""):
    if not pointer:
        return
    reactions[pointer] = dict(buffer=buffer, nick=nick, text=text, stamp=stamp, title=title, shaded=shaded, pills=pills, event=None, badge="")
    while len(reactions) > 200:
        reactions.pop(min(reactions, key=lambda p: reactions[p]["stamp"]))


def room_line(data, line):
    buffer = line["buffer"]
    nick = next((tag[5:] for tag in line["tags"].split(",") if tag.startswith("nick_")), "")
    text = line["message"]
    plain = w.string_remove_color(text, "")
    key = (buffer, nick)
    shaded = line.get("highlight") == "1"
    owner = w.buffer_get_string(buffer, "localvar_nick")
    if nick in (owner, owner + "-phone"):
        shaded = "own"
    elif not shaded and is_script(nick):
        shaded = "quiet"
    if plain.startswith(MORE):
        shaded = shaded or continuations.get(key, False)
        if join_piece(key, w.string_remove_color(text, "")):
            return {"prefix": "", "message": text, "tags": line["tags"] + "," + PIECE_TAG}
    else:
        continuations[key] = shaded
        pills = re.match(r"^\[\[([^]]*)\]\] ", plain)
        if pills:
            text = text[len(pills[0]):]
            plain = plain[len(pills[0]):]
        stamp = int(line.get("date", 0)) or int(time.time())
        group = groups.get(buffer)
        separate = not group or group["nick"] != nick or stamp - group["stamp"] > 120
        if separate:
            group = groups[buffer] = dict(nick=nick, stamp=stamp, shaded=shaded, pointers=[])
        else:
            shaded = shaded or group["shaded"]
            if shaded and not group["shaded"]:
                for ptr in group["pointers"]:
                    if ptr not in originals:
                        continue
                    b, raw, _, is_header = originals[ptr]
                    tracked = reactions.get(ptr)
                    if tracked:
                        raw = header(tracked["nick"], tracked["stamp"], tracked["pills"], shaded)
                        tracked.update(title=raw, shaded=shaded)
                    originals[ptr] = (b, raw, shaded, is_header)
                reflow("", "", "")
            group.update(stamp=stamp, shaded=shaded)
        continuations[key] = shaded
        title = header(nick, stamp, pills[1] if pills else "", shaded)
        if separate:
            pointer = print_tracked(buffer, stamp, (buffer, color("default", shaded), shaded, True), (nick, None, None))
            group["pointers"].append(pointer)
        pointer = print_tracked(buffer, stamp, (buffer, title, shaded, True), (nick, stamp, pills[1] if pills else ""))
        track(buffer, pointer, nick, plain, stamp, title, shaded, pills[1] if pills else "")
        group["pointers"].append(pointer)
    pending_body[buffer] = (buffer, text, shaded, False, nick)
    return {"prefix": "", "message": text}


def print_tracked(buffer, stamp, row, who):
    """Print a header or spacer row as displayed, and track it with its speaker."""
    w.prnt_date_tags(buffer, stamp, "no_log,notify_none,slack_hdr", "\t")
    pointer = last_data(buffer)
    originals[pointer], speakers[pointer] = row, who
    text, shaded = shown(pointer)
    w.hdata_update(w.hdata_get("line_data"), pointer, {"message": pad(buffer, text, shaded)})
    return pointer


def live_lines(buffer, limit=400):
    lines = w.hdata_pointer(w.hdata_get("buffer"), buffer, "own_lines")
    line = w.hdata_pointer(w.hdata_get("lines"), lines, "last_line")
    for _ in range(limit):
        if not line:
            break
        yield w.hdata_pointer(w.hdata_get("line"), line, "data")
        line = w.hdata_pointer(w.hdata_get("line"), line, "prev_line")


def update_reactions(data, remaining):
    if not reactions:
        return w.WEECHAT_RC_OK
    active = {ptr for buffer in {r["buffer"] for r in reactions.values()} for ptr in live_lines(buffer)}
    for ptr in list(reactions):
        if ptr not in active:
            del reactions[ptr]
    path = os.path.join(w.config_get_plugin("state"), "events.sqlite3")
    try:
        with closing(sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=0.05)) as db:
            used = {(r["buffer"], r["event"]) for r in reactions.values() if r["event"]}
            gone = {b: gone_nicks(b, {r["nick"] for r in reactions.values() if r["buffer"] == b}) for b in {r["buffer"] for r in reactions.values()}}
            for ptr, row in reactions.items():
                if row["event"] is None:
                    owner = w.buffer_get_string(row["buffer"], "localvar_nick")
                    speaker = owner if row["nick"] == owner + "-phone" else row["nick"]
                    candidates = db.execute("""SELECT id,text FROM events WHERE nick=?
                        AND id BETWEEN ? AND ? ORDER BY id""",
                        (speaker, (row["stamp"] - 3) * 10**9, (row["stamp"] + 30) * 10**9))
                    said = w.string_remove_color(row["text"], "")
                    names = nick_names(row["buffer"])
                    said = MENTION.sub(lambda m: "@" + (mention_name(m[1], names) or m[1]), said)
                    row["event"] = next((r[0] for r in candidates if (row["buffer"], r[0]) not in used and
                                         re.sub(r"\*\*([^*]+)\*\*|`([^`]+)`", lambda m: m[1] or m[2], r[1]).startswith(said)), None)
                    if row["event"] is None:
                        continue
                    used.add((row["buffer"], row["event"]))
                pills = row["pills"].split("|")
                held = [pill for pill in pills if pill.startswith("needs ")]
                # 1 on the ask itself, 0 on a line the lane said while it waited, None while the ask is open.
                answered = held and db.execute("""SELECT max(s.event=:id) FROM solved s JOIN events e ON e.id=s.event
                    WHERE e.sender=(SELECT sender FROM events WHERE id=:id) AND s.event<=:id AND s.at>=:id""",
                    {"id": row["event"]}).fetchone()[0]
                if answered is not None and held:
                    row["pills"] = "|".join("solved" if pill in held else pill for pill in pills if answered or pill not in held)
                    row["title"], row["shown"] = header(row["nick"], row["stamp"], row["pills"], row["shaded"]), None
                    if ptr in originals:
                        buffer, _, shade, is_header = originals[ptr]
                        originals[ptr] = (buffer, header(row["nick"], row["stamp"], row["pills"], shade), shade, is_header)
                        speakers[ptr] = (row["nick"], row["stamp"], row["pills"])
                groups = {}
                for emoji, nick in db.execute("SELECT emoji,nick FROM reactions WHERE event=? ORDER BY emoji,nick", (row["event"],)):
                    groups.setdefault(emoji, []).append(nick)
                row["people"] = groups
                total = db.execute("SELECT count(*) FROM deliveries WHERE event=?", (row["event"],)).fetchone()[0]
                title, shaded = shown(ptr, gone[row["buffer"]]) if ptr in originals else (row["title"], row["shaded"])
                badge = "".join("  " + w.color("default,238") + "  " + emoji + (" " + str(len(names)) + ("/" + str(total) if total else "")) + "  " + w.color("reset") + color("default", shaded)
                                for emoji, names in groups.items())
                if (badge, shaded) != (row["badge"], row.get("shown")):
                    w.hdata_update(w.hdata_get("line_data"), ptr,
                                   {"message": pad(row["buffer"], title + color("darkgray", shaded) + badge, shaded)})
                    row["badge"], row["shown"] = badge, shaded
    except sqlite3.Error:
        pass
    return w.WEECHAT_RC_OK


def forget_buffer(data, signal, buffer):
    for ptr in [p for p, r in reactions.items() if r["buffer"] == buffer]:
        del reactions[ptr]
    for key in [k for k in continuations if k[0] == buffer]:
        del continuations[key]
    for ptr in [p for p, r in originals.items() if r[0] == buffer]:
        del originals[ptr]
        speakers.pop(ptr, None)
    pending_body.pop(buffer, None)
    groups.pop(buffer, None)
    for key in [k for k in last_body if k[0] == buffer]:
        del last_body[key]
    return w.WEECHAT_RC_OK


def replace_line(buffer, pointer, message):
    # WeeChat truncates newline updates unless this flag is set. Restore it before
    # returning to the input loop so IRC paste behavior stays unchanged.
    old = w.buffer_get_integer(buffer, "input_multiline")
    w.buffer_set(buffer, "input_multiline", "1")
    try:
        w.hdata_update(w.hdata_get("line_data"), pointer, {"prefix": "", "message": message})
    finally:
        w.buffer_set(buffer, "input_multiline", str(old))


def record_body(data, buffer, date, tags, displayed, highlight, prefix, message):
    if buffer in pending_body:
        *row, nick = pending_body.pop(buffer)
        ptr = last_data(buffer)
        originals[ptr], speakers[ptr] = tuple(row), (nick, None, None)
        last_body[(buffer, nick)] = ptr
        if buffer in groups:
            groups[buffer]["pointers"].append(ptr)
            groups[buffer]["pointers"] = groups[buffer]["pointers"][-400:]
        replace_line(buffer, ptr, body(buffer, *shown(ptr)))
    while len(originals) > 2000:
        first = next(iter(originals))
        originals.pop(first)
        speakers.pop(first, None)
    return w.WEECHAT_RC_OK


def reflow(data, signal, signal_data=""):
    active = {ptr for buffer in {r[0] for r in originals.values()} for ptr in live_lines(buffer)}
    gone = {buffer: gone_nicks(buffer, {speakers[p][0] for p, r in originals.items() if r[0] == buffer and p in speakers})
            for buffer in {r[0] for r in originals.values()}}
    for ptr, (buffer, _, _, title) in list(originals.items()):
        if ptr not in active:
            originals.pop(ptr)
            speakers.pop(ptr, None)
            continue
        text, shaded = shown(ptr, gone[buffer])
        if title:
            tracked = reactions.get(ptr, {})
            # A badge painted for another shading is redrawn by update_reactions.
            badge = tracked.get("badge", "") if tracked.get("shown", shaded) == shaded else ""
            rendered = pad(buffer, text + color("darkgray", shaded) + badge, shaded)
            if tracked and not badge:
                tracked["badge"] = ""
        else:
            rendered = body(buffer, text, shaded)
        replace_line(buffer, ptr, rendered)
    return w.WEECHAT_RC_OK


def presence_changed(data, remaining):
    """A lane that leaves (or comes back) is redrawn within one tick of the bridge's nicks.json."""
    live = live_nicks()
    if live != presence["drawn"]:
        presence["drawn"] = live
        reflow("", "", "")
        update_reactions("", 0)
    return w.WEECHAT_RC_OK


def queue_reflow(data, signal, signal_data):
    w.hook_timer(1, 0, 1, "reflow", "")
    return w.WEECHAT_RC_OK


def input_mentions(data, modifier, buffer, text):
    if w.buffer_get_string(buffer, "full_name").startswith("irc.room."):
        return body(buffer, text, False, inset=False)
    return text


def restyle(data, remaining):
    hb, hd = w.hdata_get("buffer"), w.hdata_get("line_data")
    buffer = w.hdata_get_list(hb, "gui_buffers")
    while buffer:
        if w.buffer_get_string(buffer, "full_name").startswith("irc.room."):
            previous = spacer = ""
            from_cache = set()
            try:
                saved_raw = json.loads(w.buffer_get_string(buffer, "localvar_room_raw") or "{}")
            except ValueError:
                saved_raw = {}
            for ptr in reversed(list(live_lines(buffer))):
                tags = [w.hdata_string(hd, ptr, str(i) + "|tags_array")
                        for i in range(w.hdata_integer(hd, ptr, "tags_count"))]
                text = w.string_remove_color(w.hdata_string(hd, ptr, "message"), "")
                if "slack_hdr" in tags:
                    if text.strip():
                        previous = ptr
                    else:
                        spacer = ptr
                    continue
                if "irc_privmsg" not in tags:
                    continue
                cached = saved_raw.get(ptr)
                if cached and cached[0] == w.hdata_time(hd, ptr, "date"):
                    text = cached[1]
                    from_cache.add(ptr)
                else:
                    text = " ".join(part.rstrip() for part in text.split("\n")).strip()
                nick = next((tag[5:] for tag in tags if tag.startswith("nick_")), "")
                shaded = bool(w.hdata_char(hd, ptr, "highlight"))
                owner = w.buffer_get_string(buffer, "localvar_nick")
                if nick in (owner, owner + "-phone"):
                    shaded = "own"
                    stamp = w.hdata_time(hd, ptr, "date")
                    try:
                        path = os.path.join(w.config_get_plugin("state"), "events.sqlite3")
                        with closing(sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=0.05)) as db:
                            saved = db.execute("SELECT text FROM events WHERE nick=? AND id BETWEEN ? AND ? ORDER BY id",
                                               (owner, (stamp - 3) * 10**9, (stamp + 30) * 10**9))
                            text = next((r[0] for r in saved if r[0].startswith(text.rstrip())), text)
                    except sqlite3.Error:
                        pass
                key = (buffer, nick)
                if text.startswith(MORE):
                    shaded = shaded or continuations.get(key, False)
                    if PIECE_TAG not in tags:
                        # A piece the previous script drew as a body of its own: the bridge then
                        # dropped the space it cut at, so the piece joins with one.
                        if last_body.get(key) in originals:
                            b, raw, s, _ = originals[last_body[key]]
                            originals[last_body[key]] = (b, raw + " " + text.lstrip(MORE), s, False)
                            w.hdata_update(hd, ptr, {"tags_array": ",".join(tags + [PIECE_TAG])})
                            continue
                    else:
                        # A body saved at the reload already holds its pieces.
                        if last_body.get(key) in originals and last_body[key] not in from_cache:
                            b, raw, s, _ = originals[last_body[key]]
                            originals[last_body[key]] = (b, raw + piece_text(text), s, False)
                        continue
                else:
                    last_body[key] = ptr
                    continuations[key] = shaded
                    if previous:
                        stamp = w.hdata_time(hd, ptr, "date")
                        old = w.string_remove_color(w.hdata_string(hd, previous, "message"), "").replace("▌", "").strip()
                        match = re.match(re.escape(nick) + r"\s+(.*?)\s*\d\d:\d\d", old)
                        title = header(nick, stamp, match[1].strip() if match else "", shaded)
                        originals[previous] = (buffer, title, shaded, True)
                        speakers[previous] = (nick, stamp, match[1].strip() if match else "")
                        track(buffer, previous, nick, text, stamp, title, shaded, match[1].strip() if match else "")
                        if spacer:
                            originals[spacer], speakers[spacer] = (buffer, color("default", shaded), shaded, True), (nick, None, None)
                originals[ptr] = (buffer, text, shaded, False)
                speakers[ptr] = (nick, None, None)
                previous = spacer = ""
        buffer = w.hdata_pointer(hb, buffer, "next_buffer")
    presence["drawn"] = live_nicks()
    reflow("", "", "")
    update_reactions("", 0)
    return w.WEECHAT_RC_OK


def shutdown():
    # A reload (lc update) closes the lanes buffer: the core buffer remembers it was on screen.
    lanes_buf = w.buffer_search("python", "lanes")
    if lanes_buf and lanes_buf == w.current_buffer():
        w.buffer_set(w.buffer_search_main(), "localvar_set_room_lanes_shown", "1")
    hd = w.hdata_get("line_data")
    for buffer in {r[0] for r in originals.values()}:
        live = set(live_lines(buffer))
        rows = {ptr: [w.hdata_time(hd, ptr, "date"), row[1]]
                for ptr, row in originals.items() if ptr in live and row[0] == buffer and not row[3]}
        w.buffer_set(buffer, "localvar_set_room_raw", json.dumps(rows))
    return w.WEECHAT_RC_OK


def divider(data, item, window):
    return w.color("238") + "─" * max(1, w.window_get_integer(window, "win_width"))

w.bar_item_new("room_divider", "divider", "")

accounts = {"rows": [], "at": "", "error": "", "open": True, "actions": []}
ACCOUNTS_PY = os.path.expanduser("~/.claude/lex-claude/accounts.py")


def pct_color(row):
    if row["blocked"] or row["percent"] >= 90:
        return w.color("red")
    return w.color("yellow" if row["percent"] >= 75 else "green")


def accounts_item(data, item, window):
    # actions[i] is what a click on line i does: fold the bar, open the account's usage page, or log it in.
    arrow = "▾" if accounts["open"] else "▸"
    lines = [w.color("bold") + arrow + " accounts" + w.color("reset") + w.color("238") + "  " + accounts["at"]]
    actions = ["toggle"]
    for a in accounts["rows"]:
        live = w.color("cyan") + f" {a['live']} live" if a.get("live") else ""
        # A 429 is no login problem: the account keeps its last good limits and says when they were read.
        limited = a.get("error") == "rate-limited"
        read = time.strftime("%H:%M", time.localtime(a["read_at"])) if a.get("read_at") else ""
        problem = not limited and (a.get("error") or (a.get("same_as") and "same account as " + a["same_as"]))
        ends = a.get("login_ends")
        if not problem and ends and calendar.timegm(time.strptime(ends[:19], "%Y-%m-%dT%H:%M:%S")) - time.time() < 7 * 86400:
            problem = "login ends " + ends[:10]
        if not accounts["open"]:
            short = " ".join(f"{pct_color(l)}{l['percent']:.0f}%" for l in a.get("limits", []))
            if limited:
                short += w.color("yellow") + (f" {read}" if read and short else " rate-limited")
            lines.append(w.color("bold") + f"{a['name']:<6}" + w.color("reset") + (w.color("red") + problem if problem else short) + live)
            actions.append(("login" if problem else "open", a["name"]))
            continue
        lines += ["", w.color("bold") + a["name"] + w.color("reset") + live]
        actions += [None, ("open", a["name"])]
        if a.get("email"):
            lines.append(w.color("244") + a["email"] + " " + (a.get("plan") or ""))
            actions.append(("open", a["name"]))
        if problem:
            lines.append(w.color("red") + problem + w.color("238") + "  click: log in")
            actions.append(("login", a["name"]))
        elif limited:
            lines.append(w.color("yellow") + "rate-limited" + (f", last read {read}" if read else ", no read yet"))
            actions.append(("open", a["name"]))
        for l in a.get("limits", []):
            reset = time.strftime("%a %H:%M", time.localtime(calendar.timegm(time.strptime(l["resets_at"][:19], "%Y-%m-%dT%H:%M:%S")))) if l.get("resets_at") else ""
            lines.append(f"{w.color('default')}{l['label']:<6}{pct_color(l)}{l['percent']:>5.1f}%{' full' if l['blocked'] else '     '}{w.color('238')} {reset}")
            actions.append(("open", a["name"]))
    if accounts["error"]:
        lines.append(w.color("red") + accounts["error"])
        actions.append(None)
    accounts["actions"] = actions
    return "\n".join(lines)


def accounts_click(data, signal, focus):
    try:
        action = accounts["actions"][int(focus.get("_bar_item_line", "-1"))]
    except (ValueError, IndexError):
        return w.WEECHAT_RC_OK
    if action == "toggle":
        accounts["open"] = not accounts["open"]
        w.bar_item_update("room_accounts")
    elif action:
        verb = "login-tab" if action[0] == "login" else "open"
        w.hook_process(f"python3 {ACCOUNTS_PY} {verb} {action[1]}", 30000, "accounts_ran", "")
    return w.WEECHAT_RC_OK


def accounts_ran(data, command, rc, out, err):
    return w.WEECHAT_RC_OK


def accounts_done(data, command, rc, out, err):
    accounts.setdefault("buf", "")
    accounts["buf"] += out or ""
    if int(rc) >= 0:
        try:
            accounts["rows"] = json.loads(accounts["buf"])
            accounts["error"] = ""
            accounts["at"] = time.strftime("%H:%M")
        except ValueError:
            accounts["error"] = "accounts.py: " + (err or "no output").strip()[:200]
        accounts["buf"] = ""
        w.bar_item_update("room_accounts")
    return w.WEECHAT_RC_OK


def accounts_refresh(data, remaining):
    w.hook_process(f"python3 {ACCOUNTS_PY} --json", 30000, "accounts_done", "")
    return w.WEECHAT_RC_OK


def accounts_watch(data, remaining):
    # lc accounts, logins and launch picks rewrite the cache: show their result without a fetch.
    path = os.path.expanduser("~/.claude/lex-claude/state/accounts.json")
    try:
        mtime = os.path.getmtime(path)
        if mtime != accounts.get("mtime"):
            accounts["rows"] = json.load(open(path))
            accounts["mtime"] = mtime
            accounts["at"] = time.strftime("%H:%M", time.localtime(mtime))
            w.bar_item_update("room_accounts")
    except (OSError, ValueError):
        pass
    return w.WEECHAT_RC_OK


def members_item(data, item, window):
    """Who is in the channel on screen, as in an IRC nick list: above the accounts in the right bar."""
    buffer = w.window_get_pointer(window or w.current_window(), "buffer")
    if w.buffer_get_string(buffer, "localvar_type") != "channel":
        return ""
    nicks = sorted(nick_names(buffer).values(), key=str.lower)
    lines = [w.color("bold") + w.buffer_get_string(buffer, "short_name") + w.color("reset") + w.color("238") + f"  {len(nicks)}"]
    lines += [w.color(w.info_get("nick_color_name", n) or "default") + n for n in nicks]
    return "\n".join(lines + [""])


def members_changed(data, signal, signal_data):
    w.bar_item_update("room_members")
    return w.WEECHAT_RC_OK


w.bar_item_new("room_members", "members_item", "")
for signal in ("nicklist_nick_added", "nicklist_nick_removed", "buffer_switch", "window_switch", "nicklist_nick_changed"):
    w.hook_signal(signal, "members_changed", "")
w.bar_item_new("room_accounts", "accounts_item", "")
w.hook_timer(5000, 0, 0, "accounts_watch", "")
w.hook_hsignal("room_accounts_click", "accounts_click", "")
w.key_bind("mouse", {"@item(room_accounts):button1": "hsignal:room_accounts_click"})
w.hook_timer(300000, 0, 0, "accounts_refresh", "")
w.hook_timer(1, 0, 1, "accounts_refresh", "")

lanes = {"shown": None}


def cut(text, columns):
    """text in at most columns screen cells, with an ellipsis when cut."""
    if w.strlen_screen(text) <= columns:
        return text + " " * (columns - w.strlen_screen(text))
    out, used = "", 0
    for char in text:
        if used + w.strlen_screen(char) > columns - 1:
            break
        out += char
        used += w.strlen_screen(char)
    return out + "…" + " " * (columns - 1 - used)


def lanes_buffer():
    buffer = w.buffer_search("python", "lanes")
    if not buffer:
        buffer = w.buffer_new("lanes", "", "", "lanes_closed", "")
        w.buffer_set(buffer, "type", "free")
        w.buffer_set(buffer, "title", "lanes: each lane sets its own row with lc irc row PCT NEXT BLOCKER")
        w.buffer_set(buffer, "notify", "0")
        lanes["shown"] = None
        main = w.buffer_search_main()
        if w.buffer_get_string(main, "localvar_room_lanes_shown"):
            w.buffer_set(main, "localvar_del_room_lanes_shown", "")
            w.buffer_set(buffer, "display", "1")
    return buffer


def lanes_closed(data, buffer):
    lanes["shown"] = None
    return w.WEECHAT_RC_OK


def lanes_render(data, remaining):
    """One row per live lane: name, % done, next action, blocker.

    A Claude lane is live while its session file exists (Claude Code removes it at exit); a Codex
    lane while the bridge lists its thread as present."""
    state = w.config_get_plugin("state")
    try:
        with open(os.path.join(state, "nicks.json")) as f:
            nicks = json.load(f)
    except (OSError, ValueError):
        nicks = {}
    live = {}
    for path in glob.glob(w.config_get_plugin("sessions")):
        try:
            with open(path) as f:
                d, _ = json.JSONDecoder().raw_decode(f.read())
            if d.get("kind", "interactive") == "interactive" and d.get("sessionId"):
                sid = d["sessionId"].lower()
                # The bridge's nick holds the launch name of a moved lane whose file shows the copy's title.
                live[sid] = {"nick": nicks.get(sid, {}).get("nick") or d.get("name") or sid[:8]}
        except (OSError, ValueError, AttributeError):
            continue
    live.update({k: v for k, v in nicks.items() if k.startswith("codex-") and v.get("present", True)})
    try:
        with open(os.path.join(state, "rows.json")) as f:
            rows = json.load(f)
    except (OSError, ValueError):
        rows = {}
    buffer = lanes_buffer()
    window = w.window_search_with_buffer(buffer)
    columns = w.window_get_integer(window, "win_chat_width") if window else int(w.info_get("term_width", "") or 100)
    height = w.window_get_integer(window, "win_chat_height") if window else int(w.info_get("term_height", "") or 30) - 4
    name_w = max([4] + [w.strlen_screen(v["nick"]) for v in live.values()]) + 2
    pct_w = 9  # "standing" and a space
    rest = max(20, columns - name_w - pct_w)
    next_w = rest * 3 // 5
    block_w = rest - next_w - 2
    lines = [w.color("bold") + cut("lane", name_w) + cut("%".rjust(pct_w - 1), pct_w) + cut("next action", next_w) + "  " + cut("blocker", block_w) + w.color("reset")]
    # Lanes with a row first: a table too long for the window hides only lanes that report nothing.
    entries = sorted(live.items(), key=lambda kv: (kv[0] not in rows, kv[1]["nick"].lower()))
    if len(entries) > height - 1:
        entries, hidden = entries[:height - 2], len(entries) - (height - 2)
    else:
        hidden = 0
    for key, v in entries:
        row = rows.get(key)
        name = w.color(w.info_get("nick_color_name", v["nick"]) or "default") + cut(v["nick"], name_w) + w.color("reset")
        if not row:
            lines.append(name + w.color("238") + cut("-".rjust(pct_w - 1), pct_w) + cut("no row yet", next_w) + w.color("reset"))
            continue
        pct = row.get("pct", 0)
        if pct is None:
            ink, shown = w.color("cyan"), "standing"
        else:
            ink, shown = w.color("green" if pct >= 100 else "default"), f"{pct}%".rjust(pct_w - 1)
        blocker = row.get("blocker") or "-"
        lines.append(name + ink + cut(shown, pct_w) + w.color("reset") + cut(row.get("next", ""), next_w) + "  "
                     + w.color("red" if row.get("blocker") else "238") + cut(blocker, block_w) + w.color("reset"))
    if hidden:
        lines.append(w.color("238") + f"+{hidden} more lanes" + w.color("reset"))
    if lines != lanes["shown"]:
        w.buffer_clear(buffer)
        for y, line in enumerate(lines):
            w.prnt_y(buffer, y, line)
        lanes["shown"] = lines
    return w.WEECHAT_RC_OK


def lanes_resize(data, signal, signal_data):
    lanes["shown"] = None
    lanes_render("", 0)
    return w.WEECHAT_RC_OK


w.hook_timer(3000, 0, 0, "lanes_render", "")
w.hook_timer(1, 0, 1, "lanes_render", "")
for signal in ("signal_sigwinch", "window_switch", "buffer_switch"):
    w.hook_signal(signal, "lanes_resize", "")


def reaction_click(data, signal, focus):
    line = focus.get("_chat_line", "")
    pointer = w.hdata_pointer(w.hdata_get("line"), line, "data") if line else ""
    row = reactions.get(pointer)
    if row and row.get("people"):
        text = " | ".join(emoji + " " + ", ".join(names) for emoji, names in row["people"].items())
        w.prnt(row["buffer"], w.prefix("network") + "Reactions: " + text)
    return w.WEECHAT_RC_OK


def reply_click(data, signal, focus):
    global last_click
    line = focus.get("_chat_line", "")
    pointer = w.hdata_pointer(w.hdata_get("line"), line, "data") if line else ""
    if not pointer:
        return w.WEECHAT_RC_OK
    if "slack_hdr" in focus.get("_chat_line_tags", ""):
        w.hook_hsignal_send("room_go", focus)
        return w.WEECHAT_RC_OK
    now = time.monotonic()
    previous, stamp = last_click
    last_click = (pointer, now)
    if previous != pointer or now - stamp > 0.45:
        return w.WEECHAT_RC_OK
    last_click = ("", 0.0)
    buffer = w.hdata_pointer(w.hdata_get("line_data"), pointer, "buffer")
    # Continuation rows belong to the closest message header above them.
    for _ in range(50):
        if not line:
            break
        ptr = w.hdata_pointer(w.hdata_get("line"), line, "data")
        row = reactions.get(ptr)
        if row:
            prefix = "@" + row["nick"] + " "
            if row.get("event"):
                prefix += "[" + "e" + format(row["event"], "x") + "] "
            draft = w.buffer_get_string(buffer, "input")
            if not draft.startswith(prefix):
                w.buffer_set(buffer, "input", prefix + draft)
                w.buffer_set(buffer, "input_pos", str(len(prefix + draft)))
            break
        line = w.hdata_pointer(w.hdata_get("line"), line, "prev_line")
    return w.WEECHAT_RC_OK


w.hook_hsignal("room_reply", "reply_click", "")
w.hook_hsignal("room_reactions", "reaction_click", "")
# key_bind only adds missing bindings; clear the room's binding before replacing it.
w.key_unbind("mouse", "@chat(irc.room.*):button1")
w.key_bind("mouse", {"@chat(irc.room.*):button1": "hsignal:room_reply",
                     "@chat(irc.room.*):button2": "hsignal:room_reactions"})

w.hook_completion("room_at", "@names of the lanes' room", "room_at", "")
w.hook_line("formatted", "irc.room.*", "irc_privmsg", "room_line", "")
w.hook_print("", "irc_privmsg", "", 0, "record_body", "")
w.hook_modifier("input_text_display", "input_mentions", "")
for signal in ("window_switch", "buffer_switch", "signal_sigwinch"):
    w.hook_signal(signal, "queue_reflow", "")
w.hook_command_run("/window *", "queue_reflow", "")
w.hook_timer(2000, 0, 0, "update_reactions", "")
w.hook_timer(2000, 0, 0, "presence_changed", "")
w.hook_signal("buffer_closing", "forget_buffer", "")
w.hook_timer(1, 0, 1, "restyle", "")
