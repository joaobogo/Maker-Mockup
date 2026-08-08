#!/usr/bin/env python3
"""Enforce the brief's shape. The caps are the product, not a nicety —
a brief that scrolls is a brief John stops reading.

    validate_brief.py brief.txt              -> report violations, exit 1 if any
    validate_brief.py brief.txt --fix        -> print a conformant brief, exit 0

--fix is deterministic truncation, used only after the model has already had
its one corrective retry. It drops trailing lines from over-long sections
(the model orders by priority, so the tail is the cheapest thing to lose).
"""
from __future__ import annotations

import re
import sys

SECTIONS = ["HIGH PRIORITY", "YOU NEED TO DO", "TEAM", "TODAY", "WATCHING"]
CAPS = {"HIGH PRIORITY": 5, "YOU NEED TO DO": 3, "WATCHING": 3, "TEAM": 6, "TODAY": 10}
WORD_CAP = 250


def parse(text):
    """-> (preamble, [(section, [lines])]). Tolerates markdown decoration."""
    order, cur, out, pre = [], None, {}, []
    for raw in text.splitlines():
        line = raw.strip()
        bare = re.sub(r"^[#*_\s>-]+|[#*_\s:]+$", "", line).upper()
        if bare in SECTIONS:
            cur = bare
            order.append(cur)
            out[cur] = []
            continue
        if not line:
            continue
        if cur is None:
            pre.append(line)
        else:
            out[cur].append(line)
    return pre, order, out


def body_lines(lines):
    """Content lines, ignoring an explicit empty marker."""
    return [l for l in lines if l.strip("-— ").strip().lower() not in ("clear", "")]


def words(text):
    return len(re.findall(r"[^\s]+", text))


def check(text):
    pre, order, sections = parse(text)
    bad = []

    missing = [s for s in SECTIONS if s not in sections]
    if missing:
        bad.append("missing section(s): " + ", ".join(missing))
    present = [s for s in order if s in SECTIONS]
    if present != [s for s in SECTIONS if s in present]:
        bad.append("sections out of order: " + " → ".join(present))
    if pre:
        bad.append(f"text before the first section: {pre[0][:60]!r}")

    for sec, cap in CAPS.items():
        n = len(body_lines(sections.get(sec, [])))
        if n > cap:
            bad.append(f"{sec}: {n} lines (cap {cap})")

    for sec, lines in sections.items():
        if not lines:
            bad.append(f"{sec}: empty — must say '— clear'")

    w = words(text)
    if w > WORD_CAP:
        bad.append(f"{w} words (cap {WORD_CAP})")

    if re.search(r"\b(hope you|good morning|let me know if|hi john|here'?s? your)\b", text, re.I):
        bad.append("pleasantry detected")

    return bad, order, sections


def fix(text):
    _, _, sections = parse(text)
    out = []
    for sec in SECTIONS:
        lines = sections.get(sec, [])
        body = body_lines(lines)
        out.append(sec)
        out.extend(body[: CAPS[sec]] if body else ["— clear"])
    # Word cap: shed the lowest-priority sections' tails until we fit.
    for sec in reversed(SECTIONS):
        while words("\n".join(out)) > WORD_CAP:
            idx = [i for i, l in enumerate(out) if l == sec]
            if not idx:
                break
            start = idx[0]
            end = next((i for i in range(start + 1, len(out)) if out[i] in SECTIONS), len(out))
            if end - start <= 2:
                break
            out.pop(end - 1)
    if words("\n".join(out)) > WORD_CAP:
        out.append("[truncated to fit the 250-word cap]")
    return "\n".join(out)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    text = open(args[0]).read() if args else sys.stdin.read()

    if "--fix" in sys.argv:
        print(fix(text))
        return 0

    bad, _, _ = check(text)
    if bad:
        for b in bad:
            print(f"- {b}", file=sys.stderr)
        return 1
    print("ok", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
