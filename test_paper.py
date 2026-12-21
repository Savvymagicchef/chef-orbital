import functools
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
import chef_scalper as s
import chef_learner as brain
import chef_controls as switch
import chef_autonomous_bot as scanner
import chef_sweep_paper as sweep
from test_guard import bars, T

S = 'XRPUSD'
M = 60000
t = 20000*86400000+15*3600000

def q(bid=100,ask=101,dt=2000):
    return dict(bid=bid,ask=ask,received=t+dt,exchange=t+dt-1,sequence=dt)

def history(sell=False):
    rows=[]
    for i in range(110):
        px=95+i*.05
        rows.append([t//1000-(110-i)*60,px-.04,px+.08,px,px+.04,10])
    rows[-1][1:]=[98,100.7,100,100.25,18]
    if sell:
        rows=[[ts,200-h,200-l,200-o,200-k,v] for ts,l,h,o,k,v in rows]
    return rows

class Paper(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir=Path(tmp.name)
        self.path=self.dir/'switch'
        self.j=self.dir/'journal'
        self.b=s.Journal(self.j)
        self.set(False)
        for mod in (s.controls,scanner.controls,sweep.controls):
            ctrl=patch.dict(mod,{n:functools.partial(getattr(switch,n),self.path) for n in ('stopped','guard')})
            ctrl.start()
            self.addCleanup(ctrl.stop)
    def set(self,paused):
        switch.set_paused(paused,self.path)
    def test_bad_switch(self):
        self.path.unlink()
        self.assertTrue(switch.stopped(self.path))
        for bad in ('{','{}','null','{"killed":0}','{"killed":"false"}'):
            self.path.write_text(bad)
            self.assertTrue(switch.stopped(self.path))
        with self.assertRaises(ValueError): self.set('false')
    def test_score_denies_before_training(self):
        self.set(True)
        with patch.object(brain,'KILL_SWITCH_PATH',self.path),patch.object(brain,'DECISION_LOG_PATH',self.dir/'decisions'),patch.object(brain,'train_model',side_effect=AssertionError):
            r=brain.score_setup({})
            self.assertFalse(r['allow'])
            self.assertEqual(r['riskMult'],0)
    def test_scanner_pause_durable(self):
        db=self.dir/'paper'
        scanner.init(db)
        self.set(True)
        self.assertEqual(scanner.process(db,S,bars(),'Coinbase',T)['decision'],'PAUSED')
        self.set(False)
        self.assertEqual(scanner.process(db,S,bars(),'Coinbase',T)['decision'],'PAUSED')
        self.assertEqual(scanner.process(db,S,bars(T+scanner.M),'Coinbase',T+scanner.M)['decision'],'OPEN')
        self.set(True)
        data=bars(T+2*scanner.M)
        data[-2].update(low=1,high=50)
        scanner.process(db,S,data,'Coinbase',T+2*scanner.M)
        with scanner.sqlite3.connect(db) as con:
            self.assertEqual(con.execute('select outcome from attempts where bar=?',(T+scanner.M,)).fetchone()[0],'AMBIGUOUS')
    def test_sweep_pause_while_quoting(self):
        sig=dict(side='BUY',bar=t,atr=1,reason='OK')
        with patch.object(sweep,'now',return_value=t),patch.object(sweep,'quote',return_value=q()),patch.object(sweep,'fetch_m15_bars',return_value=([],'Coinbase')),patch.object(sweep,'setup',return_value=sig):
            row,events=sweep.advance(S,dict(position=None,bar=0,checked=0))
            self.assertEqual(row['decision'],'OPEN')
            self.set(True)
            sweep.commit_scan(self.j,S,row,events)
            self.assertIsNone(sweep.restore(self.j)[S]['position'])
            self.assertEqual(events[0]['decision'],'PAUSED')
            self.assertFalse(any(e['event']=='OPEN' for e in events))
    def test_signal_both_directions_closed_only(self):
        for sell in (True,False):
            raw=history(sell)+[[t//1000,0,0,0,0,0]]
            with patch.object(s,'market',return_value=raw):
                b=s.candles(S,t)
                self.assertEqual(len(b),110)
                sig=s.setup(S,b,t)
                self.assertEqual(sig['side'],'SELL' if sell else 'BUY')
                b[-1]['volume']=17.9
                self.assertIsNone(s.setup(S,b,t))
    def test_gaps_bad_candles(self):
        for raw in (history()[:-1],history()[0:60]+history()[61:],history()+history()[-1:]):
            with patch.object(s,'market',return_value=raw),self.assertRaises(ValueError):
                s.candles(S,t)
    def test_bad_quotes(self):
        stamp=datetime.fromtimestamp(t/1000,timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        for age,bid,ask in ((5001,1,2),(1,2,1),(1,1,1),(1,1,'NaN'),(-1,1,2)):
            data=dict(time=stamp,auction_mode=False,bids=[[bid]],asks=[[ask]],sequence=2)
            with patch.object(s,'market',return_value=data),patch.object(s,'now',return_value=t+age),self.assertRaises(ValueError):
                s.quote(S)
    def test_spread_gate(self):
        self.assertEqual(s.enter(dict(side='BUY',wick=100),q(),t)['status'],'OPENED')
        self.assertEqual(s.enter(dict(side='BUY',wick=100.1),q(),t)['status'],'SPREAD_VETO')
        self.assertEqual(s.enter(dict(side='BUY',wick=99),q(dt=30001),t)['status'],'NO_USABLE_QUOTE')
    def test_book_sides_and_gaps(self):
        for buy in (True,False):
            sig=dict(side='BUY' if buy else 'SELL',wick=99 if buy else 102)
            p=dict(sig,**s.enter(sig,q(),t))
            self.assertEqual(p['entry'],101 if buy else 100)
            self.assertEqual(s.manage(p,q(106,107,3000) if buy else q(94,95,3000))['status'],'MARK')
            self.assertEqual(s.manage(p,q(107,108,3000) if buy else q(93,94,3000))['netR'],2)
            self.assertLess(s.manage(p,q(97,98,3000) if buy else q(103,104,3000))['netR'],-1)
            self.assertEqual(s.manage(p,q(dt=17001))['status'],'EXCLUDED')
            self.assertEqual(s.manage(p,q(dt=1999))['status'],'EXCLUDED')
    def test_journal_truncation(self):
        self.j.write_text('{')
        with self.assertRaises(ValueError):s.Journal(self.j)
    def test_pause_and_resume_no_replay(self):
        self.set(True)
        with patch.object(s,'now',return_value=t+2000),patch.object(s,'market',side_effect=AssertionError):
            s.observe(self.b,S)
            self.set(False)
            s.observe(s.Journal(self.j),S)
            self.assertEqual(json.loads(self.j.read_text())['status'],'PAUSED')
    def test_end_to_end_restart_and_fit(self):
        model=self.dir/'weights'
        with patch.multiple(brain,SCALP_PATH=self.j,SWEEP_PATH=self.dir/'noop',DATASET_PATH=self.dir/'noop',
                            MODEL_PATH=model,KILL_SWITCH_PATH=self.path,DECISION_LOG_PATH=self.dir/'log'),patch.dict(s.brain,vars(brain)):
            with patch.object(s,'now',return_value=t+2000),patch.object(s,'market',return_value=history()),patch.object(s,'quote',return_value=q()):
                s.observe(self.b,S)
            resumed=s.Journal(self.j)
            self.assertIn(S,resumed.open)
            self.set(True)
            with patch.object(s,'now',return_value=t+4000),patch.object(s,'quote',return_value=q(109,110,4000)):
                s.observe(resumed,S)
                s.observe(resumed,S)
            self.assertEqual(s.Journal(self.j).totals,dict(closed=1,scans=1,excluded=0))
            self.assertEqual(brain.train_model()['sampleCount'],1)
            self.assertEqual(json.loads(self.j.read_text().splitlines()[-1])['netR'],2)
    def test_readonly_projection(self):
        with patch.object(scanner,'ROOT',self.dir):
            f=self.dir/'scalp_paper_status.json'
            data=dict(mode=s.MODE,live=False,updated=t,open=1,closed=0,excluded=0,faults=0,scans=2,samples=0,private='hidden')
            f.write_text(json.dumps(data))
            self.assertNotIn('private',scanner.scalp_summary())
            data.update(live=True)
            f.write_text(json.dumps(data))
            self.assertIsNone(scanner.scalp_summary())
