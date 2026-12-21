import json,unittest,threading,http.client,tempfile
from pathlib import Path
from unittest.mock import patch
import chef_autonomous_bot as bot

t=int(bot.time.time()*1000)//bot.M*bot.M
class Scorecard(unittest.TestCase):
    def setUp(self):
        self.d=tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.path=Path(self.d.name)/'sweep_paper_status.json'
        root=patch.object(bot,'ROOT',self.path.parent)
        root.start()
        self.addCleanup(root.stop)
        self.data=dict(mode='SWEEP_PAPER_1',live=False,updated=t,
            books={s:dict(bar=t,position={'id':'SECRET'},mark='SECRET') for s in bot.SYMBOLS},
            errors={'XRPUSD':'SECRET'},other='SECRET',summary={s:dict(closed=3,wins=1,flat=1,excluded=2,opened=6,totalR=1.25,other='SECRET') for s in bot.SYMBOLS})
    def load(self):
        self.path.write_text(json.dumps(self.data))
        with patch.object(bot.time,'time',return_value=t/1000+1):
            return bot.sweep_scorecard()
    def test_fields(self):
        data=self.load()
        self.assertNotIn('SECRET',json.dumps(data))
        self.assertEqual(set(data),{'mode','live','updated','summary'})
        self.assertEqual(data['summary']['XRPUSD'],dict(closed=3,wins=1,flat=1,open=1,excluded=2,totalR=1.25,current=False))
        self.assertTrue(data['summary']['DOGEUSD']['current'])
    def test_late_bar(self):
        self.data['books']['DOGEUSD']['bar']-=900000
        self.assertFalse(self.load()['summary']['DOGEUSD']['current'])
    def test_unsafe(self):
        for change in [dict(mode='unknown'),dict(live=True),dict(live=0),dict(updated=t+5000)]:
            with patch.dict(self.data,change),self.assertRaises(ValueError):self.load()
    def test_bad_counts(self):
        for change in [dict(totalR=float('nan')),dict(opened=1),dict(wins=True),dict(wins=3),dict(flat=-1),dict(excluded=3)]:
            with patch.dict(self.data['summary']['XRPUSD'],change),self.assertRaises(ValueError):self.load()
    def test_routes(self):
        with bot.ThreadingHTTPServer(('127.0.0.1',0),bot.BridgeHandler) as srv:
            threading.Thread(target=srv.serve_forever,daemon=True).start()
            try:
                def check(method,path,status):
                    c=http.client.HTTPConnection(*srv.server_address,timeout=2)
                    c.request(method,path)
                    r=c.getresponse()
                    self.assertEqual(r.status,status)
                    self.assertIn('no-store',r.getheader('Cache-Control'))
                    self.assertNotIn(b'SECRET',r.read())
                    c.close()
                check('GET','/api/sweep',503)
                self.load()
                check('GET','/api/sweep',200)
                for p in ('/sweep_paper_journal.jsonl','/sweep_paper_status.json','/api/sweep/../sweep_paper_status.json'):
                    check('GET',p,404)
                for m in ('POST','DELETE','PUT','PATCH'):check(m,'/api/sweep',405)
                self.path.write_text('SECRET')
                check('GET','/api/sweep',503)
            finally:srv.shutdown()
