from unittest import TestCase
from unittest.mock import patch
from test_guard import bars, T
import chef_autonomous_bot as bot

class TestADX(TestCase):
    def test_boundary(self):
        for side in [1,-1]:
            for value,state in [(21.99,'WAIT'),(22,'CONFIRMED'),(22.01,'CONFIRMED')]:
                with patch.object(bot,'calc_adx',return_value=value):
                    ev=bot.evaluate_symbol('XRPUSD',bars(sign=side),T)
                    self.assertEqual(ev['status'],state)
                    self.assertEqual(ev['adx14'],value)
    def test_flat(self):
        self.assertEqual(bot.calc_adx(bars(sign=0)),0)
    def test_trending(self):
        for side in [1,-1]:
            self.assertAlmostEqual(bot.calc_adx(bars(sign=side)),100)
    def test_ignore_current(self):
        a=bars()
        old=bot.evaluate_symbol('XRPUSD',a,T)
        a[-1].update(high=500,low=1)
        self.assertEqual(old['adx14'],bot.evaluate_symbol('XRPUSD',a,T)['adx14'])
    def test_early_wait(self):
        a=bars()
        a[-2].update(close=a[-3]['close'])
        self.assertIn('adx14',bot.evaluate_symbol('XRPUSD',a,T))
