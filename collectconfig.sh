#!/bin/bash
cd /TopStor
rm -rf /TopStordata/*.zip
leader=$(/usr/bin/docker exec etcdclient /TopStor/etcdgetlocal.py leader)
leaderip=`docker exec etcdclient /TopStor/etcdgetlocal.py leaderip`
myhost=`docker exec etcdclient /TopStor/etcdgetlocal.py clusternode`
myhostip=`docker exec etcdclient /TopStor/etcdgetlocal.py clusternodeip`
echo $leader | grep $myhost
if [ $? -eq 0 ];
then
	etcdip=$leaderip
else
	etcdip=$myhostip
fi
echo '############################################################################################################################################'
echo node identities
echo myhost = $myhost
echo myhost ip = $myhostip
echo leader  = $leader 
echo clusterip = $leaderip
echo system version = `git show | grep commit`
echo '############################################################################################################################################'
echo Running containers
docker ps
echo '############################################################################################################################################'
echo Found disks
lsscsi -is | grep LIO
echo '############################################################################################################################################'
echo Found iscsi sessions in other nodes:
/pace/iscsirefresh.sh $etcdip `hostname`
echo '############################################################################################################################################'
echo Presented Luns to other nodes:
targetcli ls
echo '############################################################################################################################################'
echo Running local pools
zpool status
echo '############################################################################################################################################'
echo Not imported pools
zpool import 
echo '############################################################################################################################################'
echo Running local Volumes
zfs list -oname,used,avail,refer,creation
echo '############################################################################################################################################'
echo Running snapshots 
zfs list -t snapshot -oname,creation,used
echo '############################################################################################################################################'
echo Running important services
ps -ef | egrep 'zfsping|loop|iscsiwatch'
echo '############################################################################################################################################'
echo Running system services
systemctl status --no-pager
systemctl list-units --state=failed
echo '############################################################################################################################################'
echo admin status in registry:
./etcdget.py $leaderip user admin
echo '--------'
./etcdget.py $etcdip user admin 
echo '############################################################################################################################################'
echo Active Nodes  registry:
./etcdget.py $leaderip Active --prefix
echo '--------'
./etcdget.py $etcdip Active --prefix
echo '############################################################################################################################################'
echo Known running Nodes in the registry registry:
./etcdget.py $leaderip ready  --prefix
echo '--------'
./etcdget.py $etcdip ready  --prefix
echo '############################################################################################################################################'
echo Users sync between nodes:
./etcdget.py $leaderip user  --prefix | wc -l
echo '--------'
./etcdget.py $etcdip user --prefix | wc -l
echo '############################################################################################################################################'
echo Groups  sync between nodes:
./etcdget.py $leaderip group  --prefix | wc -l
echo '--------'
./etcdget.py $etcdip group --prefix | wc -l
echo '############################################################################################################################################'
echo Host device registry 
./etcdget.py $leaderip host  --prefix 
echo '############################################################################################################################################'
echo Pools identified in registry:
./etcdget.py $leaderip pool  --prefix 
echo '--------'
./etcdget.py $etcdip pool  --prefix 
echo '############################################################################################################################################'
echo Volumes identified in registry:
./etcdget.py $leaderip vol  --prefix 
echo '############################################################################################################################################'
echo Replication partners
./etcdget.py $leaderip Partner --prefix
echo '--------'
./etcdget.py $etcdip Partner  --prefix 
echo '############################################################################################################################################'
echo Known Replication Partners
./etcdget.py $etcdip repli --prefix
echo '############################################################################################################################################'
echo Active Tunnels
# a report only lists the tunnels: running activatetunnels.sh here (test 22) started tunnel loops on a non-leader node that kept this
# script's output pipe open, so collectconfig.py never ended and every later cluster command to that node queued behind it
ps -eo pid,args | egrep 'Rremote|Lremote' | grep -v egrep
echo '############################################################################################################################################'
echo sync request status
/pace/etcdget.py $leaderip sync --prefix | grep -v initial 
echo '############################################################################################################################################'
echo syncing result 
# test 2949 step 2 (F-054): this report ran a full '/pace/checksyncs.py syncrequest' pass here (it applies every pending sync;
# over 20 min on a loaded node). It runs inside the node's one-at-a-time command consumer (topstorrecvreply), so every later
# cluster command to the node (volume changes, log rows) waited behind the report. The syncrequest looper applies the syncs;
# the report only shows the state (the sync request status above and the insync flag).
echo isinsync: `timeout 20 docker exec etcdclient /TopStor/etcdgetlocal.py isinsync 2>/dev/null`
echo '############################################################################################################################################'
