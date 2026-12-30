#!/usr/bin/python3
import sys, subprocess
from etcdput import etcdput as put
from etcdget import etcdget as get 
from etcddel import etcddel as dels
from logmsg import sendlog, initlog
from sendhost import sendhost
from privthis import privthis 
from time import time as stamp


def dosync(leader,sync,  *args):
  global leaderip
  dels(leaderip, 'sync',sync) 
  put(leaderip, *args)
  put(leaderip, args[0]+'/'+leader,args[1])
  return 

def initpartner(*args):
    global leader, leaderip, clusterip, myhost, myhostip, etcdip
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
    if myhost == leader:
        etcdip = leaderip
    else:
        etcdip = myhostip
    initlog(clusterip, myhost)

def delpartner(*bargs):
 global leader, leaderip, clusterip, myhost, myhostip, etcdip
 partner = bargs[0]
 issync = bargs[1]
 userreq = bargs[2]
 if (privthis(etcdip,'Replication',userreq) != 'true'):
  print('not authorized to add partner')
  return
 sendlog('Partner1003','info',userreq,partner)
 dels(etcdip,'Partner',partner)
 dels(etcdip,'repli',partner)
 dels(leaderip,'sync', partner)
 cmdline = '/TopStor/remotetunnelremove.sh  '+partner
 result = subprocess.run(cmdline.split(),stdout=subprocess.PIPE)
 if 'yes' not in issync:
  # SnapShotPeriodDelete takes a period id (QSD5.346): the partner name never matched and every delete logged Snap1044
  # (test 704, F-030); the partner's periods are the records Snapperiod/<type>/<pool>/<vol>/<id>/<partner>
  for rec in get(leaderip, 'Snapperiod', '--prefix'):
   if isinstance(rec, (tuple, list)) and str(rec[0]).endswith('/'+partner) and len(str(rec[0]).split('/')) >= 6:
    cmdline = '/TopStor/SnapShotPeriodDelete '+leaderip+' '+str(rec[0]).split('/')[4]+' '+'system'
    result = subprocess.run(cmdline.split(),stdout=subprocess.PIPE)
  stampit = str(stamp())
  dels(etcdip,'sync',partner)
  dels(etcdip,'repli',partner)
  dels(etcdip,'sync',partner.replace('_',':::'))
  put(leaderip, 'sync/Partnr/Del_'+partner.replace('_',':::')+':yes:'+userreq+'/request','Partnr_'+stampit)
  dosync(myhost,'Partnr_', 'sync/Partnr/Del_'+partner.replace('_',':::')+':yes:'+userreq+'/request','Partnr_'+stampit) 
 
 # PartnerAdd.py writes pushusers = <alias>/<clusterip> for a Receiver; it stayed after the delete (test 704, F-029)
 try:
  alias = partner.split('_')[0]
  pushed = get(leaderip, 'pushusers')
  if pushed and str(pushed[0]).startswith(alias+'/'):
   import os
   subprocess.run(['etcdctl', '--endpoints=http://'+leaderip+':2379', 'del', 'pushusers'], stdout=subprocess.PIPE,
                  env=dict(os.environ, ETCDCTL_API='3'), timeout=10)
 except Exception as e:
  print('pushusers not removed:', e)
 sendlog('Partner1004','info',userreq,partner)

if __name__=='__main__':
 initpartner('init')
 with open('/root/PartnerDel','w') as f:
    import json
    json.dump(sys.argv[1:], f)
 delpartner(*sys.argv[1:])
