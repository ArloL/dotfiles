#!/usr/bin/env python3
"""Claude Code usage log and budget verdict.

  claude_usage.py hook       Stop/SubagentStop/SessionEnd/SessionStart hook (JSON on stdin)
  claude_usage.py pct        status-line JSON on stdin; logs 5h/7d percentage changes
  claude_usage.py [--json] [--session ID]   verdict for agents

Overrides: CLAUDE_USAGE_DIR, CLAUDE_USAGE_NOW, CLAUDE_USAGE_MACHINE. Standard library only, Python 3.9+.
"""

import gzip
import json
import math
import os
import socket
import sys
import time
from collections import Counter
from datetime import datetime, timezone

HOUR = 3600
DAY = 86400
KEEP_DAYS = 8
# Reserve per second until reset: 1% per hour (5h), 1.5% per day (7d)
WINDOWS = {"h5": ("h5_resets", 1 / HOUR), "d7": ("d7_resets", 1.5 / DAY)}
# Units: tokens weighted by list price relative to Opus input tokens
MODEL_WEIGHT = [("opus", 1.0), ("sonnet", 0.6), ("haiku", 0.2)]
TOKEN_WEIGHT = {"in": 1, "out": 5, "cache_read": 0.1, "cache_w5m": 1.25, "cache_w1h": 2}
RANK = {"go": 0, "slow down": 1, "wait": 2}


# --- log files ---

def log_dir():
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return os.environ.get("CLAUDE_USAGE_DIR") or os.path.join(base, "usage")


def machine():
    return os.environ.get("CLAUDE_USAGE_MACHINE") or socket.gethostname().split(".")[0]


def now():
    return int(os.environ.get("CLAUDE_USAGE_NOW") or time.time())


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    try:
        return int(datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
    except (TypeError, ValueError):
        return None


def day(t):
    return iso(t)[:10]


def compact(d):
    return {k: v for k, v in d.items() if v not in (None, 0, "", {})}


def append(record):
    os.makedirs(log_dir(), exist_ok=True)
    line = json.dumps(record, separators=(",", ":")) + "\n"
    # One write on an O_APPEND fd: concurrent sessions don't interleave lines
    fd = os.open(os.path.join(log_dir(), day(now()) + ".jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)


def read_recent(t):
    records = []
    for i in range(KEEP_DAYS, -1, -1):
        base = os.path.join(log_dir(), day(t - i * DAY) + ".jsonl")
        for path, opener in ((base + ".gz", gzip.open), (base, open)):
            if os.path.isfile(path):
                with opener(path, "rt") as f:
                    for line in f:
                        try:
                            obj = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(obj, dict):
                            records.append(obj)
    return records


# --- turn lines ---

def extract_turns(raw_lines, agent_type, flush):
    """raw_lines: complete transcript lines. Returns (lines to consume, turn records).

    Unless flushing, the last assistant message is held back: its lines may still be arriving.
    """
    entries = []
    for line in raw_lines:
        try:
            obj = json.loads(line)
        except ValueError:
            obj = None
        entries.append(obj if isinstance(obj, dict) else None)

    def is_msg(e):
        return e is not None and e.get("type") == "assistant" and isinstance(e.get("message"), dict) \
            and e["message"].get("id") is not None

    consume = len(entries)
    msg_idx = [i for i, e in enumerate(entries) if is_msg(e)]
    if not flush and msg_idx:
        last_id = entries[msg_idx[-1]]["message"]["id"]
        consume = next(i for i in msg_idx if entries[i]["message"]["id"] == last_id)
    chunk = entries[:consume]

    permission_mode = None
    for e in chunk:
        if e and e.get("type") == "user" and e.get("permissionMode"):
            permission_mode = e["permissionMode"]

    # Each content block is its own transcript line sharing the message id and usage
    messages = {}
    for e in chunk:
        if not is_msg(e) or (not agent_type and e.get("isSidechain")):
            continue
        m = messages.setdefault(e["message"]["id"], {"first": e, "last": e, "tools": Counter()})
        m["last"] = e
        for block in e["message"].get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                m["tools"][block.get("name")] += 1

    by_model = {}
    for m in messages.values():
        by_model.setdefault(m["last"]["message"].get("model"), []).append(m)

    turns = []
    for model, msgs in by_model.items():
        head = msgs[0]["last"]
        usages = [m["last"]["message"].get("usage") or {} for m in msgs]

        def total(get):
            return sum(get(u) or 0 for u in usages)

        tools = Counter()
        for m in msgs:
            tools.update(m["tools"])
        turns.append(compact({
            "v": 1, "kind": "turn",
            "ts": iso(max(parse_iso(m["last"].get("timestamp")) or 0 for m in msgs)),
            "machine": machine(),
            "session": head.get("sessionId"), "agent": head.get("agentId"), "agent_type": agent_type,
            "t0": iso(min(parse_iso(m["first"].get("timestamp")) or 0 for m in msgs)),
            "project": head.get("cwd"), "branch": head.get("gitBranch"),
            "entrypoint": head.get("entrypoint"), "cc_version": head.get("version"),
            "permission_mode": permission_mode,
            "model": model, "requested_model": head.get("requestedModel"), "effort": head.get("effort"),
            "speed": (head["message"].get("usage") or {}).get("speed"),
            "tier": (head["message"].get("usage") or {}).get("service_tier"),
            "api_calls": len(msgs),
            "in": total(lambda u: u.get("input_tokens")),
            "out": total(lambda u: u.get("output_tokens")),
            "thinking": total(lambda u: (u.get("output_tokens_details") or {}).get("thinking_tokens")),
            "cache_read": total(lambda u: u.get("cache_read_input_tokens")),
            "cache_w5m": total(lambda u: (u["cache_creation"].get("ephemeral_5m_input_tokens")
                                          if u.get("cache_creation") else u.get("cache_creation_input_tokens"))),
            "cache_w1h": total(lambda u: (u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens")),
            "web_search": total(lambda u: (u.get("server_tool_use") or {}).get("web_search_requests")),
            "web_fetch": total(lambda u: (u.get("server_tool_use") or {}).get("web_fetch_requests")),
            "tools": dict(sorted(tools.items())),
        }))
    return consume, turns


def log_turns(payload):
    event = payload.get("hook_event_name")
    agent_type = None
    transcript = payload.get("transcript_path")
    if payload.get("agent_transcript_path"):
        transcript = payload["agent_transcript_path"]
        agent_type = payload.get("agent_type") or "subagent"
    if not transcript or not os.path.isfile(transcript):
        return
    # A subagent transcript gets no SessionEnd, so its stop is final
    flush = event in ("SessionEnd", "SubagentStop")

    state_dir = os.path.join(log_dir(), ".offsets")
    os.makedirs(state_dir, exist_ok=True)
    state = os.path.join(state_dir, os.path.basename(transcript).rsplit(".jsonl", 1)[0])
    try:
        offset = int(open(state).read().strip())
    except (OSError, ValueError):
        offset = 0

    with open(transcript, "rb") as f:
        f.seek(offset)
        data = f.read()
    end = data.rfind(b"\n")
    if end < 0:
        return
    raw = data[:end + 1].split(b"\n")[:-1]

    consume, turns = extract_turns([r.decode("utf-8", "replace") for r in raw], agent_type, flush)
    for t in turns:
        append(t)
    consumed = sum(len(r) + 1 for r in raw[:consume])
    with open(state, "w") as f:
        f.write(str(offset + consumed))


# --- session start ---

def session_start(payload):
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    session = payload.get("session_id")
    if env_file and session:
        with open(env_file, "a") as f:
            f.write("export CLAUDE_USAGE_SESSION=%s\n" % session)
    cutoff = day(now() - KEEP_DAYS * DAY)
    d = log_dir()
    if not os.path.isdir(d):
        return
    for name in os.listdir(d):
        path = os.path.join(d, name)
        if len(name) == 16 and name.endswith(".jsonl") and name[:10] < cutoff and not os.path.exists(path + ".gz"):
            with open(path, "rb") as src, gzip.open(path + ".gz", "wb") as dst:
                dst.write(src.read())
            os.remove(path)


# --- pct lines ---

def log_pct(status):
    limits = status.get("rate_limits")
    if not isinstance(limits, dict):
        return
    h5, d7 = limits.get("five_hour") or {}, limits.get("seven_day") or {}
    values = [h5.get("used_percentage"), h5.get("resets_at"), d7.get("used_percentage"), d7.get("resets_at")]
    if all(v is None for v in values):
        return
    key = " ".join("" if v is None else str(v) for v in values)
    state = os.path.join(log_dir(), ".last-pct")
    try:
        if open(state).read().strip() == key:
            return
    except OSError:
        pass
    append({k: v for k, v in {
        "v": 1, "kind": "pct", "ts": iso(now()), "machine": machine(), "session": status.get("session_id"),
        "h5": values[0], "h5_resets": values[1], "d7": values[2], "d7_resets": values[3],
    }.items() if v is not None})
    with open(state, "w") as f:
        f.write(key)


# --- report ---

def units(turn):
    model = turn.get("model") or ""
    weight = next((w for name, w in MODEL_WEIGHT if name in model), 1.0)
    return weight * sum(turn.get(k, 0) * w for k, w in TOKEN_WEIGHT.items())


def r2(x):
    return None if x is None else round(x, 2)


def value_at(samples, t):
    found = None
    for s in samples:
        if s["t"] <= t:
            found = s
    return found


def calibrate(samples, key, rkey, turns, t_now):
    """% per unit: low percentile over whole past hours where local usage and a rise of >= 1 coincide."""
    hours = Counter()
    for tr in turns:
        if tr["t"] >= t_now - 7 * DAY:
            hours[tr["t"] // HOUR * HOUR] += units(tr)
    ratios = []
    for h, u in hours.items():
        if h + HOUR > t_now or u <= 0:
            continue
        s, e = value_at(samples, h), value_at(samples, h + HOUR)
        if s and e and s[rkey] == e[rkey] and e[key] - s[key] >= 1:
            ratios.append((e[key] - s[key]) / u)
    if len(ratios) < 5:
        return None
    ratios.sort()
    return ratios[int(0.2 * (len(ratios) - 1))]


def window(key, rkey, per_s, pcts, turns, t_now, session):
    samples = [p for p in pcts if isinstance(p.get(key), (int, float))]
    if not samples:
        return {"verdict": "go"}
    resets = samples[-1].get(rkey)
    if not isinstance(resets, (int, float)) or resets <= t_now:
        return {"pct": 0, "verdict": "go"}
    same = [s for s in samples if s.get(rkey) == resets]
    pct = samples[-1][key]

    def burn(span):
        base = value_at(same, t_now - span)
        if base is not None:
            covered = span
        else:
            base = next(s for s in same if s["t"] > t_now - span)
            covered = t_now - base["t"]
        if covered < 600:
            return None
        return max((pct - base[key]) * HOUR / covered, 0)

    b30, b60 = burn(1800), burn(HOUR)
    left = resets - t_now
    cap = 100 - per_s * left
    projected = pct + b60 * left / HOUR if b60 is not None else None
    k = calibrate(samples, key, rkey, turns, t_now)
    own = None
    if k is not None:
        own = sum(units(tr) for tr in turns if tr.get("session") == session and tr["t"] > t_now - HOUR) * k
    if pct >= cap or (b60 and (cap - pct) / b60 < 1):
        verdict = "wait"
    elif projected is not None and projected > cap:
        verdict = "slow down"
    else:
        verdict = "go"
    until = None
    if verdict == "wait":
        # When the rising cap passes pct + 1, at least 30 min out, at most the reset
        until = math.floor(min(resets, max(t_now + 1800, resets - (100 - pct - 1) / per_s)))
    return {k2: v for k2, v in {
        "pct": pct, "resets": resets, "left_h": r2(left / HOUR), "cap": r2(cap),
        "burn_30m": r2(b30), "burn_60m": r2(b60), "self_per_h": r2(own),
        "others_per_h": r2(max(b60 - own, 0)) if own is not None and b60 is not None else None,
        "projected": r2(projected), "k": k, "verdict": verdict, "until": until,
    }.items() if v is not None}


def build_report(records, t_now, session):
    timed = []
    for r in records:
        t = parse_iso(r.get("ts"))
        if t is not None:
            timed.append(dict(r, t=t))
    pcts = sorted((r for r in timed if r.get("kind") == "pct"), key=lambda r: r["t"])
    turns = [r for r in timed if r.get("kind") == "turn"]
    windows = {name: window(name, rkey, per_s, pcts, turns, t_now, session)
               for name, (rkey, per_s) in WINDOWS.items()}
    verdict = max((w["verdict"] for w in windows.values()), key=RANK.get)
    until = max((w["until"] for w in windows.values() if w.get("until")), default=None)
    return {k: v for k, v in {
        "now": t_now, "session": session or None, "k": windows["h5"].get("k"), "verdict": verdict,
        "until": until if verdict == "wait" else None, "windows": windows,
    }.items() if v is not None}


def advice(report):
    h5, d7 = report["windows"]["h5"], report["windows"]["d7"]
    share = None
    if h5.get("self_per_h") is not None and h5.get("burn_60m"):
        share = round(h5["self_per_h"] / h5["burn_60m"], 2)
    return {k: v for k, v in {
        "v": 1, "kind": "advice", "ts": iso(report["now"]), "machine": machine(),
        "session": report.get("session"), "verdict": report["verdict"], "until": report.get("until"),
        "h5": h5.get("pct"), "d7": d7.get("pct"), "burn_h5": h5.get("burn_60m"), "burn_d7": d7.get("burn_60m"),
        "self_share": share,
    }.items() if v is not None}


def format_text(report):
    t_now = report["now"]

    def when(t):
        fmt = "%H:%M" if t - t_now < DAY else "%a %H:%M"
        return time.strftime(fmt, time.localtime(t))

    def num(x):
        return "?" if x is None else ("%.1f" % x).rstrip("0").rstrip(".")

    def rate(x):
        return "?" if x is None else num(x) + "%/h"

    out = []
    for name, label in (("h5", "5h"), ("d7", "7d")):
        w = report["windows"][name]
        s = "%s  %s%%" % (label, num(w.get("pct")))
        if "cap" in w:
            s += " cap %s%%" % num(w["cap"])
        if "resets" in w:
            left = (w["resets"] - t_now) // 60
            s += "  resets %s (%dh%02dm)" % (when(w["resets"]), left // 60, left % 60)
        s += "  burn %s  you %s  others %s  %s" % (rate(w.get("burn_60m")), rate(w.get("self_per_h")),
                                                   rate(w.get("others_per_h")), w["verdict"])
        if w.get("until"):
            s += " until " + when(w["until"])
        out.append(s)
    out.append("verdict: " + report["verdict"] + (" until " + when(report["until"]) if report.get("until") else ""))
    return "\n".join(out)


# --- entry points ---

def read_stdin_json():
    try:
        obj = json.loads(sys.stdin.read())
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def quietly(fn):
    """Hooks and the status line must never fail or print."""
    try:
        fn(read_stdin_json())
    except Exception:
        pass
    return 0


def hook(payload):
    if payload.get("hook_event_name") == "SessionStart":
        session_start(payload)
    else:
        log_turns(payload)


def main(argv):
    if argv[:1] == ["hook"]:
        return quietly(hook)
    if argv[:1] == ["pct"]:
        return quietly(log_pct)
    as_json, session = False, os.environ.get("CLAUDE_USAGE_SESSION", "")
    args = list(argv)
    while args:
        a = args.pop(0)
        if a == "--json":
            as_json = True
        elif a == "--session" and args:
            session = args.pop(0)
        else:
            print("usage: claude-usage [--json] [--session ID]", file=sys.stderr)
            return 2
    t_now = now()
    report = build_report(read_recent(t_now), t_now, session)
    try:
        append(advice(report))
    except OSError:
        pass
    print(json.dumps(report) if as_json else format_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
