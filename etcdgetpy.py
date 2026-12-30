#!/usr/bin/python3
import subprocess,sys, os
import json
from time import sleep
from checkleader import checkleader

dev = 'enp0s8'
os.environ['ETCDCTL_API']= '3'

def etcdctl(etcd, key,prefix):
 cmdline=['etcdctl','--user=root:YN-Password_123','--endpoints=http://'+etcd+':2379','get',key,prefix]
 cmdline=['etcdctl','--endpoints=http://'+etcd+':2379','get',key,prefix]
 if prefix == '--prefix':
  cmdline += ['-w', 'json']
 try:
    result=subprocess.run(cmdline,stdout=subprocess.PIPE, timeout=2)
    return result 
 except:
    return '_1'
 
def _jsonpairs(result):
 # QX-099 (test 698 step 1): etcdctl's text output is "key\nvalue\n" per entry, so a key or value holding a newline
 # (hosts/config ntp=q098%0Ax made 'sync/ntp/HostManualconfigNTP__q098<newline>x:yes:admin/request', test 697) shifted
 # every later pair: a follower's syncrequest saw none of the leader's requests filed after it and stopped applying any
 # (NFS q099exp never started on the pool owner).  -w json carries every key and value base64-encoded, whatever it holds.
 import json, base64
 try:
  kvs = json.loads(result.stdout.decode()).get('kvs', [])
 except Exception:
  return []
 dec = lambda b: base64.b64decode(b).decode('utf-8', 'replace')
 return [(dec(kv.get('key', '')), dec(kv.get('value', ''))) for kv in kvs]

def etcdget(etcd, key, prefix=''):
 result = etcdctl(etcd, key,prefix)
 z=[]
 try:
  if(prefix =='--prefix'):
   zipped=_jsonpairs(result)
   for x in zipped:
    z.append(x) 
  elif(prefix == ''):
   if len(str(result.stdout).split(key)) > 2 :	
    z.append(key.join(str(result.stdout).split(key)[1:])[2:][:-3])
   else:
    z.append((str(result.stdout).split(key)[1][2:][:-3]))
  else:
   result = etcdctl(etcd,key,'--prefix')
   zipped=_jsonpairs(result)
   for x in zipped:
    if prefix in str(x):
     z.append(x)
   if(len(z) == 0):
     z.append('_1')
 except:
  z.append('_1')
 return z
if __name__=='__main__':
 etcdget(*sys.argv[1:])
