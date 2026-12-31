#!/usr/bin/python3
import sys, subprocess
from etcdput import etcdput as put
from etcdget import etcdget as get 
from etcddel import etcddel as dels
from logmsg import sendlog, initlog
from sendhost import sendhost
from privthis import privthis 
from time import time as stamp
#from replicatenow import syncpush, repliinit


def dosync(leader,sync,  *args):
  global leaderip
  dels(leaderip, 'sync',sync) 
  put(leaderip, *args)
  put(leaderip, args[0]+'/'+leader,args[1])
  return 

def initpartner(*args):
    global leader, leaderip, clusterip, myhost, myhostip
    if args[0] == 'init':
        cmdline='docker exec etcdclient /TopStor/etcdgetlocal.py leader'
        leader=subprocess.run(cmdline.split(),stdout=subprocess.PIPE).stdout.decode('utf-8').replace('\n','').replace(' ','')
        cmdline='docker exec etcdclient /TopStor/etcdgetlocal.py leaderip'
        leaderip=subprocess.run(cmdline.split(),stdout=subprocess.PIPE).stdout.decode('utf-8').replace('\n','').replace(' ','')
        cmdline='docker exec etcdclient /TopStor/etcdgetlocal.py clusternode'
        myhost=subprocess.run(cmdline.split(),stdout=subprocess.PIPE).stdout.decode('utf-8').replace('\n','').replace(' ','')
        cmdline='docker exec etcdclient /TopStor/etcdgetlocal.py clusternodeip'
        myhostip=subprocess.run(cmdline.split(),stdout=subprocess.PIPE).stdout.decode('utf-8').replace('\n','').replace(' ','')
    else:
        leader = args[0]
        leaderip = args[1]
        myhost = args[2]
        myhostip = args[3]
    clusterip = leaderip 
    initlog(clusterip, myhost)

def partner_unreachable(partnerip, repliport):
 """'' when the partner looks like a TopStor cluster, otherwise the reason."""
 import socket, os
 try:
  socket.create_connection((partnerip, int(repliport)), 5).close()
 except Exception as e:
  return 'no answer on port '+str(repliport)+': '+str(e)
 env = dict(os.environ, ETCDCTL_API='3')
 try:
  r = subprocess.run(['etcdctl', '--endpoints=http://'+partnerip+':2379', '--dial-timeout=3s', '--command-timeout=4s',
                      'get', 'ready', '--prefix', '--keys-only'], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     timeout=10, env=env)
 except Exception as e:
  return 'no cluster answer: '+str(e)
 if r.returncode != 0 or 'ready/' not in r.stdout.decode('utf-8', 'replace'):
  return 'no ready node in the partner cluster'
 return ''

def addpartner(*bargs):
 global leader, leaderip, clusterip, myhost, myhostip
 if myhost == leader:
    etcd = leaderip
 else:
    etcd = myhostip
 partnerip = bargs[0]
 partneralias = bargs[1].replace('_','').replace('/',':::')
 replitype = bargs[2]
 repliport = bargs[3]
 phrase = bargs[4]
 userreq = bargs[5]
 init = bargs[6]
 if (privthis(etcd,'Replication',userreq) != 'true'):
  print('not authorized to add partner')
  return
 sendlog('Partner1000','info',userreq,partneralias,replitype)
 #repliinit(leaderip,leader, etcd)
 if 'init' in init:
  # QX-105 (user ruling #7): the add always answered success, also for an unreachable or a wrong target; now the partner
  # must answer on its replication port and its etcd must list a ready node (replication reads ready/ there), or the add
  # fails with Partner1fa2 and nothing is stored
  why = partner_unreachable(partnerip, repliport)
  if why:
   print('partner check failed:', why)
   sendlog('Partner1fa2','error',userreq,partneralias,replitype)
   return
  put(leaderip, 'Partner/'+partneralias+'_'+replitype , partnerip+'/'+replitype+'/'+str(repliport)+'/'+phrase) 
  dosync(myhost,'Partnr_str_', 'sync/Partnr/Add_'+partneralias+':::'+replitype+'_'+partnerip+'::'+replitype+'::'+str(repliport)+'::'+phrase+'/request','Partnr_str_'+str(stamp())) 
 if 'Sender' not in replitype:
  #syncpush(partneralias+'_'+replitype,userreq) 
  put(leaderip, 'pushusers',partneralias+'/'+clusterip)
 sendlog('Partner1002','info',userreq,partneralias,replitype)
 

if __name__=='__main__':
 initpartner('init')
 with open('/root/PartnerAdd','w') as f:
    #import json
    #json.dump(sys.argv[1:], f)
    # QC-FIX F-041: argv[5] is the partner pass
    f.write(' '.join(a if i != 5 else '****' for i, a in enumerate(sys.argv)))
 addpartner(*sys.argv[1:])
