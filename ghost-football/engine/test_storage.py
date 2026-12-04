import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from storage import (Conflict, LocalStore, MergeConflict, StorageError, checkpoint_path,
                     publish_tickets, save_checkpoint)


DAY = '2026-12-04'
NOW = DAY + 'T10:00:00+01:00'
URL = 'https://example.test/storage-integration'


def checkpoint():
    return {'date': DAY, 'timezone': 'Europe/Berlin', 'mode': 'test',
            'coverage': [], 'fixtures': [], 'publication': {}}


def researched_fixture(index, tip):
    # Entirely synthetic data for an isolated persistence integration test.
    teams = {'home': f'Test Home {index}', 'away': f'Test Away {index}',
             'league': 'Test league', 'kickoff': DAY + 'T20:00:00+01:00'}
    markets = {market: {'probability': p, 'modelProbability': p, 'modelSource': URL,
                        'modelProvider': 'synthetic test', 'modelCheckedAt': NOW, 'selected': market == tip,
                        'for': ['Test evidence'], 'against': ['Test uncertainty'],
                        'uncertainty': 'medium', 'rationale': 'Isolated persistence test'}
               for market, p in [('1', .58), ('X', .25), ('2', .17), ('3+', .65), ('GG', .61)]}
    matches = [{'date': f'2026-11-{27-n}', 'opponent': f'Test {n}', 'venue': 'home',
                'gf': 2, 'ga': 1, 'source': URL} for n in range(5)]
    absence = {'summary': 'Isolated test evidence', 'players': [], 'source': URL, 'checkedAt': NOW}
    venue = {'sample': 5, 'gf': 10, 'ga': 5, 'source': URL}
    return {**teams, 'id': f'synthetic-{index}', 'status': 'complete', 'matchStatus': 'scheduled',
            'analysis': {'comment': 'Synthetic analysis', 'markets': markets,
                         'lastFive': {'home': matches, 'away': matches},
                         'absences': {'home': absence, 'away': absence}, 'venue': {'home': venue, 'away': venue}},
            'odds': {tip: {'value': 1.5, 'type': 'bookmaker', 'provider': 'Test provider',
                           'source': URL, 'checkedAt': NOW}},
            'publicationReview': {**teams, 'source': URL, 'checkedAt': NOW, 'status': 'scheduled',
                                  'absencesSources': [URL], 'lineupsSources': [URL]}}


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = LocalStore(self.root)
        self.cp = checkpoint()
        self.path = checkpoint_path(DAY)

    def test_disjoint_stale_workers_merge_both_evidence_records(self):
        self.cp['fixtures'] = [{'id': 'a', 'status': 'pending'}, {'id': 'b', 'status': 'pending'}]
        base = save_checkpoint(self.store, self.cp).value
        a, b = copy.deepcopy(base), copy.deepcopy(base)
        a['fixtures'][0]['status'] = 'complete'
        b['fixtures'][1]['status'] = 'partial'
        a.update(runs=[{'startedAt': NOW}], lastProgressAt=NOW)
        later = DAY + 'T10:01:00+01:00'
        b.update(runs=[{'startedAt': later}], lastProgressAt=later)
        save_checkpoint(self.store, a, base=base)
        merged = save_checkpoint(self.store, b, base=base)
        self.assertEqual([r['status'] for r in merged.value['fixtures']], ['complete', 'partial'])
        self.assertEqual(self.store.read(self.path).sha, merged.sha)
        self.assertEqual([r['startedAt'] for r in merged.value['runs']], [NOW, later])
        self.assertEqual(merged.value['lastProgressAt'], later)

    def test_same_match_conflict_preserves_current_work(self):
        self.cp['fixtures'] = [{'id': 'a', 'status': 'pending'}]
        base = save_checkpoint(self.store, self.cp).value
        a, b = copy.deepcopy(base), copy.deepcopy(base)
        a['fixtures'][0].update(status='complete', analysis='new evidence')
        b['fixtures'][0].update(status='partial', analysis='different evidence')
        ack = save_checkpoint(self.store, a, base=base)
        with self.assertRaises(MergeConflict):
            save_checkpoint(self.store, b, base=base)
        self.assertEqual(self.store.read(self.path).sha, ack.sha)

    def test_compare_and_swap_after_timeout_recovers_committed_checkpoint(self):
        original = self.store.put
        def ambiguous(*args):
            original(*args)
            raise Conflict('simulated lost service acknowledgement')
        with patch.object(self.store, 'put', side_effect=ambiguous) as put:
            ack = save_checkpoint(self.store, self.cp)
        self.assertEqual(put.call_count, 1)
        with self.assertRaises(Conflict):
            original(self.path, self.cp, 'stale-sha', 'test')
        self.assertEqual(self.store.read(self.path).sha, ack.sha)

    def test_no_overwrite_after_parse_failure_and_no_production_switch(self):
        dest = self.root / self.path
        dest.parent.mkdir(parents=True)
        dest.write_text('{')
        with self.assertRaises(ValueError):
            save_checkpoint(self.store, self.cp)
        self.assertEqual(dest.read_text(), '{')
        with self.assertRaises(StorageError):
            save_checkpoint(self.store, self.cp, test=False)
        with self.assertRaises(StorageError):
            self.store.put('data.json', {}, None, 'unsafe')
        with self.assertRaises(StorageError):
            self.store.put('../data.json', {}, None, 'unsafe')

    def test_two_ticket_core_validation_receipts_and_interrupted_retry(self):
        ledger = self.root / 'data.json'
        ledger.write_text(json.dumps({'initialBank': 10000, 'tickets': []}))
        seed = ledger.read_bytes()
        self.cp['fixtures'] = [researched_fixture(n, tip) for n, tip in enumerate(['1', '1', '3+', '3+'])]
        self.cp['coverage'] = [{'league': 'Test league' if n == 0 else f'Test {n}',
                                'status': 'covered' if n == 0 else 'no_matches',
                                'matchCount': 4 if n == 0 else 0} for n in range(12)]
        cp = save_checkpoint(self.store, self.cp).value
        original = self.store.put
        def crash_after_ledger(path, *args):
            if path == self.path:
                raise OSError('simulated checkpoint interruption after ledger write')
            return original(path, *args)
        with patch.object(self.store, 'put', side_effect=crash_after_ledger):
            with self.assertRaisesRegex(OSError, 'simulated checkpoint interruption'):
                publish_tickets(self.store, cp, now=NOW)
        result = publish_tickets(self.store, cp, now=NOW)
        self.assertEqual(result['status'], 'already_present')
        self.assertEqual(sorted(t['stake'] for t in result['tickets']), [350, 650])
        self.assertEqual(result['bank']['reserved'], 1000)
        self.assertEqual(result['bank']['available'], 9000)
        actual = self.store.read(self.path)
        self.assertEqual(actual.value['publication']['status'], 'published')
        self.assertEqual(len(actual.value['publication']['receipts']), 2)
        repeat = publish_tickets(self.store, actual.value, now=NOW)
        self.assertEqual(repeat['checkpointBlobSha'], actual.sha)
        self.assertEqual(self.store.read(result['path']).sha, result['blobSha'])
        self.assertEqual(ledger.read_bytes(), seed)


if __name__ == '__main__':
    unittest.main()
