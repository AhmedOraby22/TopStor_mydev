#!/bin/sh
export ETCDCTL_API=3
ipaddr=`echo $@ | awk '{print $1}'`
ipsubnet=`echo $@ | awk '{print $2}'`
# QSD5.337 (test 646): share address live via shareaddr.sh, no "nmcli conn up cmynode" (bond0 re-activation drops every address)
/TopStor/shareaddr.sh add $ipaddr $ipsubnet
# QSD5.352 r2 (test 2970 step 2, F-066): check the address is on cmynode (3 tries), every result in /TopStordata/cmynodeaddr.log
/TopStor/cmynodeaddr.sh add $ipaddr $ipsubnet /TopStor/nfs.sh $$ >/dev/null 2>&1
echo '# init' > /etc/exports
cat /TopStordata/exportip.* > /etc/exports
exportfs -r
