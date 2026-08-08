#!/usr/bin/env python3
"""Plain brief -> Teams/Outlook-safe HTML. Section headers bold, lines kept."""
import html
import re
import sys

SECTIONS = {"HIGH PRIORITY", "YOU NEED TO DO", "TEAM", "TODAY", "WATCHING"}

out = []
for raw in sys.stdin.read().splitlines():
    line = raw.rstrip()
    if not line.strip():
        continue
    esc = html.escape(line)
    if re.sub(r"[^A-Z ]", "", line.strip().upper()).strip() in SECTIONS:
        out.append(f"<br><b>{esc.strip()}</b>")
    else:
        out.append(esc)
body = "<br>".join(out)
if body.startswith("<br>"):
    body = body[4:]
sys.stdout.write("<div>" + body + "</div>")
