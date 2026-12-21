import json,unittest,threading,http.client,tempfile
from pathlib import Path
from unittest.mock import patch
import chef_autonomous_bot as bot
class Public(unittest.TestCase):
 def test_minimal_summary(self):
    with tempfile.TemporaryDirectory() as d,patch.object(bot,'ROOT',Path(d)),bot.ThreadingHTTPServer(('127.0.0.1',0),bot.BridgeHandler) as srv:
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        def check(method,path,code):
            c=http.client.HTTPConnection(*srv.server_address,timeout=2)
            c.request(method,path)
            r=c.getresponse();body=r.read();c.close()
            self.assertEqual(r.status,code)
            self.assertNotIn(b'PRIVATE',body)
            self.assertIn('no-store',r.getheader('Cache-Control'))
            return body
        try:
            check('GET','/api/brain',503)
            data={k:0 for k in 'updated captured scored excluded quotes sweepAt sweepScans sweepCloses faults nativeAt forwardAt bidAt traceAt volAt'.split()}
            row={k:0 for k in 'bar entropy z count quarterKelly posterior prediction trainedOn score baseline pips'.split()}
            data.update(mode='CHEF_BRAIN_1',liveOrders=False,forwardActive=False,correlation=None,token='PRIVATE',markets={'XRPUSD':dict(row,account='PRIVATE',venue='Coinbase')})
            f=Path(d)/'brain_status.json'
            f.write_text(json.dumps(data))
            self.assertFalse(json.loads(check('GET','/api/brain',200))['liveOrders'])
            data['liveOrders']=True;f.write_text(json.dumps(data))
            check('GET','/api/brain',503)
            for p in ['/brain.sqlite3','/brain_status.json','/learned_weights.json','/api/tick','/api/orders']:
                check('GET',p,404)
            check('POST','/api/brain',405)
        finally:srv.shutdown()
