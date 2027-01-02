#!/bin/bash
# cmynodeaddr.sh add <ip> [<bits>] [<caller path>] [<caller pid>]
# QSD5.352 r2 (test 2970 QX-367 step 2, F-066): after a share script (nfs.sh, cifs.sh, iscsi.sh) put its address on the node
# with shareaddr.sh, check that the address really is on the cmynode device. A take-over used to leave an address missing for
# minutes (QSD5.351: .163 missing ~10 minutes) with no trace of it. Up to 3 tries: an address that is there is logged
# "is on cmynode (try n)"; a missing one is logged "missing after try n", added again with shareaddr.sh and checked again after
# 2 s; after the third miss "FAILED after 3 tries" (exit 1). Every result is appended to /TopStordata/cmynodeaddr.log with
# the date, time, caller and try number (the callers drop this script's stdout).
# test 2986 QX-401 (F-073): the operation comes first; a wrong call changes nothing, answers rc 1 and (bad address) leaves the
# same line in the log
usage="usage: cmynodeaddr.sh add <ip> [<bits>] [<caller path>] [<caller pid>]"
[ "$1" = add ] || { echo "$usage"; exit 1; }
shift
ip=$1
bits=$2
# caller: the full path of the calling script (3rd argument) and its pid (4th; default the parent pid)
caller=${3:-`ps -o args= -p $PPID 2>/dev/null | awk '{print $2}'`}
callerpid=${4:-$PPID}
log=/TopStordata/cmynodeaddr.log
if ! echo "$ip" | grep -Eq '^(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])(\.(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])){3}$';
then
 echo "cmynodeaddr: no address ($ip)"
 echo "`date '+%m/%d/%Y %T'` [${caller:-unknown}:$callerpid] cmynodeaddr: no address ($ip)" >> $log
 exit 1
fi
echo "$bits" | grep -Eq '^[0-9]{1,2}$' || bits=24
dev=`nmcli -g GENERAL.DEVICES conn show cmynode 2>/dev/null | cut -d, -f1`
[ -z "$dev" ] && dev=bond0
# test 2985 QX-399 (F-072): the log is kept small: a file above 1 MB is moved to cmynodeaddr.log.1 (one old file kept)
# before the next line is written
rotate() { sz=`stat -c %s $log 2>/dev/null || echo 0`; [ "$sz" -gt 1048576 ] && mv -f $log $log.1; }
# test 2983 QX-397 (F-071): one line per result, "<date> <time> [<caller path>:<pid>] cmynodeaddr: <ip>/<bits> <result>"
note() { rotate; echo "`date '+%m/%d/%Y %T'` [${caller:-unknown}:$callerpid] cmynodeaddr: $ip/$bits $* (dev $dev)" >> $log; echo "$ip/$bits $*"; }
for try in 1 2 3;
do
 if ip -o -4 addr show dev $dev 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | grep -qxF "$ip";
 then
  note "is on cmynode (try $try)"
  exit 0
 fi
 note "missing after try $try"
 [ $try -lt 3 ] && { /TopStor/shareaddr.sh add $ip $bits; sleep 2; }
done
note "FAILED after 3 tries"
exit 1
