---
name: split-commands-between-args
description: "When wrapping pasteable commands with `\\`, break only between arguments, never inside a path or token"
metadata:
  node_type: memory
  type: feedback
  originSessionId: 0f3dc5f9-22a4-4655-81b9-0082227643cd
  modified: 2026-12-08T22:22:17.436Z
---

Break pasteable command lines with `\` only at spaces between arguments, never inside a path or other token.

**Why:** the terminal indents continuation lines when the user copies them, so a path split across lines gains a space and breaks (`cd` gets two args → zsh "string not in pwd").

**How to apply:** for long paths, use a short variable (`S=...` on its own line) or just run `open`/the command yourself instead of handing over a paste.
