"""Usage-log tests. Run: python3 -m unittest discover -s config/claude/tests"""

import glob
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
from datetime import datetime, timezone

TESTS = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(TESTS)
SCRIPT = os.path.join(SRC, "claude_usage.py")
FIX = os.path.join(TESTS, "fixtures")
SAMPLE = os.path.join(SRC, "sample.json")
NOW = 1797790000  # 2026-12-20T18:06:40Z
H = 3600
D = 86400


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = self.tmp.name
        self.dir = os.path.join(self.t, "usage")
        self.env = dict(os.environ, CLAUDE_USAGE_DIR=self.dir, CLAUDE_USAGE_NOW=str(NOW),
                        CLAUDE_USAGE_MACHINE="testmac", CLAUDE_CONFIG_DIR=self.t)
        self.env.pop("CLAUDE_ENV_FILE", None)
        self.env.pop("CLAUDE_USAGE_SESSION", None)
        self.env.pop("CLAUDE_USAGE_TRANSCRIPT", None)
        self.env.pop("CLAUDE_USAGE_PROBE", None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, args, stdin="", env=None):
        return subprocess.run([sys.executable, SCRIPT] + args, input=stdin, capture_output=True,
                              text=True, env=env or self.env)

    def quiet(self, args, stdin="", env=None):
        p = self.run_cli(args, stdin, env)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""), args)

    def lines(self):
        out = []
        if not os.path.isdir(self.dir):
            return out
        for name in sorted(os.listdir(self.dir)):
            path = os.path.join(self.dir, name)
            if name.endswith(".jsonl.gz"):
                text = gzip.open(path, "rt").read()
            elif name.endswith(".jsonl"):
                text = open(path).read()
            else:
                continue
            out += [json.loads(l) for l in text.splitlines() if l]
        return out

    def kind(self, k):
        return [l for l in self.lines() if l.get("kind") == k]


class TurnTests(Base):
    def stop(self, event, transcript, env=None):
        self.quiet(["hook"], json.dumps({"hook_event_name": event, "session_id": "s1",
                                         "transcript_path": transcript, "cwd": "/p"}), env)

    def subagent(self, transcript):
        self.quiet(["hook"], json.dumps({"hook_event_name": "SubagentStop", "session_id": "s1",
                                         "transcript_path": "/nonexistent/main.jsonl", "agent_id": "ag1",
                                         "agent_type": "Explore", "agent_transcript_path": transcript}))

    def by_model(self, model):
        return [l for l in self.kind("turn") if l["model"] == model]

    def test_sums_and_dedupes(self):
        self.stop("Stop", f"{FIX}/main.jsonl")
        self.assertEqual(len(self.lines()), 2, "one line per model, C held back")
        opus = self.by_model("claude-opus-5-5")[0]
        self.assertEqual(
            {k: opus.get(k) for k in ["in", "out", "thinking", "cache_read", "cache_w1h", "api_calls", "tools",
                                      "web_search", "permission_mode", "session", "project", "branch", "effort", "t0"]},
            {"in": 10, "out": 100, "thinking": 40, "cache_read": 1000, "cache_w1h": 50, "api_calls": 1,
             "tools": {"Bash": 1}, "web_search": 1, "permission_mode": "auto", "session": "s1", "project": "/p",
             "branch": "b", "effort": "high", "t0": "2026-12-20T10:00:00Z"})
        self.assertEqual(
            {k: opus.get(k) for k in ["v", "kind", "machine", "entrypoint", "cc_version", "requested_model",
                                      "speed", "tier", "ts"]},
            {"v": 1, "kind": "turn", "machine": "testmac", "entrypoint": "cli", "cc_version": "9.9.9",
             "requested_model": "opus", "speed": "standard", "tier": "standard", "ts": "2026-12-20T10:00:01Z"})
        self.assertFalse({"cache_w5m", "agent", "web_fetch"} & set(opus), "zero and missing values omitted")
        self.assertEqual(self.by_model("claude-haiku-5-5")[0]["tools"], {"Read": 1})

    def test_session_end_flushes(self):
        self.stop("Stop", f"{FIX}/main.jsonl")
        self.stop("SessionEnd", f"{FIX}/main.jsonl")
        self.assertEqual(self.by_model("claude-opus-5-5")[-1]["out"], 7, "C logged on flush")
        self.assertEqual(len(self.lines()), 3)

    def test_second_run_only_new(self):
        self.stop("Stop", f"{FIX}/main.jsonl")
        self.stop("Stop", f"{FIX}/main.jsonl")
        self.assertEqual(len(self.lines()), 2)

    def test_skips_sidechain_in_main(self):
        self.stop("SessionEnd", f"{FIX}/main.jsonl")
        self.assertFalse([l for l in self.lines() if l.get("in") == 999])

    def test_partial_last_line(self):
        m = f"{self.t}/m.jsonl"
        open(m, "w").write(open(f"{FIX}/main.jsonl").read().rstrip("\n"))
        self.stop("SessionEnd", m)
        self.assertEqual(sum(l["out"] for l in self.by_model("claude-opus-5-5")), 100, "C incomplete, not read")
        open(m, "a").write("\n")
        self.stop("SessionEnd", m)
        self.assertEqual(sum(l["out"] for l in self.by_model("claude-opus-5-5")), 107, "C read once complete")

    def test_subagent_stop_uses_agent_transcript(self):
        self.subagent(f"{FIX}/agent.jsonl")
        l = self.lines()[0]
        self.assertEqual({k: l.get(k) for k in ["session", "agent", "agent_type", "in", "out", "tools"]},
                         {"session": "s1", "agent": "ag1", "agent_type": "Explore", "in": 3, "out": 30,
                          "tools": {"Grep": 1}})

    def with_subagent(self, shape):
        """A main transcript with a web-fetch subagent, for which Claude Code fires no SubagentStop."""
        main, subs = f"{self.t}/s1.jsonl", f"{self.t}/s1/subagents"
        os.makedirs(subs)
        shutil.copy(f"{FIX}/main.jsonl", main)
        shutil.copy(f"{FIX}/agent.jsonl", f"{subs}/agent-ag1.jsonl")
        with open(f"{subs}/agent-ag1.meta.json", "w") as f:
            json.dump({"agentType": "web-fetch", "requestShape": shape}, f)
        return main

    def agent_turns(self):
        return [(l["agent"], l["agent_type"], l["out"]) for l in self.kind("turn") if "agent_type" in l]

    def test_stop_logs_foreground_subagents_once(self):
        main = self.with_subagent("foreground")
        self.stop("Stop", main)
        self.assertEqual(self.agent_turns(), [("ag1", "web-fetch", 30)])
        self.stop("SessionEnd", main)
        self.assertEqual(len(self.agent_turns()), 1)

    def test_background_subagent_flushed_at_session_end(self):
        main = self.with_subagent("background")
        self.stop("Stop", main)
        self.assertEqual(self.agent_turns(), [], "may still be running, last message held back")
        self.stop("SessionEnd", main)
        self.assertEqual(self.agent_turns(), [("ag1", "web-fetch", 30)])

    def test_subagent_without_meta_does_not_block(self):
        main = self.with_subagent("foreground")
        os.remove(f"{self.t}/s1/subagents/agent-ag1.meta.json")
        self.stop("SessionEnd", main)
        self.assertEqual(self.agent_turns(), [("ag1", "subagent", 30)])

    def test_accounts_share_offsets(self):
        env = dict(self.env, HOME=self.t)
        del env["CLAUDE_USAGE_DIR"]
        self.stop("SessionEnd", f"{FIX}/main.jsonl", dict(env, CLAUDE_CONFIG_DIR=f"{self.t}/.claude"))
        self.stop("SessionEnd", f"{FIX}/main.jsonl", dict(env, CLAUDE_CONFIG_DIR=f"{self.t}/.claude-work"))
        self.assertEqual(glob.glob(f"{self.t}/.claude/usage/*.jsonl"), [f"{self.t}/.claude/usage/2026-12-20.jsonl"])
        self.assertEqual(glob.glob(f"{self.t}/.claude-work/usage/*.jsonl"), [], "already logged by the other account")

    def test_bad_offset_file_does_not_block(self):
        os.makedirs(f"{self.dir}/.offsets")
        open(f"{self.dir}/.offsets/main", "w").write("garbage")
        self.stop("Stop", f"{FIX}/main.jsonl")
        self.assertEqual(len(self.lines()), 2)
        self.assertEqual(sorted(os.listdir(f"{self.dir}/.offsets")), ["main"], "no temp files left")

    def test_survives_bad_input(self):
        self.stop("Stop", f"{self.t}/missing.jsonl")
        self.assertEqual(self.lines(), [])
        m = f"{self.t}/m.jsonl"
        open(m, "w").write("not json\n\n" + open(f"{FIX}/main.jsonl").read())
        self.stop("Stop", m)
        self.assertEqual(len(self.lines()), 2, "valid lines still logged")
        self.stop("Stop", f"{FIX}/main.jsonl", dict(self.env, CLAUDE_USAGE_DIR="/dev/null/x"))
        self.quiet(["hook"], "garbage")

    def test_day_file_from_now(self):
        self.stop("Stop", f"{FIX}/main.jsonl", dict(self.env, CLAUDE_USAGE_NOW="1797811200"))
        self.assertTrue(os.path.isfile(f"{self.dir}/2026-12-21.jsonl"))


class PctTests(Base):
    def render(self, path):
        self.quiet(["pct"], open(path).read())

    def sample_with(self, fn):
        d = json.load(open(SAMPLE))
        fn(d)
        p = f"{self.t}/s.json"
        json.dump(d, open(p, "w"))
        return p

    def test_first_render(self):
        self.render(SAMPLE)
        self.assertEqual(self.lines(), [{"v": 1, "kind": "pct", "ts": "2026-12-20T18:06:40Z", "machine": "testmac",
                                         "session": "abc123...", "h5": 23.5, "h5_resets": 1738425600,
                                         "d7": 41.2, "d7_resets": 1738857600}])

    def test_skips_unchanged(self):
        self.render(SAMPLE)
        self.render(SAMPLE)
        self.assertEqual(len(self.lines()), 1)

    def test_writes_on_reset_change(self):
        self.render(SAMPLE)
        self.render(self.sample_with(lambda d: d["rate_limits"]["five_hour"].update(resets_at=1738443600)))
        self.assertEqual(len(self.lines()), 2)

    def test_heartbeat_after_10_min(self):
        self.render(SAMPLE)
        self.quiet(["pct"], open(SAMPLE).read(), dict(self.env, CLAUDE_USAGE_NOW=str(NOW + 300)))
        self.assertEqual(len(self.lines()), 1, "unchanged within 10 min")
        self.quiet(["pct"], open(SAMPLE).read(), dict(self.env, CLAUDE_USAGE_NOW=str(NOW + 600)))
        self.assertEqual(len(self.lines()), 2, "heartbeat after 10 min")

    def test_absent_rate_limits(self):
        self.render(self.sample_with(lambda d: d.pop("rate_limits")))
        self.assertEqual(self.lines(), [])

    def test_statusline_output_unchanged(self):
        p = subprocess.run(["bash", f"{SRC}/statusline-command.sh"], stdin=open(SAMPLE), capture_output=True,
                           text=True, env=self.env)
        self.assertEqual(p.stdout, "cw:8% 5h:24% 5hr:0h00m 7d:41%\n")
        self.assertEqual(len(self.kind("pct")), 1, "statusline logs pct")


class SessionStartTests(Base):
    def start(self, env=None):
        self.quiet(["hook"], json.dumps({"hook_event_name": "SessionStart", "session_id": "s1",
                                         "transcript_path": "/my dir/s1.jsonl"}), env)

    def test_exports_id(self):
        envfile = f"{self.t}/env"
        open(envfile, "w").write("export OTHER=1\n")
        self.start(dict(self.env, CLAUDE_ENV_FILE=envfile))
        self.assertEqual(open(envfile).read(), "export OTHER=1\nexport CLAUDE_USAGE_SESSION=s1\nexport CLAUDE_USAGE_TRANSCRIPT='/my dir/s1.jsonl'\n")

    def test_without_env_file(self):
        self.start()

    def test_gzips_days_older_than_8(self):
        os.makedirs(self.dir)
        for d in ["2026-12-11", "2026-12-12", "2026-12-19", "2026-12-20"]:
            open(f"{self.dir}/{d}.jsonl", "w").write("{}\n")
        self.start()
        self.assertEqual(sorted(os.listdir(self.dir)),
                         ["2026-12-11.jsonl.gz", "2026-12-12.jsonl", "2026-12-19.jsonl", "2026-12-20.jsonl"])
        self.assertEqual(gzip.open(f"{self.dir}/2026-12-11.jsonl.gz", "rt").read(), "{}\n")

    def test_leaves_existing_gz(self):
        os.makedirs(self.dir)
        p = f"{self.dir}/2026-12-01.jsonl.gz"
        with gzip.open(p, "wt") as f:
            f.write("{}\n")
        before = zlib.crc32(open(p, "rb").read())
        self.start()
        self.assertEqual(zlib.crc32(open(p, "rb").read()), before)


class ReportBase(Base):
    def write(self, obj):
        os.makedirs(self.dir, exist_ok=True)
        with open(f"{self.dir}/2026-12-20.jsonl", "a") as f:
            f.write(json.dumps(obj) + "\n")

    def pct(self, off, h5, h5r, d7, d7r):
        self.write({"v": 1, "kind": "pct", "ts": iso(NOW + off), "machine": "testmac",
                    "h5": h5, "h5_resets": h5r, "d7": d7, "d7_resets": d7r})

    def turn(self, off, session, model, tin, tout, t0_off=None):
        self.write({"v": 1, "kind": "turn", "ts": iso(NOW + off), "machine": "testmac", "session": session,
                    "model": model, "in": tin, "out": tout, "t0": iso(NOW + (off if t0_off is None else t0_off))})

    def history(self):
        """Six whole hours calibrating k to 0.001 % per unit; h5 at 16 at 18:00Z, reset in 3h."""
        start = 1797789600 - 6 * H
        for h in range(7):
            self.pct(start + h * H - NOW, 10 + h, NOW + 3 * H, 20, NOW + 5 * D)
        for h in range(6):
            self.turn(start + h * H + 1800 - NOW, "other", "claude-opus-5-5", 1000, 0)

    def report(self):
        p = self.run_cli(["--json", "--session", "s1"])
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)


class ReportTests(ReportBase):
    def test_go_under_cap(self):
        self.pct(-H, 20, NOW + 4 * H, 20, NOW + 5 * D)
        self.pct(0, 22, NOW + 4 * H, 20, NOW + 5 * D)
        r = self.report()
        h5, d7 = r["windows"]["h5"], r["windows"]["d7"]
        self.assertEqual([r["verdict"], h5["burn_60m"], h5["burn_30m"], h5["cap"], d7["cap"]], ["go", 2, 2, 96, 92.5])

    def test_slow_down(self):
        self.pct(-H, 40, NOW + 3 * H, 20, NOW + 5 * D)
        self.pct(0, 60, NOW + 3 * H, 20, NOW + 5 * D)
        r = self.report()
        self.assertEqual([r["verdict"], r["windows"]["h5"]["projected"]], ["slow down", 120])

    def test_wait_soon(self):
        self.pct(-H, 80, NOW + 2 * H, 20, NOW + 5 * D)
        self.pct(0, 95, NOW + 2 * H, 20, NOW + 5 * D)
        r = self.report()
        self.assertEqual([r["verdict"], r["until"]], ["wait", NOW + 1800])

    def test_wait_cap_catches_up(self):
        self.pct(0, 10, NOW + 3 * H, 96, NOW + 3 * D)
        d7 = self.report()["windows"]["d7"]
        self.assertEqual([d7["verdict"], d7["cap"], d7["until"]], ["wait", 95.5, NOW + D])

    def test_d7_wait_beats_h5_go(self):
        self.pct(-H, 8, NOW + 3 * H, 96, NOW + 3 * D)
        self.pct(0, 10, NOW + 3 * H, 96, NOW + 3 * D)
        r = self.report()
        self.assertEqual([r["windows"]["h5"]["verdict"], r["verdict"], r["until"]], ["go", "wait", NOW + D])

    def test_reset_in_span(self):
        self.pct(-3000, 80, NOW - 600, 20, NOW + 5 * D)
        self.pct(-1200, 3, NOW + 4 * H, 20, NOW + 5 * D)
        self.pct(0, 5, NOW + 4 * H, 20, NOW + 5 * D)
        h5 = self.report()["windows"]["h5"]
        self.assertEqual([h5["burn_30m"], h5["burn_60m"]], [6, 6])

    def test_window_past_reset(self):
        self.pct(-600, 50, NOW - 60, 20, NOW + 5 * D)
        h5 = self.report()["windows"]["h5"]
        self.assertEqual([h5["pct"], h5["verdict"], "resets" in h5], [0, "go", False])

    def test_no_data(self):
        r = self.report()
        self.assertEqual([r["verdict"], "k" in r], ["unknown", False])
        p = self.run_cli([])
        self.assertEqual((p.returncode, p.stdout.splitlines()[-1]), (0, "verdict: unknown"), p.stderr)

    def test_one_window_missing_uses_the_other(self):
        self.write({"v": 1, "kind": "pct", "ts": iso(NOW), "machine": "testmac", "d7": 20, "d7_resets": NOW + 5 * D})
        r = self.report()
        self.assertEqual([r["windows"]["h5"]["verdict"], r["verdict"]], ["unknown", "go"])

    def test_default_k_without_history(self):
        self.pct(0, 22, NOW + 4 * H, 20, NOW + 5 * D)
        self.turn(-300, "s1", "claude-opus-5-5", 1000000, 0)
        w = self.report()["windows"]
        self.assertEqual([w["h5"]["self_per_h"], w["d7"]["self_per_h"]], [7, 0.04], "7d over 24 h")

    def test_self_share(self):
        r5, start = NOW + 3 * H, 1797789600 - 6 * H  # 12:00Z
        for h in range(7):
            self.pct(start + h * H - NOW, 10 + h, r5, 20, NOW + 5 * D)
        for h in range(6):
            self.turn(start + h * H + 1800 - NOW, "other", "claude-opus-5-5", 1000, 0)
        self.pct(-60, 20, r5, 20, NOW + 5 * D)
        self.turn(-300, "s1", "claude-opus-5-5", 2000, 0)
        r = self.report()
        h5 = r["windows"]["h5"]
        self.assertEqual([r["k"], h5["burn_60m"], h5["self_per_h"], h5["machine_per_h"], h5["elsewhere_per_h"]],
                         [0.001, 4.5, 2, 1, 1.5])

    def split(self):
        """5h rises 6% in the last hour: 2 from this session, 3 from others on this machine."""
        self.history()
        self.pct(-H, 16, NOW + 3 * H, 20, NOW + 5 * D)
        self.pct(0, 22, NOW + 3 * H, 20, NOW + 5 * D)
        self.turn(-300, "s1", "claude-opus-5-5", 2000, 0)
        self.turn(-300, "s2", "claude-opus-5-5", 2000, 0)  # history() has another 1000 in this hour

    def test_splits_burn_by_origin(self):
        self.split()
        h5 = self.report()["windows"]["h5"]
        self.assertEqual([h5[k] for k in ["burn", "self_per_h", "machine_per_h", "elsewhere_per_h"]], [6, 2, 3, 1])

    def test_elsewhere_is_never_negative(self):
        self.split()
        self.turn(-300, "s2", "claude-opus-5-5", 9000, 0)
        self.assertEqual(self.report()["windows"]["h5"]["elsewhere_per_h"], 0)

    def test_text_shows_split(self):
        self.split()
        self.assertIn("burn 6%/h  you 2%/h  this machine 3%/h  elsewhere 1%/h",
                      self.run_cli(["--session", "s1"]).stdout.splitlines()[0])

    def test_advice_keeps_split(self):
        self.split()
        d7 = self.report()["windows"]["d7"]
        a = self.kind("advice")[-1]
        self.assertEqual([a["machine_h5"], a["elsewhere_h5"]], [3, 1])
        self.assertEqual([a["machine_d7"], a["elsewhere_d7"]], [d7["machine_per_h"], d7["elsewhere_per_h"]])

    def test_d7_burn_covers_24_hours(self):
        self.pct(-D, 5, NOW - 20 * H, 20, NOW + 4 * D)
        self.pct(-H, 5, NOW + 4 * H, 28, NOW + 4 * D)
        self.pct(0, 7, NOW + 4 * H, 32, NOW + 4 * D)
        d7 = self.report()["windows"]["d7"]
        self.assertEqual([d7["burn"], d7["projected"], d7["verdict"]], [0.5, 80, "go"])

    def test_d7_burn_since_reset_without_older_readings(self):
        self.pct(0, 7, NOW + 4 * H, 24, NOW + 5 * D)
        d7 = self.report()["windows"]["d7"]
        self.assertEqual([d7["burn"], d7["projected"]], [0.5, 84])

    def test_d7_burn_spreads_the_first_day(self):
        self.pct(0, 7, NOW + 4 * H, 6, NOW + 7 * D - 2 * H)
        self.assertEqual(self.report()["windows"]["d7"]["burn"], 0.25)

    def last_line(self):
        return self.run_cli(["--session", "s1"], env=dict(self.env, TZ="UTC")).stdout.splitlines()[-1]

    def test_verdict_names_the_window(self):
        self.pct(0, 10, NOW + 3 * H, 50, NOW + 5 * D)
        self.assertEqual(self.last_line(), "verdict: slow down (7d)")

    def test_wait_names_the_window(self):
        self.pct(0, 99, NOW + 2 * H, 20, NOW + 5 * D)
        self.assertEqual(self.last_line(), "verdict: wait until 20:06 (5h)")

    def test_5h_about_to_reset_beats_7d_slow_down(self):
        self.pct(0, 36, NOW + H - 60, 50, NOW + 5 * D)
        r = self.report()
        self.assertEqual([r["windows"]["d7"]["verdict"], r["verdict"]], ["slow down", "go"])
        self.assertEqual(self.last_line(), "verdict: go (5h resets soon, what's left of it is lost)")

    def test_5h_about_to_reset_but_7d_near_cap(self):
        self.pct(0, 36, NOW + H - 60, 78, NOW + 5 * D)
        self.assertEqual(self.report()["verdict"], "slow down")

    def test_burn_spans_unobserved_gap(self):
        self.pct(-3 * H, 10, NOW + 2 * H, 20, NOW + 5 * D)
        self.pct(0, 70, NOW + 2 * H, 20, NOW + 5 * D)
        r = self.report()
        self.assertEqual([r["windows"]["h5"]["burn_60m"], r["verdict"]], [20, "slow down"])

    def test_burn_ignores_stale_low_render(self):
        self.pct(-2400, 58, NOW + 4 * H, 20, NOW + 5 * D)
        self.pct(-1200, 60, NOW + 4 * H, 20, NOW + 5 * D)
        self.pct(-600, 20, NOW + 4 * H, 20, NOW + 5 * D)
        self.pct(0, 62, NOW + 4 * H, 20, NOW + 5 * D)
        h5 = self.report()["windows"]["h5"]
        self.assertEqual([h5["pct"], h5["burn_30m"]], [62, 6])

    def test_stale_low_latest_render(self):
        self.pct(-1200, 60, NOW + 4 * H, 20, NOW + 5 * D)
        self.pct(0, 20, NOW + 4 * H, 20, NOW + 5 * D)
        self.assertEqual(self.report()["windows"]["h5"]["pct"], 60)

    def test_self_spreads_long_turn(self):
        self.history()
        self.turn(0, "s1", "claude-opus-5-5", 3000, 0, t0_off=-2 * H)
        r = self.report()
        self.assertEqual(r["windows"]["h5"]["self_per_h"], round(1500 * r["k"], 2), "half the turn in the last hour")

    def test_self_includes_unlogged_tail(self):
        self.history()
        tr = f"{self.t}/s1.jsonl"
        msg = {"type": "assistant", "sessionId": "s1", "timestamp": iso(NOW - 300) + "",
               "message": {"id": "X", "model": "claude-opus-5-5", "content": [], "usage": {"input_tokens": 1000}}}
        open(tr, "w").write(json.dumps(msg) + "\n")
        self.env["CLAUDE_USAGE_TRANSCRIPT"] = tr
        self.assertEqual(self.report()["windows"]["h5"]["self_per_h"], 1)
        self.assertEqual(self.kind("turn") and [t for t in self.kind("turn") if t["session"] == "s1"], [],
                         "tail is read, not logged")

    def test_text_shows_weekday_for_tomorrow(self):
        self.pct(0, 22, NOW + 8 * H, 20, NOW + 5 * D)
        p = self.run_cli(["--session", "s1"], env=dict(self.env, TZ="UTC"))
        self.assertIn("resets Mon 02:06", p.stdout)

    def test_appends_advice(self):
        self.pct(0, 22, NOW + 4 * H, 20, NOW + 5 * D)
        self.report()
        self.assertEqual([(a["session"], a["verdict"]) for a in self.kind("advice")], [("s1", "go")])

    def test_text_output(self):
        self.pct(0, 22, NOW + 4 * H, 20, NOW + 5 * D)
        p = self.run_cli(["--session", "s1"])
        self.assertEqual(p.stdout.splitlines()[-1], "verdict: go")

    def test_wrapper_runs(self):
        p = subprocess.run(["sh", f"{SRC}/claude-usage", "--json"], capture_output=True, text=True, env=self.env)
        self.assertEqual((p.returncode, json.loads(p.stdout)["verdict"]), (0, "unknown"))


class ProbeTests(ReportBase):
    """claude-usage asks a nested `claude` for the percentages where no status line runs."""

    def setUp(self):
        super().setUp()
        self.bin = f"{self.t}/bin"
        os.makedirs(self.bin)
        self.env.update(PATH=self.bin + os.pathsep + os.environ["PATH"], CLAUDE_USAGE_PROBE="1")
        self.fake(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
            "five_hour": {"utilization": 0.29, "resetsAt": NOW + 4 * H},
            "seven_day": {"utilization": 0.2, "resetsAt": NOW + 5 * D}}}}))

    def fake(self, out, code=0):
        with open(f"{self.t}/out", "w") as f:
            f.write('{"type":"system"}\nnot json\n' + out + "\n")
        with open(f"{self.bin}/claude", "w") as f:
            f.write(f"#!/bin/sh\necho call >> '{self.t}/calls'\ncat '{self.t}/out'\nexit {code}\n")
        os.chmod(f"{self.bin}/claude", 0o755)

    def calls(self):
        p = f"{self.t}/calls"
        return len(open(p).readlines()) if os.path.exists(p) else 0

    def test_logs_percentages(self):
        r = self.report()
        self.assertEqual([r["verdict"], r["windows"]["h5"]["pct"], r["windows"]["d7"]["pct"]], ["go", 29, 20])
        self.assertEqual(self.kind("pct"), [{"v": 1, "kind": "pct", "ts": iso(NOW), "machine": "testmac",
                                             "session": "s1", "h5": 29, "h5_resets": NOW + 4 * H,
                                             "d7": 20, "d7_resets": NOW + 5 * D}])

    def test_reuses_a_recent_reading(self):
        self.pct(-599, 20, NOW + 4 * H, 20, NOW + 5 * D)
        self.report()
        self.assertEqual(self.calls(), 0)

    def test_replaces_an_old_reading(self):
        self.pct(-600, 20, NOW + 4 * H, 20, NOW + 5 * D)
        self.assertEqual([self.report()["windows"]["h5"]["burn_60m"], self.calls()], [54, 1])

    def test_off_by_default(self):
        self.env.pop("CLAUDE_USAGE_PROBE")
        self.assertEqual([self.report()["verdict"], self.calls()], ["unknown", 0])

    def test_failures_leave_unknown(self):
        self.fake("", 1)
        self.assertEqual(self.report()["verdict"], "unknown")
        self.fake('{"type":"rate_limit_event","rate_limit_info":{"status":"allowed"}}')
        self.assertEqual(self.report()["verdict"], "unknown")
        self.env["PATH"] = os.path.dirname("/bin/sh")
        self.assertEqual(self.report()["verdict"], "unknown", "no claude on PATH")


if __name__ == "__main__":
    unittest.main()
