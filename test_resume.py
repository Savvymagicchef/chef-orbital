import json, runpy, tempfile, unittest, sys, subprocess, os, shutil
from pathlib import Path
import chef_learner as b
from unittest.mock import patch
class Restart(unittest.TestCase):
    def test_scanner_can_load(self):
        mod=runpy.run_path('chef_learner.py')
        for name in ('run','capture','score_setup','set_brain_killed'):
            self.assertTrue(callable(mod[name]))
    def test_worker_and_shadow(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'chef_bridge'
            root.mkdir()
            shutil.copy('chef_learner.py',root)
            (root/'learned_weights.json').write_text('sentinel')
            (root/'learning_dataset.jsonl').write_text('{"netR":1,"status":"CLOSED"}\n'*26)
            result=subprocess.check_output([sys.executable,'-B','-I',str(root/'chef_learner.py'),'--train-shadow'],env=dict(HOME=d),timeout=10)
            self.assertFalse(json.loads(result)['active'])
            self.assertEqual(json.loads((root/'shadow_weights.json').read_text())['sampleCount'],26)
            self.assertEqual((root/'learned_weights.json').read_text(),'sentinel')
    def test_starts_collection(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'chef_bridge'
            root.mkdir()
            shutil.copy('chef_learner.py',root)
            (root/'chef_sweep_paper.py').write_text('LIVE_TRADING=False')
            (root/'sweep_paper_journal.jsonl').write_text('')
            (root/'sweep_paper_status.json').write_text('{"live":false,"updated":1}')
            import sqlite3,time
            con=sqlite3.connect(root/'dry_run.sqlite3')
            con.execute('create table attempts (id text)')
            con.close()
            mock='import runpy,subprocess;subprocess.check_output=lambda *a,**k:b"{}";runpy.run_path("chef_learner.py",run_name="__main__")'
            p=subprocess.Popen([sys.executable,'-IB','-c',mock],cwd=root,env=dict(HOME=d))
            try:
                for _ in range(60):
                    if (root/'brain_status.json').exists():break
                    time.sleep(.05)
                self.assertIsNone(p.poll())
                status=json.loads((root/'brain_status.json').read_text())
                self.assertFalse(status['liveOrders'])
                self.assertEqual(status['faults'],0)
                self.assertFalse((root/'shadow_weights.json').exists())
            finally:
                p.terminate();p.wait(timeout=3)
    def test_observe_is_neutral(self):
        with tempfile.TemporaryDirectory() as d, patch.object(b,'MODEL_PATH',str(Path(d)/'fit')),patch.object(b,'is_brain_killed',return_value=False):
            Path(b.MODEL_PATH).write_text('{"sampleCount":27}')
            self.assertEqual(b.score_setup({},3)['riskMult'],1.0)
