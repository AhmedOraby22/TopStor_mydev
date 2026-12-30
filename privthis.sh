#!/bin/sh
export ETCDCTL_API=3
cd /TopStor
userpriv='/var/www/html/des20/Data/userpriv.txt';
userreq=` echo $@ | awk '{print $2}'`;
modpriv=` echo $@ | awk '{print $1}'`;
superuser='admin';
sysuser='system';
# QC-FIX F-020 (test 691 QX-092 step 2): an active write API key may run change calls (API-USER-GUIDE.md: fapi.py
# already refuses keys the never/read-only routes before anything is queued); a key has no usersinfo row, so its
# create/delete scripts exited silently. apikeys/<name> = access/status/created/...
keyrec=`docker exec etcdclient /TopStor/etcdgetlocal.py apikeys/$userreq 2>/dev/null`
if [[ $sysuser == $userreq || $superuser == $userreq ]];
then
  echo true;
elif [ -n "$userreq" ] && echo "$keyrec" | grep -q '^write/active/';
then
  echo true;
else
 userinfo=`docker exec etcdclient /TopStor/etcdgetlocal.py usersinfo/$userreq | awk -F"$modpriv" '{print $2}'`
 priv=`echo $userinfo | cut -c 2- |  awk -F'/' '{print $1}'`
 echo $priv | grep 'true' >/dev/null
 if [ $? -eq 0 ];
 then
   echo $priv;
 else
  echo 'false'
 fi
fi
