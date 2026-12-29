"""Claude Code hook: refuses a subagent's Bash command that could keep its turn running past the life of its prompt cache.

The cache lives 5 minutes from the model call, and the calls of one turn mostly run one after another, so two waits can
lose it. The hook runs just before each call and reads the turn's start from the subagent's transcript. The first call of a
turn always runs, so a refused one passes when sent again alone. In doubt, and whenever something breaks here, it runs.
"""

import json
import os
import re
import sys
import time
from datetime import datetime

LIMIT = 290  # seconds; the cache lives 300
CALL = 180  # Claude Code moves a subagent's call to the background after this
DEFAULT_TIMEOUT = 120  # of a Bash call; a longer one says that the command is long
CHUNK = 1 << 20

# A command can be long: no pattern may run to the end, or over the same blanks, again from each place it is tried at.
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")
WORD_LINE = re.compile(r"^[^\S\n]*(\w+)[ \t]*$", re.MULTILINE)
TOKEN = re.compile(
    r"\bfor\s+\w+\s+in\s+(?P<words>[^;\n]*)|\bfor\s*\(\((?P<count>(?:(?!\bfor\b)[^)])*)\)\)|\b(?P<forever>while|until)\b|(?:^|(?<=[;&\n)]))\s?(?:(?P<do>do)|(?P<done>done))\b"
    r"|\bsleep\s+(?P<sleep>(?:\d*\.)?\d+)(?P<unit>[smhd]?)\b")
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}


def rounds(match):
    """How often a loop runs at most."""
    if match["forever"]:
        return float("inf")
    if match["count"] is not None:
        numbers = re.search(r"=\s*(\d+)\s*;[^;]*?<(=?)\s*(\d+)", match["count"])
        return int(numbers[3]) - int(numbers[1]) + bool(numbers[2]) if numbers else float("inf")
    span = re.search(r"\{(\d+)\.\.(\d+)\}", match["words"]) or re.search(r"\bseq\s+(?:(\d+)\s+)?(\d+)\s*[)`]", match["words"])
    return abs(int(span[2]) - int(span[1] or 1)) + 1 if span else max(1, len(match["words"].split()))


def without_heredocs(command):
    ends = {}  # by word, the first one last
    for line in reversed(list(WORD_LINE.finditer(command))):
        ends.setdefault(line[1], []).append(line)
    parts, done, body = [], 0, -1
    for match in HEREDOC.finditer(command):
        if body < match.end():
            body = command.find("\n", match.end())
            if body < 0:
                break
        if match.start() < done:
            continue
        lines = ends.get(match[2], [])
        while lines and lines[-1].start() <= body:
            lines.pop()
        if lines:
            parts.append(command[done:match.start()] + command[match.end():body + 1])
            done = lines[-1].end()
    return "".join(parts) + command[done:]


def slept(command):
    """The seconds a command's `sleep`s add up to at most."""
    total, factors, head = 0, [1], 1
    command = re.sub(r"\s+", lambda blanks: "\n" if "\n" in blanks[0] else " ", without_heredocs(command))
    for match in TOKEN.finditer(command):
        if match["do"]:
            factors.append(factors[-1] * head)
            head = 1
        elif match["done"]:
            if len(factors) > 1:
                factors.pop()
        elif match["sleep"]:
            total += float(match["sleep"]) * UNITS[match["unit"]] * factors[-1]
        else:
            head = rounds(match)
    return total


def longest(tool_input):
    """The seconds a call may take, 0 if nothing says that it is long."""
    if tool_input.get("run_in_background"):
        return 0
    timeout = (tool_input.get("timeout") or 0) / 1000
    end = min(timeout or DEFAULT_TIMEOUT, CALL)
    return end if timeout > DEFAULT_TIMEOUT else min(slept(tool_input["command"]), end)


def turn(path, call):
    """When the model's answer with this call began, and whether the call is its first. None if it isn't written yet."""
    with open(path, "rb") as file:
        size = file.seek(0, os.SEEK_END)
        length = CHUNK
        while True:
            file.seek(max(0, size - length))
            lines = file.read().splitlines()
            if length < size:
                del lines[0]  # cut off
            entries, complete = answer(lines, call)
            if complete or length >= size:
                break
            length *= 8
    if not entries:
        return None
    began = datetime.fromisoformat(entries[-1]["timestamp"].replace("Z", "+00:00")).timestamp()
    return began, sum(len(calls(entry)) for entry in entries) == 1


def answer(lines, call):
    """The entries of the answer up to this call, the last one first, and whether that is all of them."""
    entries = []
    for line in reversed(lines):
        if b'"assistant"' not in line:
            continue
        entry = json.loads(line)
        if entry.get("type") != "assistant":
            continue
        if entries and entry["message"]["id"] != entries[0]["message"]["id"]:
            return entries, True
        if entries or call in calls(entry):
            entries.append(entry)
    return entries, False


def calls(entry):
    return [part["id"] for part in entry["message"]["content"] if part["type"] == "tool_use"]


def judge(event, now):
    """None if the call may run, else why not."""
    if event.get("tool_name") != "Bash" or not event.get("agent_id"):
        return None
    more = longest(event["tool_input"])
    if not more:
        return None
    path = os.path.join(event["transcript_path"].removesuffix(".jsonl"), "subagents", f"agent-{event['agent_id']}.jsonl")
    began, first = turn(path, event["tool_use_id"]) or (now, True)
    ran = now - began
    if first or ran + more <= LIMIT:
        return None
    return (f"this turn has already run {ran:.0f} s and this call may take {more:.0f} s more; after 300 s without a model call your prompt cache "
            "is lost. Send this call again, unchanged, as the only call of your next turn: it will run then")


def main():
    """The answer is JSON and the exit code 0: 2 would block."""
    try:
        refused = judge(json.load(sys.stdin), time.time())
    except Exception:
        return
    if refused:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": f"wait-guard: refused, nothing of this command was run: {refused}."}}))


if __name__ == "__main__":
    main()
