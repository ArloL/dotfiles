#!/usr/bin/env python3
"""Claude Code usage log and budget verdict.

  claude_usage.py hook       Stop/SubagentStop/SessionEnd/SessionStart hook (JSON on stdin)
  claude_usage.py pct        status-line JSON on stdin; logs 5h/7d percentage changes
  claude_usage.py [--json] [--session ID]   verdict for agents

CLAUDE_USAGE_PROBE=1: no status line runs here (cloud sessions), so the verdict asks a nested `claude`
for the percentages when the last reading is PCT_HEARTBEAT old.

Overrides: CLAUDE_USAGE_DIR, CLAUDE_USAGE_NOW, CLAUDE_USAGE_MACHINE. Standard library only, Python 3.9+.
"""

import bisect
import glob
import gzip
import json
import math
import os
import shlex
import shutil
import socket
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone

HOUR = 3600
DAY = 86400
KEEP_DAYS = 8
# Log an unchanged percentage this often, so gaps in observation are visible
PCT_HEARTBEAT = 600
# Reserve per second until reset: 1% per hour (5h), 1.5% per day (7d)
WINDOWS = {"h5": ("h5_resets", 1 / HOUR), "d7": ("d7_resets", 1.5 / DAY)}
LABELS = {"h5": "5h", "d7": "7d"}
# A 7d "slow down" gives way when the 5h window resets within the hour, unless 7d is this close to its
# cap: a whole 5h window is about 12 points of 7d
D7_MARGIN = 15
# Units: tokens weighted by list price relative to Opus input tokens
MODEL_WEIGHT = [("opus", 1.0), ("sonnet", 0.6), ("haiku", 0.2)]
TOKEN_WEIGHT = {"in": 1, "out": 5, "cache_read": 0.1, "cache_w5m": 1.25, "cache_w1h": 2}
# % per unit until a machine has its own history (a cloud VM never does); measured on a Mac, 2026-12-22
DEFAULT_K = {"h5": 7e-6, "d7": 8.7e-7}
# "unknown" loses to any window that has data
RANK = {"unknown": -1, "go": 0, "slow down": 1, "wait": 2}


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


def offset_dir():
    # Not under CLAUDE_CONFIG_DIR: accounts share transcripts, so a session can move between them
    return os.path.join(os.environ.get("CLAUDE_USAGE_DIR") or os.path.expanduser("~/.claude/usage"), ".offsets")


def offset_file(transcript):
    return os.path.join(offset_dir(), os.path.basename(transcript).rsplit(".jsonl", 1)[0])


def unread_lines(transcript):
    """(offset, complete lines after it); an unterminated last line is still being written."""
    try:
        offset = int(open(offset_file(transcript)).read().strip())
    except (OSError, ValueError):
        offset = 0
    with open(transcript, "rb") as f:
        f.seek(offset)
        data = f.read()
    end = data.rfind(b"\n")
    if end < 0:
        return offset, []
    return offset, [r.decode("utf-8", "surrogateescape") for r in data[:end + 1].split(b"\n")[:-1]]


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
    log_transcript(transcript, agent_type, event in ("SessionEnd", "SubagentStop"))
    if not agent_type:
        log_subagents(transcript, event == "SessionEnd")


def log_subagents(transcript, flush):
    """Claude Code fires no SubagentStop for web-fetch agents, so the parent's stop collects what is left."""
    for path in sorted(glob.glob(os.path.join(glob.escape(transcript[:-len(".jsonl")]), "subagents", "agent-*.jsonl"))):
        try:
            with open(path[:-len(".jsonl")] + ".meta.json") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            meta = {}
        # A foreground agent has ended when its parent stops; a background one may still be writing
        log_transcript(path, meta.get("agentType") or "subagent", flush or meta.get("requestShape") == "foreground")


def log_transcript(transcript, agent_type, flush):
    os.makedirs(offset_dir(), exist_ok=True)
    state = offset_file(transcript)
    offset, raw = unread_lines(transcript)
    if not raw:
        return
    consume, turns = extract_turns(raw, agent_type, flush)
    for t in turns:
        append(t)
    consumed = sum(len(r.encode("utf-8", "surrogateescape")) + 1 for r in raw[:consume])
    tmp = "%s.%d.tmp" % (state, os.getpid())
    with open(tmp, "w") as f:
        f.write(str(offset + consumed))
    os.replace(tmp, state)


# --- session start ---

def session_start(payload):
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    session = payload.get("session_id")
    if env_file and session:
        with open(env_file, "a") as f:
            f.write("export CLAUDE_USAGE_SESSION=%s\n" % shlex.quote(session))
            if payload.get("transcript_path"):
                f.write("export CLAUDE_USAGE_TRANSCRIPT=%s\n" % shlex.quote(payload["transcript_path"]))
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
        last_key, last_t = open(state).read().rstrip("\n").rsplit("\t", 1)
        if last_key == key and now() - int(last_t) < PCT_HEARTBEAT:
            return
    except (OSError, ValueError):
        pass
    append({k: v for k, v in {
        "v": 1, "kind": "pct", "ts": iso(now()), "machine": machine(), "session": status.get("session_id"),
        "h5": values[0], "h5_resets": values[1], "d7": values[2], "d7_resets": values[3],
    }.items() if v is not None})
    with open(state, "w") as f:
        f.write("%s\t%d" % (key, now()))


# --- probe ---

# Smallest call that still reports the limits: no tools, MCP, skills, settings or hooks
PROBE_ARGS = ["--print", "--verbose", "--output-format", "stream-json", "--model", "haiku",
              "--no-session-persistence", "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
              "--setting-sources", "", "--settings", '{"disableAllHooks":true}',
              "--system-prompt", "Reply with ok", "ok"]


def probe(session):
    claude = shutil.which("claude")
    if not claude:
        return
    try:
        out = subprocess.run([claude] + PROBE_ARGS, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=30).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
            continue
        windows = (event.get("rate_limit_info") or {}).get("unifiedWindows") or {}
        limits = {name: {"used_percentage": round(w["utilization"] * 100, 2), "resets_at": w.get("resetsAt")}
                  for name, w in windows.items() if isinstance((w or {}).get("utilization"), (int, float))}
        log_pct({"rate_limits": limits, "session_id": session or None})


def probe_if_stale(records, t_now, session):
    """True if it probed."""
    last = max((parse_iso(r.get("ts")) or 0 for r in records if r.get("kind") == "pct"), default=0)
    if os.environ.get("CLAUDE_USAGE_PROBE") != "1" or t_now - last < PCT_HEARTBEAT:
        return False
    probe(session)
    return True


# --- report ---

def units(turn):
    model = turn.get("model") or ""
    weight = next((w for name, w in MODEL_WEIGHT if name in model), 1.0)
    return weight * sum(turn.get(k, 0) * w for k, w in TOKEN_WEIGHT.items())


def r2(x):
    return None if x is None else round(x, 2)


def units_between(turn, a, b):
    """A turn's units spread evenly over [t0, ts], the part falling in [a, b)."""
    t0, t1 = turn["t0"], turn["t"]
    if t1 <= t0:
        return units(turn) if a <= t1 < b else 0
    overlap = min(t1, b) - max(t0, a)
    return units(turn) * overlap / (t1 - t0) if overlap > 0 else 0


class Series:
    """Samples of one window within one reset period; pct never falls there, so stale low renders are ignored."""

    def __init__(self, samples, key):
        self.times = [s["t"] for s in samples]
        self.resets = [s["resets"] for s in samples]
        self.values, top, prev = [], None, None
        for s in samples:
            top = s[key] if top is None or s["resets"] != prev else max(top, s[key])
            prev = s["resets"]
            self.values.append(top)
        # Start of the current reset period
        self.start = len(samples) - 1
        while self.start > 0 and self.resets[self.start - 1] == self.resets[-1]:
            self.start -= 1

    def at(self, t):
        """Index of the latest sample at or before t, or None."""
        i = bisect.bisect_right(self.times, t) - 1
        return i if i >= 0 else None


def calibrate(series, turns, t_now):
    """% per unit: low percentile over whole past hours where local usage and a rise of >= 1 coincide."""
    hours = Counter()
    for tr in turns:
        if tr["t"] < t_now - 7 * DAY:
            continue
        h = tr["t0"] // HOUR * HOUR
        while h <= tr["t"]:
            hours[h] += units_between(tr, h, h + HOUR)
            h += HOUR
    ratios = []
    for h, u in hours.items():
        if h + HOUR > t_now or u <= 0:
            continue
        s, e = series.at(h), series.at(h + HOUR)
        if s is None or e is None or series.resets[s] != series.resets[e]:
            continue
        rise = series.values[e] - series.values[s]
        if rise >= 1:
            ratios.append(rise / u)
    if len(ratios) < 5:
        return None
    ratios.sort()
    return ratios[int(0.2 * (len(ratios) - 1))]


def window(key, rkey, per_s, pcts, turns, t_now, session):
    samples = [dict(p, resets=p.get(rkey)) for p in pcts if isinstance(p.get(key), (int, float))]
    if not samples:
        return {"verdict": "unknown"}
    series = Series(samples, key)
    resets = samples[-1]["resets"]
    if not isinstance(resets, (int, float)) or resets <= t_now:
        return {"pct": 0, "verdict": "go"}
    pct = series.values[-1]

    def burn(span):
        # Baseline: the last observation before the span. If observation stopped earlier, the rise is
        # spread back to that observation instead of being booked inside the span.
        i = series.at(t_now - span)
        if i is None or i < series.start:
            i = series.start
        covered = t_now - series.times[i]
        if covered < 600:
            return None
        return max((pct - series.values[i]) * HOUR / covered, 0)

    b30, b60 = burn(1800), burn(HOUR)
    left = resets - t_now
    # 7d: an hour says nothing about nights, so take the last 24 h, or the average since the reset
    rate, span = b60, HOUR
    if key == "d7":
        span = DAY
        i = series.at(t_now - DAY)
        rate = burn(DAY) if i is not None and i >= series.start else pct * HOUR / max(7 * DAY - left, DAY)
    cap = 100 - per_s * left
    projected = pct + rate * left / HOUR if rate is not None else None
    k = calibrate(series, turns, t_now) or DEFAULT_K[key]
    own = siblings = 0
    for tr in turns:
        used = units_between(tr, t_now - span, t_now + 1) * k * HOUR / span
        if tr.get("session") == session:
            own += used
        else:
            siblings += used
    if pct >= cap or (rate and (cap - pct) / rate < 1):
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
        "burn_30m": r2(b30), "burn_60m": r2(b60), "burn": r2(rate), "self_per_h": r2(own),
        "machine_per_h": r2(siblings),
        "elsewhere_per_h": r2(max(rate - own - siblings, 0)) if rate is not None else None,
        "projected": r2(projected), "k": k, "verdict": verdict, "until": until,
    }.items() if v is not None}


def unlogged_turns(transcript):
    """The current session's usage not logged yet (its turn is still running); read-only."""
    if not transcript or not os.path.isfile(transcript):
        return []
    return extract_turns(unread_lines(transcript)[1], None, True)[1]


def build_report(records, t_now, session, transcript=None):
    timed = []
    for r in records + (unlogged_turns(transcript) if session else []):
        t = parse_iso(r.get("ts"))
        if t is not None:
            t0 = parse_iso(r.get("t0"))
            timed.append(dict(r, t=t, t0=t0 if t0 is not None and t0 <= t else t))
    pcts = sorted((r for r in timed if r.get("kind") == "pct"), key=lambda r: r["t"])
    turns = [r for r in timed if r.get("kind") == "turn"]
    windows = {name: window(name, rkey, per_s, pcts, turns, t_now, session)
               for name, (rkey, per_s) in WINDOWS.items()}
    verdict = max((w["verdict"] for w in windows.values()), key=RANK.get)
    h5, d7 = windows["h5"], windows["d7"]
    use_5h = verdict == "slow down" and h5["verdict"] == "go" and h5.get("left_h", 5) < 1 \
        and d7["pct"] + D7_MARGIN <= d7["cap"]
    limited_by = [name for name, w in windows.items() if w["verdict"] == verdict and RANK[verdict] > 0]
    if use_5h:
        verdict, limited_by = "go", []
    until = max((w["until"] for w in windows.values() if w.get("until")), default=None)
    return {k: v for k, v in {
        "now": t_now, "session": session or None, "k": windows["h5"].get("k"), "verdict": verdict,
        "limited_by": limited_by or None, "use_5h": use_5h or None,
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
        "h5": h5.get("pct"), "d7": d7.get("pct"), "burn_h5": h5.get("burn_60m"), "burn_d7": d7.get("burn"),
        "self_share": share,
        "machine_h5": h5.get("machine_per_h"), "elsewhere_h5": h5.get("elsewhere_per_h"),
        "machine_d7": d7.get("machine_per_h"), "elsewhere_d7": d7.get("elsewhere_per_h"),
    }.items() if v is not None}


def format_text(report):
    t_now = report["now"]

    def when(t):
        same_day = time.localtime(t)[:3] == time.localtime(t_now)[:3]
        return time.strftime("%H:%M" if same_day else "%a %H:%M", time.localtime(t))

    def num(x):
        return "?" if x is None else ("%.1f" % x).rstrip("0").rstrip(".")

    def rate(x):
        return "?" if x is None else num(x) + "%/h"

    out = []
    for name, label in LABELS.items():
        w = report["windows"][name]
        s = "%s  %s%%" % (label, num(w.get("pct")))
        if "cap" in w:
            s += " cap %s%%" % num(w["cap"])
        if "resets" in w:
            left = (w["resets"] - t_now) // 60
            s += "  resets %s (%dh%02dm)" % (when(w["resets"]), left // 60, left % 60)
        s += "  burn %s  you %s  this machine %s  elsewhere %s  %s" % (
            rate(w.get("burn")), rate(w.get("self_per_h")), rate(w.get("machine_per_h")),
            rate(w.get("elsewhere_per_h")), w["verdict"])
        if w.get("until"):
            s += " until " + when(w["until"])
        out.append(s)
    s = "verdict: " + report["verdict"] + (" until " + when(report["until"]) if report.get("until") else "")
    if report.get("limited_by"):
        s += " (%s)" % ", ".join(LABELS[name] for name in report["limited_by"])
    if report.get("use_5h"):
        s += " (5h resets soon, what's left of it is lost)"
    out.append(s)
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
    records = read_recent(t_now)
    try:
        if probe_if_stale(records, t_now, session):
            records = read_recent(t_now)
    except OSError:
        pass
    report = build_report(records, t_now, session, os.environ.get("CLAUDE_USAGE_TRANSCRIPT"))
    try:
        append(advice(report))
    except OSError:
        pass
    print(json.dumps(report) if as_json else format_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
