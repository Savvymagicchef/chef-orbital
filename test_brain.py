import unittest, tempfile, json
from unittest.mock import patch
import chef_learner as b
import chef_autonomous_bot as bot
from test_guard import bars,T
class Test(unittest.TestCase):
 def setUp(self):
    self.db=b.db_open(':memory:');self.addCleanup(self.db.close)
    a=bars();ev=bot.evaluate_symbol('XRPUSD',a,T)
    ev.update(observed=T,source='Coinbase',bar=T,decision='OPEN')
    self.a=b.snapshot(ev,a[:-1],bot.calc_atr(a[:-1]))
    self.q={'bid':.70,'ask':.701,'received':T+500}
    self.m=b.fit([])
 def test_causal(self):
    k='A'
    with patch.object(b,'now',return_value=T):
        def enter(*args):
            self.assertTrue(b.get(self.db,'prediction',k));return self.q
        b.step(self.db,k,self.a,self.m,enter)
    with patch.object(b,'now',return_value=T+181000):
        for i in range(2):
            b.step(self.db,k,self.a,self.m,lambda *_:dict(bid=.702,ask=.703,received=T+181000))
    self.assertEqual(b.get(self.db,'timed',k)['pips'],10)
    m=b.models(self.db)['XRPUSD','Coinbase']
    self.assertEqual(m['n'],1);self.assertGreater(m['posterior'],.5)
    self.assertGreater(b.predict(m,self.a)['pred'],.5)
    self.assertIsNone(m['quarterKelly'])
    self.assertEqual(b.models(self.db)['XRPUSD','Kraken']['n'],0)
 def test_missed(self):
    with patch.object(b,'now',return_value=T+15001):
        b.step(self.db,'a',self.a,self.m,None)
    self.assertTrue(b.get(self.db,'exclude','a'));self.assertFalse(b.rows(self.db,'timed'))
 def test_sell(self):
    self.a['side']='SELL'
    p=dict(at=T)
    self.assertEqual(b.settle(self.a,p,self.q,dict(bid=.698,ask=.699,received=T+180500))['pips'],10)
    with self.assertRaises(ValueError):b.settle(self.a,p,self.q,dict(bid=.696,ask=.697,received=T+190501))
 def test_flat(self):
    self.assertEqual(b.indicators([1]*61)['entropy'],0)
    self.assertIsNone(b.correlation([1]*61,[1]*61))
 def test_restart(self):
    with tempfile.TemporaryDirectory() as d:
        p=b.Path(d)/'db';db=b.db_open(p);b.put(db,'setup','X',self.a);db.close()
        db=b.db_open(p);self.assertFalse(b.put(db,'setup','X',{}))
        self.assertEqual(b.get(db,'setup','X'),self.a);db.close()
 def test_late(self):
    self.a['observed']=T+50000
    with patch.object(b,'now',return_value=T+50000):b.step(self.db,'k',self.a,self.m,lambda *_:dict(self.q,received=T+50500))
    with patch.object(b,'now',return_value=T+231000):b.step(self.db,'k',self.a,self.m,lambda *_:dict(self.q,received=T+231000))
    self.assertEqual(b.get(self.db,'exclude','k')['reason'],'LATE_START')
    self.assertEqual(b.models(self.db)['XRPUSD','Coinbase']['n'],0)
 def test_sweep_learning(self):
    k='XRPUSD-1'
    b.put(self.db,'sweep_CLOSE',k,dict(symbol='XRPUSD',entered=T,closedAt=T+10,venue='Coinbase',netR=1.25))
    self.assertFalse(b.sweep_models(self.db))
    b.put(self.db,'sweep_OPEN',k,dict(position=dict(entered=T)))
    b.put(self.db,'sweep_SCAN',k,dict(decision='OPEN',venue='Coinbase'))
    self.assertEqual(b.sweep_models(self.db)['XRPUSD-Coinbase']['totalR'],1.25)
    b.put(self.db,'sweep_EXCLUDED',k,dict(reason='QUOTE_GAP'))
    self.assertFalse(b.sweep_models(self.db))
 def test_outcomes_and_skill(self):
    x=b.vector(self.a)
    m=b.fit([dict(x=x,pred=.75,base=.5,pips=1) for _ in range(24)])
    self.assertIsNone(m['quarterKelly'])
    self.assertEqual(m['brier'],.0625)
    self.assertEqual(m['baselineBrier'],.25)
    n=b.fit([dict(x=x,pred=.5,base=.5,pips=r) for r in [1]*20+[-1]*5])
    self.assertAlmostEqual(n['quarterKelly'],.25*(22-7)/29,places=5)
 def test_correlations(self):
    self.assertEqual(b.correlation([1,2,3],[3,2,1]),-1)
    self.assertEqual(b.correlation([1,2,3],[1,2,3]),1)
 def test_duplicate_setup_same_market(self):
    with tempfile.TemporaryDirectory() as d,patch.object(b,'ROOT',b.Path(d)),patch.object(b,'_saved',{}):
        a=bars();ev=bot.evaluate_symbol('XRPUSD',a,T)
        ev.update(bar=T,observed=T,decision='OCCUPIED',source='Coinbase')
        b.capture(ev,a,bot.calc_atr)
        ev.update(decision='OPEN')
        b.capture(ev,a,bot.calc_atr)
        db=b.db_open(b.ROOT/'brain.sqlite3')
        r=b.rows(db,'setup');db.close()
        self.assertEqual(len(r),1)
        self.assertEqual(next(iter(r.values()))['decision'],'OCCUPIED')
 def test_missing_exit(self):
    b.put(self.db,'entry','x',self.q)
    b.put(self.db,'prediction','x',dict(at=T))
    with patch.object(b,'now',return_value=T+190501):
        b.step(self.db,'x',self.a,self.m,None)
    self.assertEqual(b.get(self.db,'exclude','x')['reason'],'MISSED_EXIT')
 def test_no_trading_hooks(self):
    import ast
    tree=ast.parse(b.Path(b.__file__).read_text())
    calls={n.func.attr for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)}
    self.assertFalse(calls & {'SendOrder','ValidateOrder','execute_bracket_order','post','request'})
