import os,sys,json,unittest
from decimal import Decimal
os.environ['CLOUDSIGMA_CONFIG']='/dev/null'
def deny(event,args):
 if event.startswith('socket.') or event in ('subprocess.Popen','os.system','os.fork','os.exec'):raise PermissionError('offline')
sys.addaudithook(deny)
import requests
from cloudsigma.scheduler_reads import BackupSchedulerReads
class Wire:
 def __init__(self,body,status=200):self.body=body;self.status=status;self.calls=[]
 def get(self,url,**kw):
  self.calls.append((url,kw));r=requests.Response();r.status_code=self.status;r._content=self.body.encode();return r
class Tests(unittest.TestCase):
 def obj(self,cls,body,status=200):
  o=cls(api_endpoint='https://next.cloudsigma.com/api/2.0/',username='synthetic',password='synthetic');w=Wire(body,status);o.c._session=w;return o,w
 def test_readers_share_decoder_without_router_inheritance(self):
  from cloudsigma._raw_read import _RawReadClient
  from cloudsigma.account_reads import PricingRead
  from cloudsigma.snapshot_reads import SnapshotReads
  from cloudsigma.resource import ResourceBase
  self.assertEqual(BackupSchedulerReads.__bases__, (ResourceBase,))
  for cls in (BackupSchedulerReads, PricingRead, SnapshotReads):
   self.assertIs(cls._client_class, _RawReadClient)
 def test_precision_ownership_pages(self):
  text='{"objects":[{"n":9007199254740993.00000000000001,"unknown":null}],"meta":{"limit":0,"total_count":9007199254740993}}';o,w=self.obj(BackupSchedulerReads,text);a=o.list({'limit':0,'offset':1});self.assertEqual(w.calls[0][1]['params'],{'limit':0,'offset':1});self.assertIs(type(a['objects'][0]['n']),Decimal);self.assertEqual(str(a['objects'][0]['n']),'9007199254740993.00000000000001');self.assertIs(type(a['meta']['total_count']),int);a['objects'][0]['unknown']='mutated';self.assertIsNone(o.list()['objects'][0]['unknown'])
 def test_invalid_inputs_shapes(self):
  for identifier in (None,'','../x','a?b',True):
   o,w=self.obj(BackupSchedulerReads,'{}')
   with self.assertRaises(ValueError):o.get(identifier)
   self.assertEqual(w.calls,[])
  for body in ('null','[]','1','{'):
   o,w=self.obj(BackupSchedulerReads,body)
   with self.assertRaises(ValueError):o.get('id')
  o,w=self.obj(BackupSchedulerReads,'{}');self.assertEqual(o.get('id'),{})
  for q in ({'limit':-1},{'limit':True},{'other':1}):
   o,w=self.obj(BackupSchedulerReads,'{}')
   with self.assertRaises(ValueError):o.list(q)
   self.assertEqual(w.calls,[])
  for body in ('{}','{"objects":null}','{"objects":[]}'):
   o,w=self.obj(BackupSchedulerReads,body);self.assertEqual(o.list(),json.loads(body))
 def test_errors_transport(self):
  from cloudsigma import errors
  for status,exc in ((403,errors.PermissionError),(404,errors.ClientError),(500,errors.ServerError)):
   o,w=self.obj(BackupSchedulerReads,'{}',status)
   with self.assertRaises(exc) as c:o.get('id')
   self.assertEqual(c.exception.status_code,status);self.assertEqual(len(w.calls),1)
  o,w=self.obj(BackupSchedulerReads,'{}')
  def fail(*a,**kw):raise requests.Timeout('synthetic')
  w.get=fail
  with self.assertRaises(requests.Timeout):o.get('id')
if __name__=='__main__':unittest.main(verbosity=2)
