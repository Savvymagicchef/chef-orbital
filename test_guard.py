import json, threading, tempfile, unittest, sqlite3, http.client
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import chef_autonomous_bot as m
from contextlib import closing
T=2000000*m.M
def bars(start=T,sign=1):
    def bar(j):
        price=10+sign*(j/1000+(0.1 if j>=398 else 0))
        op=price if j!=398 else price-sign*0.099
        return dict(ts=start-(399-j)*m.M,open=op,close=price,high=max(price,op)+.0001,low=min(price,op)-.0001,volume=4 if j==398 else 1)
    return [bar(j) for j in range(400)]
def cb(b):
    return [b['ts']//1000,b['low'],b['high'],b['open'],b['close'],b['volume']]
class Guard(unittest.TestCase):
 def setUp(self):
    folder=tempfile.TemporaryDirectory()
    self.addCleanup(folder.cleanup)
    import pathlib, functools
    path=pathlib.Path(folder.name)/"switch.json"
    mod=m.controls
    mod['set_paused'](False,path)
    control=patch.dict(mod,{k:functools.partial(mod[k],path) for k in ('guard','stopped')})
    control.start()
    self.addCleanup(control.stop)
    self.tmp=tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.db=Path(self.tmp.name)/'test.db'
    m.init(self.db)
    m.CACHE.clear()
 def runone(self,sym='XRPUSD',t=T,a=None,venue='Coinbase'):
    return m.process(self.db,sym,a or bars(t),venue,t)
 def rows(self):
    with closing(sqlite3.connect(self.db)) as c:return c.execute('SELECT symbol,outcome FROM attempts ORDER BY bar').fetchall()
 def test_offsets(self):
    for i in range(16):
        t=T+m.M*i
        for sign,trend,side in [(1,'BULL','BUY'),(-1,'BEAR','SELL')]:
            d=m.evaluate_symbol('XRPUSD',bars(t,sign),t)
            self.assertEqual((trend,side,'CONFIRMED'),(d['h4'],d['side'],d['status']))
            self.assertIn('incomplete',m.evaluate_symbol('XRPUSD',bars(t,sign)[-300:],t)['reason'])
 def test_exact(self):
    self.assertEqual(m.evaluate_symbol('XRPUSD',bars()[-337:],T)['h4'],'BULL')
 def test_pages(self):
    a=[cb(b) for b in bars()]
    with patch.object(m,'read_public',side_effect=[a[:200][::-1],a[200:]+[a[199]]]) as req:
        for _ in range(2):self.assertEqual(m.fetch_m15_bars('XRPUSD',T),(bars(),'Coinbase'))
        self.assertEqual(req.call_count,2)
 def test_invalid(self):
    a=[cb(b) for b in bars()]
    for r in [a[1:],a[:-1],a+[a[0][:4]+[100,2]],a[:200]+a[201:],a[:-1]+[a[-1][:5]+[float('nan')]]]:
        with self.assertRaises(ValueError):m.normalize(r,'Coinbase',T)
 def test_whole_fallback(self):
    kr=[[b['ts']//1000,b['open'],b['high'],b['low'],b['close'],0,b['volume']] for b in bars(T,-1)]
    with patch.object(m,'read_public',side_effect=[[cb(b) for b in bars()[:200]],[],{'result':{'pair':kr,'last':0}}]):
        self.assertEqual(m.fetch_m15_bars('XRPUSD',T),(bars(T,-1),'Kraken'))
 def next_signal(self):
    a=bars()[1:]
    a[-1].update(high=10.513,low=10.4988,open=10.499,close=10.512,volume=10)
    a.append(dict(a[-1],ts=T+m.M,open=10.512))
    return self.runone(t=T+m.M,a=a)
 def test_parallel(self):
    with ThreadPoolExecutor(8) as pool:list(pool.map(self.runone,list(m.SYMBOLS)*6))
    self.assertEqual(len(self.rows()),3)
    m.init(self.db)
    self.assertEqual(self.next_signal()['decision'],'LIMIT')
    self.assertEqual(sum(x[1]=='OPEN' for x in self.rows()),3)
 def test_symbol(self):
    self.runone()
    self.assertEqual(self.next_signal()['decision'],'OCCUPIED')
    self.assertEqual(self.next_signal()['decision'],'OCCUPIED')
    self.assertEqual(len(self.rows()),2)
 def test_hold(self):
    self.runone()
    self.assertEqual(self.runone(t=T+m.M,venue='Kraken')['decision'],'OCCUPIED')
    self.assertEqual(self.rows()[0][1],'REVIEW')
 def test_ambiguous(self):
    self.runone()
    a=bars(T+m.M);a[-2].update(low=9,high=12)
    self.runone(t=T+m.M,a=a)
    self.assertEqual(self.rows()[0][1],'AMBIGUOUS')
 def test_forming_ignored(self):
    a=bars();a[-1].update(high=12,low=4)
    self.runone(a=a)
    self.runone(a=a)
    self.assertEqual(self.rows(),[('XRPUSD','OPEN')])
 def test_server_offline(self):
    with patch.object(m,'DB',self.db),patch.object(m,'read_public',side_effect=AssertionError()),m.ThreadingHTTPServer(('127.0.0.1',0),m.BridgeHandler) as srv:
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        try:
            for method in ['POST','OPTIONS','PUT','DELETE','PATCH','GET']:
                c=http.client.HTTPConnection(*srv.server_address,timeout=3)
                c.request(method,'/api/signal')
                r=c.getresponse()
                self.assertIn(r.status,[405,404]);self.assertIsNone(r.getheader('Access-Control-Allow-Origin'));c.close()
            c=http.client.HTTPConnection(*srv.server_address,timeout=3)
            c.request('GET','/api/status')
            data=json.loads(c.getresponse().read());c.close()
            self.assertFalse(data['liveTradingEnabled'])
            self.assertEqual(data['maxPositions'],3)
            self.assertFalse(set(data)&{'account','equity','metrics','openPositions','token'})
            self.assertFalse(self.rows())
        finally:srv.shutdown()
if __name__=='__main__':unittest.main()
