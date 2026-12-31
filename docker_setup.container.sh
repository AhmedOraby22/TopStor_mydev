#!/usr/bin/sh
# --- NO-ARG FALLBACK ---
# If docker_setup.sh is invoked without any arguments, reset the
# network to its baked-in image state by running /TopStor/cleannw.sh
# before the rest of the setup proceeds. This keeps re-runs idempotent
# so a bare `docker_setup.sh` always lands on a known-clean network.
if [ "$#" -eq 0 ];
then
	echo "[docker_setup] no arguments supplied -> running /TopStor/cleannw.sh to clean the network"
	/TopStor/cleannw.sh
fi

# --- CRON IN THE CONTAINER ---
# The node image has crond but no /etc/pam.d/crond: PAM then falls back to "other" (pam_deny), every cron job dies at
# once (cronie logs "pid died, stat=1") and nothing scheduled ever ran -- the periodic snapshots (Snapshotnowhost via
# putcron.sh), the log cleaning ... Give crond its own permissive service file and restart it once.
if [ ! -f /etc/pam.d/crond ]
then
	printf '#%%PAM-1.0\nauth       required   pam_permit.so\naccount    required   pam_permit.so\nsession    required   pam_permit.so\n' > /etc/pam.d/crond
	pkill crond 2>/dev/null; sleep 1
	(setsid /usr/sbin/crond -n </dev/null >/dev/null 2>&1 &)
fi

# Enslave eth10 to bond0 as a real NM port profile (slave-eth10-to-bond0), so
# nmcli shows it. Call it only AFTER `nmcli conn up cmynode`/bond0 are up. The
# profile autoconnects, so later `nmcli conn up cmynode` calls by the app
# (iscsiwatchdog, cifs, nfs...) make NM recreate bond0 and re-enslave eth10 by
# itself. Idempotent: no-op if the profile is already active on eth10.
enslave_eth10_to_bond0() {
	[ -d /sys/class/net/bond0 ] || { echo "[!] enslave_eth10_to_bond0: bond0 does not exist" >&2; return 1; }
	if nmcli -t -f NAME,DEVICE,STATE conn show --active | grep -q '^slave-eth10-to-bond0:eth10:activated'; then
		return 0
	fi
	echo "[*] Enslaving eth10 to bond0 (NM profile slave-eth10-to-bond0)" >&2
	# The entrypoint left eth10 unmanaged so cleannw/cmynode deletes could not
	# take it down; hand it to NM now.
	nmcli device set eth10 managed yes 2>/dev/null
	nmcli conn delete slave-eth10-to-bond0 2>/dev/null
	nmcli conn add type bond ifname eth10 con-name slave-eth10-to-bond0 \
		master bond0 slave-type bond ipv4.method disabled ipv6.method disabled
	nmcli conn up slave-eth10-to-bond0
	if nmcli -t -f NAME,DEVICE,STATE conn show --active | grep -q '^slave-eth10-to-bond0:eth10:activated' \
	   && grep -qw eth10 /sys/class/net/bond0/bonding/slaves 2>/dev/null; then
		echo "[*] eth10 is now a slave of bond0 (nmcli: slave-eth10-to-bond0 active)" >&2
	else
		echo "[!] enslave_eth10_to_bond0 FAILED: slave-eth10-to-bond0 is not active on eth10" >&2
		return 1
	fi
}

# --- HOSTNAME RESOLVER ---
# Keep /etc/hosts in sync with whatever hostname this script just assigned.
# Without this, services that resolve the node name via the container
# hostname (RabbitMQ's Erlang distribution is the canonical offender — it
# fails with "TCP connection succeeded but Erlang distribution failed"
# because the broker was started under the *previous* hostname while the
# init/local branch later randomised the hostname to a dhcpNNNNNN form).
# Idempotent: no-op if 127.0.0.1 <h> is already present.
resolve_local_host () {
	local h="$1"
	[ -z "$h" ] && return 0
	grep -qE "^127\.0\.0\.1[[:space:]]+${h}([[:space:]]|$)" /etc/hosts \
		|| echo "127.0.0.1 $h" >> /etc/hosts
}

# clean up logical connections before proceeding
#nmcli -t -f NAME conn show | grep -E '(node|cluster)' | while read -r conn; do
#    echo "[*] Deleting old logical connection: $conn"
#    nmcli conn delete "$conn"
#done

# --- CALL BOND RECONCILATION SCRIPT ---
bonds=$(/TopStor/reconcile_bonds.sh | tr -d '\r')
read -r nmbond cmbond dbond dbond <<< $bonds
echo "After bonds reconcilation:"
echo "    bonds: $bonds"
echo "    Node Device: $nmbond"
echo "    Cluster Device: $cmbond"
echo "    Data1 Device: $dbond"
echo "    Data2 Device: $dbond"

#modprobe bnx2
#modprobe hpsa 
modprobe target_core_mod iscsi_target_mod target_core_iblock 
#systemctl restart NetworkManager
myclusterf='/topstorwebetc/mycluster'
mynodef='/topstorwebetc/mynode'
hostname=`cat /root/myhostname`
hostname $hostname
echo $hostname > /etc/hostname
resolve_local_host "$hostname"
myhost=`hostname`
firewall-cmd --permanent --add-service={nfs,rpc-bind,mountd}
firewall-cmd --permanent --add-port=5672/tcp
firewall-cmd --permanent --add-port=5672/udp
firewall-cmd --permanent --add-port=137/tcp
firewall-cmd --permanent --add-port=137/udp
firewall-cmd --permanent --add-port=138/tcp
firewall-cmd --permanent --add-port=138/udp
firewall-cmd --permanent --add-port=139/tcp
firewall-cmd --permanent --add-port=139/udp
firewall-cmd --permanent --add-port=445/tcp
firewall-cmd --permanent --add-port=445/udp
firewall-cmd --permanent --add-port=389/tcp
firewall-cmd --permanent --add-port=389/udp
firewall-cmd --permanent --add-port=88/tcp
firewall-cmd --permanent --add-port=88/udp
firewall-cmd  --permanent --add-port=2381-2481/tcp
firewall-cmd  --permanent --add-port=2381-2481/udp
firewall-cmd --reload
#systemctl stop nfs-server
#systemctl  disable nfs-server
cat /etc/ssh/sshd_config | grep Gateway | grep yes 
if [ $? -ne 0 ];
then
	echo GatewayPorts yes >> /etc/ssh/sshd_config
fi
cmdline=$@
order=`cat /root/nodeconfigured`
echo l$order | grep  reset
if [ $? -eq 0 ];
then 
	cmdline='reset'
	cp /TopStordata/ports /root/
	cp /TopStordata/bootdiskf /root/
	rm -rf /TopStordata/*
	cp /root/ports /TopStordata/
	rm -rf /root/ports
	cp /root/bootdiskf /TopStordata/
	rm -rf /root/bootdiskf
	echo no > /root/nodeconfigured
	rm -rf /dev/disk
	mkdir -p /dev/disk/by-id
fi

mypid='/TopStordata/diskchange'
echo stop stop stop stop > $mypid
cp /TopStor/101-qstor.rules /usr/lib/udev/rules.d/
udevadm control -R
sed -i 's/\=enforcing/\=disabled/g' /etc/selinux/config
echo '# init' > /etc/exports
rm -rf /TopStordata/exportip.*
echo ${myhost}$cmdline | grep reboot
if [ $? -ne 0 ];
then
	echo $myhost and $cmdline
	nmcli conn up mynode
	enslave_eth10_to_bond0
	hostname $hostname
	echo $hostname > /etc/hostname
	resolve_local_host "$hostname"
	# NOT "zpool export -a": in the container flavour all nodes share one kernel, so -a would export the pools of the
	# other nodes too -- and on a pool that is suspended (its owner container was removed) the export never returns
	# and holds ZFS's global lock: after that every zpool/zfs command on the host hangs until it is rebooted
	# (it happened on 2026-10-07).  Export only pools this node owns and that are healthy.
	for mypool in `/pace/cpoolowner.sh mine $(hostname) 2>/dev/null`
	do
		case "`cat /proc/spl/kstat/zfs/$mypool/state 2>/dev/null`" in ONLINE|DEGRADED) zpool export $mypool ;; esac
	done
fi
# only this node's exports and those of nodes that are gone -- NOT clearconfig, which would wipe every running node's disk exports in the shared kernel
/TopStor/cleanlioscoped.sh
targetcli saveconfig
/TopStor/cleanlioluns.sh
# The entrypoint needs the image-baked bond profiles to autoconnect at the next boot: NM creates bond0
# from them and the entrypoint renames it to eth10. cleannw.sh turns autoconnect off during a run and a
# normal run re-adds cmynode with it on, but the early container reboots below leave it off, so the
# next start had no eth10 (and the next docker_setup.sh hung waiting for etcd).
restore_bond_autoconnect() {
	for c in cmynode clusterstub; do
		nmcli conn modify "$c" connection.autoconnect yes 2>/dev/null || true
	done
}
mkdir -p /dev/disk/by-id/
echo ${myhost}$cmdline | egrep 'init|local'
if [ $? -eq 0 ];
then
	myhost='dhcp'`echo $RANDOM$RANDOM | cut -c -6`
	hostname $myhost
	echo $myhost > /etc/hostname
	resolve_local_host "$myhost"
	echo $myhost >  /root/myhostname
	echo frstreboot > /root/hostname
	echo InitiatorName=iqn.1994-05.com.redhat:$myhost > /etc/iscsi/initiatorname.iscsi
	# iscsid caches the InitiatorName from /etc/iscsi/initiatorname.iscsi
	# at startup; a fresh write alone is invisible to iscsid until we
	# restart it. The next line (resetdocker.sh; reboot.sh) is about to
	# reboot this container, so this restart is mostly belt-and-suspenders
	# for the brief window before the reboot (and covers the manual-recovery
	# path where the reboot is skipped).
	systemctl restart iscsid 2>/dev/null || /usr/local/sbin/start-iscsid.sh
	/TopStor/resetdocker.sh
	restore_bond_autoconnect
	/TopStor/reboot.sh
fi
cat /root/hostname | grep frstreboot
if [ $? -eq 0 ];
then
	echo $myhost > /root/hostname
	restore_bond_autoconnect
	/TopStor/reboot.sh
fi
echo l$cmdline | grep restart
if [ $? -eq 0 ];
then
	/TopStor/resetdocker.sh
fi
lencmdline=`echo $cmdline | wc -w`
if [ $lencmdline -ge 1 ];
then 
	echo $cmdline | egrep 'stop|reboot|reset'
	if [ $? -eq 0 ];
	then
		/TopStor/resetdocker.sh
		#/TopStor/reboot.sh
		#echo checking in reboot reset
		#exit
		echo $cmdline | grep reset
		if [ $? -eq 0 ];
		then
			rm -rf /root/node*
			rm  -rf /root/etcddata/* 
			echo yes | cp /TopStor/passwd /etc/
			echo yes | cp /TopStor/group /etc/
			echo reset > /root/nodestatus
			echo no_fromreset > /root/nodeconfigured
			systemctl start target
			/TopStor/cleanlioscoped.sh
			targetcli saveconfig 
			/TopStor/cleanlioluns.sh
			/TopStor/resetdocker.sh	
			nmcli conn up clusterstub 
			enslave_eth10_to_bond0
			nmcli conn delete mynode 
			nmcli conn delete mycluster 
			hostname localhost
			echo localhost  > /etc/hostname
			echo localhost  > /root/myhostname
			resolve_local_host localhost
			# if reset -> delete all nmcli conns
			#echo "$@" | grep -q "reset"
			#if [ $? -eq 0 ]; then
			#		nmcli -t -f NAME conn show | grep -Ev '^(docker0|lo|br-)' | while read -r conn; do
			#			nmcli conn delete "$conn"
			#				done
			#			fi

	fi
	echo $cmdline | egrep 'reboot|reset'
	if [ $? -eq 0 ];
	then
		restore_bond_autoconnect
		/TopStor/reboot.sh
	fi
	echo $cmdline | grep 'stop'
	if [ $? -eq 0 ];
	then
		echo hihihihihi
		exit
	fi
fi
echo $cmdline | grep restart 
if [ $? -ne 0 ];
then
	eth1=$1
fi
fi
if [ $# -ge 2 ];
then
	eth2=$1
fi

mynodedev=$nmbond
myclusterdev=$cmbond
data1dev=$dbond
data2dev=$dbond
setenforce 0
aliast='alias'
/TopStor/cleanlioscoped.sh
targetcli saveconfig
/TopStor/cleanlioluns.sh
#nmcli conn delete clusterstub 
#nmcli conn delete mynode 
#nmcli conn delete mycluster 
nmcli conn up mynode
enslave_eth10_to_bond0


# ──────────────────────────────────────────────────────────────────────
# eth10 (the image-baked kernel bond the entrypoint renamed from bond0)
# ends up owned by whichever image-baked bond connection won the
# boot-order race to activate before the entrypoint's rename ran — most
# often "cmynode", the SAME name this script uses below for its own,
# separate, dynamically-recreated node-addressing connection (see
# cleannw.sh's comments for the full baked-connection picture). Left
# alone, that name collision means the unconditional
# `nmcli conn delete cmynode` right after this silently destroys the
# eth10 kernel device. This step only renames that connection out of the
# way (and repoints its interface-name at the real device, eth10,
# instead of its stale configured "bond0") — it deliberately does NOT
# enslave it to bond0 yet, because bond0's owning connection ("mynode")
# still gets deleted and recreated further down this same script, which
# destroys and recreates the bond0 kernel device too; enslaving now
# would just get silently orphaned when that happens. The actual
# enslave step runs once bond0 has stopped churning, right before this
# script exits — see rescue_eth10_from_cmynode's twin, below. Idempotent.
rescue_eth10_from_cmynode() {
	[ -d /sys/class/net/eth10 ] || return 0
	local uuid
	uuid=$(nmcli -t -f NAME,UUID,DEVICE conn show 2>/dev/null | awk -F: '$3=="eth10"{print $2; exit}')
	if [ -z "$uuid" ]; then
		local u ifn
		for u in $(nmcli -t -f UUID conn show 2>/dev/null); do
			ifn=$(nmcli -g connection.interface-name conn show uuid "$u" 2>/dev/null)
			if [ "$ifn" = "eth10" ]; then uuid="$u"; break; fi
		done
	fi
	if [ -z "$uuid" ]; then
		echo "[!] rescue_eth10_from_cmynode: no NM connection owns eth10; leaving it alone." >&2
		return 0
	fi
	if [ "$(nmcli -g connection.id conn show uuid "$uuid" 2>/dev/null)" = "slave-eth10-to-bond0" ]; then
		return 0
	fi
	echo "[*] Rescuing eth10's connection (uuid=${uuid:0:8}) from the cmynode name collision" >&2
	nmcli conn modify uuid "$uuid" connection.id slave-eth10-to-bond0
	nmcli conn modify uuid "$uuid" connection.interface-name eth10
	nmcli conn up uuid "$uuid"
}
rescue_eth10_from_cmynode

nmcli conn delete cmynode
nmcli conn delete cmycluster
isinitn='S'`cat /root/nodeconfigured`
echo $isinitn | grep 'Syes'
if [ $? -ne 0 ];
then
	#mynode='10.11.11.244/24'
	isconf='no'
	ipaddr=`cat /root/newipaddr`
	ipaddrn=`echo 'S'$ipaddr | wc -c`
	if [ $ipaddrn -ge 5 ];
	then
		mynode=$ipaddr
	else
		x=$(( ( RANDOM % 40 )  + 3 ))
		mynode='10.11.11.'$x'/24'
	fi
	nmcli conn delete mynode
	nmcli conn add con-name mynode type bond ifname $mynodedev ip4 $mynode
	nmcli conn mynode up
	nmcli conn delete clusterstub
	nmcli conn add con-name clusterstub type bond ifname $myclusterdev ip4 169.168.12.12 
	#nmcli conn up clusterstub 

	enslave_eth10_to_bond0
	ping -w 3 10.11.11.250
	if [ $? -ne 0 ];
	then
		mycluster='10.11.11.250/24'
		isconf_prim='noyes'
		isprimary=1
		echo the ping didn\'t find the initial cluster 250 so I am primary
	else
		mycluster=$mynode
		isconf_prim='nono'
		isprimary=0
		echo the ping found the initial cluster so I will not be primary
	fi
	nmcli conn delete mycluster
	nmcli conn add con-name mycluster type bond ifname $myclusterdev ip4 $mycluster
else
	isconf='yes'
	ipaddr=`cat /root/newipaddr`
	ipaddrn=`echo 'S'$ipaddr | wc -c`
	if [ $ipaddrn -ge 5 ];
	then
		mynode=$ipaddr
		nmcli conn mod mynode connection.interface-name $mynodedev
		nmcli conn mod mynode ipv4.addresses $ipaddr
		nmcli conn up mynode 
		enslave_eth10_to_bond0

	else
		mynode=`nmcli conn show mynode | grep ipv4.addresses | awk '{print $2}'`
		if [ "$mynodedev" != "bond0" ]; then
			nmcli conn mod mynode connection.interface-name $mynodedev
			nmcli conn up mynode
			enslave_eth10_to_bond0
		fi
	fi

	caddr=`cat /root/newcaddr`
	caddrn=`echo 'S'$caddr | wc -c`
	if [ $caddrn -ge 5 ];
	then
		mycluster=$caddr
		nmcli conn mod mycluster connection.interface-name $myclusterdev
		nmcli conn mod mycluster ipv4.addresses $caddr
	else
		mycluster=`nmcli conn show mycluster | grep ipv4.addresses | awk '{print $2}'`
		if [ "$myclusterdev" != "bond0" ]; then
			nmcli conn mod mycluster connection.interface-name $myclusterdev
		fi
	fi
	myclusterip=`echo $mycluster | awk -F'/' '{print $1}'`
	mynodeip=`echo $mynode | awk -F'/' '{print $1}'`

	# Wait for node to be up
	ping -w 3 $mynodeip
	while [ $? -ne 0 ];
	do
		sleep 1
		ping -w 3 $mynodeip
	done 
	# now the port should be up--- or other wise comment out all the above block and uncomment the below sleep
	#sleep 20

	isconf_prim='yesno'
	isprimary=0
	enslave_eth10_to_bond0
	ping -w 3 $myclusterip 
	counter=`echo $RANDOM | cut -c -1`
	counter=$((counter+5))
	while [ $counter -ne 0 ];
	do
		echo counter=$counter
		ping -w 1 $myclusterip 
		if [ $? -eq 0 ];
		then
			counter=0
		else
			counter=$((counter-1))
			if [ $counter -eq 0 ];
			then
				isconf_prim='yesyes'
				isprimary=1
			fi
		fi
	done		
fi
myclusterip=`echo $mycluster | awk -F'/' '{print $1}'`
mynodeip=`echo $mynode | awk -F'/' '{print $1}'`
myip=$mynodeip
myhostip=$mynodeip
#/pace/zfsping.py $leaderip $myhost & disown #### it is in refreshdisown
echo $mynodedev | grep $myclusterdev
if [ $? -eq 0 ];
then
	case $isconf_prim in 
		nono)
			;;
		noyes)
			;;
		yesno)
			;;
		yesyes)
			;;
	esac
	if [ $isprimary -ne 0 ];
	then
		echo I am prmary
		nmcli conn delete cmynode 
		echo nmcli conn add con-name cmynode type bond ifname $mynodedev ip4 $mynode ip4 $mycluster
		nmcli conn add con-name cmynode type bond ifname $mynodedev ip4 $mynode ip4 $mycluster
	else
		echo I am a cluster node 
		nmcli conn delete cmynode 
		nmcli conn add con-name cmynode type bond ifname $mynodedev ip4 $mynode
	fi
else
	case $isconf_prim in 
		nono)
			;;
		noyes)
			;;
		yesno)
			;;
		yesyes)
			;;
	esac
	nmcli conn add con-name cmynode type bond ifname $mynodedev ip4 $mynode
	nmcli conn add con-name cmycluster type bond ifname $myclusterdev ip4 $mycluster
	if [ $isprimary -ne 0 ];
	then
		nmcli conn up cmycluster
		enslave_eth10_to_bond0
	fi

fi
echo adding cmynode
nmcli conn up cmynode
# test 680: this script brings cmynode up itself; NetworkManager must not auto-activate the saved profile at the next boot
# (an old leader re-activated the cluster ip for ~4 s next to the new leader: 11 s without .249 for the clients)
nmcli conn mod cmynode connection.autoconnect no 2>/dev/null
enslave_eth10_to_bond0
# Wait for node to be up
ping -w 3 $mynodeip
while [ $? -ne 0 ];
do
	sleep 1
	ping -w 3 $mynodeip
done 

if [[ $isconf == 'yes' ]];
then
	echo strting target
	systemctl start target
	echo starting iscsid
	systemctl start iscsid 
fi
echo starting docker containers
#systemctl start docker
newalias=`cat /root/newalias 2>/dev/null`
rm -rf /root/newalias
rm -rf /root/newipaddr
rm -rf /root/newcaddr
hostname $hostname
echo $hostname > /etc/hostname
resolve_local_host "$hostname"
docker run --rm -d --name software --hostname software --network intdns-net --ip 10.11.12.10 -p $mynodeip:9418:9418 -v /etc/localtime:/etc/localtime:ro -v /root/gitrepo/resolv.conf:/etc/resolv.conf:ro -v /root/gitrepo/git:/srv/git -v /TopStor/abdopuppet-entrypoint.sh:/usr/local/bin/entrypoint.sh:ro topstor/abdopuppet:latest
echo starting intdns
/TopStor/containerresolv.sh   # writes the intdns forward files before intdns starts (test 674)
docker run --rm --name intdns --hostname intdns --net intdns-net -e DNS_DOMAIN=qs.dom -e DNS_IP=10.11.12.7 -e LOG_QUERIES=true -itd --ip 10.11.12.7 -v /etc/localtime:/etc/localtime:ro -v /root/gitrepo/dnshosts:/etc/hosts -v /root/gitrepo/intdns-cluster.conf:/etc/dnsmasq.d/cluster.conf:ro -v /root/gitrepo/intdns-cluster.servers:/etc/dnsmasq.d/cluster.servers:ro moataznegm/quickstor:dns

docker run -d --name wetty   --rm -p $mynodeip:3000:3000 moataznegm/aiwork:wetty-patched --ssh-host=$mynodeip --ssh-user=root --base=/
leaderip=$myclusterip
if [ $isprimary -eq 1 ];
then
	etcd=$myclusterip
	leader=$myhost
else
	etcd=$mynodeip
	leader=`/pace/etcdget.py $myclusterip leader`
fi

/TopStor/containerresolv.sh   # containers: intdns 10.11.12.7, cluster DNS, search; intdns forwards the domain (test 673)
echo starting etcd 
docker run -itd --rm --name etcd --hostname etcd -v /etc/localtime:/etc/localtime:ro -v /root/gitrepo/resolv.conf:/etc/resolv.conf -p $etcd:2379:2379 -v /TopStor/:/TopStor -v /root/etcddata:/default.etcd --net intdns-net moataznegm/quickstor:etcd

echo starting etcdclient
docker run -itd --rm --name etcdclient --hostname etcdclient -v /etc/localtime:/etc/localtime:ro -v /root/gitrepo/resolv.conf:/etc/resolv.conf --net intdns-net -v /TopStor/:/TopStor -v /pace/:/pace moataznegm/quickstor:etcdclient

if [[ $isconf_prim == 'nono' ]];
then
	exit
fi
echo /TopStor/setipports.sh $myclusterip $leader $myhost sync
/TopStor/setipports.sh $myclusterip $leader $myhost sync

echo starting intstub 
docker run -itd --rm --privileged \
	-v /TopStor/smb.conf:/etc/samba/smb.conf:rw \
	-v /etc/:/hostetc/   \
	-v /root/gitrepo/resolv.conf:/etc/resolv.conf \
	-v /var/lib/samba/private:/var/lib/samba/private:rw \
	-v /TopStor/smbuser.sh:/root/smbuser.sh \
	--net intdns-net \
	--name intsmb --hostname intsmb moataznegm/quickstor:smb
docker exec intsmb sh /hostetc/VolumeCIFSupdate.sh
#docker run -d --rm --name rmq --hostname rmq  -v /root/gitrepo/resolv.conf:/etc/resolv.conf --net intdns-net -p $etcd:5672:5672 -v /TopStor/:/TopStor -v /pace/:/pace moataznegm/quickstor:rabbitmq 
echo starting rabbitmq 
systemctl start rabbitmq-server &
systemctl is-active rabbitmq-server
while [ $? -ne 0 ];
do
	sleep 1
	echo checking rabbitmq again
	systemctl is-active rabbitmq-server
done
rabbitmqctl add_user rabb_Mezo YousefNadody 2>/dev/null
rabbitmqctl set_permissions -p / rabb_Mezo ".*" ".*" ".*" 2>/dev/null
started=0
while [ $started -eq 0 ];
do
	echo waiting etcd to settle 
	docker logs etcd | grep 'successfully notified init daemon' 
	if [ $? -eq 0 ];
	then
		started=1
	else
		sleep 1
	fi
done
/TopStor/rabbitnodefix.sh
echo starting > /root/dockerlogs.txt
checkcluster='0'
echo hihi$checkcluster | grep $myclusterip
while [ $? -ne 0 ];
do
	sleep 1
	docker exec etcdclient /pace/etcdputlocal.py clusternodeip $mynodeip
	docker exec etcdclient /pace/etcdputlocal.py clusternode $myhost
	if [ $isprimary -eq 1 ];
	then
		echo initializing etcd params 
		echo docker exec etcdclient /pace/etcdput.py $myclusterip clusternode $myhost
		echo isprimary $isprimary >> /root/dockerlogs.txt
		/TopStor/etcdput.py $myclusterip ActivePartners/$myhost $mynodeip 
		/TopStor/etcdput.py $myclusterip leaderip $myclusterip 
		echo docker exec  etcdclient /TopStor/etcdput.py $myclusterip leaderip $myclusterip >> /root/dockerlogs.txt
		/TopStor/etcdput.py $myclusterip leader $myhost 
		/TopStor/etcdput.py $myclusterip nextlead/er 'None' 
		etcdip=$myculsterip

	else
		echo waiting for me to join the cluster 
		echo isprimaryin0 $isprimary >> /root/dockerlogs.txt
		/pace/etcdget.py $myclusterip Active --prefix | grep $myhost
		if [ $? -ne 0 ];
		then
			/TopStor/etcdput.py $myclusterip possible/$myhost $mynodeip 
			echo I joined the cluster
		fi
		stillpossible=1
		while [ $stillpossible -eq 1 ];
		do
			/TopStor/etcdget.py possible --prefix | grep $myhost
			if [ $? -ne 0 ];
			then
				stillpossible=0
			else
				sleep 2
				echo waiting for me to join the cluster 
			fi
		done
		etcdip=$mynodeip
		stamp=`date +%s%N`
	fi
	echo initializaing volume pool leader clsuternode data
	myalias=`docker exec etcdclient /pace/etcdgetlocal.py $aliast/$myhost`
	if [ -n "$newalias" ]; then myalias=$newalias; fi
	# test 678: '_1' is etcdget's "not found"; it was stored as the alias of a node without one (alias/<host> = _1 on
	# every node and in hosts/allinfo).  No alias of its own: keep the cluster's alias for this node, else its host name
	case "$myalias" in ''|_1|-1) myalias=`/pace/etcdget.py $myclusterip $aliast/$myhost`;; esac
	case "$myalias" in ''|_1|-1) myalias=$myhost;; esac
	docker exec etcdclient /pace/etcdputlocal.py $aliast/$myhost $myalias   # its own local copy too (it kept _1)
	leader=`/pace/etcdget.py $myclusterip leader`
	docker exec etcdclient /pace/etcdputlocal.py leader $leader 
	docker exec etcdclient /pace/etcdputlocal.py leaderip $myclusterip
	docker exec etcdclient /pace/etcdputlocal.py clusternode $myhost
	docker exec etcdclient /pace/etcddellocal.py sync/Snapperiod/initial $myhost request/$myhost 2>/dev/null
	# QC-FIX F-049: 'pool --prefix' also matched pooldeleting/ (the guards of deleted pools, kept 30 days by
	# poolguard): after a start of both nodes the guards were gone and a guarded pool could be imported again.
	# They are kept: read before the delete and put back after it.
	qcguards=`docker exec etcdclient python3 -c 'import sys; sys.path.insert(0,"/TopStor")
	from etcdgetlocalpy import etcdget as g
	for x in g("pooldeleting/","--prefix"):
	 isinstance(x,(tuple,list)) and len(x)==2 and str(x[0]).startswith("pooldeleting/") and print(x[0], x[1])' 2>/dev/null`
	docker exec etcdclient /pace/etcddellocal.py pool --prefix 2>/dev/null
	echo "$qcguards" | grep "^pooldeleting/" | while read qk qv; do [ -n "$qk" ] && [ -n "$qv" ] && docker exec etcdclient /pace/etcdputlocal.py $qk $qv >/dev/null 2>&1; done
	docker exec etcdclient /pace/etcddellocal.py volume --prefix 2>/dev/null
	docker exec etcdclient /pace/etcddellocal.py sync/pool Add_ 2>/dev/null
	docker exec etcdclient /pace/etcddellocal.py sync/pool Del_ 2>/dev/null
	docker exec etcdclient /pace/etcddellocal.py sync/volume Add_ 2>/dev/null
	docker exec etcdclient /pace/etcddellocal.py sync/volume Del_ 2>/dev/null
	# test 678 step 2: the local pool/volume keys were just deleted, but this node's done marks of the initial sync requests
	# (sync/<x>/initial/request/<me>) were still there from an earlier start: a returning follower got no pools/ or volumes/
	# keys again.  Its marks go, so it copies them anew.
	[ "$isprimary" -eq 0 ] 2>/dev/null && { /pace/etcddel.py $myclusterip sync/pool /initial/request/$myhost; /pace/etcddel.py $myclusterip sync/volume /initial/request/$myhost; }   # only these (test 679: all of them made the first pass ~35 min)
	/pace/etcdput.py $myclusterip $aliast/$myhost $myalias
	#/TopStor/syncq.py $myclusterip $myhost 2>/root/syncqerror
	stamp=`date +%s%N`
	myalias=`echo $myalias | sed 's/\_/\:\:\:/g'`
	/pace/etcddel.py $myclusterip sync/$aliast/Add_${myhost} --prefix
	if [ $isprimary -ne 0 ];
	then
		/pace/etcddel.py $myclusterip ready --prefix
		/pace/etcddel.py $myclusterip sync/ready/Add --prefix
	else
		/pace/etcddel.py $mynodeip ready --prefix
		/TopStor/activepoolsync.py

	fi		
	/pace/etcdput.py $myclusterip sync/$aliast/Add_${myhost}_$myalias/request ${aliast}_$stamp.
	/pace/etcdput.py $myclusterip sync/$aliast/Add_${myhost}_$myalias/request/$myhost ${aliast}_$stamp.
	/pace/etcdput.py $myclusterip sync/$aliast/Add_${myhost}_$myalias/request/$leader ${aliast}_$stamp.
	issync=`/pace/etcdget.py $myclusterip sync initial`initial
	/pace/checksyncs.py restetcd $myclusterip $myhost >/dev/null
	echo $issync | grep $myhost
	if [ $? -eq 0 ];
	then
		echo syncrequests only
		echo row 262 checksync init >> /root/checksync
		/pace/checksyncs.py syncrequest $myclusterip $myhost $myip >/dev/null 2>&1 & disown
	else
		echo have to syncall
		echo row 266 checksync init >> /root/checksync
		/pace/checksyncs.py syncall $myclusterip $myhost $myip >/dev/null 2>&1 & disown
	fi
	checkcluster=`docker exec etcdclient /TopStor/etcdgetlocal.py leaderip`
	echo $checkcluster >> /root/dockerlogs.txt
	echo hihi$checkcluster | grep $myclusterip
done
#############################3
/TopStor/etcddel.py $etcd pools --prefix 
/TopStor/etcddel.py $etcd sync/pools --prefix 
/TopStor/etcddel.py $etcd volume --prefix 
/TopStor/etcddel.py $etcd sync/volume --prefix 
/TopStor/etcdput.py $etcd mynodeip $mynodeip 
/TopStor/etcdput.py $etcd mynode $myhost 
/TopStor/etcdput.py $etcd leaderip $myclusterip 
/TopStor/etcdput.py $etcd isprimary $isprimary 
/TopStor/putEthernetPorts.py $myclusterip $leader $myhost

isreset=`cat /root/nodestatus`
echo ${isreset}$isprimary | grep reset1
if [ $? -eq 0 ];
then
	echo initializing admin user
	docker exec etcdclient /TopStor/UnixsetUser.py $myclusterip `hostname` admin tmatem
	/TopStor/UnixAddGroup $etcd Everyone usersNoUser admin
	echo runningnode > /root/nodestatus
fi
#rm -rf /TopStor/key/adminfixed.gpg && cp /TopStor/factory/factoryadmin /TopStor/key/adminfixed.gpg
if [ $isprimary -eq 1 ];
then
	echo adding all sync inits as I am primary
	echo docker exec etcdclient /pace/checksyncs.py syncinit $etcd
	echo row 293 checksync init >> /root/checksync
	/pace/checksyncs.py syncinit $etcd $myhost >/dev/null 2>&1 & disown 
fi
/TopStor/etcdput.py $etcd ready/$myhost $mynodeip 

templhttp='/TopStor/httpd_template.conf'
rm -rf /TopStordata/httpd.conf
cp /TopStor/httpd.conf /TopStordata/
shttpdf='/TopStordata/httpd.conf'
docker rm -f httpd 2>/dev/null
docker rm -f flask 2>/dev/null
docker rm -f react-dev-ui 2>/dev/null
rm -rf $httpdf
echo docker exec etcdclient /TopStor/etcdput.py $myclusterip ready/$myhost $mynodeip 
/TopStor/etcdput.py $myclusterip ready/$myhost $mynodeip 
echo InitiatorName=iqn.1994-05.com.redhat:$myhost > /etc/iscsi/initiatorname.iscsi
# Reload iscsid so the freshly-written InitiatorName takes effect NOW,
# not on the next container restart. iscsiadm talks to iscsid via its
# AF_UNIX management socket; iscsid has the name cached in memory from
# startup and ignores file changes until restarted.
#systemctl restart iscsid 2>/dev/null || /usr/local/sbin/start-iscsid.sh
echo 'lllllllllllllllllllllllllllllllllllllllllllllllllll'
lsscsi -is
ip a | grep bond
echo 'lllllllllllllllllllllllllllllllllllllllllllllllllll'
/pace/cdiskref.sh $leader $myclusterip $myhost $mynodeip 
echo /pace/cdiskref.sh $leader $myclusterip $myhost $mynodeip 
/TopStor/etcdput.py $myclusterip ActivePartners/$myhost $mynodeip 
stamp=`date +%s%N`
/pace/etcddel.py $myclusterip sync/ready/Add_${myhost} --prefix
/pace/etcddel.py $myclusterip sync/ActivePartners/Add_${myhost} --prefix
/TopStor/etcdput.py $myclusterip sync/ready/Add_${myhost}_$mynodeip/request ready_$stamp
/TopStor/etcdput.py $myclusterip sync/ready/Add_${myhost}_$mynodeip/request/$leader ready_$stamp
/TopStor/etcdput.py $myclusterip sync/ActivePartners/Add_${myhost}_$mynodeip/request/$leader ready_$stamp
/TopStor/etcdput.py $myclusterip sync/ActivePartners/Add_${myhost}_$mynodeip/request ActivePartners_$stamp
echo running iscsi watchdog daemon
/TopStor/etcddel.py $myclusterip rebootme $myhost
if [ $isprimary -ne 0 ];
then
	/pace/etcddel.py $myclusterip sync/ready/Add_${myhost} --prefix
	/pace/etcddel.py $myclusterip pools --prefix
	/pace/etcddel.py $myclusterip hosts --prefix
	/pace/etcddel.py $myclusterip vol  --prefix
	/pace/etcddel.py $myclusterip list --prefix
else
	/TopStor/etcddel.py $etcd rebootme $myhost
	# nextlead/er is not set here any more: the leader names the next leader when it sees this node ready
	# (pace/heartbeat.py leadernextlead) and posts the sync, so every node gets the same '<host>/<ip>'.
fi
#/TopStor/etcddel.py $myclusterip sync/diskref --prefix
#/TopStor/etcdput.py $myclusterip sync/diskref/add_add_add______/request diskref_$stamp
#/pace/diskref.sh $leader $myclusterip $myhost $mynodeip >/dev/null & disown 
cd /TopStor/
if [ $isprimary -ne 1 ];
then
	leaderversion=`/TopStor/etcdget.py $myclusterip cversion/$leader | sed 's/-[^-]*$//'`   # '<branch>-<commit>': drop the commit only, branch names have dashes
	myversion=`/TopStor/etcdget.py $myclusterip cversion/$myhost | sed 's/-[^-]*$//'`
	echo c$leaderversion | grep c$myversion 
	if [ $? -ne 0 ];
	then
		/TopStor/cmyrepopull.sh $leaderversion	
	fi 
else
	cd /TopStor/
	BRANCH_NAME=$(git rev-parse --abbrev-ref HEAD)  # Get the current branch name
	/TopStor/cmyrepopush.sh $BRANCH_NAME & disown
fi
echo I a hhhhhhhhhhhhhhhhhhhhhhhhere
#if [ $isprimary -ne 0 ];
#then
/pace/checksyncs.py syncrequest $myclusterip $myhost >/dev/null 2>&1 & disown 
#/TopStor/etcddel.py $myclusterip sync/diskref --prefix
#/TopStor/etcdput.py $myclusterip sync/diskref/add_add_add______/request diskref_$stamp
#fi
/TopStor/etcdput.py $etcd refreshdisown/$myhost yes 
echo /TopStor/etcdput.py $etcd refreshdisown/$myhost yes 

/TopStor/refreshdisown.sh >/dev/null 2>&1 & disown 

#/pace/diskref.sh $leader $leaderip $myhost $myhostip & disown
/pace/rebootmeplslooper.sh $myclusterip $myhost >/dev/null 2>&1 & disown 
#/TopStor/receivereplylooper.sh & disown
#/TopStor/iscsiwatchdoglooper.sh $mynodeip $myhost & disown 
/pace/heartbeatlooper.sh >/dev/null 2>&1 & disown 
#/pace/updateconfiglooper.sh $myclusterip $myhost & disown
stamp=`date +%s%N`
/TopStor/etcddel.py $myclusterip rebootwait/$myhost
/TopStor/etcddel.py $myclusterip sync/ready $myhost 
/TopStor/etcdput.py $myclusterip ready/$myhost $mynodeip
if [ $isprimary -ne 1 ];
then
	/TopStor/etcdput.py $mynodeip ready/$myhost $mynodeip 2>/dev/null
	/pace/etcdsync.py $myclusterip $mynodeip ready ready 2>/dev/null
	/pace/etcdsync.py $myclusterip $mynodeip Active Active 2>/dev/null
fi
/TopStor/etcdput.py $myclusterip sync/ready/Add_${myhost}_$mynodeip/request ready_$stamp 
/TopStor/etcdput.py $myclusterip sync/ready/Add_${myhost}_$mynodeip/request/$leader ready_$stamp 
#/pace/diskchange.sh add initial disk >/dev/null  & disown
rm -rf /promgraf/grafana.db
mkdir /promgraf
cp -p /TopStor/grafana.db /promgraf/
echo /TopStor/getcversion.sh $myclusterip $leader $myhost >/dev/null & disown
/TopStor/getcversion.sh $myclusterip $leader $myhost >/dev/null 2>&1 & disown
if [ $isprimary -ne 0 ];
then
	echo I am hhhhhhhhhhhhhhhhhhhhhhinnhgjjjjhhhhhhhhhhhhhere
	cp $templhttp $shttpdf
	sed -i "s/MYCLUSTERH/$myclusterip/g" $shttpdf
	sed -i "s/MYCLUSTER/$myclusterip/g" $shttpdf
	mkdir -p /topstorweb/build_react
	# Build the React UI only when /TopStor is at a commit not built yet: an empty
	# marker file in /TopStordata is named after the last 10 chars of the commit.
	# The repo's src is mounted over the image's baked-in one so pulled changes
	# are what gets built.
	reactcommit=`git -C /TopStor rev-parse HEAD 2>/dev/null`
	reactmark=${reactcommit: -10}
	if [ -n "uibuilt_$reactmark" ] && [ -e /TopStordata/uibuilt_$reactmark ] && [ -s /topstorweb/build_react/index.html ]; then
		echo React UI already built for commit ...$reactmark -- skipping build
	else
		echo building React UI into /topstorweb/build_react
		docker run --rm -v /topstorweb/src:/app/src -v /topstorweb/public:/app/public -v /topstorweb/index.html:/app/index.html -v /topstorweb/vite.config.js:/app/vite.config.js -v /topstorweb/tailwind.config.js:/app/tailwind.config.js -v /topstorweb/postcss.config.js:/app/postcss.config.js -v /topstorweb/build_react:/app/build_react quickstor-ui:latest npm run build \
			&& [ -n "$reactmark" ] && rm -rf /TopStordata/uibuilt* && touch /TopStordata/uibuilt_$reactmark
	fi
	# httpd.conf points SSLCertificateFile at topstorwebetc/TopStor.crt; without
	# it httpd exits at start (and --rm removes it). Provide the repo's cert.
	mkdir -p /root/topstorwebetc
	[ -s /root/topstorwebetc/TopStor.crt ] || cp -p /TopStor/topstorwebetc/TopStor.crt /TopStor/topstorwebetc/TopStor.key /root/topstorwebetc/
	echo running httpd
	docker run --rm --name httpd --hostname shttpd --net intdns-net -v /etc/localtime:/etc/localtime:ro -v /root/gitrepo/resolv.conf:/etc/resolv.conf -p $myclusterip:19999:19999 -p $myclusterip:81:81 -p 443:443 -v $shttpdf:/usr/local/apache2/conf/httpd.conf -v /root/topstorwebetc:/usr/local/apache2/topstorwebetc -v /topstorweb:/usr/local/apache2/htdocs/ -itd moataznegm/quickstor:git
	docker run -itd --rm --name flask --hostname apisrv -v /etc/localtime:/etc/localtime:ro -v /pace/:/pace -v /pacedata/:/pacedata/ -v /root/gitrepo/resolv.conf:/etc/resolv.conf --net intdns-net -p $myclusterip:5001:5001 -v /TopStor/:/TopStor -v /TopStordata/:/TopStordata moataznegm/quickstor:flask3
	/TopStor/promserver.sh $myclusterip
fi
mydns=`/TopStor/etcdget.py $myclusterip dnsname/$myhost`
if [ -n "$mydns" ] && [ "$mydns" != "_1" ]; then
	nmcli conn modify cmynode ipv4.dns $mydns
	nmcli conn  up cmynode 
	enslave_eth10_to_bond0
fi

enslave_eth10_to_bond0

/TopStor/registerports.sh $myclusterip
setsid nohup /pace/fapilooper.sh >/dev/null 2>&1 </dev/null &
#nmcli con modify cmynode bond.options "mode=active-backup,miimon=100,fail_over_mac=1"
#nmcli conn down cmynode && nmcli conn up cmynode
docker rm -f promexport
docker run --rm -d -p $mynodeip:9100:9100 -v /proc:/proc -v /sys:/sys --name promexport prom/node-exporter
docker rm -f promcadvisor
docker run   --rm   --volume=/:/rootfs:ro   --volume=/var/run:/var/run:ro   --volume=/sys:/sys:ro   --volume=/var/lib/docker/:/var/lib/docker:ro   --volume=/dev/disk/:/dev/disk:ro   --publish=$mynodeip:9101:8080   --detach=true   --name=promcadvisor   --privileged   --device=/dev/kmsg   gcr.io/cadvisor/cadvisor

