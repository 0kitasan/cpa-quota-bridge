import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import refresh as r

CFG = json.loads((Path(__file__).parent / 'examples/config.json').read_text())


class Bridge(unittest.TestCase):
    def test_activity_rotation_and_resume(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'activity'
            cfg = dict(CFG, activity_log=str(path))
            now = 10000
            state = {}
            path.write_text(''.join(f'{now - i}.000\n' for i in range(1, 21)))
            self.assertEqual(r.activity(cfg, state, now)[:2], ('high', 300))
            path.rename(str(path) + '.1')
            path.write_text('10001.000\n')
            self.assertEqual(r.activity(cfg, state, now + 2)[:2], ('high', 300))
            self.assertEqual(len(state['events']), 20)
            self.assertEqual(r.activity(cfg, state, now + 601)[:2], ('low', 900))
            self.assertEqual(r.activity(cfg, state, now + 1802)[:2], ('idle', None))
            with path.open('a') as f: f.write('11803.000\n')
            self.assertEqual(r.activity(cfg, state, 11804)[:2], ('low', 900))

    def test_missing_expired_and_exhausted(self):
        w = r.parse_windows({'rateLimit': {'primaryWindow': {
            'limitWindowSeconds': 18000, 'usedPercent': 100, 'resetAt': 20}}}, 10)
        state = {'mode': 'idle', 'interval': None, 'accounts': {'acct-example': {'windows': w}}}
        def window(t, k): return r.render(state, t)['accounts'][0]['windows'][k]
        self.assertEqual(window(19, 'five_hour')['status'], 'quota_exhausted')
        self.assertEqual(window(19, 'five_hour')['remaining_percent'], 0)
        self.assertEqual(window(20, 'five_hour')['status'], 'cache_expired')
        self.assertIsNone(window(20, 'five_hour')['remaining_percent'])
        self.assertIsNone(window(19, 'weekly')['remaining_percent'])

    def test_first_idle_resume_failure(self):
        a = [{'provider': 'codex', 'auth_index': 'fake', 'id_token': {'chatgpt_account_id': 'fixture'}}]
        w = {'five_hour': {'used_percent': 25, 'remaining_percent': 75, 'reset_at': 9000, 'last_success_at': 1000}}
        state = {}
        working = float('inf')
        with patch.object(r, 'activity', return_value=('idle', None, False, False)), \
             patch.object(r, 'api', return_value={'files': a}) as api, \
             patch.object(r, 'query', return_value=w) as q, patch.object(r.time, 'time', return_value=1000):
            r.run(CFG, state, 'fixture', b'fixture', 1000, False, True, working)
            r.run(CFG, state, 'fixture', b'fixture', 1100, False, False, working)
            self.assertEqual((api.call_count, q.call_count), (1, 1))
        with patch.object(r, 'activity', return_value=('low', 900, False, False)), \
             patch.object(r, 'api', return_value={'files': a}), \
             patch.object(r, 'query', side_effect=r.InvalidResponse('fixture')) as q, \
             patch.object(r.time, 'time', return_value=1101):
            r.run(CFG, state, 'fixture', b'fixture', 1101, False, False, working)
            r.run(CFG, state, 'fixture', b'fixture', 1200, False, False, working)
            self.assertEqual(q.call_count, 1)
            row = r.render(state, 1200)['accounts'][0]['windows']['five_hour']
            self.assertEqual((row['status'], row['remaining_percent']), ('query_failed', 75))


if __name__ == '__main__':
    unittest.main()
