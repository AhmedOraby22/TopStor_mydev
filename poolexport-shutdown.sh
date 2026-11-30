#!/bin/sh
# poolexport-shutdown.sh: run by topstor-poolexport.service when the node shuts down (see the unit for why).
# 1. pace's loops that import pools (zfsping, heartbeat) are stopped by their exact PIDs, so an exported pool is not taken
#    back while the node goes down;
# 2. every imported pool is exported (forced, at most 90 s each); one that does not export in time is left to the kernel.
# Log: /root/poolexportlog (kept across the reboot).
log=/root/poolexportlog
echo "`date '+%F %T'` shutdown: pool export start" >> $log
for pat in '^/usr/bin/python3 /pace/zfsping.py' '^/usr/bin/python3 /pace/heartbeat.py'
do
  for pid in `pgrep -f "$pat"`
  do
    kill $pid 2>/dev/null && echo "`date '+%T'` stopped pid $pid ($pat)" >> $log
  done
done
sleep 1
# QSD5.410 (test 654 QX-055 step 2): the LIO block backstore of an iSCSI volume (zdN-<host>-<volume>) holds its zvol open,
# so 'zpool export' answered "pool is busy" and the pool went down imported. This host's backstores and the data targets on
# its own addresses are released first (pace/ciscsirelease.sh; never the :t1 disk targets); the new owner builds them again.
[ -x /pace/ciscsirelease.sh ] && /pace/ciscsirelease.sh && echo "`date '+%T'` iSCSI backstores released (ciscsirelease.sh)" >> $log
for pool in `/sbin/zpool list -H -o name 2>/dev/null`
do
  timeout 90 /sbin/zpool export -f $pool >> $log 2>&1
  rc=$?
  if [ $rc -eq 0 ]
  then
    echo "`date '+%T'` exported $pool" >> $log
  else
    echo "`date '+%T'` export of $pool failed or timed out (rc $rc)" >> $log
  fi
done
echo "`date '+%F %T'` shutdown: pool export done" >> $log
exit 0
