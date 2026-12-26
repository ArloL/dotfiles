#!/usr/bin/env bash
# Folders trusted in one Claude account become trusted in the other. Only the
# trust flag is copied: .claude.json also holds each account's login.
set -euo pipefail

private="$HOME/.claude.json"
work="$HOME/.claude-work/.claude.json"

# A running session may overwrite .claude.json with its own copy.
for session in "$HOME"/.claude/sessions/*.json "$HOME"/.claude-work/sessions/*.json; do
    pid="$(basename "$session" .json)"
    if kill -0 "$pid" 2>/dev/null; then
        echo "Claude is running (pid $pid), quit it first" >&2
        exit 1
    fi
done

for file in "$private" "$work"; do
    if ! jq --exit-status '.projects | type == "object"' "$file" >/dev/null 2>&1; then
        echo "$file: missing, invalid or without projects" >&2
        exit 1
    fi
done

trap 'rm -f "$private.trust-sync" "$work.trust-sync"' EXIT
umask 077

# merge <file> <other>: write <file> plus the trust in <other> to <file>.trust-sync
merge() {
    jq --slurpfile other "$2" '
        reduce ($other[0].projects | to_entries[]
            | select(.value.hasTrustDialogAccepted == true) | .key) as $dir
            (.; .projects[$dir].hasTrustDialogAccepted = true)
    ' "$1" > "$1.trust-sync"
}

trusted() {
    jq '[.projects[] | select(.hasTrustDialogAccepted == true)] | length' "$1"
}

merge "$private" "$work"
merge "$work" "$private"

for file in "$private" "$work"; do
    added=$(($(trusted "$file.trust-sync") - $(trusted "$file")))
    if [ "$added" -gt 0 ]; then
        cp -p "$file" "$file.before-trust-sync"
        mv "$file.trust-sync" "$file"
    fi
    echo "$file: $added added"
done
