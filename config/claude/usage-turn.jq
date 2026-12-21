# Input: raw text of complete transcript lines (jq -R -s).
# Args: $machine, $agent_type ("" for the main transcript), $flush (bool).
# Output: {"consume": <lines to consume>, "lines": [<turn object>...]}

def iso: sub("\\.[0-9]+Z$"; "Z");
def nz: with_entries(select(.value != null and .value != 0 and .value != "" and .value != {}));

(split("\n") | .[:-1]) as $raw
| [$raw[] | (try fromjson catch null)] as $all
| [range(0; $all | length) | select($all[.].type? == "assistant" and $all[.].message.id? != null)] as $ai
| (if $flush or ($ai | length) == 0 then ($all | length)
   else ($all[$ai[-1]].message.id) as $last
     | [$ai[] | select($all[.].message.id == $last)][0]
   end) as $consume
| $all[0:$consume] as $chunk
| ([$chunk[] | select(.type? == "user" and .permissionMode != null)] | last | .permissionMode) as $pm
| [$chunk[]
   | select(.type? == "assistant" and .message.id? != null)
   | select($agent_type != "" or .isSidechain != true)]
| group_by(.message.id)
| map({last: .[-1], first: .[0],
       tools: ([.[] | .message.content[]? | select(.type == "tool_use") | .name] )})
| group_by(.last.message.model)
| map(. as $msgs | (map(.last.message.usage)) as $u | ($msgs[0].last) as $m
    | {v: 1, kind: "turn", ts: ($msgs | map(.last.timestamp) | max | iso), machine: $machine,
       session: $m.sessionId, agent: $m.agentId,
       agent_type: (if $agent_type == "" then null else $agent_type end),
       t0: ($msgs | map(.first.timestamp) | min | iso),
       project: $m.cwd, branch: $m.gitBranch, entrypoint: $m.entrypoint, cc_version: $m.version,
       permission_mode: $pm,
       model: $m.message.model, requested_model: $m.requestedModel, effort: $m.effort,
       speed: $m.message.usage.speed, tier: $m.message.usage.service_tier,
       api_calls: ($msgs | length),
       in: ($u | map(.input_tokens // 0) | add),
       out: ($u | map(.output_tokens // 0) | add),
       thinking: ($u | map(.output_tokens_details.thinking_tokens // 0) | add),
       cache_read: ($u | map(.cache_read_input_tokens // 0) | add),
       cache_w5m: ($u | map(if .cache_creation then .cache_creation.ephemeral_5m_input_tokens // 0 else .cache_creation_input_tokens // 0 end) | add),
       cache_w1h: ($u | map(.cache_creation.ephemeral_1h_input_tokens // 0) | add),
       web_search: ($u | map(.server_tool_use.web_search_requests // 0) | add),
       web_fetch: ($u | map(.server_tool_use.web_fetch_requests // 0) | add),
       tools: ($msgs | map(.tools[]) | group_by(.) | map({(.[0]): length}) | add)}
    | nz)
| {consume: $consume, lines: .}
