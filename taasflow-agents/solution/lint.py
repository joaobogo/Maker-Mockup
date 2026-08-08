#!/usr/bin/env python3
"""
Static checks over the generated flow definitions.

    python3 build.py && python3 lint.py

Catches the mistakes that survive a successful import and only show up as a
red run three days later:

  * runAfter pointing at a name that is not a sibling action
  * body('X') / outputs('X') referring to an action that does not exist
  * variables('X') with no matching InitializeVariable
  * two actions in one flow sharing an operationMetadataId
  * unresolved REPLACE_ placeholders (reported, not an error)

It does not validate connector operationIds or parameter names — only Power
Automate itself can do that, at import time.
"""

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOWS = os.path.join(HERE, "src", "Workflows")

BODY_REF = re.compile(r"(?:body|outputs|actions)\('([^']+)'\)")
VAR_REF = re.compile(r"variables\('([^']+)'\)")
ITEMS_REF = re.compile(r"items\('([^']+)'\)")
PLACEHOLDER = re.compile(r"REPLACE_[A-Za-z0-9_@.]+")

CONTAINERS = ("Scope", "If", "Foreach", "Switch", "Until")


def walk(actions, path=""):
    """Yield (name, action, siblings, path) for every action, at every depth."""
    for name, action in actions.items():
        yield name, action, actions, path
        t = action.get("type")
        if t in CONTAINERS:
            for child in ("actions",):
                if child in action:
                    for r in walk(action[child], path + name + "/"):
                        yield r
            if "else" in action and "actions" in action["else"]:
                for r in walk(action["else"]["actions"], path + name + "/else/"):
                    yield r
            for case in action.get("cases", {}).values():
                for r in walk(case.get("actions", {}), path + name + "/case/"):
                    yield r
            if "default" in action:
                for r in walk(
                    action["default"].get("actions", {}), path + name + "/default/"
                ):
                    yield r


def check(path):
    errors, warnings = [], []
    with open(path) as fh:
        doc = json.load(fh)

    d = doc["properties"]["definition"]
    flow = os.path.basename(path)

    all_actions = {}
    loops = set()
    variables = set()
    metadata_ids = {}

    for name, action, siblings, prefix in walk(d["actions"]):
        all_actions[name] = action
        if action.get("type") == "Foreach":
            loops.add(name)
        if action.get("type") == "InitializeVariable":
            for v in action["inputs"]["variables"]:
                variables.add(v["name"])

        mid = action.get("metadata", {}).get("operationMetadataId")
        if mid:
            if mid in metadata_ids:
                errors.append(
                    "duplicate operationMetadataId: %s and %s"
                    % (metadata_ids[mid], name)
                )
            metadata_ids[mid] = name

        # runAfter must name a sibling — a parent or nephew silently never runs
        for dep in action.get("runAfter", {}):
            if dep not in siblings:
                errors.append(
                    "%s%s runAfter '%s' is not a sibling" % (prefix, name, dep)
                )

    blob = json.dumps(d)

    trigger_names = set(d["triggers"].keys())
    for ref in set(BODY_REF.findall(blob)):
        if ref not in all_actions and ref not in trigger_names:
            errors.append("reference to unknown action: %s" % ref)

    for ref in set(VAR_REF.findall(blob)):
        if ref not in variables:
            errors.append("variables('%s') never initialized" % ref)

    for ref in set(ITEMS_REF.findall(blob)):
        if ref not in loops:
            errors.append("items('%s') is not a Foreach in this flow" % ref)

    for ph in sorted(set(PLACEHOLDER.findall(blob))):
        warnings.append("placeholder to fill in the designer: %s" % ph)

    return flow, errors, warnings


def main():
    if not os.path.isdir(WORKFLOWS):
        print("no src/Workflows — run build.py first")
        return 1

    total_err = 0
    for name in sorted(os.listdir(WORKFLOWS)):
        if not name.endswith(".json"):
            continue
        flow, errors, warnings = check(os.path.join(WORKFLOWS, name))
        status = "FAIL" if errors else "ok"
        print("%-4s %s" % (status, flow.split("-")[0]))
        for e in errors:
            print("       ERROR   %s" % e)
        for w in warnings:
            print("       .       %s" % w)
        total_err += len(errors)

    print("\n%d error(s)" % total_err)
    return 1 if total_err else 0


if __name__ == "__main__":
    sys.exit(main())
