"""No connection to the real paper worker or any account."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import chef_autonomous_bot as bot


class RapidFloor(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        root = patch.object(bot,'ROOT',self.root)
        root.start()
        self.addCleanup(root.stop)
        t = int(time.time()*1000)
        self.status = dict(mode='SCALP_PAPER_2',live=False,updated=t,open=1,faults=0,
                           stream='CB_L2_30_10_5_V1',profile='M1_M5_30_10_V1',
                           tpPips=30,slPips=10,lots=.26,timing=dict(connected=True),
                           comparison=dict(paired=2,excluded=1,spreadIneligible=0,
                                           fiveWins=1,tenWins=1,fivePips=25,tenPips=20))
        self.row = dict(mode=self.status['mode'],stream=self.status['stream'],profile=self.status['profile'],
                        status='MARK',at=t,symbol='XRPUSD',side='BUY',lots=.26,pipSize=.0001,
                        entry=.80,sl=.799,tp=.803,five=dict(status='OPEN',sl=.7995),
                        mark=dict(symbol='XRPUSD',received=t,bid=.8004,ask=.8006),
                        token='PRIVATE',id='PRIVATE')

    def read(self,*rows):
        (self.root/'scalp_paper_status.json').write_text(json.dumps(self.status))
        (self.root/'scalp_rapid_3010.jsonl').write_text(
            ''.join(json.dumps(r)+'\n' for r in (self.row,*rows))+'{"partial":')
        result = bot.rapid_scorecard()
        self.assertNotIn('PRIVATE',json.dumps(result))
        return result['markets']['XRPUSD']

    def test_buy_bid_and_cutoff(self):
        self.assertEqual(self.read(dict(self.row,status='EXCLUDED',at=self.row['at']+1))['pips'],4)

    def test_sell_ask_and_locked_five(self):
        self.row.update(side='SELL',sl=.801,tp=.797,five=dict(status='CLOSED',sl=.8005,netPips=-5.2))
        r = self.read()
        self.assertEqual((r['pips'],r['fivePips']),(-6,-5.2))

    def test_exclusion_clears_position(self):
        self.status['open'] = 0
        self.assertEqual(self.read(dict(self.row,status='EXCLUDED'))['state'],'EXCLUDED')

    def test_invalid_or_stale(self):
        for k,v in [('live',True),('updated',0),('open',2),('timing',{'connected':False})]:
            with self.subTest(k=k),patch.dict(self.status,{k:v}),self.assertRaises(ValueError):
                self.read()
        for k,v in [('received',0),('ask',float('nan')),('symbol','XLMUSD')]:
            with self.subTest(k=k),patch.dict(self.row['mark'],{k:v}),self.assertRaises(ValueError):
                self.read()

    def test_exit_uses_capped_price(self):
        self.status['open'] = 0
        self.row.update(status='CLOSED',exitPrice=.803,netPips=30,five=dict(status='CLOSED',sl=.7995,netPips=30))
        self.row['mark'].update(bid=.8031,ask=.8032)
        r = self.read()
        self.assertEqual((r['price'],r['fivePips'],r['pips']),(.803,30,30))
