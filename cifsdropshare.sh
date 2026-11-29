#!/bin/sh
# cifsdropshare.sh <pool> <vol> <address>
# QSD5.403 (test 643 QX-044 step 4): take ONE share off its CIFS address without stopping the other shares of that address.
# volumes/config moving a share to another address (VolumeChangeCIFS) removed the whole address container and the address
# (VolumeDockerChange.py), although other shares still used it; the container was then rebuilt from a stale volume list and
# kept serving the moved share on the old address too. This is the in-place part of cifsremove.sh (test 643 step 3): the
# share's block is cut out of /TopStordata/smb.<address> on the same inode, the running container reloads its config and
# closes the share; only the last share takes the container and the address with it.
cd /TopStor
pool=$1
vol=$2
volip=$3
[ -n "$pool" ] && [ -n "$vol" ] && [ -n "$volip" ] || { echo "usage: cifsdropshare.sh <pool> <vol> <address>" >&2; exit 2; }
log=/root/cifsdropsharelog
exec 9>/tmp/cifsremove.${volip}.lock
flock -w 120 9
rm -rf /TopStordata/smb.${volip}.new
/TopStor/delblock.py start${vol}_only stop${vol}_only /TopStordata/smb.$volip  ;
rm -rf /TopStordata/smb.$vol
rm -rf /TopStordata/tempsmb.$volip
touch /TopStordata/smb.${volip}.new
cat /TopStordata/smb.${volip}.new > /TopStordata/smb.${volip}
rm -rf /TopStordata/smb.${volip}.new
cat /TopStordata/smb.${volip}
# the container of this address only (a name ending in -<address>: 10.11.11.15 must not find CIFS-10.11.11.156)
resname=`docker ps --format '{{.Names}}' | awk -v ip="-$volip" 'length($0) > length(ip) && substr($0, length($0)-length(ip)+1) == ip' | head -n 1`
echo `date +%T` $vol $volip container=$resname >> $log
grep start /TopStordata/smb.$volip | grep -q only
if [ $? -ne 0 ]
then 
  [ -n "$resname" ] && docker rm -f $resname
  # QSD5.337 (test 646): share address live via shareaddr.sh, no "nmcli conn up cmynode" (bond0 re-activation drops every address)
  /TopStor/shareaddr.sh del $volip
  rm -rf /TopStordata/smb.$volip;
  echo `date +%T` last share of $volip: container and address removed >> $log
else
  reloaded=0
  # the local-user share image (cifs.sh, moataznegm/quickstor:smb) runs smbd on /config/smb.conf; a domain member container
  # builds its own config at start and cannot reload it
  if [ -n "$resname" ] && docker exec $resname test -f /config/supervisord.conf
  then
    # a container started on an older copy of the file (another inode) gets the new content written into its own copy
    docker exec $resname cat /config/smb.conf | cmp -s - /TopStordata/smb.$volip
    if [ $? -ne 0 ]
    then
      docker exec -i $resname sh -c 'cat > /config/smb.conf' < /TopStordata/smb.$volip
      echo `date +%T` config copied into $resname >> $log
    fi
    try=0
    while [ $try -lt 10 ]
    do
      try=$((try+1))
      docker exec $resname smbcontrol all reload-config
      if [ $? -ne 0 ]
      then
        sleep 1
        continue
      fi
      reloaded=1
      docker exec $resname smbclient -L //127.0.0.1 -N -g 2>/dev/null | grep -q "^Disk|$vol|"
      if [ $? -ne 0 ]
      then
        break
      fi
      sleep 1
    done
    echo `date +%T` reload-config $resname reloaded=$reloaded tries=$try shares: `docker exec $resname smbclient -L //127.0.0.1 -N -g 2>/dev/null | grep '^Disk|' | cut -d'|' -f2` >> $log
    if [ $reloaded -eq 1 ]
    then
      docker exec $resname smbcontrol smbd close-share $vol
      docker exec $resname umount /$pool/$vol || docker exec $resname umount -l /$pool/$vol
    fi
  fi
  if [ $reloaded -eq 0 ]
  then
    # no container that can reload: VolumeCheck starts the address container once with the remaining shares (cifs.py)
    [ -n "$resname" ] && docker rm -f $resname
    echo `date +%T` no reload, $resname removed for VolumeCheck to re-create >> $log
  fi
fi
flock -u 9
exec 9>&-
