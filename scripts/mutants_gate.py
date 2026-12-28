import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import tomllib

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / '.cargo/mutants-gate.toml'
WORK = ROOT / '.work/mutants-gate'
ACTIONS_LOCK = '.github/workflows/actions.lock'
GATE = {'Makefile', '.github/workflows/ci.yml', '.github/forge.env', '.cargo/mutants.toml',
        '.cargo/mutants-gate.toml', 'scripts/mutants_gate.py', 'scripts/test_mutants_gate.py'}


class GateError(Exception):
    pass


def untested(pending):
    shown = ', '.join(pending[:10])
    more = f' and {len(pending) - 10} more' if len(pending) > 10 else ''
    return f'budget exhausted; {len(pending)} untested: {shown}{more}'


def classify(path, status, config):
    if path in GATE:
        return 'gate'
    if path == ACTIONS_LOCK:
        return 'irrelevant'
    if any(fnmatch.fnmatchcase(path, pattern) for pattern in config['irrelevant']):
        return 'irrelevant'
    if path.startswith('src/') and path.endswith('.rs'):
        return 'deleted production' if status == 'D' else 'production'
    if path.endswith('.rs') and not path.startswith('src/'):
        return 'tests'
    if path.startswith(('tests/', 'fixtures/')):
        return 'fixtures'
    if path in {'Cargo.toml', 'Cargo.lock', 'rust-toolchain', 'rust-toolchain.toml', 'build.rs'} or path.startswith('.cargo/') or Path(path).name in {'Cargo.toml', 'Cargo.lock', 'build.rs'}:
        return 'build configuration'
    return 'unclassified'


def load_config(text):
    try:
        config = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise GateError(f'invalid gate config: {error}') from error
    scope = config.get('scope')
    if (not isinstance(scope, list) or not scope
            or any(not isinstance(p, str) or not p.endswith('.rs') or any(c in p for c in '*?[') for p in scope)):
        raise GateError('gate config must declare scope as an explicit list of .rs files, not a directory or glob')
    critical = config.get('critical')
    if not isinstance(critical, str) or not critical.strip():
        raise GateError('gate config must declare critical, a regex naming the important functions; '
                        'the gate never mutates a whole tree by default')
    if not isinstance(config.get('irrelevant'), list):
        raise GateError('gate config must declare irrelevant as a list of patterns')
    return config


def is_relevant(classes):
    return any(kind not in {'irrelevant', 'deleted production'} for kind in classes.values())


def scope_for(classes, config):
    triggers = {'tests', 'fixtures', 'build configuration', 'gate', 'unclassified'}
    return set(config['scope']) if any(kind in triggers for kind in classes.values()) else set()


def select(classes, config, test_hunks=False):
    """Return (critical scope files, changed production files).

    A change that can weaken a protecting test (tests, fixtures, build
    configuration, the gate, or edited test code inside a production file)
    selects the declared critical scope. Every changed production file is
    selected by its changed lines, whether or not the scope is also selected.
    """
    critical = scope_for(classes, config)
    if test_hunks:
        critical |= set(config['scope'])
    return critical, sorted(p for p, kind in classes.items() if kind == 'production')


def scope_args(files, config):
    args = sum((['-f', p] for p in sorted(files)), [])
    return args + ['--re', config['critical']]


def exact_name_regex(name):
    return '^' + re.sub(r'([\\.^$|?*+()\[\]{}])', r'\\\1', name) + '$'


def line_diff(name, root):
    # cargo-mutants 27.1.0 lists struct-field deletions regardless of --re
    # and --exclude-re, so a replay selects its mutant by line as well as name.
    try:
        path, line = name.split(':')[:2]
        text = (root / path).read_text().splitlines()[int(line) - 1]
    except (ValueError, IndexError) as error:
        raise GateError(f'cannot locate the line of mutant {name}') from error
    return f'--- a/{path}\n+++ b/{path}\n@@ -{line},1 +{line},1 @@\n-{text}\n+{text}\n'


def resolve_replay(name, selected, replay):
    """Outcome of a timeout replay; `replay` is None when it was not run.

    Only a replay that selected exactly this mutant and timed out again
    confirms a hang. Any other replay leaves the timeout unresolved.
    """
    if selected != [name] or replay is None:
        return 'timeout'
    return 'confirmed hang' if replay == 'timeout' else replay


def parse_changes(data):
    fields = data.split('\0')
    changes = {}
    i = 0
    while i < len(fields) and fields[i]:
        status = fields[i]
        i += 1
        if status[0] in 'RC':
            old, new = fields[i:i + 2]
            i += 2
            changes[old] = 'D' if status[0] == 'R' else 'M'
            changes[new] = 'A'
        else:
            changes[fields[i]] = status[0]
            i += 1
    return changes


def read_results(path, selected):
    try:
        data = json.loads(path.read_text())
        outcomes = data['outcomes']
        if not isinstance(outcomes, list):
            raise ValueError('outcomes is not a list')
        results = {}
        summaries = {'CaughtMutant': 'caught', 'MissedMutant': 'missed', 'Timeout': 'timeout', 'Unviable': 'unviable'}
        for outcome in outcomes:
            scenario = outcome['scenario']
            if scenario == 'Baseline':
                if outcome['summary'] != 'Success':
                    raise ValueError('baseline failed')
                continue
            name = scenario['Mutant']['name']
            summary = summaries[outcome['summary']]
            if name in results:
                raise ValueError('duplicate mutant')
            results[name] = summary
        if set(results) != set(selected) or data['total_mutants'] != len(selected):
            raise ValueError('tested count or identities differ from selection')
        for kind in summaries.values():
            if data[kind] != list(results.values()).count(kind):
                raise ValueError('summary count mismatch')
        return results
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        raise GateError(f'incomplete result: {path}: {error}') from error


def verdict(results):
    if 'missed' in results.values():
        raise GateError('missed mutants: ' + ', '.join(n for n, v in results.items() if v == 'missed'))
    if 'timeout' in results.values():
        raise GateError('unresolved timeout: ' + ', '.join(n for n, v in results.items() if v == 'timeout'))


def parse_listing(text):
    if not text.strip():
        return []
    try:
        names = [entry['name'] for entry in json.loads(text)]
    except (ValueError, KeyError, TypeError) as error:
        raise GateError(f'selection error: {error}') from error
    if len(set(names)) != len(names):
        raise GateError('selection error: duplicate mutant names')
    return names


def selected_or_fail(relevant, names):
    if relevant and not names:
        raise GateError('unexpected empty selection')


def main():
    started = time.monotonic()
    config = load_config(CONFIG.read_text())
    deadline = started + config['budget_seconds']
    WORK.mkdir(parents=True, exist_ok=True)
    base = sys.argv[1]
    common = ['cargo', 'mutants', '--gitignore', 'true']
    phases = []
    counts = {'caught': 0, 'missed': 0, 'unviable': 0, 'timeout': 0, 'confirmed hang': 0}
    hangs = []
    base_sha = head = version = host = 'unavailable'
    excluded = 'unavailable'
    dirty = ''
    pending = []

    def run(args, *, allowed=(0,), capture=True):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise GateError(untested(pending))
        process = subprocess.Popen(args, cwd=ROOT, text=True, stdout=subprocess.PIPE if capture else None,
                                   stderr=subprocess.PIPE if capture else None, start_new_session=True)
        try:
            stdout, stderr = process.communicate(timeout=remaining)
        except subprocess.TimeoutExpired as error:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise GateError(untested(pending)) from error
        if process.returncode not in allowed:
            raise GateError(f'command failed ({process.returncode}): {args}: {stderr or ""}')
        return stdout if capture else ''

    def listing(args):
        return parse_listing(run(common + ['--list', '--json'] + args))

    try:
        base_sha = run(['git', 'merge-base', base, 'HEAD']).strip()
        head = run(['git', 'rev-parse', 'HEAD']).strip()
        dirty = ' dirty' if run(['git', 'status', '--porcelain', '--untracked-files=normal']).strip() else ''
        host = next(line for line in run(['rustc', '-vV']).splitlines() if line.startswith('host:'))
        changes = parse_changes(run(['git', 'diff', '--merge-base', base, '--name-status', '-M', '-z']))
        for path in run(['git', 'ls-files', '--others', '--exclude-standard', '-z']).split('\0'):
            if path:
                changes[path] = 'A'
        classes = {path: classify(path, status, config) for path, status in changes.items()}
        for path, kind in sorted(classes.items()):
            print(f'{kind}: {path}', flush=True)
        if not is_relevant(classes):
            print('irrelevant change: no mutants selected', flush=True)
            return
        production = select(classes, config)[1]
        diffs = {}
        test_hunks = False
        for path in production:
            diff = run(['git', 'diff', '--merge-base', base, '--no-ext-diff', '--', path])
            if not diff and changes[path] == 'A':
                diff = run(['git', 'diff', '--no-index', '--', '/dev/null', path], allowed=(0, 1))
            diffs[path] = diff
            old = run(['git', 'show', f'{base_sha}:{path}'], allowed=(0, 128))
            current = (ROOT / path).read_text()
            old_line = next((i for i, x in enumerate(old.splitlines(), 1) if x.strip() == '#[cfg(test)]'), 10**9)
            new_line = next((i for i, x in enumerate(current.splitlines(), 1) if x.strip() == '#[cfg(test)]'), 10**9)
            for match in re.finditer(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', diff, re.M):
                old_end = int(match[1]) + int(match[2] or 1) - 1
                new_end = int(match[3]) + int(match[4] or 1) - 1
                if old_end >= old_line or new_end >= new_line:
                    test_hunks = True
        critical, production = select(classes, config, test_hunks)
        in_diff = []
        for path in production:
            file_diff = WORK / 'file.diff'
            file_diff.write_text(diffs[path])
            if listing(['--in-diff', str(file_diff)]):
                in_diff.append(path)
            else:
                print(f'no mutable changed lines: {path}', flush=True)
        if critical:
            args = scope_args(critical, config)
            names = listing(args)
            selected_or_fail(True, names)
            phases.append(('critical ' + ', '.join(sorted(critical)), args, names))
        if in_diff:
            path = WORK / 'pr.diff'
            path.write_text(''.join(diffs[p] for p in in_diff))
            args = ['--in-diff', str(path)]
            phases.append(('diff ' + ', '.join(in_diff), args, listing(args)))
        if not phases:
            print('no mutable changed lines: no mutants selected', flush=True)
            return
        version = run(common + ['--version']).strip()
        configured = set(listing([]))
        unconfigured = set(listing(['--no-config']))
        excluded = str(len(unconfigured - configured))
        for index, (label, args, names) in enumerate(phases):
            pending[:] = [n for _, _, ns in phases[index:] for n in ns]
            print(f'phase: {label}; selected {len(names)}', flush=True)
            out = WORK / f'phase-{index}'
            run(common + ['--baseline', 'run', '--timeout', str(config['timeout_seconds']),
                '--build-timeout', str(config['build_timeout_seconds']), '--jobs', str(config['jobs']),
                '--output', str(out)] + args, allowed=(0, 2, 3), capture=False)
            results = read_results(out / 'mutants.out/outcomes.json', names)
            for name, result in results.items():
                counts[result] += 1
                if result != 'timeout':
                    pending.remove(name)
            for number, name in enumerate(n for n, v in results.items() if v == 'timeout'):
                diff = WORK / f'retry-{index}-{number}.diff'
                try:
                    diff.write_text(line_diff(name, ROOT))
                except (GateError, OSError):
                    replayed, rerun = [], None
                else:
                    retry_args = ['--in-diff', str(diff), '--re', exact_name_regex(name)]
                    replayed, rerun = listing(retry_args), None
                    if replayed == [name]:
                        out = WORK / f'retry-{index}-{number}'
                        run(common + ['--baseline', 'skip', '--timeout', str(config['timeout_seconds'] * 3),
                            '--build-timeout', str(config['build_timeout_seconds']), '--jobs', '1',
                            '--output', str(out)] + retry_args, allowed=(0, 2, 3), capture=False)
                        rerun = read_results(out / 'mutants.out/outcomes.json', [name])[name]
                final = resolve_replay(name, replayed, rerun)
                if final == 'timeout':
                    print(f'unresolved timeout: {name} (replay did not select exactly this mutant)', flush=True)
                    continue
                counts['timeout'] -= 1
                results[name] = final
                if final == 'confirmed hang':
                    hangs.append(name)
                counts[final] += 1
                pending.remove(name)
            verdict(results)
    finally:
        print('\nEvidence:', flush=True)
        print(f'base: {base_sha}; head: {head}{dirty}; {version}', flush=True)
        print(f'config sha256: {hashlib.sha256(CONFIG.read_bytes()).hexdigest()}; excluded mutants: {excluded}', flush=True)
        print(f'{host}; features: default', flush=True)
        for label, _, names in phases:
            print(f'phase: {label}; selected: {len(names)}', flush=True)
        print('counts: ' + ', '.join(f'{k}={v}' for k, v in counts.items()), flush=True)
        print('confirmed hangs: ' + (', '.join(hangs) if hangs else 'none'), flush=True)
        print(f'wall time: {time.monotonic() - started:.1f}s', flush=True)


if __name__ == '__main__':
    try:
        main()
    except (GateError, OSError, ValueError, StopIteration) as error:
        print(f'gate failure: {error}', file=sys.stderr)
        sys.exit(1)
