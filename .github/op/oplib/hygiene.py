"""Hygiene of a push: what is in the changed files that should not be pushed. Part of the pre-push check.

    scan(changes, h)        -> findings, from the changed files only (h = pushCheck.hygiene of the settings)
    apply(repo, fix)        -> makes one fix; the caller asks first, every time

Kinds: secret (a credential file, or an added line that looks like a key), artifact (build output), binary (a
compiled program or another binary file), large, debug (print statements left in), commented (commented-out code).
A finding is a warning unless its kind is listed in hygiene.blockOn. A secret's value is never put into a finding.

The only fixes are housekeeping around the task, never the task itself: lines for .gitignore and taking files out
of the index (`git rm --cached`: the file stays on disk). clang-format, the third housekeeping fix, belongs to its
check in checks.py.
"""
import fnmatch, os, re

from . import gitx

COMMENTED = re.compile(r'^\s*//\s*(.*[;{}]\s*$|(if|for|while|switch|return|else|#\s*include|#\s*define)\b)')
TITLE = {'secret': 'Looks like a secret', 'artifact': 'Build output', 'binary': 'Binary file', 'large': 'Large file',
         'debug': 'Debug prints left in', 'commented': 'Commented-out code'}


def match(name, globs):
    return any(fnmatch.fnmatchcase(name, g) for g in globs.split())


def artifact_entry(path, h):
    """The .gitignore line that covers `path` when it is build output, else None."""
    parts = path.split('/')
    for d in parts[:-1]:
        if match(d, h['artifactDirs']):
            return d + '/'
    base = parts[-1]
    return next((g for g in h['artifactFiles'].split() if fnmatch.fnmatchcase(base, g)), None)


def is_artifact_dir(path, h):
    return any(match(d, h['artifactDirs']) for d in path.split('/'))


def _runs(numbers):
    """[3, 4, 5, 9] -> [(3, 5), (9, 9)]"""
    out = []
    for n in numbers:
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def _lines(nums, limit=6):
    s = ', '.join(str(n) for n in nums[:limit])
    return ('line ' if len(nums) == 1 else 'lines ') + s + (f' and {len(nums) - limit} more' if len(nums) > limit else '')


def scan(changes, h, code_globs='*.cpp *.cc *.cxx *.c *.hpp *.hh *.hxx *.h'):
    """-> findings, most serious first. Each: dict(kind, level, title, paths, text, fix, hide).

    hide: the paths whose content must not leave the machine or be reviewed (a credential file, build output, a binary).

    fix is None or dict(ignore=[.gitignore lines], untrack=[tracked paths]): what `apply` would do after a yes.
    """
    block = set(h['blockOn'].split())
    secret_re = re.compile(h['secretPattern']) if h['secretPattern'] else None
    debug_re = re.compile(h['debugPattern']) if h['debugPattern'] else None
    found = []

    def add(kind, paths, text, ignore=(), untrack=(), whole=True):
        fix = dict(ignore=sorted(set(ignore)), untrack=sorted(set(untrack))) if ignore or untrack else None
        found.append(dict(kind=kind, level='block' if kind in block else 'warn', title=TITLE[kind], paths=list(paths), text=text, fix=fix,
                          hide=list(paths) if whole and kind in ('secret', 'artifact', 'binary', 'large') else []))

    art, art_ignore, art_untrack = [], [], []
    for c in changes:
        if c['status'] == 'D':
            continue
        path, base = c['path'], os.path.basename(c['path'])
        tracked = [path] if c['tracked'] else []
        if c['is_dir']:                                  # an untracked folder of build output, kept as one entry
            art.append(path + '/')
            art_ignore.append(next(d for d in path.split('/') if match(d, h['artifactDirs'])) + '/')
            continue
        if match(base, h['secretFiles']) and not match(base, h['secretFilesOk']):
            add('secret', [path], f'{path}: a file that usually holds credentials', ignore=[base], untrack=tracked)
            continue
        entry = artifact_entry(path, h)
        if entry:
            art.append(path)
            art_ignore.append(entry)
            art_untrack += tracked
            continue
        hits = [n for n, text in c['added'] if secret_re and secret_re.search(text)]
        if hits:
            add('secret', [path], f'{path}: {_lines(hits)} look{"s" if len(hits) == 1 else ""} like a key, token or password (value not shown)', whole=False)
        size_kb = (c['size'] or 0) / 1024
        if c['binary'] and not match(base, h['binaryOk']):
            what = {'executable': 'a compiled program', 'library': 'a compiled library'}.get(c['magic'], 'a binary file')
            add('binary', [path], f'{path}: {what}, {size_kb:,.0f} KB', ignore=['/' + path], untrack=tracked)
        elif size_kb > h['maxFileKb']:
            add('large', [path], f'{path}: {size_kb:,.0f} KB, over the limit of {h["maxFileKb"]:,} KB', ignore=['/' + path], untrack=tracked)
        if c['binary'] or not match(base, code_globs):
            continue
        prints = [n for n, text in c['added'] if debug_re and debug_re.search(text) and not text.lstrip().startswith('//')]
        if len(prints) > h['debugMaxPerFile']:
            add('debug', [path], f'{path}: {len(prints)} print statements added ({_lines(prints)}); more than {h["debugMaxPerFile"]} in one file reads as debug output')
        runs = [(a, b) for a, b in _runs([n for n, text in c['added'] if COMMENTED.match(text)]) if b - a + 1 >= h['commentedCodeMinLines']]
        if runs or any(re.match(r'\s*#\s*if\s+0\b', text) for _, text in c['added']):
            where = ', '.join(f'lines {a}-{b}' for a, b in runs) or 'an #if 0 block'
            add('commented', [path], f'{path}: commented-out code ({where})')
    if art:
        shown = ', '.join(art[:5]) + (f' and {len(art) - 5} more' if len(art) > 5 else '')
        state = 'tracked by git' if art_untrack else 'not ignored'
        add('artifact', art, f'{shown}: build output, {state}', ignore=art_ignore, untrack=art_untrack)
    order = {'block': 0, 'warn': 1}
    return sorted(found, key=lambda f: (order[f['level']], list(TITLE).index(f['kind'])))


def describe_fix(fix):
    """What a fix would do, as the question put to the person."""
    parts = []
    if fix['ignore']:
        parts.append('add ' + ', '.join(fix['ignore']) + ' to .gitignore')
    if fix['untrack']:
        n = len(fix['untrack'])
        parts.append(f'take {n} file{"" if n == 1 else "s"} out of git\'s index (they stay on disk)')
    return ' and '.join(parts)


def apply(repo, fix):
    """Make one fix. -> what was done, as lines of text. Only ever called after a yes."""
    done = []
    if fix.get('ignore'):
        path = os.path.join(repo, '.gitignore')
        old = ''
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                old = f.read()
        have = {l.strip() for l in old.splitlines()}
        new = [e for e in fix['ignore'] if e not in have and e.rstrip('/') not in have]
        if new:
            with open(path, 'a', encoding='utf-8') as f:
                f.write(('' if not old or old.endswith('\n') else '\n') + '\n'.join(new) + '\n')
            done.append('.gitignore: added ' + ', '.join(new))
    if fix.get('untrack'):
        gitx.git(repo, 'rm', '-r', '--cached', '--quiet', '--ignore-unmatch', '--', *fix['untrack'])
        n = len(fix['untrack'])
        done.append(f'{n} file{"" if n == 1 else "s"} taken out of the index and still on disk. This is staged: commit it before you push.')
    return done
