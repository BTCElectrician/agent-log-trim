# agent-log-trim

[![Test](https://github.com/BTCElectrician/agent-log-trim/actions/workflows/test.yml/badge.svg)](https://github.com/BTCElectrician/agent-log-trim/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Your coding-agent chat logs are mostly screenshots. This keeps every word of
your old chats and removes only the saved pictures, so the chats still open
and resume, and the disk gets the space back.

```bash
git clone https://github.com/BTCElectrician/agent-log-trim.git ~/.claude/skills/agent-log-trim
```

For Codex, clone into `~/.agents/skills/agent-log-trim` instead.

## The problem

Claude Code keeps a log of every chat in `~/.claude/projects`. Every
screenshot or image the agent looks at (browser checks, pasted screenshots,
image files it reads) is written into that log as text, usually twice. One
agent that checked a web page a few hundred times can leave a single log
over 1 GB.

On the maintainer's Mac, on 2026-12-01:

| | Size | Screenshots inside |
| --- | --- | --- |
| Claude Code chat logs | 12.25 GB | 7.61 GB |
| Codex chat logs | 12.06 GB | 1.08 GB in uncompressed logs (most archived logs are already compressed by Codex) |

Deleting old chats frees space but loses them: they can no longer be resumed
or searched. Most of the space is the pictures, not the words.

## What it does

```bash
python3 ~/.claude/skills/agent-log-trim/scripts/agent_log_trim.py scan
```

```
Claude Code chats: 2057 logs, 12.25 GB, of which screenshots 7.61 GB.
  trim --older-than 7 would free about 4.08 GB from 450 logs (dry run first; nothing is changed by scan).
Codex chats: 7620 logs, 12.06 GB, of which lines holding screenshots 1.08 GB (measured only; this version does not change Codex logs).
```

Then a dry run, and the real thing after you say yes:

```bash
python3 ~/.claude/skills/agent-log-trim/scripts/agent_log_trim.py trim
python3 ~/.claude/skills/agent-log-trim/scripts/agent_log_trim.py trim --confirm
```

Or ask your agent "why is ~/.claude so big?" and the skill should trigger on
its own.

In each Claude Code chat not touched for 7 days (`--older-than N`), every
saved picture becomes one line of text:
`[screenshot removed by agent-log-trim on 2026-12-01 to save disk space]`.
The chat still opens and resumes; the agent just cannot see those old
pictures any more.

## What it will not do

- **It never deletes a chat.** Only the pictures inside older ones.
- **It never touches a chat in use.** Chats changed in the last 7 days (at
  least 2) are skipped, and so is any chat a running program has open. That
  is checked once at the start and again for each chat just before it is
  swapped, so a chat you reopen mid-run is left alone. If it cannot list open
  files, it refuses and changes nothing. On Linux it reads `/proc`, which does
  not show the open files of programs started with raised privileges (such
  as setuid helpers); those are passed over.
- **It changes nothing it cannot check.** Each trimmed chat is written next to
  the original and compared line by line: same number of lines, every line
  valid, nothing different except the pictures. Lines without pictures are
  copied byte for byte. If the original changed meanwhile, or a line cannot be
  read, that chat is left exactly as it was.
- **It keeps each chat's modified time,** so other tools that judge how recent
  a chat is by that time are not misled.
- **It does not change Codex logs yet.** It measures them. Trimming them
  waits until a trimmed Codex chat has been shown to resume.
- It does not upload anything. A private receipt of what it trimmed goes to
  `~/.local/state/agent-log-trim/`.

## Is it safe for my chats?

The format of Claude Code's chat logs is not documented. A chat trimmed by
this tool was resumed with Claude Code 2.1.332 and answered a question about
the trimmed conversation correctly. A screenshot removed from a chat is gone:
if you want to keep the pictures from one chat, copy its log first.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Every test builds its chat logs in a throwaway folder with its own HOME.

## Related

[agent-copy-sort](https://github.com/BTCElectrician/agent-copy-sort) finds the
working copies (worktrees and clones) that Claude Code, Codex and Cursor leave
behind and removes only the ones whose work is saved. Together they cover the
two ways coding agents fill a disk.

## Contributions

Bug reports and ideas are welcome as
[issues](https://github.com/BTCElectrician/agent-log-trim/issues). Pull
requests are not accepted. This tool rewrites files on your disk, so every
change goes through the maintainer's own review and tests before it ships.

## License

MIT. See [LICENSE](LICENSE).
