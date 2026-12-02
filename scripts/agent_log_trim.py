#!/usr/bin/env python3
"""agent-log-trim: free disk space taken by screenshots saved inside coding-agent chat logs.

Claude Code and Codex save every screenshot and image the agent reads inside the chat's log
file, as text (base64). Over weeks that is gigabytes. This tool keeps every word of a
chat and replaces only the saved pictures in older chats with a one-line placeholder, so
the chat still opens, resumes and can be searched.

Commands
  scan   Read-only. How much space the chat logs take, how much of it is screenshots,
         and how much `trim` would free. Measures Claude Code and Codex.
  trim   Replaces screenshots in chats not touched for --older-than days (default 7): Claude
         Code logs, and Codex logs Codex has already compressed (every line keeps its exact
         length there, because Codex's own index points into the file). A dry run unless
         --confirm is given. Each file is rewritten next to itself, checked line by line,
         and swapped in only if nothing else changed it meanwhile; its modified time is kept.

Standard library only. macOS and Linux.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time

TOOL = 'agent-log-trim'
DAY = 86400
DEFAULT_OLDER_THAN = 7.0
MIN_OLDER_THAN = 2.0
IMAGE_MARKERS = (b'"type":"image"', b'"type": "image"')
CODEX_MARKER = b'data:image/'
# A 1x1 transparent PNG. Claude Code keeps a second copy of an image a tool read under
# toolUseResult.file; its app shows that copy when an old chat is reopened, so the field
# stays a valid picture, just a tiny one.
TINY_PNG = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAA'
            'AABJRU5ErkJggg==')


def placeholder(when):
    return f'[screenshot removed by {TOOL} on {when:%Y-%m-%d} to save disk space]'


# ---------------------------------------------------------------- finding chat logs

def claude_projects(home):
    env = os.environ.get('CLAUDE_CONFIG_DIR') if str(home) == str(Path.home()) else None
    return (Path(env) if env else Path(home) / '.claude') / 'projects'


def codex_home(home):
    env = os.environ.get('CODEX_HOME') if str(home) == str(Path.home()) else None
    return Path(env) if env else Path(home) / '.codex'


def claude_logs(home):
    """Every Claude Code chat log: projects/<project>/<session>.jsonl and the subagent logs
    under projects/<project>/<session>/subagents/. Links are never followed."""
    root = claude_projects(home)
    out = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            if name.endswith('.jsonl'):
                p = Path(dirpath) / name
                if not p.is_symlink():
                    out.append(p)
    return sorted(out)


def codex_logs(home):
    root = codex_home(home)
    out = []
    for sub in ('sessions', 'archived_sessions'):
        for dirpath, _dirnames, filenames in os.walk(root / sub, followlinks=False):
            for name in filenames:
                if name.endswith('.jsonl') or name.endswith('.jsonl.zst'):
                    out.append(Path(dirpath) / name)
    return sorted(out)


# ---------------------------------------------------------------- what is a screenshot

def strip_images(obj, text):
    """Return (new object, bytes of image data removed). Replaces every Claude content
    block {"type": "image", "source": {"type": "base64", ...}} with a text block, and the
    base64 copy in toolUseResult.file with a tiny picture. Nothing else changes."""
    removed = 0

    def walk(o, key=None):
        nonlocal removed
        if isinstance(o, dict):
            src = o.get('source')
            if o.get('type') == 'image' and set(o) == {'type', 'source'} and isinstance(src, dict) \
                    and src.get('type') == 'base64' and isinstance(src.get('data'), str):
                removed += len(src['data'])
                return {'type': 'text', 'text': text}
            out = {}
            for k, v in o.items():
                out[k] = walk(v, k)
            return out
        if isinstance(o, list):
            return [walk(v, key) for v in o]
        return o

    new = walk(obj)
    tur = new.get('toolUseResult') if isinstance(new, dict) else None
    f = tur.get('file') if isinstance(tur, dict) and tur.get('type') == 'image' else None
    if isinstance(f, dict) and isinstance(f.get('base64'), str) and len(f['base64']) > len(TINY_PNG):
        removed += len(f['base64'])
        f['base64'] = TINY_PNG
        f['type'] = 'image/png'
    return new, removed


def without_images(obj, text):
    """The record with every screenshot, and every placeholder `text` put in its place,
    reduced to {"type": "image"}, for comparing before and after."""
    if isinstance(obj, dict):
        src = obj.get('source')
        if obj.get('type') == 'image' and set(obj) == {'type', 'source'} and isinstance(src, dict) \
                and src.get('type') == 'base64':
            return {'type': 'image'}
        if obj == {'type': 'text', 'text': text}:
            return {'type': 'image'}
        return {k: without_images(v, text) for k, v in obj.items()}
    if isinstance(obj, list):
        return [without_images(v, text) for v in obj]
    return obj


def _normal_file_field(rec):
    rec = json.loads(json.dumps(rec))
    tur = rec.get('toolUseResult') if isinstance(rec, dict) else None
    f = tur.get('file') if isinstance(tur, dict) and tur.get('type') == 'image' else None
    if isinstance(f, dict):
        f.pop('base64', None)
        f.pop('type', None)
    return rec


def same_apart_from_images(before, after, text):
    """True when `after` differs from `before` only where screenshots were replaced by `text`."""
    return _normal_file_field(without_images(before, text)) == _normal_file_field(without_images(after, text))


# ---------------------------------------------------------------- measuring

def measure_claude_file(path):
    """(total bytes, screenshot bytes) of one Claude Code log; None when it cannot be read."""
    total = image = 0
    try:
        with open(path, 'rb') as fh:
            for line in fh:
                total += len(line)
                if any(m in line for m in IMAGE_MARKERS) or b'"base64"' in line:
                    try:
                        _new, removed = strip_images(json.loads(line), '')
                    except ValueError:
                        continue
                    image += removed
    except OSError:
        return None
    return total, image


def measure_codex_file(path):
    total = image = 0
    try:
        if path.name.endswith('.zst'):
            return os.path.getsize(path), None
        with open(path, 'rb') as fh:
            for line in fh:
                total += len(line)
                if CODEX_MARKER in line:
                    image += len(line)
    except OSError:
        return None
    return total, image


def age_days(path, now):
    try:
        return (now - os.stat(path).st_mtime) / DAY
    except OSError:
        return None


def cmd_scan(args):
    home = Path(args.home or Path.home())
    now = time.time()
    report = {'claude': {'files': 0, 'bytes': 0, 'images': 0, 'trimmable': 0, 'trimmable_files': 0,
                         'unreadable': 0},
              'codex': {'files': 0, 'bytes': 0, 'images': 0, 'compressed_files': 0, 'unreadable': 0}}
    c = report['claude']
    for p in claude_logs(home):
        m = measure_claude_file(p)
        if m is None:
            c['unreadable'] += 1
            continue
        c['files'] += 1
        c['bytes'] += m[0]
        c['images'] += m[1]
        a = age_days(p, now)
        if m[1] and a is not None and a >= args.older_than:
            c['trimmable'] += m[1]
            c['trimmable_files'] += 1
    x = report['codex']
    for p in codex_logs(home):
        m = measure_codex_file(p)
        if m is None:
            x['unreadable'] += 1
            continue
        x['files'] += 1
        x['bytes'] += m[0]
        if m[1] is None:
            x['compressed_files'] += 1
        else:
            x['images'] += m[1]
    if args.json:
        print(json.dumps(report, indent=1))
        return 0
    gb = lambda n: f'{n / 1e9:.2f} GB'  # noqa: E731
    print(f'Claude Code chats: {c["files"]} logs, {gb(c["bytes"])}, of which screenshots {gb(c["images"])}.')
    print(f'  trim --older-than {args.older_than:g} would free about {gb(c["trimmable"])} '
          f'from {c["trimmable_files"]} logs (dry run first; nothing is changed by scan).')
    if c['unreadable']:
        print(f'  {c["unreadable"]} logs could not be read and are not counted.')
    print(f'Codex chats: {x["files"]} logs, {gb(x["bytes"])} on disk.')
    if x['compressed_files']:
        print(f'  {x["compressed_files"]} of them are compressed by Codex; trim\'s dry run measures the pictures '
              'inside those. Plain Codex logs are never changed (they would not get smaller).')
    return 0


# ---------------------------------------------------------------- open files

def open_paths():
    """Paths of files that this user's running programs have open, or None when that
    cannot be found out (then nothing is trimmed)."""
    if sys.platform.startswith('linux'):
        try:
            return set(_linux_open_files())
        except OSError:
            return None
    lsof = shutil.which('lsof')
    if not lsof:
        return None
    try:
        r = subprocess.run([lsof, '-n', '-P', '-w', '-u', str(os.getuid()), '-Fn'],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode not in (0, 1) or (r.returncode == 1 and r.stderr.strip()):
        return None
    return {ln[1:] for ln in r.stdout.splitlines() if ln.startswith('n')}


def _linux_open_files(skip_pid=None):
    """Targets of the files this user's running programs have open, from /proc. Raises
    OSError when /proc cannot be read. A program whose open files Linux will not show to
    this user (one started with raised privileges, such as a setuid helper) is passed over:
    coding agents do not run that way, and refusing because of one would stop the tool on
    any Linux machine running one."""
    uid = os.getuid()
    for pid in os.listdir('/proc'):
        if not pid.isdigit() or int(pid) == skip_pid:
            continue
        try:
            if os.stat(f'/proc/{pid}').st_uid != uid:
                continue
            fds = os.listdir(f'/proc/{pid}/fd')
        except (FileNotFoundError, PermissionError):
            continue
        for fd in fds:
            try:
                yield os.readlink(f'/proc/{pid}/fd/{fd}')
            except OSError:
                continue


def open_now(path):
    """Whether another running program has this one file open right now: True, False, or
    None when that cannot be found out. This program's own handles do not count."""
    me = os.getpid()
    names = {str(path), os.path.realpath(path)}
    if sys.platform.startswith('linux'):
        try:
            return any(f in names for f in _linux_open_files(skip_pid=me))
        except OSError:
            return None
    lsof = shutil.which('lsof')
    if not lsof:
        return None
    try:
        r = subprocess.run([lsof, '-n', '-P', '-w', '-Fp', '--', os.path.realpath(path)],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    pids = {ln[1:] for ln in r.stdout.splitlines() if ln.startswith('p')}
    if r.returncode == 1 and not pids and not r.stderr.strip():
        return False
    if r.returncode != 0:
        return None
    return bool(pids - {str(me)})

# ---------------------------------------------------------------- trimming one file

class Skip(Exception):
    """This file is left exactly as it was."""


def trim_file(path, when, check_open=None, open_at_swap=None):
    """Rewrite one Claude Code log without its screenshots. Returns bytes freed.

    check_open is the run's first look at open files; open_at_swap asks again about this one
    file just before it is swapped (True, False, or None when that cannot be found out).
    Raises Skip when anything is unexpected; the original is then untouched."""
    st0 = os.lstat(path)
    if not stat.S_ISREG(st0.st_mode):
        raise Skip('not a regular file')
    if check_open is not None and check_open(str(path)):
        raise Skip('a program has it open')
    text = placeholder(when)
    fd, tmp = tempfile.mkstemp(prefix=f'.{path.name}.', suffix=f'.{TOOL}', dir=str(path.parent))
    freed = 0
    lines_in = lines_out = 0
    src = open(path, 'rb')
    try:
        with os.fdopen(fd, 'wb') as dst:
            for line in src:
                lines_in += 1
                if not (any(m in line for m in IMAGE_MARKERS) or b'"base64"' in line):
                    dst.write(line)
                    lines_out += 1
                    continue
                try:
                    rec = json.loads(line, object_pairs_hook=_no_repeated_keys)
                except RepeatedKey:
                    raise Skip(f'line {lines_in} repeats a key')
                except (ValueError, RecursionError):
                    raise Skip(f'line {lines_in} is not valid JSON')
                new, removed = strip_images(rec, text)
                if not removed:
                    dst.write(line)
                    lines_out += 1
                    continue
                if not same_apart_from_images(rec, new, text):
                    raise Skip(f'line {lines_in} would change beyond its screenshots')
                try:
                    out = json.dumps(new, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                except UnicodeEncodeError:
                    # Half of a character pair (as a cut-off emoji leaves): written as an escape,
                    # which is how Node writes it too. The same JSON value.
                    out = json.dumps(new, ensure_ascii=True, separators=(',', ':')).encode('ascii')
                if json.loads(out) != new:
                    raise Skip(f'line {lines_in} did not survive a round trip')
                ending = b'\r\n' if line.endswith(b'\r\n') else b'\n' if line.endswith(b'\n') else b''
                dst.write(out + ending)
                lines_out += 1
                freed += len(line) - len(out) - len(ending)
            dst.flush()
            os.fsync(dst.fileno())
        if lines_in != lines_out:
            raise Skip('line count changed')
        if freed <= 0:
            raise Skip('no screenshots')
        os.chmod(tmp, stat.S_IMODE(st0.st_mode))
        # The original must be exactly as it was when reading started: same file, size and time.
        st1 = os.lstat(path)
        if (st1.st_ino, st1.st_dev, st1.st_size, st1.st_mtime_ns) != \
                (st0.st_ino, st0.st_dev, st0.st_size, st0.st_mtime_ns):
            raise Skip('it changed while it was being trimmed')
        if check_open is not None and check_open(str(path)):
            raise Skip('a program opened it while it was being trimmed')
        if open_at_swap is not None:
            now_open = open_at_swap(path)
            if now_open is None:
                raise Skip('could not check whether a program has it open')
            if now_open:
                raise Skip('a program opened it while it was being trimmed')
        # Keep its times: other tools judge whether a chat is recent by them.
        os.utime(tmp, ns=(st0.st_atime_ns, st0.st_mtime_ns))
        os.replace(tmp, path)
        tmp = None
        # Claude Code opens a chat, appends a line and closes it. A line it appended to the old
        # file in the moment between the check above and the swap is carried over, so nothing
        # it wrote is lost (and the chat keeps the newer time that line gave it).
        late = _bytes_after(src, st0.st_size)
        if late:
            with open(path, 'ab') as fh:
                fh.write(late)
                fh.flush()
                os.fsync(fh.fileno())
        _fsync_dir(path.parent)
        return freed
    finally:
        src.close()
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


class RepeatedKey(ValueError):
    pass


def _no_repeated_keys(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise RepeatedKey(k)
        out[k] = v
    return out


def _bytes_after(fh, offset):
    """Whatever was written to an open file past `offset`."""
    try:
        size = os.fstat(fh.fileno()).st_size
        if size <= offset:
            return b''
        fh.seek(offset)
        return fh.read(size - offset)
    except OSError:
        return b''


def _fsync_dir(path):
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


# ---------------------------------------------------------------- Codex chats

# Codex keeps an index of each chat (thread_history_1.sqlite) that records byte positions
# inside the chat's log. So a Codex log is never made shorter: each picture becomes a short
# text item and the line is padded with spaces outside any string (which JSON ignores) back
# to its exact length. Every line keeps its length and every position stays right. Only
# logs Codex has already compressed (.jsonl.zst) are changed: there the padding compresses
# to almost nothing, so the space comes back. Plain Codex logs would not get smaller.

def _codex_data_image(o):
    url = o.get('image_url') if isinstance(o, dict) else None
    return (o.get('type') == 'input_image' and set(o) <= {'type', 'image_url', 'detail'}
            and isinstance(url, str) and url.startswith('data:image/') and ';base64,' in url[:80])


def strip_codex_images(obj, text):
    """Return (new object, bytes of image data removed). Replaces every Codex item
    {"type": "input_image", "image_url": "data:image/...;base64,...", "detail": ...} with
    {"type": "input_text", "text": text}. Nothing else changes."""
    removed = 0

    def walk(o):
        nonlocal removed
        if isinstance(o, dict):
            if _codex_data_image(o):
                removed += len(o['image_url'])
                return {'type': 'input_text', 'text': text}
            return {k: walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o

    return walk(obj), removed


def _codex_without_images(obj, text):
    if isinstance(obj, dict):
        if _codex_data_image(obj) or obj == {'type': 'input_text', 'text': text}:
            return {'type': 'input_image'}
        return {k: _codex_without_images(v, text) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_codex_without_images(v, text) for v in obj]
    return obj


def codex_same_apart_from_images(before, after, text):
    return _codex_without_images(before, text) == _codex_without_images(after, text)


def same_length_line(line, new):
    """`new` written as JSON and padded with spaces before its closing brace to the exact
    byte length of `line` (line ending kept). Raises Skip if it cannot be done."""
    ending = b'\r\n' if line.endswith(b'\r\n') else b'\n' if line.endswith(b'\n') else b''
    body_len = len(line) - len(ending)
    try:
        out = json.dumps(new, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    except UnicodeEncodeError:
        out = json.dumps(new, ensure_ascii=True, separators=(',', ':')).encode('ascii')
    if not out.endswith(b'}') or len(out) > body_len:
        raise Skip('a line would not fit in its old length')
    return out[:-1] + b' ' * (body_len - len(out)) + b'}' + ending


def trim_codex_lines(src, dst, text):
    """Copy a Codex log from src to dst (binary files) with its pictures replaced, every line
    the same length. Returns (bytes of picture data removed, sha256 of what was written)."""
    h = hashlib.sha256()
    removed_total = 0
    for n, line in enumerate(src, 1):
        out = line
        if CODEX_MARKER in line:
            try:
                rec = json.loads(line, object_pairs_hook=_no_repeated_keys)
            except RepeatedKey:
                raise Skip(f'line {n} repeats a key')
            except (ValueError, RecursionError):
                raise Skip(f'line {n} is not valid JSON')
            new, removed = strip_codex_images(rec, text)
            if removed:
                if not codex_same_apart_from_images(rec, new, text):
                    raise Skip(f'line {n} would change beyond its screenshots')
                out = same_length_line(line, new)
                if len(out) != len(line) or json.loads(out) != new:
                    raise Skip(f'line {n} did not survive a round trip')
                removed_total += removed
        dst.write(out)
        h.update(out)
    return removed_total, h.hexdigest()


def _zstd():
    return shutil.which('zstd')


def _sha256_of_zst(zstd, path):
    h = hashlib.sha256()
    with subprocess.Popen([zstd, '-dc', '--', str(path)], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as p:
        for chunk in iter(lambda: p.stdout.read(1 << 20), b''):
            h.update(chunk)
        rc = p.wait()
    return h.hexdigest() if rc == 0 else None


def trim_codex_file(path, when, check_open=None, open_at_swap=None):
    """Replace the pictures in one compressed Codex log (.jsonl.zst) without changing the
    length of any line. Returns bytes freed. Raises Skip when anything is unexpected; the
    original is then untouched."""
    zstd = _zstd()
    if not zstd:
        raise Skip('the zstd program is not installed')
    st0 = os.lstat(path)
    if not stat.S_ISREG(st0.st_mode):
        raise Skip('not a regular file')
    if check_open is not None and check_open(str(path)):
        raise Skip('a program has it open')
    text = placeholder(when)
    work = tempfile.mkdtemp(prefix=f'.{path.name}.', suffix=f'.{TOOL}', dir=str(path.parent))
    raw, raw2, packed = (os.path.join(work, n) for n in ('in.jsonl', 'out.jsonl', 'out.jsonl.zst'))
    try:
        with open(raw, 'wb') as fh:
            if subprocess.run([zstd, '-dc', '--', str(path)], stdout=fh,
                              stderr=subprocess.DEVNULL).returncode != 0:
                raise Skip('could not be decompressed')
        with open(raw, 'rb') as src, open(raw2, 'wb') as dst:
            removed, digest = trim_codex_lines(src, dst, text)
        if not removed:
            raise Skip('no screenshots')
        if os.path.getsize(raw2) != os.path.getsize(raw):
            raise Skip('its length would change')
        if subprocess.run([zstd, '-q', '-3', '--no-check', '-o', packed, '--', raw2],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
            raise Skip('could not be compressed again')
        if _sha256_of_zst(zstd, packed) != digest:
            raise Skip('the compressed copy did not unpack to the same text')
        new_size = os.path.getsize(packed)
        if new_size >= st0.st_size:
            raise Skip('it would not get smaller')
        os.chmod(packed, stat.S_IMODE(st0.st_mode))
        st1 = os.lstat(path)
        if (st1.st_ino, st1.st_dev, st1.st_size, st1.st_mtime_ns) != \
                (st0.st_ino, st0.st_dev, st0.st_size, st0.st_mtime_ns):
            raise Skip('it changed while it was being trimmed')
        if check_open is not None and check_open(str(path)):
            raise Skip('a program opened it while it was being trimmed')
        if open_at_swap is not None:
            now_open = open_at_swap(path)
            if now_open is None:
                raise Skip('could not check whether a program has it open')
            if now_open:
                raise Skip('a program opened it while it was being trimmed')
        os.utime(packed, ns=(st0.st_atime_ns, st0.st_mtime_ns))
        os.replace(packed, path)
        _fsync_dir(path.parent)
        return st0.st_size - new_size
    finally:
        shutil.rmtree(work, ignore_errors=True)


def measure_codex_zst(path):
    """(compressed bytes, estimated bytes a trim would free) for one .jsonl.zst Codex log, by
    unpacking it as a stream: its size times the share of its text that is pictures. None when
    it cannot be read."""
    zstd = _zstd()
    if not zstd:
        return None
    raw = pic = 0
    try:
        size = os.path.getsize(path)
        with subprocess.Popen([zstd, '-dc', '--', str(path)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            for line in proc.stdout:
                raw += len(line)
                if CODEX_MARKER in line:
                    try:
                        _new, removed = strip_codex_images(json.loads(line), '')
                    except (ValueError, RecursionError):
                        continue
                    pic += removed
            if proc.wait() != 0:
                return None
    except OSError:
        return None
    return size, int(size * pic / raw) if raw else 0


def codex_trimmable(path):
    return path.name.endswith('.jsonl.zst')


# ---------------------------------------------------------------- trim command

def state_dir(home):
    env = os.environ.get('XDG_STATE_HOME') if str(home) == str(Path.home()) else None
    return (Path(env) if env else Path(home) / '.local' / 'state') / TOOL


def write_receipt(home, receipt):
    d = state_dir(home)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(d, 0o700)
    p = d / f'trim-receipt-{time.strftime("%Y%m%d-%H%M%S")}-{os.urandom(3).hex()}.json'
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as fh:
        json.dump(receipt, fh, indent=1)
    return p


def cmd_trim(args):
    home = Path(args.home or Path.home())
    if args.older_than < MIN_OLDER_THAN:
        print(f'Refusing: --older-than must be at least {MIN_OLDER_THAN:g} days, so a chat in use is never '
              'touched.', file=sys.stderr)
        return 2
    now = time.time()
    when = dt.date.today()
    candidates = []
    for p in claude_logs(home):
        a = age_days(p, now)
        if a is None or a < args.older_than:
            continue
        m = measure_claude_file(p)
        if m and m[1]:
            candidates.append((p, m[1]))
    total = sum(b for _p, b in candidates)
    codex, plain_codex = [], 0
    have_zstd = bool(_zstd())
    for p in codex_logs(home):
        a = age_days(p, now)
        if a is None or a < args.older_than:
            continue
        if not codex_trimmable(p):
            plain_codex += 1
            continue
        if have_zstd:
            codex.append(p)
    if not args.confirm:
        print(f'Dry run: {len(candidates)} Claude Code chat logs older than {args.older_than:g} days hold '
              f'{total / 1e9:.2f} GB of screenshots. Nothing was changed.')
        for p, b in sorted(candidates, key=lambda x: -x[1])[:10]:
            print(f'  {b / 1e6:8.1f} MB  {p}')
        if len(candidates) > 10:
            print(f'  ... and {len(candidates) - 10} more')
        if not have_zstd:
            print('Codex: the zstd program is not installed, so compressed Codex chats are left alone.')
        elif codex:
            est = [m for m in (measure_codex_zst(p) for p in codex) if m and m[1]]
            print(f'Codex: {len(est)} compressed chat logs older than {args.older_than:g} days hold pictures; '
                  f'trimming them would free about {sum(e for _s, e in est) / 1e9:.2f} GB.')
        if plain_codex:
            print(f'  {plain_codex} older Codex logs are not compressed yet and are left alone (they would not '
                  'get smaller; Codex compresses older chats itself).')
        print('Run again with --confirm to trim them.')
        return 0
    opened = open_paths()
    if opened is None:
        print('Refusing: could not list the files running programs have open, so a chat in use could not '
              'be ruled out. Nothing was changed.', file=sys.stderr)
        return 2
    is_open = lambda path: path in opened or os.path.realpath(path) in opened  # noqa: E731
    done, skipped, freed = [], [], 0
    jobs = [(p, trim_file) for p, _b in candidates] + [(p, trim_codex_file) for p in codex]
    for p, trim_one in jobs:
        try:
            n = trim_one(p, when, is_open, open_now)
        except Skip as e:
            if str(e) != 'no screenshots':
                skipped.append({'path': str(p), 'why': str(e)})
            continue
        except OSError as e:
            skipped.append({'path': str(p), 'why': f'could not be rewritten ({e.strerror or e})'})
            continue
        except Exception as e:  # one chat's surprise never stops the run or loses the receipt
            skipped.append({'path': str(p), 'why': f'unexpected {type(e).__name__}: {e}'})
            continue
        done.append({'path': str(p), 'freed_bytes': n})
        freed += n
    receipt = {'tool': TOOL, 'at': dt.datetime.now().astimezone().isoformat(timespec='seconds'),
               'older_than_days': args.older_than, 'trimmed': done, 'skipped': skipped,
               'freed_bytes': freed}
    rp = write_receipt(home, receipt)
    print(f'Trimmed {len(done)} chat logs, freed {freed / 1e9:.2f} GB. Skipped {len(skipped)}.')
    for s in skipped[:10]:
        print(f'  skipped {s["path"]}: {s["why"]}')
    print(f'receipt: {rp}')
    return 0


# ---------------------------------------------------------------- entry point

def build_parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--home', help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest='command')
    s = sub.add_parser('scan', help='read-only: how much space chat logs and their screenshots take')
    s.add_argument('--older-than', type=float, default=DEFAULT_OLDER_THAN,
                   help='days; used to say how much trim would free (default 7)')
    s.add_argument('--json', action='store_true')
    t = sub.add_parser('trim', help='replace screenshots in older Claude Code chats (dry run unless --confirm)')
    t.add_argument('--older-than', type=float, default=DEFAULT_OLDER_THAN,
                   help='only chats not touched for this many days (default 7, at least 2)')
    t.add_argument('--confirm', action='store_true', help='actually trim; without it, a dry run')
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    if args.command is None:
        args = build_parser().parse_args([*argv, 'scan'])
    return cmd_trim(args) if args.command == 'trim' else cmd_scan(args)


if __name__ == '__main__':
    sys.exit(main())
