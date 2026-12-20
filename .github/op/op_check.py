#!/usr/bin/env python3
"""The OP Technologies check, as GitHub Actions runs it on every push (.github/workflows/op-check.yml).

    python3 .github/op/op_check.py [--base COMMIT] [--out report.json]

The same rules as `learn check` without its AI review (that is done by OP Technologies, from what you pushed):
  hygiene      the changed files: a credential file or a line that looks like a key, build output, binaries, large
               files, debug prints, commented-out code (oplib/hygiene.py; a secret blocks, the rest are warnings)
  build        CMake, Debug, with the warning flags of settings.json (warnings are errors)
  tests        every test registered with add_test, through CTest
  sanitizers   built again with AddressSanitizer + UndefinedBehaviorSanitizer, and CTest run on that build
  tsan         the same with ThreadSanitizer, when the changed code uses threads

A check that cannot run (no CMakeLists.txt, no test registered) is skipped and says why; it never fails. NOT PASS when
a required check failed or a hygiene finding blocks. The exit code is 0 on PASS and 1 on NOT PASS, so GitHub shows
the check as passed or failed; the report (--out) says why, and so does the job's summary page.

You can run it on your own machine too, in your repository: python3 .github/op/op_check.py
Only Python's standard library, git, CMake and a C++ compiler are needed. Nothing is sent anywhere.
"""
import argparse, json, os, platform, re, shutil, subprocess, sys, tempfile, time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from oplib import gitx, hygiene          # noqa: E402    copies of the platform's own, kept the same

VERSION = 1
EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'      # git's empty tree: "everything is new" on a first push
LABEL = dict(build='Build (warnings are errors)', tests='Tests (CTest)', sanitizers='AddressSanitizer + UBSan', tsan='ThreadSanitizer')
CODE = ('.cpp', '.cc', '.cxx', '.c', '.hpp', '.hh', '.hxx', '.h', '.ipp')
OUTPUT = 4000                                                # characters of a failed step's output kept in the report


def settings():
    with open(os.path.join(HERE, 'settings.json'), encoding='utf-8') as f:
        return json.load(f)


def sh(cmd, cwd, timeout, env=None):
    """Run a command (never through a shell). -> dict(rc, out, seconds, timed_out)."""
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors='replace', timeout=timeout,
                           env=dict(os.environ, **(env or {})))
        return dict(rc=p.returncode, out=(p.stdout or '') + (p.stderr or ''), seconds=round(time.time() - t0, 1), timed_out=False)
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b'').decode('utf-8', 'replace') if isinstance(e.stdout, bytes) else (e.stdout or '')
        return dict(rc=-1, out=out, seconds=round(time.time() - t0, 1), timed_out=True)
    except OSError as e:
        return dict(rc=-1, out=str(e), seconds=round(time.time() - t0, 1), timed_out=False)


def tail(text, n=OUTPUT):
    text = (text or '').strip()
    return text if len(text) <= n else '…' + text[-n:]


# ------------------------------------------------------------------ what changed --------------------------------
def base_of(repo, given, s):
    """The commit the push is compared with: the one GitHub names (the branch before the push, or a pull request's
    base), else where this branch left the default branch, else nothing (a first push: every file is new)."""
    if given and not set(given) <= {'0'} and gitx.rev(repo, given):
        return gitx.rev(repo, given), 'before'
    branch = gitx.current_branch(repo) or 'HEAD'
    try:
        b = gitx.find_base(repo, branch, s['baseBranches'].split(), tip=gitx.rev(repo, 'HEAD'))
    except gitx.GitError:
        b = dict(kind='none')
    if b['kind'] != 'none' and b['commit'] != gitx.rev(repo, 'HEAD'):
        return b['commit'], b['kind'] + ' ' + (b['ref'] or '')
    return EMPTY_TREE, 'first'


def changed(repo, base):
    return gitx.changes(repo, base, 'HEAD', untracked=False)


def uses_threads(repo, changes, pattern):
    """Does the changed code use threads? Looked for in the whole of each changed C or C++ file."""
    rx = re.compile(pattern)
    for c in changes:
        if c['status'] == 'D' or not c['path'].endswith(CODE):
            continue
        try:
            with open(os.path.join(repo, c['path']), encoding='utf-8', errors='replace') as f:
                if rx.search(f.read(400_000)):
                    return True
        except OSError:
            pass
    return False


# ------------------------------------------------------------------ the checks ----------------------------------
def san_env():
    env = {'UBSAN_OPTIONS': os.environ.get('UBSAN_OPTIONS', 'print_stacktrace=1')}
    if platform.system() == 'Linux':
        env['ASAN_OPTIONS'] = os.environ.get('ASAN_OPTIONS', 'detect_leaks=1')
    return env


def san_report(out):
    """The first line of a sanitizer's report in some output, or None."""
    for rx in (r'(ERROR: AddressSanitizer: [^\n]+)', r'(ERROR: LeakSanitizer: [^\n]+)', r'(WARNING: ThreadSanitizer: [^\n]+)',
               r'([^\n]*runtime error: [^\n]+)', r'(SUMMARY: UndefinedBehaviorSanitizer: [^\n]+)'):
        m = re.search(rx, out or '')
        if m:
            return m.group(1).strip()[:300]
    return None


def ctest_line(out):
    m = re.search(r'\d+% tests passed, (\d+) tests failed out of (\d+)', out or '')
    return (int(m.group(1)), int(m.group(2))) if m else None


class Run:
    def __init__(self, repo, s, cache):
        self.repo, self.s, self.cache, self.results = repo, s, cache, []
        self.cmake = shutil.which('cmake')
        ct = self.cmake and os.path.join(os.path.dirname(self.cmake), 'ctest')
        self.ctest = ct if ct and os.path.exists(ct) else shutil.which('ctest')
        self.t = s.get('timeouts', {})

    def put(self, cid, status, detail, output='', seconds=0.0):
        self.results.append(dict(id=cid, label=LABEL[cid], status=status, detail=detail, output=tail(output) if status in ('fail', 'warn') else '',
                                 seconds=round(seconds, 1)))

    def build(self, name, flags, link=''):
        bdir = os.path.join(self.cache, name)
        cmd = [self.cmake, '-S', self.repo, '-B', bdir, '-DCMAKE_BUILD_TYPE=Debug', '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON',
               '-DCMAKE_CXX_FLAGS=' + flags, '-DCMAKE_C_FLAGS=' + flags, '-DCMAKE_EXE_LINKER_FLAGS=' + link, '-DCMAKE_SHARED_LINKER_FLAGS=' + link]
        r = sh(cmd, self.repo, self.t.get('build', 600))
        if r['rc'] != 0:
            return dict(r, step='configure'), bdir
        b = sh([self.cmake, '--build', bdir, '--parallel'], self.repo, self.t.get('build', 600))
        return dict(b, seconds=r['seconds'] + b['seconds'], step='build'), bdir

    def run_tests(self, bdir):
        per = int(self.t.get('test', 120))
        return sh([self.ctest, '--test-dir', bdir, '--output-on-failure', '--timeout', str(per)], bdir, per * 4, san_env())

    def cmake_flow(self, threads):
        s = self.s
        if not os.path.exists(os.path.join(self.repo, 'CMakeLists.txt')):
            for cid in ('build', 'tests', 'sanitizers', 'tsan'):
                self.put(cid, 'skip', 'no CMakeLists.txt at the top of the repository')
            return
        if not self.cmake or not self.ctest:
            for cid in ('build', 'tests', 'sanitizers', 'tsan'):
                self.put(cid, 'skip', 'cmake was not found')
            return
        r, bdir = self.build('warn', s['warningFlags'])
        ok = r['rc'] == 0
        why = 'stopped: time limit' if r['timed_out'] else 'CMake could not configure the project' if r['step'] == 'configure' else 'does not compile cleanly'
        self.put('build', 'pass' if ok else 'fail', 'CMake build' if ok else why, '' if ok else r['out'], r['seconds'])
        tdir, note = bdir, ''
        if not ok and r['step'] == 'build' and not r['timed_out']:       # only the warning flags broke it: do the tests run without them?
            plain, pdir = self.build('plain', '')
            if plain['rc'] == 0:
                tdir, note = pdir, ' (on a build without the warning flags)'
        if not ok and not note:
            self.put('tests', 'skip', 'not run: the build failed')
        else:
            t = self.run_tests(tdir)
            n = ctest_line(t['out'])
            if 'No tests were found' in t['out'] or (t['rc'] == 0 and not n):
                self.put('tests', 'skip', 'no test is registered with CTest (enable_testing + add_test)', seconds=t['seconds'])
            elif t['rc'] == 0:
                self.put('tests', 'pass', f'{n[1]} CTest test{"" if n[1] == 1 else "s"} passed' + note, seconds=t['seconds'])
            else:
                self.put('tests', 'fail', 'stopped: time limit' if t['timed_out'] else
                         (f'{n[0]} of {n[1]} CTest tests failed' if n else f'ctest ended with exit code {t["rc"]}') + note, t['out'], t['seconds'])
        for cid, sanitizer in (('sanitizers', s['sanitizers']), ('tsan', s['concurrencySanitizer'])):
            if cid == 'tsan' and not threads:
                self.put(cid, 'skip', 'no threads in the changed files')
                continue
            r, sdir = self.build(cid, '-fsanitize=' + sanitizer + ' ' + s['sanitizerFlags'], '-fsanitize=' + sanitizer)
            if r['rc'] != 0:
                self.put(cid, 'skip', 'not run: the project does not build with ' + sanitizer, r['out'], r['seconds'])
                continue
            t = self.run_tests(sdir)
            rep, secs = san_report(t['out']), r['seconds'] + t['seconds']
            if rep:
                self.put(cid, 'fail', rep, t['out'], secs)
            elif 'No tests were found' in t['out'] or (t['rc'] == 0 and not ctest_line(t['out'])):
                self.put(cid, 'skip', 'built with ' + sanitizer + ', but no CTest test runs the code', seconds=secs)
            elif t['rc'] != 0:
                self.put(cid, 'warn', 'tests failed in the ' + sanitizer + ' build, without a sanitizer report', t['out'], secs)
            else:
                self.put(cid, 'pass', 'CTest ran clean' + ('' if platform.system() == 'Linux' or cid == 'tsan' else ' (no leak detection on macOS)'),
                         seconds=secs)


def verdict(results, findings, s):
    """NOT PASS when a required check failed or a hygiene finding blocks. The same rule as `learn check`, without
    the AI score."""
    required = set(s['required'].split())
    failed = [r['id'] for r in results if r['status'] == 'fail' and r['id'] in required]
    blocking = [f for f in findings if f['level'] == 'block']
    reasons = [f'{LABEL[c]}: failed' for c in failed] + [f'{f["title"]}: {f["text"]}' for f in blocking]
    return dict(passed=not reasons, reasons=reasons, failed=failed, blocking=len(blocking),
                advisory=[r['id'] for r in results if r['status'] in ('fail', 'warn') and r['id'] not in required])


# ------------------------------------------------------------------ the report ----------------------------------
MARK = dict(passed='✅', fail='❌', warn='⚠️', skip='➖')


def summary(report):
    """The report as Markdown, for the job's summary page on GitHub and for a terminal."""
    v = report['verdict']
    lines = [f'## OP Technologies check: {"PASS" if v["passed"] else "NOT PASS"}', '',
             f'`{report["branch"] or report["commit"][:12]}` · {len(report["files"])} changed file{"" if len(report["files"]) == 1 else "s"} '
             f'(compared with {report["compared_with"]})', '', '| | Check | Result |', '|---|---|---|']
    for r in report['checks']:
        lines.append(f'| {MARK["passed" if r["status"] == "pass" else r["status"]]} | {r["label"]} | {r["detail"]} |')
    if report['hygiene']:
        lines += ['', '**Hygiene**', '']
        lines += [f'- {"❌" if f["level"] == "block" else "⚠️"} {f["title"]}: {f["text"]}' for f in report['hygiene']]
    if v['reasons']:
        lines += ['', '**Why NOT PASS**', ''] + [f'- {r}' for r in v['reasons']]
    for r in report['checks']:
        if r['output']:
            lines += ['', f'<details><summary>{r["label"]}: output</summary>', '', '```', r['output'], '```', '', '</details>']
    return '\n'.join(lines) + '\n'


def check(repo, base_given=None, s=None):
    s = s or settings()
    repo = gitx.root(repo)
    base, compared = base_of(repo, base_given, s)
    changes = changed(repo, base)
    findings = hygiene.scan(changes, s['hygiene'])
    cache = tempfile.mkdtemp(prefix='op-check-')
    try:
        run = Run(repo, s, cache)
        run.cmake_flow(uses_threads(repo, changes, s['concurrencyPattern']))
    finally:
        shutil.rmtree(cache, ignore_errors=True)
    head = gitx.rev(repo, 'HEAD') or ''
    report = dict(kind='op-check', version=VERSION, at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                  repo=os.environ.get('GITHUB_REPOSITORY') or os.path.basename(repo), branch=gitx.current_branch(repo), commit=head,
                  base=None if base == EMPTY_TREE else base, compared_with=compared,
                  files=[dict(path=c['path'], status=c['status']) for c in changes][:500],
                  hygiene=[dict(kind=f['kind'], level=f['level'], title=f['title'], text=f['text'], paths=f['paths'][:20]) for f in findings],
                  checks=run.results)
    report['verdict'] = verdict(run.results, findings, s)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description='The OP Technologies check: hygiene, build, tests and sanitizers.')
    ap.add_argument('--base', help='the commit to compare with (GitHub gives it to the workflow)')
    ap.add_argument('--out', help='write the report here, as JSON')
    ap.add_argument('--repo', default='.', help='the repository (default: here)')
    a = ap.parse_args(argv)
    try:
        report = check(a.repo, a.base)
    except gitx.GitError as e:
        print('OP Technologies check: ' + str(e), file=sys.stderr)
        return 2
    text = summary(report)
    print(text)
    if a.out:
        with open(a.out, 'w', encoding='utf-8') as f:
            json.dump(report, f, indent=1)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            f.write(text)
    return 0 if report['verdict']['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
