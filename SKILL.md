---
name: agent-log-trim
description: Free the disk space that screenshots take inside coding-agent chat logs. Claude Code and Codex save every screenshot and image the agent reads inside the chat's log file, which grows to gigabytes. This measures both and, after a yes, replaces the saved pictures in older chats with a one-line placeholder while keeping every word, so chats still open, resume and can be searched. Use when the disk is filling up, when someone asks what ~/.claude or ~/.codex holds, or why agent logs are so big.
license: MIT
compatibility: Needs Python 3.9+ on macOS or Linux. Uses lsof on macOS, and the zstd program for Codex chats.
---

# Agent log trim

Coding agents keep a log of every chat. Claude Code writes each one to
`~/.claude/projects/<project>/<session>.jsonl`, and every screenshot or image
the agent looks at goes into that file as text (base64), usually twice. On a
busy machine that is most of the space the logs take.

Codex writes its chats to `~/.codex/sessions` and `~/.codex/archived_sessions`
and compresses older ones itself (`.jsonl.zst`).

This skill keeps the chats and removes only the pictures from older ones. A
trimmed chat still opens and resumes; the agent sees
`[screenshot removed by agent-log-trim on <date> to save disk space]` where a
picture was. Whole chats are never deleted.

## 1. Scan (read-only)

```bash
python3 <this-skill>/scripts/agent_log_trim.py scan
```

It reports the size of the Claude Code and Codex chat logs, how much of that
is screenshots, and how much `trim` would free (`--older-than N`, default 7
days). `--json` for machine-readable output. For Codex, `scan` counts the logs;
`trim`'s dry run unpacks the compressed ones and estimates what trimming them
would free.

## 2. Show the user, then wait

Say in plain words how big the logs are, how much is pictures, and how much a
trim of chats older than 7 days would free. Explain the trade: old screenshots
in those chats are gone for good; the words, tool calls and results stay.
Never trim without the user's explicit yes.

## 3. Dry run, then trim

```bash
python3 <this-skill>/scripts/agent_log_trim.py trim                 # dry run, lists the biggest
python3 <this-skill>/scripts/agent_log_trim.py trim --confirm       # after the user's yes
```

`--older-than N` (default 7, at least 2) limits it to chats not touched for N
days. What it does with each chat:

- Skips any chat a running program has open, checked at the start and again
  for each chat just before it is swapped. If open files cannot be listed at
  all, it refuses and changes nothing; if one chat cannot be checked, that
  chat is left alone.
- Writes the trimmed chat to a new file beside it and checks every changed
  line: valid JSON, identical to the original except where pictures were.
  Lines without pictures are copied byte for byte. A line it cannot read
  leaves the whole chat untouched.
- Swaps the new file in only if the original is exactly as it was when
  reading started (same file, size and modified time), then gives it the
  original's modified time back, so tools that judge a chat's age by it are
  not misled.
- Writes a private receipt to `~/.local/state/agent-log-trim/`.

Codex logs are handled differently: Codex's own index points at byte positions
inside each log, so a Codex log never gets shorter. Each picture becomes the
placeholder text and the line is padded with blank space outside any string
back to its exact length. Only logs Codex already compressed are changed (the
padding packs down to almost nothing there); plain Codex logs and Codex's
index are never touched. Needs the `zstd` program; without it Codex logs are
left alone.

Running it again does nothing to chats already trimmed.

## Limits

- Neither tool documents its log format. Resuming a trimmed chat was tested
  with Claude Code 2.1.332 and with Codex CLI 0.173.0 (a compressed log). If
  a later version changes the format, lines it does not recognize are left
  as they are.
- A screenshot removed from a chat is gone. If the user wants to keep the
  pictures from a particular chat, copy its log first.
