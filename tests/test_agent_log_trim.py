"""Tests for scripts/agent_log_trim.py.

Every chat log lives in a throwaway HOME; nothing outside it is read or changed.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPT = Path(__file__).parents[1] / 'scripts/agent_log_trim.py'
_spec = importlib.util.spec_from_file_location('agent_log_trim', SCRIPT)
alt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(alt)

BIG = 'A' * 200_000  # stands in for a screenshot's base64


def tool_result_with_image(data=BIG):
    """The shape Claude Code writes when a tool returns a screenshot: the image inside the
    message, and a second copy under toolUseResult."""
    return {'type': 'user', 'sessionId': 's1', 'cwd': '/w',
            'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 't1', 'content': [
                {'type': 'text', 'text': 'here it is'},
                {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': data}}]}]},
            'toolUseResult': [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg',
                                                           'data': data}}]}


def read_result_with_image(data=BIG):
    """The shape Claude Code writes when its Read tool opens a picture file."""
    return {'type': 'user', 'sessionId': 's1', 'cwd': '/w',
            'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 't2', 'content': [
                {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': data}}]}]},
            'toolUseResult': {'type': 'image', 'file': {'base64': data, 'type': 'image/png', 'originalSize': 9,
                                                        'dimensions': {'originalWidth': 2, 'originalHeight': 2}}}}


def pasted_image(data=BIG):
    return {'type': 'user', 'sessionId': 's1', 'cwd': '/w',
            'message': {'role': 'user', 'content': [
                {'type': 'text', 'text': 'what is wrong here?'},
                {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': data}}]}}


def text_line(text='hello', **extra):
    return {'type': 'assistant', 'sessionId': 's1', 'cwd': '/w',
            'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': text}]}, **extra}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(os.path.realpath(self.tmp.name)) / 'home'
        self.proj = self.home / '.claude' / 'projects' / '-w'
        self.proj.mkdir(parents=True)

    def log(self, name, records, days_old=10, raw_lines=()):
        p = self.proj / name
        p.parent.mkdir(parents=True, exist_ok=True)
        body = ''.join(json.dumps(r) + '\n' for r in records) + ''.join(raw_lines)
        p.write_text(body)
        stamp = time.time() - days_old * 86400
        os.utime(p, (stamp, stamp))
        return p

    def run_cli(self, *argv):
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = alt.main(['--home', str(self.home), *argv])
        return rc, buf.getvalue() + err.getvalue()

    def trim(self, *extra, open_paths=frozenset()):
        with mock.patch.object(alt, 'open_paths', return_value=set(open_paths)):
            return self.run_cli('trim', '--confirm', *extra)


class StripTests(Base):
    def test_every_screenshot_spot_is_replaced_and_nothing_else(self):
        for rec in (tool_result_with_image(), read_result_with_image(), pasted_image()):
            new, removed = alt.strip_images(json.loads(json.dumps(rec)), 'gone')
            self.assertGreaterEqual(removed, len(BIG))
            self.assertNotIn(BIG, json.dumps(new))
            self.assertTrue(alt.same_apart_from_images(rec, new, 'gone'))
            changed = json.loads(json.dumps(new))
            changed['sessionId'] = 's2'
            self.assertFalse(alt.same_apart_from_images(rec, changed, 'gone'))
            self.assertEqual(new['sessionId'], 's1')

    def test_a_record_without_pictures_is_unchanged(self):
        rec = text_line('a "type":"image" mention in plain text')
        new, removed = alt.strip_images(rec, 'gone')
        self.assertEqual(removed, 0)
        self.assertEqual(new, rec)

    def test_an_image_given_by_url_is_left_alone(self):
        rec = {'message': {'content': [{'type': 'image', 'source': {'type': 'url', 'url': 'https://x/y.png'}}]}}
        new, removed = alt.strip_images(rec, 'gone')
        self.assertEqual((new, removed), (rec, 0))


class TrimTests(Base):
    def test_old_chat_is_trimmed_keeps_its_words_lines_and_time(self):
        p = self.log('a.jsonl', [text_line('before'), tool_result_with_image(), read_result_with_image(),
                                 pasted_image(), text_line('after')])
        before = p.read_text().splitlines()
        mtime = os.stat(p).st_mtime_ns
        rc, out = self.trim()
        self.assertEqual(rc, 0, out)
        after = p.read_text().splitlines()
        self.assertEqual(len(before), len(after))
        self.assertEqual(before[0], after[0])
        self.assertEqual(before[-1], after[-1])
        self.assertNotIn(BIG, p.read_text())
        self.assertIn('[screenshot removed by agent-log-trim', p.read_text())
        self.assertEqual(os.stat(p).st_mtime_ns, mtime)
        text = alt.placeholder(alt.dt.date.today())
        for a, b in zip(before, after):
            self.assertTrue(alt.same_apart_from_images(json.loads(a), json.loads(b), text))
        self.assertEqual(json.loads(after[2])['toolUseResult']['file']['base64'], alt.TINY_PNG)
        self.assertEqual(list(self.proj.glob('.*agent-log-trim')), [])
        receipts = list((self.home / '.local/state/agent-log-trim').glob('trim-receipt-*.json'))
        self.assertEqual(len(receipts), 1)
        self.assertEqual(oct(os.stat(receipts[0]).st_mode & 0o777), '0o600')

    def test_dry_run_changes_nothing(self):
        p = self.log('a.jsonl', [tool_result_with_image()])
        data = p.read_bytes()
        rc, out = self.run_cli('trim')
        self.assertEqual(rc, 0)
        self.assertIn('Dry run', out)
        self.assertEqual(p.read_bytes(), data)

    def test_recent_chat_is_not_touched(self):
        p = self.log('a.jsonl', [tool_result_with_image()], days_old=1)
        data = p.read_bytes()
        self.trim()
        self.assertEqual(p.read_bytes(), data)

    def test_open_chat_is_skipped(self):
        p = self.log('a.jsonl', [tool_result_with_image()])
        data = p.read_bytes()
        rc, out = self.trim(open_paths={str(p)})
        self.assertIn('a program has it open', out)
        self.assertEqual(p.read_bytes(), data)

    def test_unknown_open_files_refuse_everything(self):
        p = self.log('a.jsonl', [tool_result_with_image()])
        data = p.read_bytes()
        with mock.patch.object(alt, 'open_paths', return_value=None):
            rc, out = self.run_cli('trim', '--confirm')
        self.assertEqual(rc, 2)
        self.assertEqual(p.read_bytes(), data)

    def test_a_broken_line_leaves_the_whole_file_alone(self):
        p = self.log('a.jsonl', [tool_result_with_image()], raw_lines=['{"type":"image" broken\n'])
        data = p.read_bytes()
        rc, out = self.trim()
        self.assertIn('not valid JSON', out)
        self.assertEqual(p.read_bytes(), data)
        self.assertEqual(list(self.proj.glob('.*agent-log-trim')), [])

    def test_a_chat_written_to_during_the_trim_is_left_alone(self):
        p = self.log('a.jsonl', [tool_result_with_image()])
        real_check = alt.same_apart_from_images

        def append_meanwhile(a, b, text):
            with open(p, 'a') as fh:
                fh.write(json.dumps(text_line('new')) + '\n')
            return real_check(a, b, text)
        with mock.patch.object(alt, 'same_apart_from_images', append_meanwhile):
            rc, out = self.trim()
        self.assertIn('changed while it was being trimmed', out)
        self.assertIn(BIG, p.read_text())
        self.assertIn('"new"', p.read_text())

    def test_subagent_logs_are_trimmed_and_links_are_not_followed(self):
        sub = self.log('s1/subagents/agent-x.jsonl', [tool_result_with_image()])
        outside = Path(self.tmp.name) / 'outside.jsonl'
        outside.write_text(json.dumps(tool_result_with_image()) + '\n')
        os.symlink(outside, self.proj / 'link.jsonl')
        self.trim()
        self.assertNotIn(BIG, sub.read_text())
        self.assertIn(BIG, outside.read_text())

    def test_trimming_twice_changes_nothing_the_second_time(self):
        p = self.log('a.jsonl', [read_result_with_image()])
        self.trim()
        data = p.read_bytes()
        rc, out = self.trim()
        self.assertEqual(p.read_bytes(), data)
        self.assertIn('Trimmed 0 chat logs', out)

    def test_older_than_below_two_days_is_refused(self):
        rc, out = self.run_cli('trim', '--older-than', '1', '--confirm')
        self.assertEqual(rc, 2)
        self.assertIn('at least 2', out)

    def test_plain_codex_logs_are_never_changed(self):
        cx = self.home / '.codex' / 'sessions' / '2026' / '11' / '01'
        cx.mkdir(parents=True)
        p = cx / 'rollout-x.jsonl'
        p.write_text(json.dumps({'payload': {'content': [{'type': 'input_image',
                                                          'image_url': 'data:image/png;base64,' + BIG}]}}) + '\n')
        stamp = time.time() - 30 * 86400
        os.utime(p, (stamp, stamp))
        data = p.read_bytes()
        self.trim()
        self.assertEqual(p.read_bytes(), data)


class ReviewFindingTests(Base):
    """The first outside review (2026-12-01), one test per finding."""

    def test_half_an_emoji_does_not_stop_the_run(self):
        rec = tool_result_with_image()
        rec['message']['content'].append({'type': 'text', 'text': 'cut off PLACEHOLDER'})
        line = json.dumps(rec).replace('PLACEHOLDER', '\\ud83d') + '\n'
        a = self.log('a.jsonl', [tool_result_with_image()])
        b = self.log('b.jsonl', [], raw_lines=[line])
        c = self.log('c.jsonl', [tool_result_with_image()])
        rc, out = self.trim()
        self.assertEqual(rc, 0, out)
        for p in (a, b, c):
            self.assertNotIn(BIG, p.read_text(), p.name)
        self.assertIn('\\ud83d', b.read_text())
        self.assertIn('Trimmed 3 chat logs', out)

    def test_a_line_appended_during_the_swap_is_kept(self):
        p = self.log('a.jsonl', [tool_result_with_image()])
        real_replace = alt.os.replace

        def append_then_replace(a, b):
            with open(p, 'a') as fh:
                fh.write(json.dumps(text_line('late line')) + '\n')
            return real_replace(a, b)
        with mock.patch.object(alt.os, 'replace', append_then_replace):
            rc, out = self.trim()
        text = p.read_text()
        self.assertNotIn(BIG, text)
        self.assertIn('late line', text)
        self.assertEqual(len(text.splitlines()), 2)

    def test_a_picture_with_extra_settings_is_left_alone(self):
        rec = pasted_image()
        rec['message']['content'][1]['cache_control'] = {'type': 'ephemeral'}
        p = self.log('a.jsonl', [rec])
        data = p.read_bytes()
        self.trim()
        self.assertEqual(p.read_bytes(), data)

    def test_a_repeated_key_leaves_the_chat_alone(self):
        line = json.dumps(tool_result_with_image())[:-1] + ', "sessionId": "other"}\n'
        p = self.log('a.jsonl', [], raw_lines=[line])
        data = p.read_bytes()
        rc, out = self.trim()
        self.assertIn('repeats a key', out)
        self.assertEqual(p.read_bytes(), data)

    def test_windows_line_endings_are_kept(self):
        p = self.log('a.jsonl', [], raw_lines=[json.dumps(tool_result_with_image()) + '\r\n',
                                               json.dumps(text_line()) + '\r\n'])
        self.trim()
        data = p.read_bytes()
        self.assertNotIn(BIG.encode(), data)
        self.assertEqual(data.count(b'\r\n'), 2)


class OpenedLaterTests(Base):
    """A program that opens a chat after the run's first look at open files must still stop
    that chat being swapped. Uses a real second process and the real open-file check."""

    def hold_open(self, path):
        proc = subprocess.Popen([sys.executable, '-c',
                                 'import sys, time\nf = open(sys.argv[1], "rb")\n'
                                 'print("ready", flush=True)\ntime.sleep(60)', str(path)],
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.assertEqual(proc.stdout.readline().strip(), 'ready')
        return proc

    def test_chat_opened_after_the_first_look_is_skipped(self):
        p = self.log('a.jsonl', [tool_result_with_image()])
        data = p.read_bytes()
        self.hold_open(p)
        rc, out = self.trim(open_paths=set())   # the first look saw nothing open
        self.assertIn('a program opened it', out)
        self.assertEqual(p.read_bytes(), data)

    def test_own_handle_does_not_count_as_open(self):
        p = self.log('a.jsonl', [tool_result_with_image()])
        with open(p, 'rb'):
            self.assertIs(alt.open_now(p), False)
        self.hold_open(p)
        self.assertIs(alt.open_now(p), True)

    def test_unknown_open_state_at_the_swap_leaves_the_chat(self):
        p = self.log('a.jsonl', [tool_result_with_image()])
        data = p.read_bytes()
        with mock.patch.object(alt, 'open_now', return_value=None):
            rc, out = self.trim()
        self.assertIn('could not check', out)
        self.assertEqual(p.read_bytes(), data)


RANDOM_PICTURE = __import__('base64').b64encode(os.urandom(150_000)).decode()  # does not compress, like a real one
DATA_URL = 'data:image/png;base64,' + RANDOM_PICTURE


def codex_lines():
    """The shapes Codex writes: a tool's screenshot in a function_call_output, a pasted picture
    in a user message, a picture given by web address, and plain text, with Codex's spacing."""
    return [
        {'timestamp': 't1', 'type': 'session_meta', 'payload': {'id': 'x', 'cwd': '/w'}},
        {'timestamp': 't2', 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'c1',
         'output': [{'type': 'input_text', 'text': 'shot taken'},
                    {'type': 'input_image', 'image_url': DATA_URL, 'detail': 'auto'}]}},
        {'timestamp': 't3', 'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
         'content': [{'type': 'input_text', 'text': 'what is wrong, caf\u00e9?'},
                     {'type': 'input_image', 'image_url': DATA_URL}]}},
        {'timestamp': 't4', 'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
         'content': [{'type': 'input_image', 'image_url': 'https://example.com/a.png'}]}},
        {'timestamp': 't5', 'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': 'done'}},
    ]


@unittest.skipUnless(shutil.which('zstd'), 'needs the zstd program')
class CodexTests(Base):
    def codex_log(self, records, days_old=10, compress=True):
        d = self.home / '.codex' / 'archived_sessions'
        d.mkdir(parents=True, exist_ok=True)
        plain = d / 'rollout-2026-11-01T00-00-00-x.jsonl'
        plain.write_bytes(b''.join(json.dumps(r, ensure_ascii=False).encode() + b'\n' for r in records))
        if not compress:
            path = plain
        else:
            path = plain.with_name(plain.name + '.zst')
            subprocess.run(['zstd', '-q', '-3', '--no-check', '--rm', '-o', str(path), str(plain)], check=True)
        stamp = time.time() - days_old * 86400
        os.utime(path, (stamp, stamp))
        return path

    def unpack(self, path):
        return subprocess.run(['zstd', '-dc', str(path)], capture_output=True, check=True).stdout

    def test_pictures_go_and_every_line_keeps_its_length(self):
        p = self.codex_log(codex_lines())
        before, size0, mtime0 = self.unpack(p), p.stat().st_size, p.stat().st_mtime_ns
        rc, out = self.trim()
        self.assertEqual(rc, 0, out)
        after = self.unpack(p)
        self.assertLess(p.stat().st_size, size0 // 10)
        self.assertEqual(p.stat().st_mtime_ns, mtime0)
        b, a = before.splitlines(True), after.splitlines(True)
        self.assertEqual([len(x) for x in b], [len(x) for x in a])
        self.assertNotIn(RANDOM_PICTURE.encode(), after)
        self.assertIn(b'https://example.com/a.png', after)
        text = alt.placeholder(alt.dt.date.today())
        for old, new in zip(b, a):
            want, _n = alt.strip_codex_images(json.loads(old), text)
            self.assertEqual(json.loads(new), want)
        self.assertEqual(after.count(text.encode()), 2)

    def test_a_trimmed_log_is_left_alone_the_second_time(self):
        p = self.codex_log(codex_lines())
        self.trim()
        data = p.read_bytes()
        rc, out = self.trim()
        self.assertEqual(p.read_bytes(), data)
        self.assertIn('Trimmed 0 chat logs', out)

    def test_plain_and_recent_codex_logs_are_not_touched(self):
        p = self.codex_log(codex_lines(), compress=False)
        data = p.read_bytes()
        self.trim()
        self.assertEqual(p.read_bytes(), data)
        p.unlink()
        q = self.codex_log(codex_lines(), days_old=1)
        data = q.read_bytes()
        self.trim()
        self.assertEqual(q.read_bytes(), data)

    def test_dry_run_estimates_and_changes_nothing(self):
        p = self.codex_log(codex_lines())
        data = p.read_bytes()
        rc, out = self.run_cli('trim')
        self.assertIn('Codex: 1 compressed chat logs', out)
        self.assertEqual(p.read_bytes(), data)

    def test_a_broken_line_leaves_the_whole_log_alone(self):
        lines = codex_lines()
        p = self.codex_log(lines)
        raw = self.unpack(p) + b'{"payload": "data:image/ broken\n'
        p.unlink()
        plain = p.with_name(p.name[:-4])
        plain.write_bytes(raw)
        subprocess.run(['zstd', '-q', '--rm', '-o', str(p), str(plain)], check=True)
        stamp = time.time() - 10 * 86400
        os.utime(p, (stamp, stamp))
        data = p.read_bytes()
        rc, out = self.trim()
        self.assertIn('not valid JSON', out)
        self.assertEqual(p.read_bytes(), data)

    def test_open_codex_log_is_skipped(self):
        p = self.codex_log(codex_lines())
        data = p.read_bytes()
        rc, out = self.trim(open_paths={str(p)})
        self.assertIn('a program has it open', out)
        self.assertEqual(p.read_bytes(), data)

    def test_without_zstd_codex_logs_are_left_alone(self):
        p = self.codex_log(codex_lines())
        data = p.read_bytes()
        with mock.patch.object(alt, '_zstd', return_value=None):
            rc, out = self.run_cli('trim')
            self.assertIn('zstd program is not installed', out)
            self.trim()
        self.assertEqual(p.read_bytes(), data)

    def test_a_line_that_would_grow_is_refused(self):
        with self.assertRaises(alt.Skip):
            alt.same_length_line(b'{"a":1}\n', {'a': 'much longer than before'})


class ScanTests(Base):
    def test_scan_reports_both_tools_and_changes_nothing(self):
        p = self.log('a.jsonl', [tool_result_with_image(), text_line()])
        recent = self.log('b.jsonl', [pasted_image()], days_old=1)
        cx = self.home / '.codex' / 'sessions'
        cx.mkdir(parents=True)
        (cx / 'r.jsonl').write_text(json.dumps({'image_url': 'data:image/png;base64,xx'}) + '\n')
        (cx / 'old.jsonl.zst').write_bytes(b'zz')
        before = (p.read_bytes(), recent.read_bytes())
        rc, out = self.run_cli('scan', '--json')
        self.assertEqual(rc, 0)
        r = json.loads(out)
        self.assertEqual(r['claude']['files'], 2)
        self.assertGreaterEqual(r['claude']['images'], 3 * len(BIG))
        self.assertGreaterEqual(r['claude']['trimmable'], 2 * len(BIG))
        self.assertLess(r['claude']['trimmable'], r['claude']['images'])
        self.assertEqual(r['codex']['files'], 2)
        self.assertEqual(r['codex']['compressed_files'], 1)
        self.assertEqual((p.read_bytes(), recent.read_bytes()), before)

    def test_plain_scan_is_the_default(self):
        self.log('a.jsonl', [tool_result_with_image()])
        rc, out = self.run_cli()
        self.assertEqual(rc, 0)
        self.assertIn('Claude Code chats: 1 logs', out)


if __name__ == '__main__':
    unittest.main()
