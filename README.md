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

Claude Code keeps a log of every chat in `~/.claude/projects`, and Codex in
`~/.codex/sessions` and `~/.codex/archived_sessions`. Every screenshot or
image the agent looks at (browser checks, pasted screenshots, image files it
reads) is written into that log as text, in Claude Code usually twice. One
agent that checked a web page a few hundred times can leave a single log
over 1 GB.

On the maintainer's Mac, on 2026-12-01:

| | Size | Screenshots inside |
| --- | --- | --- |
| Claude Code chat logs | 12.25 GB | 7.61 GB |
| Codex chat logs (2026-12-02) | 10.64 GB | trim took 4.46 GB of pictures out of 801 compressed logs older than a week (the dry run had estimated 3.55 GB) |

Deleting old chats frees space but loses them: they can no longer be resumed
or searched. Most of the space is the pictures, not the words.

## What it does

```bash
python3 ~/.claude/skills/agent-log-trim/scripts/agent_log_trim.py scan
```

```
Claude Code chats: 2057 logs, 12.25 GB, of which screenshots 7.61 GB.
  trim --older-than 7 would free about 4.08 GB from 450 logs (dry run first; nothing is changed by scan).
Codex chats: 7632 logs, 10.64 GB on disk.
  7288 of them are compressed by Codex; trim's dry run measures the pictures inside those. Plain Codex logs are never changed (they would not get smaller).
```

Then a dry run, and the real thing after you say yes:

```bash
python3 ~/.claude/skills/agent-log-trim/scripts/agent_log_trim.py trim
python3 ~/.claude/skills/agent-log-trim/scripts/agent_log_trim.py trim --confirm
```

The dry run unpacks the compressed Codex logs to measure them (about a
minute and a half for 7,288 logs on the maintainer's Mac):

```
Codex: 810 compressed chat logs older than 7 days hold pictures; trimming them would free about 3.55 GB.
```

Or ask your agent "why is ~/.claude so big?" and the skill should trigger on
its own.

In each chat not touched for 7 days (`--older-than N`), every saved picture
becomes one line of text:
`[screenshot removed by agent-log-trim on 2026-12-01 to save disk space]`.
The chat still opens and resumes; the agent just cannot see those old
pictures any more.

Codex is handled differently, because Codex keeps its own index of each chat
that points at byte positions inside the log. So a Codex log is never made
shorter: each picture is swapped for the line of text and the line is padded
with blank space (outside any text, where it means nothing) back to its exact
length. Every position in Codex's index stays right. That only frees space in
logs Codex has already compressed (`.jsonl.zst`), where the blank space
packs down to almost nothing, so those are the only Codex logs it changes.
Codex compresses older chats on its own. This needs the `zstd` program
(`brew install zstd`); without it, Codex logs are left alone.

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
- **It never changes Codex's own index** (`thread_history_1.sqlite`) or any
  Codex log that is not compressed.
- It does not upload anything. A private receipt of what it trimmed goes to
  `~/.local/state/agent-log-trim/`.

## Is it safe for my chats?

Neither tool documents the format of its chat logs. A chat trimmed by this
tool was resumed with Claude Code 2.1.332 and answered a question about the
trimmed conversation correctly. A compressed Codex chat trimmed by this tool
was resumed with Codex CLI 0.173.0: it still knew the code word it had been
given and what it had said the picture showed, and said it could no longer
see the picture itself. A screenshot removed from a chat is gone:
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
