#!/bin/sh
# smbuserfix.sh x <user> <password>: set a user's samba password inside a share container.
# QSD5.403 (test 643 QX-044 step 4): every share container of a node uses the same passdb (/var/lib/samba/private). This
# deleted the account first (smbpasswd -x) and added it again; when a new container ran it while another one used the
# database, the user was left as a disabled account with no password ([DU], "Password last set 0") on EVERY share of the
# node, and the caller's check (the user exists) passed. Now the password is set in place (smbpasswd -a adds or updates),
# the account is enabled, and the delete is only the fallback when the add itself fails.
x=`echo $@ | awk '{print $1}'`
username=`echo $@ | awk '{print $2}'`
userpass=`echo $@ | awk '{print $3}'`
# QSD5.417 (test 658 QX-059 finding): the password on the command line was visible in the node's process list
# (docker exec ... smbuserfix.sh x <user> <password>); the callers now send it on stdin, the argument stays accepted
[ -z "$userpass" ] && IFS= read -r userpass
( echo "$userpass"; echo "$userpass" ) | smbpasswd -s -a "$username"
if [ $? -ne 0 ]
then
  smbpasswd -x "$username"
  ( echo "$userpass"; echo "$userpass" ) | smbpasswd -s -a "$username"
fi
smbpasswd -e "$username"
