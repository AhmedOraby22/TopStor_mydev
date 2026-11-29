#!/usr/bin/python3
import sys, subprocess, os
from logmsg import sendlog, initlog
from etcdput import etcdput as put
from etcdget import etcdget as get 
from etcddel import etcddel as dels
from time import time as stamp, sleep


def waitonline(pool, disk, most=180):
  # QX-035 step 3: right after `zpool online` the disk is UNAVAIL for ~10 s while the kernel re-reads it; offlinethis/<pool>
  # was deleted at once, so the spare logic (pace/selectspare.py solvedegradedraid) took the disk for faulty and replaced it
  # by a dm stub. The key now stays until zpool status shows the disk ONLINE and no resilver runs (at most `most` s).
  end = stamp() + most
  while stamp() < end:
    out = subprocess.run(['zpool', 'status', pool], capture_output=True).stdout.decode()
    lines = [l.split() for l in out.split('\n') if disk in l]
    if lines and len(lines[0]) > 1 and lines[0][1] == 'ONLINE' and 'resilver in progress' not in out \
       and 'resilvering' not in out:
      return True
    sleep(3)
  return False


def clearlater(pool, disk, most):
  # the caller (actionreply.py Pumpthis) waits for this script, so the wait runs in a detached child
  pid = os.fork()
  if pid > 0:
    os.waitpid(pid, 0)
    return
  os.setsid()
  if os.fork() > 0:
    os._exit(0)
  # let go of the caller's stdout pipe, or subprocess.run in the caller waits for this child too
  nul = os.open(os.devnull, os.O_RDWR)
  for fd in (0, 1, 2):
    os.dup2(nul, fd)
  try:
    waitonline(pool, disk, most)
    dels(leaderip, 'offlinethis/'+pool)
  finally:
    os._exit(0)


def dosync(sync,  *args):
  global leaderip, leader
  dels(leaderip, 'sync',sync)
  put(leaderip, *args)
  put(leaderip, args[0]+'/'+leader,args[1])
  return

def control(*argv):
    global leaderip, leader
    myhost = argv[0]
    leaderip = argv[2]
    user = argv[1]
    action = argv[3]
    pool = argv[4]
    disk = argv[5]
    newdisk = argv[6] if len(argv) > 6 and argv[6] not in ('', 'none', '_') else ''
    exception = get(leaderip, 'offlinethis','--prefix')
    initlog(leaderip,myhost)
    # QX-035 step 5: a second offline in a pool that already has a disk offline was dropped with no message; it is
    # refused with Dist12 (a mirror would lose its last copy)
    if pool in str(exception) and 'offline' in action:
        sendlog('Dist12', 'error', user, pool, disk)
        return
    stampit = str(stamp())
    cmdline='docker exec etcdclient /TopStor/etcdgetlocal.py leader'
    leader=subprocess.run(cmdline.split(),stdout=subprocess.PIPE).stdout.decode('utf-8').replace('\n','').replace(' ','')
    # QX-035 step 4: only an offline marks the pool (offlinethis/<pool>: the spare logic leaves the disk alone); before,
    # every action wrote the key and a failed replace left it behind
    hadkey = pool in str(exception)
    if action == 'offline' or (action == 'replace' and not hadkey):
        # a replace holds the raid too while it resilvers; a failed one removes the key again (below)
        put(leaderip,'offlinethis/'+pool,disk)
    cmdline = ['zpool', action, pool, disk]
    if action == 'replace' and newdisk:
        cmdline.append(newdisk)
    print(' '.join(cmdline))
    result = subprocess.run(cmdline, capture_output=True)
    error = str(result.stderr.decode()).replace('\n\n','\n').split('\n')
    error = [i for i in error if i]
    if (not error or error[0] == ''):
        if (action == 'offline'):
            sendlog('Dist8', 'info', user, disk)
        elif action == 'replace':
            sendlog('Dist13', 'info', user, disk, newdisk or disk)
            clearlater(pool, newdisk or disk, 600)
        else:
            sendlog('Dist10', 'info', user, disk)
            clearlater(pool, disk, 180)
        dosync('offlinethis_', 'sync/offlinethis/add/request','offlinethis_'+stampit)
    else:
        if (action == 'offline'):
            dels(leaderip,'offlinethis/'+pool)
            sendlog('Dist9', 'error', user, disk)
            dosync('offlinethis_', 'sync/offlinethis/add/request','offlinethis_'+stampit)
        elif action == 'replace':
            if not hadkey:
                dels(leaderip,'offlinethis/'+pool)
            sendlog('Dist14', 'error', user, disk, newdisk or disk)
        else:
            sendlog('Dist11', 'error', user, disk)
    
if __name__=='__main__':
    with open('/root/actionOnDisk','w') as f:
        f.write(' '.join(sys.argv[1:])+'\n')
    control(*sys.argv[1:])
