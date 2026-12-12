"""WeeChat room layout, mentions, completion and deliberate reactions."""

from contextlib import closing
import os
import json
import re
import sqlite3
import time

import weechat as w

w.register("room_at", "lex-claude", "2", "MIT", "Room messages and reactions", "shutdown", "")
for key, value in {"highlight_bg": "235", "own_bg": "236", "owner_mention_bg": "237", "state": os.path.expanduser("~/.claude/lex-claude/state/irc")}.items():
    if not w.config_is_set_plugin(key):
        w.config_set_plugin(key, value)

continuations = {}
groups = {}
reactions = {}
originals = {}
pending_body = {}
MENTION = re.compile(r"(?<![\w@])@([A-Za-z0-9_-]+)")


def nick_names(buffer):
    result = {}
    rows = w.infolist_get("nicklist", buffer, "")
    while w.infolist_next(rows):
        if w.infolist_string(rows, "type") == "nick":
            name = w.infolist_string(rows, "name")
            result[name.lower()] = name
    w.infolist_free(rows)
    return result


def room_at(data, item, buffer, completion):
    for name in [*nick_names(buffer).values(), "all", "leads", "memory"]:
        w.completion_list_add(completion, "@" + name, 0, w.WEECHAT_LIST_POS_SORT)
    return w.WEECHAT_RC_OK


def color(name, shaded=False):
    option = "own_bg" if shaded == "own" else "highlight_bg"
    return w.color(name + ("," + w.config_get_plugin(option) if shaded else ""))


def width(buffer):
    window = w.window_search_with_buffer(buffer)
    return max(1, w.window_get_integer(window, "win_chat_width") - 1) if window else 0


def pad(buffer, text, shaded):
    if not shaded:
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
        name = names.get(match[1].lower())
        if name:
            shade = w.info_get("nick_color_name", name)
        elif match[1].lower() in ("all", "lead", "leads", "memory", "gate"):
            shade = "cyan"
        else:
            return match[0]
        ink = w.color(shade + "," + w.config_get_plugin("owner_mention_bg")) if name and name == w.buffer_get_string(buffer, "localvar_nick") else color(shade, shaded)
        return ink + match[0] + base

    if inset:
        text = w.string_remove_color(text, "")
    rows = wrap(text, max(1, width(buffer) - 4)) if inset else [text]
    result = "\n".join(pad(buffer, base + ("  " if inset else "") + MENTION.sub(mention, row), shaded) for row in rows)
    return result + ("\n" + pad(buffer, base + " ", shaded) if inset else "")


def header(nick, stamp, pills, shaded):
    base = color("default", shaded)
    badges = " ".join(w.color("black,cyan") + " " + pill + " " + w.color("reset") + base
                      for pill in pills.split("|") if pill)
    return (color("default", shaded) + "  " + color(w.info_get("nick_color_name", nick), shaded) + w.color("bold") + nick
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
    if nick == w.buffer_get_string(buffer, "localvar_nick"):
        shaded = "own"
    if plain.startswith("\u2060"):
        shaded = shaded or continuations.get(key, False)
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
            w.prnt_date_tags(buffer, stamp, "no_log,notify_none,slack_hdr", "\t" + pad(buffer, color("default", shaded), shaded))
            pointer = last_data(buffer)
            originals[pointer] = (buffer, color("default", shaded), shaded, True)
            group["pointers"].append(pointer)
        w.prnt_date_tags(buffer, stamp, "no_log,notify_none,slack_hdr", "\t" + pad(buffer, title, shaded))
        pointer = last_data(buffer)
        originals[pointer] = (buffer, title, shaded, True)
        track(buffer, pointer, nick, plain, stamp, title, shaded, pills[1] if pills else "")
        group["pointers"].append(pointer)
    pending_body[buffer] = (buffer, text, shaded, False)
    return {"prefix": "", "message": text}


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
            for ptr, row in reactions.items():
                if row["event"] is None:
                    candidates = db.execute("""SELECT id,text FROM events WHERE nick=?
                        AND id BETWEEN ? AND ? ORDER BY id""",
                        (row["nick"], (row["stamp"] - 3) * 10**9, (row["stamp"] + 30) * 10**9))
                    shown = w.string_remove_color(row["text"], "")
                    row["event"] = next((r[0] for r in candidates if (row["buffer"], r[0]) not in used and
                                         re.sub(r"\*\*([^*]+)\*\*|`([^`]+)`", lambda m: m[1] or m[2], r[1]).startswith(shown)), None)
                    if row["event"] is None:
                        continue
                    used.add((row["buffer"], row["event"]))
                groups = {}
                for emoji, nick in db.execute("SELECT emoji,nick FROM reactions WHERE event=? ORDER BY emoji,nick", (row["event"],)):
                    groups.setdefault(emoji, []).append(nick)
                row["people"] = groups
                total = db.execute("SELECT count(*) FROM deliveries WHERE event=?", (row["event"],)).fetchone()[0]
                badge = "".join("  " + w.color("default,238") + "  " + emoji + (" " + str(len(names)) + ("/" + str(total) if total else "")) + "  " + w.color("reset") + color("default", row["shaded"])
                                for emoji, names in groups.items())
                if badge != row["badge"]:
                    w.hdata_update(w.hdata_get("line_data"), ptr,
                                   {"message": pad(row["buffer"], row["title"] + color("darkgray", row["shaded"]) + badge, row["shaded"])})
                    row["badge"] = badge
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
    pending_body.pop(buffer, None)
    groups.pop(buffer, None)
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
        row = pending_body.pop(buffer)
        ptr = last_data(buffer)
        originals[ptr] = row
        if buffer in groups:
            groups[buffer]["pointers"].append(ptr)
            groups[buffer]["pointers"] = groups[buffer]["pointers"][-400:]
        replace_line(buffer, ptr, body(buffer, row[1], row[2]))
    while len(originals) > 2000:
        originals.pop(next(iter(originals)))
    return w.WEECHAT_RC_OK


def reflow(data, signal, signal_data=""):
    active = {ptr for buffer in {r[0] for r in originals.values()} for ptr in live_lines(buffer)}
    for ptr, (buffer, text, shaded, title) in list(originals.items()):
        if ptr not in active:
            originals.pop(ptr)
            continue
        if title:
            badge = reactions.get(ptr, {}).get("badge", "")
            rendered = pad(buffer, text + color("darkgray", shaded) + badge, shaded)
        else:
            rendered = body(buffer, text, shaded)
        replace_line(buffer, ptr, rendered)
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
            previous = ""
            try:
                saved_raw = json.loads(w.buffer_get_string(buffer, "localvar_room_raw") or "{}")
            except ValueError:
                saved_raw = {}
            for ptr in reversed(list(live_lines(buffer))):
                tags = [w.hdata_string(hd, ptr, str(i) + "|tags_array")
                        for i in range(w.hdata_integer(hd, ptr, "tags_count"))]
                text = w.string_remove_color(w.hdata_string(hd, ptr, "message"), "")
                if "slack_hdr" in tags and text.strip():
                    previous = ptr
                    continue
                if "irc_privmsg" not in tags:
                    continue
                cached = saved_raw.get(ptr)
                if cached and cached[0] == w.hdata_time(hd, ptr, "date"):
                    text = cached[1]
                else:
                    text = " ".join(part.rstrip() for part in text.split("\n")).strip()
                nick = next((tag[5:] for tag in tags if tag.startswith("nick_")), "")
                shaded = bool(w.hdata_char(hd, ptr, "highlight"))
                if nick == w.buffer_get_string(buffer, "localvar_nick"):
                    shaded = "own"
                    stamp = w.hdata_time(hd, ptr, "date")
                    try:
                        path = os.path.join(w.config_get_plugin("state"), "events.sqlite3")
                        with closing(sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=0.05)) as db:
                            saved = db.execute("SELECT text FROM events WHERE nick=? AND id BETWEEN ? AND ? ORDER BY id",
                                               (nick, (stamp - 3) * 10**9, (stamp + 30) * 10**9))
                            text = next((r[0] for r in saved if r[0].startswith(text.rstrip())), text)
                    except sqlite3.Error:
                        pass
                key = (buffer, nick)
                if text.startswith("\u2060"):
                    shaded = shaded or continuations.get(key, False)
                else:
                    continuations[key] = shaded
                    if previous:
                        stamp = w.hdata_time(hd, ptr, "date")
                        old = w.string_remove_color(w.hdata_string(hd, previous, "message"), "").replace("▌", "").strip()
                        match = re.match(re.escape(nick) + r"\s+(.*?)\s*\d\d:\d\d", old)
                        title = header(nick, stamp, match[1].strip() if match else "", shaded)
                        w.hdata_update(hd, previous, {"message": pad(buffer, title, shaded)})
                        originals[previous] = (buffer, title, shaded, True)
                        track(buffer, previous, nick, text, stamp, title, shaded, match[1].strip() if match else "")
                replace_line(buffer, ptr, body(buffer, text, shaded))
                originals[ptr] = (buffer, text, shaded, False)
                previous = ""
        buffer = w.hdata_pointer(hb, buffer, "next_buffer")
    update_reactions("", 0)
    return w.WEECHAT_RC_OK


def shutdown():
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

def reaction_click(data, signal, focus):
    line = focus.get("_chat_line", "")
    pointer = w.hdata_pointer(w.hdata_get("line"), line, "data") if line else ""
    row = reactions.get(pointer)
    if row and row.get("people"):
        text = " | ".join(emoji + " " + ", ".join(names) for emoji, names in row["people"].items())
        w.prnt(row["buffer"], w.prefix("network") + "Reactions: " + text)
    return w.WEECHAT_RC_OK


w.hook_hsignal("room_reactions", "reaction_click", "")
w.key_bind("mouse", {"@chat(irc.room.*):button2": "hsignal:room_reactions"})

w.hook_completion("room_at", "@names of the lanes' room", "room_at", "")
w.hook_line("formatted", "irc.room.*", "irc_privmsg", "room_line", "")
w.hook_print("", "irc_privmsg", "", 0, "record_body", "")
w.hook_modifier("input_text_display", "input_mentions", "")
for signal in ("window_switch", "buffer_switch", "signal_sigwinch"):
    w.hook_signal(signal, "queue_reflow", "")
w.hook_command_run("/window *", "queue_reflow", "")
w.hook_timer(2000, 0, 0, "update_reactions", "")
w.hook_signal("buffer_closing", "forget_buffer", "")
w.hook_timer(1, 0, 1, "restyle", "")
