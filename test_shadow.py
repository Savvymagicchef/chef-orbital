import unittest, tempfile, json, pathlib, math
from unittest.mock import patch
import chef_sweep_paper as bot

M=bot.M
T=M*800
sym='XRPUSD'
def quote(bid,ask,dt=1000):
    return dict(bid=bid,ask=ask,received=T+dt)
def signal(side):
    return dict(side=side,bar=T,atr=2)
def position(side='BUY'):
    return bot.enter(sym,'Coinbase',signal(side),quote(99,100) if side=='BUY' else quote(100,101))
def bars(bull=True):
    candles=[]
    for i in range(400):
        price=(100+i*.1) if bull else (180-i*.1)
        candles.append(dict(ts=T+(i-399)*M,open=price,high=price+1,low=price-1,close=price,volume=10))
    candles[-2].update(low=136,high=140,open=138,close=138.4,volume=15)
    if not bull: candles[-2].update(low=140,high=144,open=142,close=141.6)
    return candles
def empty():
    return dict(position=None,bar=0,checked=0)
class Check(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        import pathlib, functools
        path=pathlib.Path(folder.name)/"switch.json"
        mod=bot.controls
        mod['set_paused'](False,path)
        control=patch.dict(mod,{k:functools.partial(mod[k],path) for k in ('guard','stopped')})
        control.start()
        self.addCleanup(control.stop)
    def test_both_sides_and_exact_thresholds(self):
        for b in (True,False):
            s=bot.setup(bars(b),T)
            self.assertEqual(s['side'],'BUY' if b else 'SELL')
            self.assertEqual(s['volumeRatio'],1.5)
    def test_last_incomplete_ignored(self):
        a=bars()
        old=bot.setup(a,T)
        a[-1].update(high=10000,volume=9000,close=9000)
        self.assertEqual(old,bot.setup(a,T))
    def test_only_one_timeframe_needed(self):
        for pair in [('WAIT','BULL'),('BULL','BEAR'),('BEAR','WAIT')]:
            with patch.object(bot,'htf_trend',side_effect=pair):
                self.assertEqual(bot.setup(bars(),T)['side'],'BUY' if 'BULL' in pair else None)
    def test_failures(self):
        for changes,reason in [({'low':137.8},'NO_SWEEP'),({'close':137.8},'NO_RECLAIM'),({'close':138.39},'WEAK_REJECTION'),({'open':137.99},'WEAK_REJECTION'),({'volume':14.99},'LOW_VOLUME')]:
            a=bars()
            a[-2].update(changes)
            self.assertEqual(bot.setup(a,T)['reason'],reason)
        a=bars()
        a[3]['ts']=0
        with self.assertRaises(ValueError):bot.setup(a,T)
    def test_dual_targets(self):
        for side,q in [('BUY',quote(119,120)),('SELL',quote(80,81))]:
            after,ev=bot.manage(position(side),q)
            self.assertIsNone(after)
            self.assertEqual([e['event'] for e in ev],['BREAKEVEN','CORE','CLOSE'])
            self.assertEqual(ev[-1]['netR'],4.25)
    def test_core_then_be(self):
        p,ev=bot.manage(position(),quote(107.5,108))
        self.assertEqual(p['bankedR'],1.25)
        self.assertEqual(bot.manage(p,quote(109,110))[1],[])
        self.assertEqual(bot.manage(p,quote(100,101))[1][0]['netR'],1.25)
    def test_stops(self):
        self.assertEqual(bot.manage(position(),quote(97,98))[1][0]['netR'],-1)
        self.assertEqual(bot.manage(position('SELL'),quote(105,106))[1][0]['netR'],-2)
        p,ev=bot.manage(position('SELL'),quote(95,95.5))
        self.assertTrue(p['locked'])
        self.assertEqual(bot.manage(p,quote(99,100))[1][0]['netR'],0)
    def test_spread_and_lateness(self):
        for q in [quote(96,100),quote(99,100,45001),quote(99,100,-1)]:
            with self.assertRaises(ValueError):bot.enter(sym,'Coinbase',signal('BUY'),q)
        self.assertEqual(bot.manage(position(),quote(104,105))[1],[])
    def test_gap_is_excluded(self):
        old=dict(position=position(),bar=T,checked=T+1000)
        with patch.object(bot,'now',return_value=T+36001):
            state,e=bot.advance(sym,old)
            self.assertIsNone(state['position'])
            self.assertEqual(e[0]['event'],'EXCLUDED')
            self.assertNotIn('netR',e[0])
    def test_no_backdating(self):
        with patch.object(bot,'now',return_value=T+47000),patch.object(bot,'fetch_m15_bars',return_value=(bars(),'Coinbase')):
            state,e=bot.advance(sym,empty())
            self.assertEqual(state['decision'],'LATE_OBSERVATION')
    def test_restart_sequence(self):
        with tempfile.TemporaryDirectory() as d,patch.object(bot,'fetch_m15_bars',return_value=(bars(),'Coinbase')),patch.object(bot,'now',return_value=T+1000) as clock,patch.object(bot,'quote',return_value=quote(99,100)) as get:
            path=pathlib.Path(d)/'journal'
            row,events=bot.advance(sym,empty())
            self.assertEqual(row['decision'],'OPEN')
            bot.store(path,sym,row,events)
            restored=bot.restore(path)[sym]
            self.assertEqual(restored,row)
            p=row['position']
            clock.return_value=T+16000
            get.return_value=quote(p['target'],p['target']+.01,16000)
            row,events=bot.advance(sym,restored)
            bot.store(path,sym,row,events)
            self.assertEqual(bot.advance(sym,bot.restore(path)[sym])[1],[])
            result=bot.report(path)[sym]
            self.assertEqual((result['opened'],result['closed'],result['meanR']),(1,1,4.25))
            with path.open('a') as f:f.write('{')
            with self.assertRaises(ValueError):bot.restore(path)
    def test_occupied(self):
        old=dict(position=position(),bar=T-M,checked=T)
        with patch.object(bot,'now',return_value=T+1000),patch.object(bot,'quote',return_value=quote(99,100)),patch.object(bot,'fetch_m15_bars',return_value=(bars(),'Kraken')):
            row,events=bot.advance(sym,old)
            self.assertEqual(row['decision'],'OCCUPIED')
            self.assertEqual(row['position']['venue'],'Coinbase')
    def test_not_live(self):
        self.assertFalse(bot.LIVE_TRADING)
        with self.assertRaises(ValueError):bot.read_public('https://example.org/')
        for word in ('SendOrder','Authorization','api/status','subprocess','POST','bridge_server','chef_autonomous_bot'):
            self.assertNotIn(word,pathlib.Path(bot.__file__).read_text())
