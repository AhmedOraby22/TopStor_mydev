#!/usr/bin/python3
import pika, re
from ast import literal_eval as mtuple

# QC-FIX F-040 (test 2939 QX-233 step 2): the debug files and the queue rows held passwords and tokens in clear
SECRETKEYS = re.compile(r'(pass|token|chappas|secret)', re.I)
def masksecrets(obj):
 """a copy of obj (dict/list/tuple/str) with the values of secret-looking keys replaced by '****'"""
 if isinstance(obj, dict):
  return {k: ('****' if SECRETKEYS.search(str(k)) and obj[k] not in ('', None) else masksecrets(obj[k])) for k in obj}
 if isinstance(obj, (list, tuple)):
  return type(obj)(masksecrets(x) for x in obj)
 if isinstance(obj, str):
  return re.sub(r"""(['"]?[A-Za-z_]*(?:pass|token|chappas|secret)[A-Za-z_]*['"]?\s*[:=]\s*)(['"])[^'"]*\2""", r"\1\2****\2", obj, flags=re.I)
 return obj

def sendhost(host, req, que, frmhst, port=5672):
 with open('/root/sendhostparam','a') as f:
  # QC-FIX F-042: no body at all (secrets in command lists are positional, masksecrets cannot see them)
  try:
   rtype = str(mtuple(str(req)).get('req', '?'))
  except Exception:
   rtype = '?'
  f.write(host+' req='+rtype+' '+str(len(str(req)))+'chars '+str(que)+' '+str(frmhst)+'\n')
# Check if the file needs to be pruned
 with open('/root/sendhostparam', 'r') as f:
        lines = f.readlines()

 if len(lines) > 30:
        # Keep only the last 30 lines
        with open('/root/sendhostparam', 'w') as f:
            f.writelines(lines[-30:])
# creds=pika.PlainCredentials('rabb_'+frmhst,'YousefNadody')
 creds=pika.PlainCredentials('rabb_Mezo','YousefNadody')
 param=pika.ConnectionParameters(host, port, '/', creds)
 conn=pika.BlockingConnection(param)
 chann=conn.channel()
 chann.basic_publish(exchange='',routing_key=que, body=str(req))
 conn.close()
if __name__ == "__main__":
 import sys
 if len(sys.argv) < 2:
    import os
    host='10.11.11.250' if (os.path.exists('/.dockerenv') or os.path.isdir('/sys/class/net/eth10')) else '10.11.11.100'
    req = {'req': 'Pumpthis', 'reply': ['/TopStor/VolumeCreateCIFS', '10.11.11.100', 'pdhcp1055322164', 'nf5', '1G', 'Everyone', '10.11.11.34', '24', 'active', 'admin', 'dhcp152953', 'admin']}
    que='recvreply'
    frmhst='dhcp152953'
    sendhost(host, req, que, frmhst)
 else:
    sendhost(*sys.argv[1:])
 
