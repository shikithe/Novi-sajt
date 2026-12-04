"""Per-match checkpoints and idempotent publication to the existing Ghost ledger."""
import base64
import binascii
import copy
from dataclasses import dataclass
from datetime import date, datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib import error, request


class StorageError(RuntimeError):
    pass


class Conflict(StorageError):
    """The blob changed between GET and PUT; retry against the new head."""


class MergeConflict(StorageError):
    """Concurrent edits touched the same evidence; refresh that match before retrying."""


@dataclass
class Snapshot:
    value: dict
    sha: str
    commit: str | None = None


def _encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()


def _invalid_number(value):
    raise ValueError('Invalid JSON number: ' + value)


def _decode(raw):
    value = json.loads(raw, parse_constant=_invalid_number)
    if not isinstance(value, dict):
        raise StorageError('Expected a JSON object')
    return value


def _blob_sha(raw):
    return hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()


def checkpoint_path(day, test=True):
    if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
        raise StorageError('Invalid checkpoint date')
    return ('analysis-tests/v4/' if test else 'analysis/') + day + '.json'


def _check_path(path):
    if path == 'data.json' or re.fullmatch(r'(?:analysis/\d{4}-\d{2}-\d{2}|analysis-tests/v4/\d{4}-\d{2}-\d{2}(?:-data)?)\.json', path):
        return
    raise StorageError('Path outside the supported Ghost data files')


class LocalStore:
    """Atomic POSIX file replacement with compare-and-swap shared by local writers."""
    def __init__(self, root, *, allow_production=False):
        self.root = Path(root)
        self.allow_production = allow_production

    def read(self, path):
        _check_path(path)
        try:
            raw = (self.root / path).read_bytes()
        except FileNotFoundError:
            return None
        return Snapshot(_decode(raw), _blob_sha(raw))

    def put(self, path, value, sha, message):
        _check_path(path)
        if not path.startswith('analysis-tests/') and not self.allow_production:
            raise StorageError('Production writes are disabled')
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Lock the directory inode, which stays in place across atomic file replacements.
        directory = os.open(dest.parent, os.O_RDONLY)
        temp_name = None
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            latest = self.read(path)
            if (latest.sha if latest else None) != sha:
                raise Conflict(path)
            raw = _encode(value)
            with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as handle:
                temp_name = handle.name
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, dest)
            os.fsync(directory)
            return Snapshot(copy.deepcopy(value), _blob_sha(raw))
        finally:
            if temp_name:
                Path(temp_name).unlink(missing_ok=True)
            os.close(directory)


class GitHubStore:
    """GitHub Contents API on the single approved master/ghost-football destination."""
    api = 'https://api.github.com/repos/shikithe/Novi-sajt'
    branch = 'master'

    def __init__(self, token=None, *, allow_production=False, timeout=15):
        self.token = token
        self.timeout = timeout
        self.allow_production = allow_production

    def _request(self, endpoint, payload=None):
        headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'Ghost-Football-Engine'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        req = request.Request(self.api + endpoint, headers=headers,
                              data=_encode(payload) if payload is not None else None,
                              method='PUT' if payload is not None else 'GET')
        if payload is not None:
            req.add_header('Content-Type', 'application/json')
        with request.urlopen(req, timeout=self.timeout) as response:
            return json.load(response)

    def read(self, path):
        _check_path(path)
        filename = 'ghost-football/' + path
        try:
            entry = self._request('/contents/' + filename + '?ref=' + self.branch)
        except error.HTTPError as exc:
            if exc.code != 404:
                raise
            # A hidden repository or invalid branch can also return 404 on Contents.
            tree = self._request('/git/trees/' + self.branch + '?recursive=1')
            if tree.get('truncated') or not isinstance(tree.get('tree'), list):
                raise StorageError('Cannot prove file absence from the branch tree') from exc
            paths = {row['path'] for row in tree['tree']}
            if filename in paths or 'ghost-football/data.json' not in paths:
                raise StorageError('Cannot verify repository path') from exc
            return None
        if entry.get('encoding') != 'base64' or entry.get('type') != 'file':
            raise StorageError('GitHub did not return full file contents')
        try:
            raw = base64.b64decode(''.join(entry['content'].split()), validate=True)
        except (ValueError, KeyError, binascii.Error) as exc:
            raise StorageError('Invalid GitHub blob encoding') from exc
        if _blob_sha(raw) != entry['sha']:
            raise StorageError('GitHub blob hash mismatch')
        return Snapshot(_decode(raw), entry['sha'])

    def put(self, path, value, sha, message):
        _check_path(path)
        if not self.token:
            raise StorageError('GitHub Contents writes require an authorized token')
        if not path.startswith('analysis-tests/') and not self.allow_production:
            raise StorageError('Production writes are disabled')
        raw = _encode(value)
        body = {'branch': self.branch, 'message': message,
                'content': base64.b64encode(raw).decode()}
        if sha is not None:
            body['sha'] = sha
        try:
            ack = self._request('/contents/ghost-football/' + path, body)
        except error.HTTPError as exc:
            if exc.code in (409, 422):
                # If GitHub's 422 concerned the content, permissions, or a ruleset
                # rather than a racing creator, surface it as the original error.
                current = self.read(path)
                if (current.sha if current else None) != sha:
                    raise Conflict(path) from exc
            if exc.code < 500:
                raise
            raise Conflict('Uncertain write, re-read ' + path) from exc
        except (OSError, EOFError) as exc:
            raise Conflict('Uncertain write, re-read ' + path) from exc
        if ack.get('content', {}).get('sha') != _blob_sha(raw) or not ack.get('commit', {}).get('sha'):
            raise StorageError('GitHub did not acknowledge the expected blob and commit')
        return Snapshot(copy.deepcopy(value), ack['content']['sha'], ack['commit']['sha'])


_MISSING = object()


def _indexed(rows, key):
    out = {}
    if not isinstance(rows, list):
        raise StorageError('Expected an array of records')
    for row in rows:
        identity = row.get(key) if isinstance(row, dict) else None
        if not isinstance(identity, str) or not identity or identity in out:
            raise StorageError('Missing or duplicate checkpoint key ' + key)
        out[identity] = row
    return out


def _overlay(base, remote, desired, path):
    """Apply one three-way change without deleting unknown or independently added keys."""
    if desired == base or remote == desired:
        return remote
    if remote == base:
        return desired
    if all(isinstance(v, dict) or v is _MISSING for v in (base, remote, desired)) and isinstance(desired, dict) and isinstance(remote, dict):
        merged = dict(remote)
        for key, value in desired.items():
            previous = base.get(key, _MISSING) if isinstance(base, dict) else _MISSING
            merged[key] = _overlay(previous, remote.get(key, _MISSING), value, path + '/' + key)
        return merged
    raise MergeConflict('Concurrent change at ' + path)


def merge_checkpoint(base, remote, desired):
    """Merge by fixture ID / league. An overlapping edit needs fresh evidence."""
    base = base or {}
    remote = remote or {}
    for value in (base, remote):
        if value and any(value.get(k) != desired.get(k) for k in ('date', 'timezone', 'mode')):
            raise StorageError('Checkpoint identity mismatch')
    merged = dict(remote)
    for field in ('fixtures', 'coverage'):
        key = 'id' if field == 'fixtures' else 'league'
        original = _indexed(base.get(field, []), key)
        current = _indexed(remote.get(field, []), key)
        for identity, row in _indexed(desired.get(field, []), key).items():
            old = original.get(identity, _MISSING)
            actual = current.get(identity, _MISSING)
            # Treat a match's status, evidence, and analysis as one unit. Never
            # combine one worker's conclusion with another worker's conflicting data.
            if row == old and actual is _MISSING:
                continue
            if row == old or row == actual:
                continue
            if actual != old:
                raise MergeConflict('Concurrent edit to ' + field + '/' + identity)
            current[identity] = row
        merged[field] = list(current.values())
    for key, value in desired.items():
        if key in ('fixtures', 'coverage', 'updatedAt'):
            continue
        if key == 'runs':
            runs = _indexed(remote.get(key, []), 'startedAt')
            prior = _indexed(base.get(key, []), 'startedAt')
            for stamp, entry in _indexed(value, 'startedAt').items():
                runs[stamp] = _overlay(prior.get(stamp, _MISSING), runs.get(stamp, _MISSING),
                                       entry, 'runs/' + stamp)
            merged[key] = list(runs.values())
            continue
        if key == 'errors' and isinstance(value, list):
            entries = list(remote.get(key, []))
            for item in value:
                if item not in entries:
                    entries.append(item)
            merged[key] = entries
            continue
        if key == 'lastProgressAt' and value and remote.get(key):
            merged[key] = max([value, remote[key]], key=lambda v: datetime.fromisoformat(v.replace('Z', '+00:00')))
            continue
        merged[key] = _overlay(base.get(key, _MISSING), remote.get(key, _MISSING), value, key)
    if merged != remote:
        merged['updatedAt'] = datetime.now(timezone.utc).isoformat()
    return merged


def save_checkpoint(store, checkpoint, *, base=None, test=True):
    path = checkpoint_path(checkpoint['date'], test)
    _check_mode(checkpoint, test)
    for _ in range(4):
        latest = store.read(path)
        merged = merge_checkpoint(base, latest.value if latest else None, checkpoint)
        if latest and merged == latest.value:
            return latest
        try:
            return store.put(path, merged, latest.sha if latest else None, 'Ghost: checkpoint ' + checkpoint['date'])
        except Conflict:
            continue
    raise Conflict('Checkpoint changed repeatedly; resume from latest ' + path)


def _check_mode(checkpoint, test):
    allowed = ('test', 'dry-run') if test else ('production',)
    if checkpoint.get('mode') not in allowed or checkpoint.get('timezone') != 'Europe/Berlin':
        raise StorageError('Checkpoint mode/timezone does not match destination')


def _node(command, payload):
    script = Path(__file__).resolve().parent
    result = subprocess.run(['node', *command], input=json.dumps(payload, allow_nan=False), text=True,
                            capture_output=True, timeout=45, cwd=script, check=False)
    if result.returncode:
        raise StorageError(result.stderr.strip()[:500] or 'Node validation failed')
    return json.loads(result.stdout)


def _build(data, checkpoint, now, names):
    return _node(['tickets.cjs'], {'data': data, 'checkpoint': checkpoint, 'phase': 'publish' if checkpoint['mode'] == 'production' else 'dry-run', 'now': now, 'names': names})


def _totals(data, day, tickets=None, now=None):
    # The file being verified may include a subsequent live update after our PUT.
    # Always calculate readback totals using its actual tickets.
    return _node(['-e', """
const core = require('../core.js');
const p = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
if (p.tickets) core.validatePublication(p.data,p.tickets,p.day,Date.parse(p.now));
console.log(JSON.stringify(core.totals(p.data,p.day)));
"""], {'data': data, 'day': day, 'tickets': tickets, 'now': now})


def _ticket_proof(ticket):
    return {**{k: ticket[k] for k in ('id', 'date', 'name', 'stake', 'bankBasis')},
            'legs': [{k: leg[k] for k in ('home', 'away', 'league', 'kickoff', 'tip', 'odds', 'oddsSource')}
                     for leg in ticket['legs']]}


def _verify(store, path, day, ids, expected, commit):
    snapshot = store.read(path)
    if snapshot is None:
        raise StorageError('Ledger missing on readback')
    rows = {t['id']: _ticket_proof(t) for t in snapshot.value['tickets'] if t['id'] in ids}
    if set(rows) != set(ids) or any(rows.get(key) != row for key, row in expected.items()):
        raise StorageError('Readback does not match submitted ticket identities, odds, stakes or bank basis')
    return {'path': path, 'commit': commit, 'blobSha': snapshot.sha, 'tickets': list(rows.values()),
            'bank': _totals(snapshot.value, day)}


def _record(store, checkpoint, test, result):
    """The ledger is authoritative. A retry repairs a missing receipt after a crash."""
    path = checkpoint_path(checkpoint['date'], test)
    for _ in range(4):
        current = store.read(path)
        base = current.value if current else None
        cp = copy.deepcopy(base if base is not None else checkpoint)
        publication = cp.setdefault('publication', {})
        receipts = publication.setdefault('receipts', {})
        for ticket in result['tickets']:
            key = ticket['id']
            if key in receipts:
                if receipts[key].get('ticket') != ticket:
                    raise StorageError('Conflicting prior publication receipt ' + key)
                continue
            receipts[key] = {'ticket': ticket, 'ledgerPath': result['path'],
                             'verifiedAt': datetime.now(timezone.utc).isoformat(),
                             'commit': result['commit'], 'ledgerBlobSha': result['blobSha'],
                             'readbackTotals': result['bank']}
        publication['status'] = 'published' if len(receipts) == 2 else 'partial'
        try:
            ack = save_checkpoint(store, cp, base=base, test=test)
        except (Conflict, MergeConflict):
            continue
        return {**result, 'checkpointBlobSha': ack.sha}
    raise Conflict('Verified ledger, receipt update still pending; resume publication')


def publish_tickets(store, checkpoint, *, names=None, now=None, production_enabled=False, test=True):
    """Build against a fresh ledger on every CAS attempt. Default destination is isolated."""
    day = checkpoint['date']
    _check_mode(checkpoint, test)
    # A caller may replay any dated slate in test mode. A production caller must
    # always use wall time, even if a stale clock was accidentally supplied.
    if not test and (not production_enabled or not store.allow_production or now is not None):
        raise StorageError('Production publication requires explicit activation and the actual clock')
    candidates = ['Fixevi', 'Golovi'] if names is None else list(dict.fromkeys(names))
    if not candidates or any(n not in ('Fixevi', 'Golovi') for n in candidates):
        raise StorageError('Unexpected ticket name')
    path = checkpoint_path(day, True)[:-5] + '-data.json' if test else 'data.json'
    ids = {day + '-' + n.lower() for n in candidates}
    expected = {}
    for _ in range(4):
        latest = store.read(path)
        seed = latest or (store.read('data.json') if test else None)
        if seed is None:
            raise StorageError('Cannot verify existing bank and ticket history')
        data = seed.value
        stamp = now or datetime.now(timezone.utc).isoformat()
        before = _totals(data, day)
        existing = {t['id'] for t in data['tickets']}
        missing = [n for n in candidates if day + '-' + n.lower() not in existing]
        if not missing:
            if latest is None:  # Both IDs were already present in the production seed.
                return {'status': 'already_in_seed', 'tickets': [], 'bank': before, 'path': path}
            return _record(store, checkpoint, test, {'status': 'already_present', **_verify(store, path, day, ids, expected, None)})
        result = _build(data, checkpoint, stamp, missing)
        tickets = result['tickets']
        if not tickets:
            known = ids.intersection(existing)
            if latest and known:
                proof = _verify(store, path, day, known, expected, None)
                return _record(store, checkpoint, test, {'status': 'partial', **proof, 'issues': result.get('issues', [])})
            return {'status': 'no_candidates', 'tickets': [], 'bank': before, 'path': path, 'issues': result.get('issues', [])}
        if any(t['name'] not in missing for t in tickets):
            raise StorageError('Builder returned an unrequested ticket')
        _totals(data, day, tickets, stamp)
        next_data = {**data, 'updatedAt': stamp, 'tickets': [*data['tickets'], *tickets]}
        after = _totals(next_data, day)
        debit_cents = sum(round(t['stake'] * 100) for t in tickets)
        if round(after['reserved'] * 100) - round(before['reserved'] * 100) != debit_cents:
            raise StorageError('The proposed entries do not reserve exactly their stakes')
        new_ids = {t['id'] for t in tickets}
        expected = {t['id']: _ticket_proof(t) for t in tickets}
        try:
            ack = store.put(path, next_data, latest.sha if latest else None, 'Ghost: ' + ', '.join(sorted(new_ids)))
        except Conflict:
            continue
        proof = _verify(store, path, day, new_ids, expected, ack.commit)
        return _record(store, checkpoint, test, {'status': 'verified', 'before': before, 'expectedAfter': after, **proof})
    raise Conflict('Ledger changed repeatedly; resume with the latest balance')
