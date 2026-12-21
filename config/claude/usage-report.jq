# Input: array of usage-log lines (jq -s). Args: $now (epoch), $session.
# Output: {now, session, k, verdict, until, windows: {h5, d7}}; unknown values omitted.

# Units: tokens weighted by list price relative to Opus input tokens
def weight: (.model // "") as $m
  | if $m | test("opus") then 1 elif $m | test("sonnet") then 0.6 elif $m | test("haiku") then 0.2 else 1 end;
def units: weight * ((.in // 0) + 5 * (.out // 0) + 0.1 * (.cache_read // 0)
                     + 1.25 * (.cache_w5m // 0) + 2 * (.cache_w1h // 0));

def r2: if . == null then null else (. * 100 | round) / 100 end;
def nn: with_entries(select(.value != null));
def rank: {go: 0, "slow down": 1, wait: 2}[.];

map(select(type == "object") | . + {t: (.ts | try fromdateiso8601 catch null)} | select(.t != null)) as $lines
| ($lines | map(select(.kind == "pct")) | sort_by(.t)) as $pcts
| ($lines | map(select(.kind == "turn"))) as $turns

# Latest sample at or before $t among $samples
| def at($samples; $t): [$samples[] | select(.t <= $t)] | last;

# % per unit: low percentile over whole past hours where local usage and a rise of >= 1 coincide
  def k($key; $rkey):
    ($pcts | map(select(.[$key] != null))) as $p
    | [$turns[] | select(.t >= $now - 7 * 86400) | {h: ((.t / 3600 | floor) * 3600), u: units}]
    | group_by(.h)
    | map({h: .[0].h, u: (map(.u) | add)})
    | map(select(.h + 3600 <= $now and .u > 0)
          | . as $b
          | at($p; $b.h) as $s | at($p; $b.h + 3600) as $e
          | select($s != null and $e != null and $s[$rkey] == $e[$rkey] and ($e[$key] - $s[$key]) >= 1)
          | ($e[$key] - $s[$key]) / $b.u)
    | sort
    | if length >= 5 then .[(0.2 * (length - 1)) | floor] else null end;

  def window($key; $rkey; $per_s):
    ($pcts | map(select(.[$key] != null))) as $p
    | if ($p | length) == 0 then {verdict: "go"}
      else ($p[-1]) as $cur | ($cur[$rkey]) as $R
      | if $R == null or $R <= $now then {pct: 0, verdict: "go"}
        else
          ($p | map(select(.[$rkey] == $R))) as $same
          | $cur[$key] as $pct
          | def burn($m):
              ($now - $m) as $from
              | (at($same; $from)) as $b
              | (if $b != null then {v: $b[$key], c: $m}
                 else ([$same[] | select(.t > $from)] | first) as $e | {v: $e[$key], c: ($now - $e.t)} end)
              | if .c < 600 then null else ([($pct - .v) * 3600 / .c, 0] | max) end;
          burn(1800) as $b30 | burn(3600) as $b60
          | ($R - $now) as $left
          | (100 - $per_s * $left) as $cap
          | (if $b60 != null then $pct + $b60 * $left / 3600 else null end) as $proj
          | k($key; $rkey) as $k
          | (if $k != null then ([$turns[] | select(.session == $session and .t > $now - 3600) | units] | add // 0) * $k
             else null end) as $self
          | (if $pct >= $cap or ($b60 != null and $b60 > 0 and ($cap - $pct) / $b60 < 1) then "wait"
             elif $proj != null and $proj > $cap then "slow down"
             else "go" end) as $verdict
          | {pct: $pct, resets: $R, left_h: ($left / 3600 | r2), cap: ($cap | r2),
             burn_30m: ($b30 | r2), burn_60m: ($b60 | r2),
             self_per_h: ($self | r2),
             others_per_h: (if $self != null and $b60 != null then ([$b60 - $self, 0] | max | r2) else null end),
             projected: ($proj | r2), k: $k, verdict: $verdict,
             until: (if $verdict == "wait"
                     then [$R, ([$now + 1800, $R - (100 - $pct - 1) / $per_s] | max)] | min | floor
                     else null end)}
          | nn
        end
      end;

{h5: window("h5"; "h5_resets"; 1 / 3600), d7: window("d7"; "d7_resets"; 1.5 / 86400)} as $w
| ([$w[] | .verdict] | max_by(rank)) as $verdict
| {now: $now, session: (if $session == "" then null else $session end), k: $w.h5.k, verdict: $verdict,
   until: (if $verdict == "wait" then [$w[] | select(.verdict == "wait") | .until] | max else null end),
   windows: $w}
| nn
