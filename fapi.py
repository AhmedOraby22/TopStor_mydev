#!/usr/bin/python3
import time as _startclock; _FAPI_T0 = _startclock.time()      # for the start-up log at the bottom: when the interpreter started
import time
# sample-data mode (pzfs UI work): /TopStordata/mockapi exists -> serve mockfapi.py instead of the real API (rm it to switch off)
import os as _os
if _os.path.exists('/TopStordata/mockapi'):
    import mockfapi; mockfapi.run(); raise SystemExit
import flask, os, Evacuate, subprocess, Joincluster, sys, re
from getversions import getversions
from functools import wraps
from copy import deepcopy
from flask import request, jsonify, render_template, redirect, url_for, g, send_file
import re, ipaddress, traceback, inspect
import Hostsconfig
from Hostconfig import config
from allphysicalinfo import getall, initallphy
from uservalid import check_new_user_coded, logname
from volvalid import check_volname_coded, logname as vollogname
from UnixChkUser import setlogin
import sqlite3
from etcdget2 import etcdgetjson
from etcdgetlocalpy import etcdget  as get
from etcddellocal import etcddel  as dels 
from etcdput import etcdput as put
from sendhost import sendhost
from socket import gethostname as hostname
from getlogs import getlogs, onedaylog, keyuser
from fapistats import allvolstats, cpuperf
from datetime import datetime
from getallraids import newraids
from fastselect import selectdisks
from raid10 import selectraid10
from raid5060 import selectraid50, selectraid60, raidwidthof
from secrets import token_hex
from time import time as timestamp
import logmsg
from sendhost import masksecrets
from collectNodeConfig import getConfig, downloadConfig
import zipfile
from time import sleep
import socket
import json
import threading

_cmdctx = threading.local()
_orig_popen_init = subprocess.Popen.__init__

def _cmdaudit_popen_init(self, args, *a, **kw):
 try:
  cmds = getattr(_cmdctx, 'commands', None)
  if cmds is not None:
   cmds.append(args if isinstance(args, str) else ' '.join(str(x) for x in args))
 except:
  pass
 return _orig_popen_init(self, args, *a, **kw)

subprocess.Popen.__init__ = _cmdaudit_popen_init

getalltimestamp = 0
os.environ['ETCDCTL_API'] = '3'
loggedusers = dict() 
alldsks = []
allpools = 0
allgroups = []
allvolumes = []
allusers = []
readyhosts = []
activehosts = []
losthosts = []
possiblehosts = []
pooldict = dict()
app = flask.Flask(__name__)
# QSD5.321: no Flask debug mode.  With DEBUG True app.run() served the interactive Werkzeug debugger (tracebacks with source
# and local values, a PIN-protected console = remote code execution as root) on port 5001 of every interface for any
# unhandled exception (tests 601, 625).  Unhandled exceptions now answer the generic JSON 500 of fapi_unhandled() below.
app.config["DEBUG"] = False
app.config["PROPAGATE_EXCEPTIONS"] = False
logcatalog = ''
with open('/TopStor/msgsglobal.txt') as f:
 logcatalog = f.read().split('\n')
logdict = dict()
for log in logcatalog:
 msgcode= log.split(':')[0]
 logdict[msgcode] = log.replace(msgcode+':','').split(' ')
allinfo = 0

from werkzeug.exceptions import HTTPException as _HTTPException
@app.errorhandler(Exception)
def fapi_unhandled(e):
 # HTTP errors (404, 405, 400 ...) keep Flask's own answer; any other exception is logged on the node (stderr of fapi,
 # with the traceback) and the client gets only a generic JSON 500, never a traceback or the debugger
 if isinstance(e, _HTTPException):
  # JSON, never Flask's HTML page or a route list (QX-002 step 6/7)
  code = getattr(e, 'code', 500) or 500
  msg = {404: 'not found', 405: 'method not allowed', 413: 'request too large'}.get(code, str(getattr(e, 'name', 'error')).lower())
  return jsonify({'response': 'error', 'message': msg}), code
 try:
  print('fapi: unhandled exception on '+str(request.method)+' '+str(request.path), file=sys.stderr)
  traceback.print_exc()
 except Exception:
  pass
 return jsonify({'response': 'error', 'message': 'internal error'}), 500


def is_valid_ip(ip):
    try:
        ipaddress.ip_address(ip)
        return 0 
    except ValueError:
        return 10 


def is_unique_ip(ip, vtype='NZ#@A' ):
        global leaderip
        if not ip or not str(ip).strip():
            return 0
        allvols = get('vol', '--prefix')
        allvols = [x for x in allvols if vtype not in str(x)]
        allvols = str(allvols)
        allnodes= get('Active','--prefix')
        allnodes = str(allnodes)
        allpartners= get('Partner','--prefix')
        allpartners = str(allpartners)
        allips = allvols+'/'+leaderip+'/'+allnodes+'/'+allpartners
        ip_pattern = rf'\b{re.escape(ip)}\b' 
        if bool(re.search(ip_pattern,allips)):
                    print("Invalid IP")
                    return 100 
        print("Valid IP")
        return 0 

# Every user is a member of the group Everyone, always: the front end neither shows nor edits it, so the group lists
# it sends never contain it.  Every command that sets the groups of a user goes through this function.
EVERYONE = 'Everyone'
def with_everyone(groupstr):
        names = [g for g in str(groupstr).split(',') if g and g != 'NoGroup']
        if EVERYONE not in names:
                names.append(EVERYONE)
        return ','.join(names)

# The groups of a user as a client sends them: a comma separated list of group ids (the position in getgroups(), what
# users/grouplist answers as 'id') or of group names.  A value of digits only is an id; anything else must be the exact
# name of a group.  Returns (groupstr, bad): groupstr is 'NoGroup' or the names joined by ',', bad lists the values that
# are neither, so the caller refuses them instead of failing on them (test 609 step 2: names gave an HTTP 500).
def resolve_groups(grps, allgroups):
        names, bad = [], []
        for grp in str(grps or '').split(','):
                grp = grp.strip()
                if not grp or grp == 'NoGroup':
                        continue
                if grp.isdigit() and int(grp) < len(allgroups):
                        name = allgroups[int(grp)][0]
                else:
                        name = next((g[0] for g in allgroups if g[0] == grp), None)
                if name is None:
                        bad.append(grp)
                elif name not in names:
                        names.append(name)
        return (','.join(names) if names else 'NoGroup'), bad

# test 2951 step 3 (F-059): the groups of a share as a client sends them (ids = positions in getgroups(), or names) become
# group names; volumes/create and volumes/config passed an id such as '1' on as the group (write list = 1, ACL of gid 1).
# Only an all-digit value is an id (a name, Everyone or a domain group included, passes on unchanged as before); an id
# that is no group is returned in bad.  Everyone among them means Everyone alone.
def volume_groups(grps):
        items = [g.strip() for g in str(grps or '').split(',') if g.strip()]
        if not any(g.isdigit() for g in items):
                return only_everyone(grps), []
        allgroups = getgroups()
        names, bad = [], []
        for g in items:
                if g.isdigit():
                        if int(g) < len(allgroups):
                                g = allgroups[int(g)][0]
                        else:
                                bad.append(g)
                                continue
                if g not in names:
                        names.append(g)
        return only_everyone(','.join(names) if names else 'NoGroup'), bad

# Everyone as the group of a share means all users (every user is a member of it): when it is among the groups the
# others add nothing, so the share gets Everyone alone.
def only_everyone(groups):
        names = [g for g in str(groups).split(',') if g]
        return EVERYONE if EVERYONE in names else groups

# Which volumes may share the IP address a new or changed volume asks for.  is_unique_ip() leaves out the volumes whose etcd
# key holds this text: a CIFS share may share an address only with the CIFS shares of the same context (the workgroup shares
# volumes/CIFS/..., the shares of a domain volumes/CIFS_<domain>/...: one share container serves one workgroup or one domain),
# homes with homes, iSCSI with iSCSI; NFS shares share no address at all.
def ip_context(kind, domain=''):
        if kind == 'CIFS':
                return 'volumes/CIFS/'
        if kind == 'CIFSdom':
                return 'volumes/CIFS_'+str(domain)+'/'
        if kind.startswith('CIFS_'):
                return 'volumes/'+kind+'/'
        if 'NFS' in kind:
                return 'ANYthing'
        return kind

def has_privilege(priv, user):
        # same rule as /TopStor/privthis.sh: admin and system may do everything, any other user needs the privilege flag '<priv>-true' in
        # usersinfo/<user>.  Read from etcd here: this code runs inside the 'flask' container, where privthis.sh cannot work (/bin/sh is dash
        # and there is no docker CLI), so shelling out answered 'false' for every non-admin user, also for one that HAS the privilege.
        if user in ('admin', 'system'):
                return True
        try:
                info = str(get('usersinfo/'+str(user))[0])
                return re.search(r'(^|/)'+re.escape(str(priv))+r'-true(/|$)', info) is not None
        except Exception:
                return False

def _etcdkeys(prefix):
        # the keys of a --prefix read; etcdget answers [(key, value), ...] or ['_1'] when there is nothing
        try:
                return [str(x[0]) for x in get(prefix, '--prefix') if isinstance(x, (tuple, list)) and len(x) > 0]
        except Exception:
                return []

def volshortname(volkey):
        # volumes/<type>/<host>/<pool>/<name>_<id> -> <name> (a replica keeps its <name>_<id>: the same short name)
        return re.sub(r'_[0-9]+$', '', str(volkey).rstrip('/').split('/')[-1])

def is_unique_name(name, vols=True):
        # 1000 when a user, a group or (vols=True) a volume has EXACTLY this name. It was a \b regex over the whole etcd dump:
        # `_` is a word character, so the volume q022c (key .../q022c_268804297) never matched and a user/group q022c was
        # created next to it, while any word of any value (member names, pools, hosts) did match.
        # volumes/create passes vols=True too (F-061, test 2955), except for a replica name <name>_repli, which its own
        # source volume must not stop.
        name = str(name)
        taken = False
        for key in _etcdkeys('users'):
                part = key.split('/')
                if len(part) >= 2 and part[0] in ('usersinfo', 'usershash', 'usersigroup') and part[1] == name:
                        taken = True
                        break
        if not taken and vols:
                # a home (volumes/HOME*/.../<user>_<id>) is the user's own and goes with the user (userdel deletes it later)
                taken = any(volshortname(key) == name for key in _etcdkeys('volumes/') if not key.startswith('volumes/HOME'))
        if not taken and vols:
                # test 2956 step 2 (F-062): a dataset whose volumes/ record is lost (not yet written back) still holds its name:
                # the volumes of allinfo (the datasets every node reports, putzpool) are read too, homes left out as above
                try:
                        getalltime()
                        taken = any(volshortname(vname) == name for vname, vol in allinfo.get('volumes', {}).items()
                                    if not str((vol or {}).get('prot', '') if isinstance(vol, dict) else '').upper().startswith('HOME'))
                except Exception as e:
                        print('is_unique_name: allinfo volumes not read', e)
        if taken:
                    print("Invalid Name")
                    return 1000 
        print("Valid Name")
        return 0 

# volumes/create type=HOME: a home is named after its user, so the name must be an EXISTING user without a home (the opposite
# of is_unique_name, which refused every home: test 655 QX-056 step 2).  Returns (error, message, pool), (None, None, None)
# when the home may be made.  'hashome' when usersinfo/<user> names a pool (not NoHome) or a volumes/HOME*/.../<user>_<id>
# exists (the check of VolumeCreateHOME, Unlin1028, answered here at once).
def home_user_check(name):
        name = str(name)
        info = None
        try:
                for x in get('usersinfo/'+name, '--prefix'):
                        if isinstance(x, (tuple, list)) and len(x) > 1 and str(x[0]) == 'usersinfo/'+name:
                                info = str(x[1])
                                break
        except Exception:
                info = None
        if info is None:
                return 'nouser', 'no such user: '+name, ''
        part = info.split('/')
        pool = part[1] if len(part) > 1 else ''
        if pool and pool != 'NoHome':
                return 'hashome', 'the user '+name+' already has a home folder in pool '+pool+': delete it first', pool
        for key in _etcdkeys('volumes/HOME'):
                if volshortname(key) == name:
                        part = key.split('/')
                        pool = part[3] if len(part) > 4 else ''
                        return 'hashome', 'the user '+name+' already has a home folder in pool '+pool+': delete it first', pool
        return None, None, None



def getalltime(renew='no'):
 global allinfo,alldsks, getalltimestamp, leaderip
 #if (getalltimestamp+30) < timestamp() or renew == 'yes':
 if (getalltimestamp+1) < timestamp() or renew == 'yes':
  alldsks = deepcopy(get('host','current'))
  allinfo = deepcopy(getall(leaderip, alldsks))
  getalltimestamp = timestamp()
 return

# ---------------------------------------------------------------------------------------------------------------------------
# API keys (QSD5.308): named credentials for scripts and applications.  A key is NOT a system user (no unix user, group, home,
# no usersinfo/usersigroup entry, no console login); its name is the user name of the audit log and of the notifications.
# The key  qsk.<name>.<secret>  is passed as 'token'.  etcd (leader, synced to every node as the whole-etcd sync 'apikeys'):
#    apikeys/<name> = <access>/<status>/<created>/<createdby>/<lastused>/<revoked>/<salt>/<hash>     ('-' = empty)
# only a salted HMAC of the secret is stored; the key itself is shown once, on create/regenerate.
import hmac as _hmac, hashlib as _hashlib, secrets as _secrets
from etcdgetpy import etcdget as _getleader
from etcddel import etcddel as _delleader

APIKEY_NAME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{2,31}$')
APIKEY_FAIL_MAX = 10                 # failed key attempts from one source IP ...
APIKEY_FAIL_WINDOW = 300             # ... within this many seconds lock that IP out ...
APIKEY_LOCKOUT = 300                 # ... for this many seconds
APIKEY_LASTUSED_EVERY = 60           # lastused is written at most once a minute per key
_apikey_fails = {}                   # ip -> [timestamps of failures]
_apikey_locked = {}                  # ip -> locked until
_apikey_lastwrite = {}               # name -> time of the last lastused write

# the key may never call these (key management, users, groups, privileges, joining, software, login session)
APIKEY_NEVER = ('/api/v1/users/uploadUsers', '/api/v1/groups/groupchange', '/api/v1/users/userchange', '/api/v1/users/userdel',
                '/api/v1/groups/groupdel', '/api/v1/groups/UnixAddgroup', '/api/v1/users/UnixAddUser', '/api/v1/users/usersauth',
                '/api/v1/user/changepass', '/api/v1/tenant/adduser', '/api/v1/hosts/joincluster', '/api/v1/software/update',
                '/api/v1/software/localFileUpdate', '/api/v1/software/setversion', '/api/v1/software/apply',
                '/api/v1/login/renewtoken', '/api/v1/logout', '/api/v1/replication/addpartner', '/api/v1/users/userhomechange')
# calls that change nothing: a 'read' key may call only these (every other call is a change call)
APIKEY_READ = ('/api/v1/volumes/connections', '/api/v1/software/versions', '/api/v1/hosts/allinfo', '/api/v1/pools/dgsinfo',
               '/api/v1/volumes/stats', '/api/v1/volumes/volumelist', '/api/v1/tenants/tenantinfo', '/api/v1/volumes/poolsinfo',
               '/api/v1/volumes/snapshots/snapshotsinfo', '/api/v1/volumes/CIFS/volumesinfo', '/api/v1/volumes/ISCSI/volumesinfo',
               '/api/v1/volumes/NFS/volumesinfo', '/api/v1/volumes/HOME/volumesinfo', '/api/v1/volumes/S3/volumesinfo',
               '/api/v1/volumes/volumesinfo',
               '/api/v1/pools/poolsinfo', '/api/v1/info/onedaylog', '/api/v1/info/logs', '/api/v1/info/commandlog',
               '/api/v1/info/cversion', '/api/v1/info/notification', '/api/v1/info/summary', '/api/v1/volumes/grouplist',
               '/api/v1/groups/grouplist', '/api/v1/users/userauths', '/api/v1/partners/partnerlist',
               '/api/v1/partners/freeport', '/api/v1/users/userlist', '/api/v1/groups/userlist', '/api/v1/users/grouplist',
               '/api/v1/hosts/getConfig', '/api/v1/hosts/getAllConfig', '/api/v1/login/test')

def _apikey_hash(salt, secret):
 return _hmac.new(salt.encode(), secret.encode(), _hashlib.sha256).hexdigest()

def _apikey_record(raw):
 # etcd value -> dict (None when it is not a key record)
 f = str(raw).split('/')
 if len(f) != 8:
  return None
 return {'access': f[0], 'status': f[1], 'created': f[2], 'createdby': f[3], 'lastused': f[4], 'revoked': f[5], 'salt': f[6], 'hash': f[7]}

def _apikey_value(rec):
 return '/'.join(str(rec[k]) or '-' for k in ('access','status','created','createdby','lastused','revoked','salt','hash'))

def apikey_names():
 # QC-FIX F-021: names of the existing API keys (for the 'apikey <name>' label in logs and notifications)
 try:
  return set(apikeys_all().keys())
 except Exception:
  return set()

def apikeys_all():
 # name -> record, read from the leader's etcd (a revoke is effective at once, on whichever node the call arrives)
 keys = {}
 try:
  rows = _getleader(leaderip, 'apikeys/', '--prefix')
 except Exception:
  rows = get('apikeys/', '--prefix')
 for row in rows:
  if not isinstance(row, (tuple, list)) or len(row) < 2:
   continue
  rec = _apikey_record(row[1])
  if rec:
   keys[str(row[0]).split('/', 1)[1]] = rec
 return keys

def apikey_sync(name):
 # whole-etcd sync 'apikeys' (checksyncs.py): every node copies apikeys/* from the leader
 global myhost
 _delleader(leaderip, 'sync', 'apikeys_')
 stampv = 'apikeys_'+str(timestamp())
 put(leaderip, 'sync/apikeys/Add_'+name+'/request', stampv)
 put(leaderip, 'sync/apikeys/Add_'+name+'/request/'+myhost, stampv)

def apikey_put(name, rec):
 put(leaderip, 'apikeys/'+name, _apikey_value(rec))

def apikey_clientip():
 try:
  return request.remote_addr or '-'
 except Exception:
  return '-'

def apikey_refused(ip, name, why):
 now = timestamp()
 fails = [t for t in _apikey_fails.get(ip, []) if t > now-APIKEY_FAIL_WINDOW]
 fails.append(now)
 _apikey_fails[ip] = fails
 try:
  if len(fails) <= APIKEY_FAIL_MAX:
   logmsg.sendlog('ApiKeyfa0', 'warning', 'system', str(name)[:40] or '-', ip)
  if len(fails) == APIKEY_FAIL_MAX:
   logmsg.sendlog('ApiKeyfa1', 'warning', 'system', ip)
 except Exception:
  pass
 if len(fails) >= APIKEY_FAIL_MAX:
  _apikey_locked[ip] = now+APIKEY_LOCKOUT
 return {'response': 'baduser'}

def apikey_authenticate(data):
 # returns (None, data prepared) when the key is good, else (reply, None)
 ip = apikey_clientip()
 now = timestamp()
 if _apikey_locked.get(ip, 0) > now:
  return {'response': 'baduser'}, None
 token = str(data.get('token', ''))
 parts = token.split('.', 2)
 if len(parts) != 3 or parts[0] != 'qsk' or not APIKEY_NAME_RE.match(parts[1]) or len(parts[2]) < 32:
  return apikey_refused(ip, parts[1] if len(parts) > 1 else '-', 'malformed'), None
 name, secret = parts[1], parts[2]
 rec = apikeys_all().get(name)
 if not rec:
  return apikey_refused(ip, name, 'unknown'), None
 if not _hmac.compare_digest(_apikey_hash(rec['salt'], secret), rec['hash']) or rec['status'] != 'active':
  return apikey_refused(ip, name, 'bad'), None
 path = request.path
 if path.startswith('/api/v1/apikeys/') or path in APIKEY_NEVER:
  return {'response': 'error', 'message': 'not allowed for an API key'}, None
 if rec['access'] != 'write' and path not in APIKEY_READ:
  return {'response': 'error', 'message': 'key is read only'}, None
 _apikey_fails.pop(ip, None)
 if _apikey_lastwrite.get(name, 0)+APIKEY_LASTUSED_EVERY < now:
  _apikey_lastwrite[name] = now
  rec['lastused'] = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
  try:
   apikey_put(name, rec)
  except Exception:
   pass
 data['user'] = name
 data['response'] = name
 data['keyaccess'] = rec['access']
 return None, data

def apikey_manager(data):
 # None when the caller (a logged in user, never a key) may manage keys, else the reply
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 if data.get('keyaccess') or not has_privilege('UserPrivilegesch', data['user']):
  return {'response': 'error', 'message': 'not authorized'}
 return None

def apikey_nameclash(name):
 if name in ('admin', 'system', 'root'):
  return True
 try:
  if name in [u['name'].replace('usersinfo/', '') for u in etcdgetjson(leaderip, 'usersinfo', '--prefix')]:
   return True
  if name in [str(g[0]) for g in getgroups()]:
   return True
 except Exception as e:
  print('apikey_nameclash:', e)
 return False

def apikey_newsecret(rec):
 secret = _secrets.token_urlsafe(30)
 rec['salt'] = _secrets.token_hex(16)
 rec['hash'] = _apikey_hash(rec['salt'], secret)
 return secret

def apikey_access(value, default='read'):
 value = str(value or default).lower()
 return value if value in ('read', 'write') else None

def login_required(f):
 global loggedusers
 @wraps(f)
 def decorated_function(*args, **kwargs):
  global loggedusers
  data = request.args.to_dict()
  if 'disks[]' in data:
   data['disks'] = request.args.getlist('disks[]')
   del data['disks[]']
  if 'cache[]' in data:
   data['cache'] = request.args.getlist('cache[]')
   del data['cache[]']
  if 'cache_disks[]' in data:
   data['cache_disks'] = request.args.getlist('cache_disks[]')
   del data['cache_disks[]']


  for dat in data:
   if isinstance(data[dat], str):
    data[dat] = data[dat].replace(' ','')
  data['response'] = 'baduser'
  if str(data.get('token', '')).startswith('qsk.'):
   reply, keydata = apikey_authenticate(data)
   if reply is not None:
    return reply
   refusal = param_guard(keydata)
   if refusal:
    return param_refusal(refusal)
   return debounced(f, keydata, apikey=True)
  data['token'] = data.get('token', '')   # no token: bad user (it was a KeyError -> HTTP 500)
  if data['token'] in loggedusers:
   if loggedusers[data['token']]['timestamp'] > timestamp():
    data['user'] = loggedusers[data['token']]['user']
    data['response'] = data['user'] 
    refusal = param_guard(data)
    if refusal:
     return param_refusal(refusal)
    return debounced(f, data)
   else:
    try:
        logmsg.sendlog('Lognsa0','warning','system',loggedusers[data['token']]['user'])
        return f({'response':'baduser'})
    except:
        return f({'response':'baduser'})
  else:
   try:
    logmsg.sendlog('Lognno0','warning','system1',masktoken(data['token']))
    return f({'response':'baduser'})
   except:
    return f({'response':'baduser'})
 return decorated_function

# QX-002 (test 601) API error contract: a call that misses a required parameter, carries an over-long or badly formed one,
# answers {"response":"error","message":...} (HTTP 200) before anything is read or queued; before, a missing key was a KeyError
# (HTTP 500) or went on with a wrong default (volumedel without name answered "novolume").
#   PARAM_REQUIRED: <route>: [(key, may be empty)]
PARAM_REQUIRED = {
 'volumes/volumedel': [('name', False)],
 'pools/delpool': [('pool', False)],
 'volumes/snapshots/snapshotdel': [('name', False)],
 'groups/groupdel': [('name', False)],
 'hosts/getConfig': [('nodeName', False)],
 'pools/actionOnDisk': [('action', False)],
 'software/setversion': [('version', False)],
 'users/userdel': [('name', False)],
 'groups/UnixAddgroup': [('name', False), ('users', True)],
 'volumes/create': [('ipaddress', False)],
}
PARAM_MAXLEN = 255
PARAM_LENKEYS = ('name', 'pool', 'alias', 'nodeName', 'version', 'action', 'volume', 'owner')
PARAM_NAMECHARS = {'groups/UnixAddgroup': ('name',)}
# QX-030 (test 629): a member list (ids joined by ',') may be long, but not past 20000 characters; a new group name is at
# most 32 characters (groupadd's own limit: a longer one was accepted here and failed later in UnixAddGroup, Unlin1120)
PARAM_LONGKEYS = {'users': 20000}
PARAM_NAMEMAX = {'groups/UnixAddgroup': ('name', 32)}
PARAM_NUMBERS = {'partners/AddPartner': ('port',)}
MAX_BODY = 2*1024*1024

@app.before_request
def body_limit():
 # every parameter travels in the URL; a body is only for the file uploads (multipart: users list, software update), which
 # keep their own size; any other body over 2 MB is refused before it is read (QX-002 step 6)
 if request.mimetype == 'multipart/form-data':
  return None
 if request.content_length is not None and request.content_length > MAX_BODY:
  # read (and drop) the body first: answering before it is read made the web server's proxy see a reset and send its own
  # HTML 502 page; past 64 MB the connection is just closed
  try:
   left = min(request.content_length, 64*1024*1024)
   while left > 0:
    chunk = request.stream.read(min(65536, left))
    if not chunk:
     break
    left -= len(chunk)
  except Exception:
   pass
  return jsonify({'response': 'error', 'message': 'request too large'}), 413

# QX-098 (test 697 step 2): the change scripts get their parameters joined by blanks into one command line, and the
# routes checked names one by one, so users/userdel, groups/groupdel|groupchange, users/userchange, partners/partnerdel,
# volumes/volumeactive and pools/cachespares queued names like 'q098$(touch /tmp/x)', 'q098;id', '../q098' or '-rf'
# (junk sync keys; AddPartner made a partner '-rf_Receiver'), and hosts/config stored ntp 'q098<newline>x'.
# Every change call now refuses, in a name-like parameter, a shell character, a leading '-' or '../' (blanks are already
# taken out of every parameter by login_required); and any
# call refuses a control character (newline, tab ...) in any parameter but a secret.  Member lists, numbers and
# passwords keep their own rules (passwords may hold '$' and '(' by user decision #13).
SHELLSAFE_KEYS = ('name', 'alias', 'volume', 'pool', 'tenant', 'owner', 'active', 'type', 'host', 'hostname',
                  'snapshot', 'partner', 'receiver', 'chapuser', 'username', 'groupname', 'rootname', 'cache_disks',
                  'cache_disks[]', 'disks[]', 'cache[]', 'disk', 'actualdisk')
SHELLSAFE_BAD = re.compile(r'[$`;|&<>()\\\'"*?!{}\[\]]')
class NameRefusal(str):
 """test 2957 step 2 (F-063): a name refused by param_guard (too long): HTTP 400 with error invalidname, like the name
 refusal of volumes/create (it was a 200 'error' without an error name)."""

class ShellRefusal(str):
 """A shell_refusal message: answered with HTTP 400, like the route checks it runs before (AddPartner alias/type,
 hosts/config alias); a 200 'error' made the Partners page report 'Partner added successfully' (test 697 re-sweep)."""

def shell_refusal(route, raw):
 last = route.split('/')[-1]
 for key in raw:
  if key in SECRET_KEYS or key.lower() in CHAP_SECRETS or 'pass' in key.lower():
   continue
  for v in request.args.getlist(key):
   if re.search(r'[\x00-\x1f\x7f]', str(v)):
    return ShellRefusal('invalid character in parameter: '+key)
 if DEBOUNCE_READ.search(last):
  return None
 for key in SHELLSAFE_KEYS:
  for v in request.args.getlist(key):
   v = str(v)
   # QC-FIX F-044 (test 2940 QX-237 step 5): chapuser=- is a CHAP reserved word: the route refuses it with ISCSIfa02
   if key == 'chapuser' and v.strip().lower() in CHAP_RESERVED:
    continue
   if SHELLSAFE_BAD.search(v) or v.startswith('-') or '../' in v or v.startswith('..'):
    return ShellRefusal('invalid character in parameter: '+key)
 return None

def param_guard(data):
 """None when the call may go on, else the refusal message (QX-002)."""
 route = str(request.path).split('/api/v1/', 1)[-1].strip('/')
 raw = request.args.to_dict()
 bad = shell_refusal(route, raw)
 if bad:
  return bad
 for key, mayempty in PARAM_REQUIRED.get(route, []):
  # QSD5.416 (test 657 QX-058 step 4): a volume type without a create script (S3, unknown) is refused by the route itself
  # ("Failed to create S3 bucket volume" / unknown volume type); the address check here answered first with "missing
  # parameter: ipaddress" (the S3 page has no address field)
  if route == 'volumes/create' and key == 'ipaddress' and str(raw.get('type', '')) not in VOLCREATE_TYPES:
   continue
  if key not in raw or (not mayempty and str(raw.get(key, '')).strip() == ''):
   return 'missing parameter: '+key
 for key in PARAM_LENKEYS:
  if len(str(raw.get(key, ''))) > PARAM_MAXLEN:
   return 'parameter too long: '+key
 for key, most in PARAM_LONGKEYS.items():
  if len(str(raw.get(key, ''))) > most:
   return 'parameter too long: '+key
 nm = PARAM_NAMEMAX.get(route)
 if nm and len(str(raw.get(nm[0], ''))) > nm[1]:
  # QC-FIX F-034 (test 708 QX-109 step 2): the refusal of a too long group name left no notification row at all
  if route == 'groups/UnixAddgroup':
   try:
    # F-063: the code is Unlin1027gn (it was Unlin1027gl)
    logmsg.sendlog('Unlin1027gn','error',str(data.get('user','system')),str(raw.get(nm[0], ''))[:nm[1]]+'...')
   except Exception as e:
    print('group name refusal not logged:', e)
   return NameRefusal('the group name is longer than '+str(nm[1])+' characters')
  return 'parameter too long: '+nm[0]
 # test 2958 step 1 (F-064): a new group follows the user name rule (3 to 32 letters, digits or -, starting with a
 # letter; uservalid.check_username): q353_x, 1q353, ab and q353.x were created ('_' also splits the sync requests)
 if route == 'groups/UnixAddgroup' and 'name' in raw:
  gname = str(raw.get('name', '')).replace(' ', '')
  if not re.match(r'^[A-Za-z][A-Za-z0-9-]{2,}$', gname):
   try:
    logmsg.sendlog('Unlin1027gn','error',str(data.get('user','system')),gname[:32])
   except Exception as e:
    print('group name refusal not logged:', e)
   return NameRefusal('the group name must be 3 to 32 letters, digits or - and start with a letter')
 for key in PARAM_NAMECHARS.get(route, ()):
  # QX-030 step 3: a name may not start with '-' (read as an option by groupadd) or '.', nor hold '..'; '-q030' was
  # accepted and failed in the script, 'q030..x' was made on the leader only
  # blanks are taken out of every value by login_required: the name checked is the one stored (test 703 step 1)
  if key in raw and (not re.match(r'^[A-Za-z0-9_][A-Za-z0-9._-]*$', str(raw[key]).replace(' ', '')) or '..' in str(raw[key])):
   return 'invalid character in parameter: '+key
 for key in PARAM_NUMBERS.get(route, ()):
  if key in raw and not re.match(r'^[0-9]{1,9}$', str(raw[key])):
   return 'parameter must be a number: '+key
 return None

# QX-003 (test 602): duplicate-request guard.  The same write (same caller, route and parameters; token and the cache buster
# "_" ignored) while the first one runs or within DEBOUNCE_SECS after it was accepted answers
# {"response":"duplicate","message":"duplicate request ignored (debounce)"} and is not run again: a double click or a
# client retry queued the same change twice.  Reads are never debounced; a call that failed (error/baduser answer) is
# forgotten at once, so a retry runs.  nodebounce=1 is honoured only for API keys and calls from the node itself.
import threading as _threading
DEBOUNCE_SECS = 3
DEBOUNCE_IGNORE = ('token', '_', 'nodebounce')
DEBOUNCE_READ = re.compile(r'(^get|^list|^fetch|info|list|stats|logs?$|log$|test$|status|^login|token$|logout$|grouplist|userlist)', re.I)
_debounce = {}
_debounce_lock = _threading.Lock()

def _debounce_failed(result):
 try:
  body, code = result, 200
  if isinstance(result, tuple):
   body = result[0]
   code = result[1] if len(result) > 1 and isinstance(result[1], int) else 200
  if hasattr(body, 'get_json'):
   code = getattr(body, 'status_code', code) or code
   body = body.get_json(silent=True)
  if int(code) >= 400:
   return True
  if isinstance(body, dict):
   if body.get('error') or str(body.get('response', '')) in ('error', 'baduser', 'duplicate'):
    return True
 except Exception:
  return False
 return False

# secrets are never echoed back: a write answers with its parameters, and users/UnixAddUser sent the new user's password
# back in clear text to the browser (found in the QX-002/003 re-checks)
SECRET_KEYS = ('Password', 'password', 'pass', 'dompass', 'chappas', 'oldpass', 'newpass')
def _scrub(result):
 try:
  if isinstance(result, dict):
   for k in SECRET_KEYS:
    if k in result and result[k] not in ('', None):
     result[k] = '***'
 except Exception:
  pass
 return result

DEBOUNCE_LOG = '/TopStordata/fapi-debounce.log'
def _debounce_note(line):
 print(line, flush=True)
 try:
  with open(DEBOUNCE_LOG, 'a') as fh:
   fh.write(time.strftime('%Y-%m-%d %H:%M:%S ')+line+chr(10))
 except Exception:
  pass

def debounced(f, data, apikey=False):
 route = str(request.path).split('/api/v1/', 1)[-1].strip('/')
 last = route.split('/')[-1]
 nodebounce = str(request.args.get('nodebounce', '')) == '1' and (apikey or request.remote_addr in ('127.0.0.1', '::1'))
 if nodebounce or DEBOUNCE_READ.search(last):
  return _scrub(f(data))
 args = request.args.to_dict()
 key = (str(data.get('user', '')), route, tuple(sorted((k, str(v)) for k, v in args.items() if k not in DEBOUNCE_IGNORE)))
 now = time.time()
 with _debounce_lock:
  for k in [k for k, v in _debounce.items() if v is not None and v < now]:
   del _debounce[k]
  if key in _debounce:
   _debounce_note('Debounce: duplicate '+route+' from '+str(data.get('user', ''))+' ignored')
   return {'response': 'duplicate', 'message': 'duplicate request ignored (debounce)'}
  _debounce[key] = None          # running
 ok = False
 try:
  result = f(data)
  ok = not _debounce_failed(result)
  return _scrub(result)
 finally:
  with _debounce_lock:
   if ok:
    _debounce[key] = time.time() + DEBOUNCE_SECS
   else:
    _debounce.pop(key, None)

def param_refusal(msg):
 if isinstance(msg, NameRefusal):
  return jsonify({'response': 'error', 'error': 'invalidname', 'message': str(msg)}), 400
 if isinstance(msg, ShellRefusal):
  return jsonify({'response': 'error', 'message': str(msg)}), 400
 return jsonify({'response': 'error', 'message': msg})

COMMAND_LOG_PATH = '/TopStordata/cmdaudit.log'

# QC-FIX F-041 (test 2939 QX-233 step 4): the recorded command lines held '/TopStor/encthis.sh admin <password>' and
# info/commandlog served them; the secret arguments of these scripts, and every secret value of the request, are masked
_CMDSECRET = re.compile(r'((?:^|/|\s)(?:encthis\.sh|decthis\.sh)\s+\S+\s+)\S+|((?:^|/|\s)PartnerAdd\.py(?:\s+\S+){4}\s+)\S+')
def mask_command(cmd, secrets=()):
 cmd = str(cmd)
 for v in secrets:
  if v and len(v) >= 3:
   cmd = cmd.replace(v, '****')
 return _CMDSECRET.sub(lambda m: (m.group(1) or m.group(2))+'****', cmd)

def record_command(data, endpoint, method, commands=None):
 try:
  secrets = [str(data[k]) for k in data if re.search(r'(pass|chappas|secret)', str(k), re.I) and data[k] not in ('', None, '***', '****')]
  commands = [mask_command(c, secrets) for c in (commands or [])]
  user = data.get('user')
  if not user:
   return
  excluded = ('response', 'user', 'token', 'keyaccess')
  params = dict()
  for k in data:
   if k in excluded:
    continue
   if 'pass' in k.lower() or k.lower() in CHAP_SECRETS:   # chappas has no 'pass' in it (test 653)
    continue
   params[k] = data[k]
  entry = {
   'date': datetime.now().strftime('%m/%d/%Y'),
   'time': datetime.now().strftime('%H:%M:%S'),
   'ts': timestamp(),
   'user': user,
   'source': 'apikey' if data.get('keyaccess') else 'login',
   'host': hostname(),
   'endpoint': endpoint,
   'method': method,
   'params': params,
   'commands': commands or [],
  }
  with open(COMMAND_LOG_PATH, 'a') as fh:
   fh.write(json.dumps(entry)+'\n')
 except:
  pass

def get_command_log(user=None, limit=200):
 if not os.path.exists(COMMAND_LOG_PATH):
  return []
 with open(COMMAND_LOG_PATH) as fh:
  rows = fh.readlines()[-5000:]
 entries = []
 for row in reversed(rows):
  row = row.strip()
  if not row:
   continue
  try:
   entry = json.loads(row)
  except:
   continue
  if user and entry.get('user') != user:
   continue
  entry['commands'] = [mask_command(c) for c in (entry.get('commands') or [])]   # F-041: entries written before the fix
  entry['params'] = masksecrets(entry.get('params') or {})
  entries.append(entry)
  if len(entries) >= limit:
   break
 return entries

def audit_command(f):
 @wraps(f)
 def decorated_function(data, *args, **kwargs):
  _cmdctx.commands = []
  try:
   result = f(data, *args, **kwargs)
  finally:
   cmds = getattr(_cmdctx, 'commands', [])
   _cmdctx.commands = None
   try:
    record_command(data, request.path, request.method, cmds)
   except:
    pass
  return result
 return decorated_function

@app.route('/api/v1/apikeys/list', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_list(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 allkeys = []
 for name, rec in sorted(apikeys_all().items()):
  allkeys.append({'name': name, 'access': rec['access'], 'status': rec['status'], 'created': rec['created'],
                  'createdby': rec['createdby'], 'lastused': rec['lastused'], 'revoked': rec['revoked']})
 return {'response': 'Ok', 'allkeys': allkeys}

@app.route('/api/v1/apikeys/create', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_create(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 name = str(data.get('name', ''))
 access = apikey_access(data.get('access'))
 if not APIKEY_NAME_RE.match(name):
  return {'response': 'error', 'message': 'name must be 3-32 characters: letters, digits, _ or -, starting with a letter'}
 if access is None:
  return {'response': 'error', 'message': 'access must be read or write'}
 if name in apikeys_all():
  return {'response': 'error', 'message': 'a key with this name already exists'}
 if apikey_nameclash(name):
  return {'response': 'error', 'message': 'the name is already used by a user or a group'}
 rec = {'access': access, 'status': 'active', 'created': datetime.now().strftime('%Y-%m-%dT%H:%M:%S'),
        'createdby': data['user'], 'lastused': '-', 'revoked': '-', 'salt': '', 'hash': ''}
 secret = apikey_newsecret(rec)
 apikey_put(name, rec)
 apikey_sync(name)
 logmsg.sendlog('ApiKey1000', 'info', data['user'], name)
 return {'response': 'Ok', 'name': name, 'access': access, 'key': 'qsk.'+name+'.'+secret}

@app.route('/api/v1/apikeys/regenerate', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_regenerate(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 name = str(data.get('name', ''))
 rec = apikeys_all().get(name)
 if not rec:
  return {'response': 'error', 'message': 'no such key'}
 access = apikey_access(data.get('access'), rec['access'])
 if access is None:
  return {'response': 'error', 'message': 'access must be read or write'}
 rec.update({'access': access, 'status': 'active', 'revoked': '-', 'lastused': '-',
             'created': datetime.now().strftime('%Y-%m-%dT%H:%M:%S'), 'createdby': data['user']})
 secret = apikey_newsecret(rec)
 apikey_put(name, rec)
 apikey_sync(name)
 logmsg.sendlog('ApiKey1001', 'info', data['user'], name)
 return {'response': 'Ok', 'name': name, 'access': access, 'key': 'qsk.'+name+'.'+secret}

@app.route('/api/v1/apikeys/revoke', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_revoke(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 name = str(data.get('name', ''))
 rec = apikeys_all().get(name)
 if not rec:
  return {'response': 'error', 'message': 'no such key'}
 rec['status'] = 'revoked'
 rec['revoked'] = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
 apikey_put(name, rec)
 apikey_sync(name)
 logmsg.sendlog('ApiKey1002', 'info', data['user'], name)
 return {'response': 'Ok', 'name': name, 'status': 'revoked'}

@app.route('/api/v1/apikeys/delete', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_delete(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 name = str(data.get('name', ''))
 if name not in apikeys_all():
  return {'response': 'error', 'message': 'no such key'}
 _delleader(leaderip, 'apikeys/'+name)
 apikey_sync(name)
 logmsg.sendlog('ApiKey1003', 'info', data['user'], name)
 return {'response': 'Ok', 'name': name}


@app.route('/api/v1/users/uploadUsers', methods=['GET','POST'])
@login_required
@audit_command
def uploadUsers(data):
    global allgroups, leaderip, myhost
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    # test 3010 QX-432 (F-084): any logged-in user could bulk-add users; that is the Users & Groups privilege (Box_Users)
    if not has_privilege('Box_Users', data['response']):
      logmsg.sendlog('Priv1004', 'error', 'system', str(data['response']))
      return jsonify({'response': data['response'], 'error': 'noprivilege'}), 403
    uploaded_file = request.files.get('file')
    # test 3014 QX-436 step 2 (F-087): a name with nothing left after the base-name reduction ('dir/', '..') is refused
    # before the content check; it used to become 'upload.xlsx'
    if uploaded_file is not None and uploaded_file.filename != '' and \
       (os.path.basename(uploaded_file.filename.replace(chr(92), '/')).replace(' ', '') in ('', '.', '..') or
        upload_target_bad(os.path.basename(uploaded_file.filename.replace(chr(92), '/')).replace(' ', ''))):
      logmsg.sendlog('Unlin1026', 'error', data["user"])
      return jsonify({'response': data['response'], 'error': 'badfilename'}), 400
    if uploaded_file is not None and uploaded_file.filename != '':
      # QX-017 step 5: only a real Excel template is taken.  A PNG renamed to .csv or an empty file answered "Adding
      # users started" and then nothing (the parser raised, the file stayed in /TopStordata).  Now: refused at once with
      # Unlin1026 and a message, nothing saved.  The file name is reduced to its base name (no path parts).
      head = uploaded_file.stream.read(8)
      uploaded_file.stream.seek(0)
      isxlsx = head[:4] == bytes([0x50, 0x4b, 0x03, 0x04])                          # .xlsx (zip)
      isxls = head[:8] == bytes([0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1])   # .xls (OLE2)
      if not (isxlsx or isxls):
        logmsg.sendlog('Unlin1026', 'error', data["user"])
        why = 'the file is empty' if len(head) == 0 else 'the file is not an Excel user template (.xlsx/.xls)'
        return jsonify({'response': 'error', 'error': 'badfile', 'message': 'Failed uploading file: '+why})
      # test 3011 QX-433 (F-085): uploads have their own folder, not the cluster's state folder /TopStordata itself
      dirPath = '/TopStordata/uploads'
      isExist = os.path.exists(dirPath)
      if not isExist:
        os.makedirs(dirPath, mode=0o700)   # F-093: not readable by other local accounts
      filename =  os.path.basename(uploaded_file.filename.replace(chr(92), '/')).replace(' ', '') or 'upload.xlsx'
      filePath = os.path.join(dirPath, filename)
      uploaded_file.save(filePath)
      os.chmod(filePath, 0o600)   # F-093 (test 3019 QX-443): an uploaded template holds passwords
      cmdline = 'python /TopStor/UsersMassAddition.py '+ leaderip +' '+ data['user'] + ' ' + myhost + ' ' + filePath + ' '+ data['token']
      # "adding users started" before the job is queued, so it is always logged ahead of the rows and Unlin1027
      logmsg.sendlog('Unlin1025', 'info', data["user"])
      postchange(cmdline)
      return {"data":data}
    else:
      logmsg.sendlog('Unlin1026', 'error', data["user"])
      return 'Error while uploading file!'


def postchange(cmndstring,host='leader'):
 global leaderip, myhost, myhostip
 z= cmndstring.split(' ')
 if 'leader' in host:
    host=myhost
 msg={'req': 'Pumpthis', 'reply':z}
 if myhost in host:
     ownerip=myhostip
 else:
    try:
        ownerip=get('ready/'+host,'--prefix')[0][1]
    except:
        return 'host is not ready'
 # (no copy of the command in /TopStordata/tempdata any more: a debug log, mode 644, read by nothing, that kept every
 # queued command, the plaintext passwords of UnixAddUser and of the password changes included -- test 619 side finding)
 sendhost(ownerip, str(msg),'recvreply',myhost)
 return 'queued'

def dict_factory(cursor, row):
    d = {}
    for idx, col in enumerate(cursor.description):
        d[col[0]] = row[idx]
    return d

# usersinfo/<user> = <uid>/<pool>/<home>/<size>/<privileges...>: a row with fewer than 4 '/' fields (e.g. '_1/Logs-true' that
# Priv.py wrote for a user that did not exist before QSD5.321) or etcdget's '_1' / '-1' for a missing key is not a user
def usersinfo_ok(prop):
 prop = str(prop) if prop is not None else ''
 if prop in ('', '_1', '-1', 'None'):
  return False
 fields = prop.split('/')
 return len(fields) >= 4 and fields[0] not in ('_1', '-1', '')

_usersinfo_badlogged = set()
def usersinfo_badrow(username, prop):
 # printed once per row value (fapi's stderr), not on every list call
 key = str(username)+'='+str(prop)
 if key not in _usersinfo_badlogged:
  _usersinfo_badlogged.add(key)
  print('fapi: skipping malformed usersinfo row usersinfo/'+key, file=sys.stderr)

def getusers():
 global leaderip
 userlst = etcdgetjson(leaderip,'usersinfo','--prefix') 
 uid = 0
 users = []
 for user in userlst:
  username = user['name'].replace('usersinfo/','')
  users.append([username,str(uid)]) 
  uid += 1
 return users

def getgroups():
 global leaderip
 groupslst = etcdgetjson(leaderip, 'usersigroup','--prefix') 
 gid = 0
 groups = []
 for group in groupslst:
  grpusers = group['prop'].split('/')[2]
  groupname = group['name'].replace('usersigroup/','')
  groups.append([groupname,str(gid), grpusers]) 
  gid += 1
 return groups

@app.route('/', methods=['GET'])
def home():
    return '''<h1>Distant Reading Archive</h1>
<p>A prototype API for distant reading of science fiction novels.</p>'''

def gettenants():
 global leaderip
 vols = get('vol','/NFS/')
 volinfo = []
 pid = 0
 for vol in vols:
  if 'active' not in vol[1]:
    continue
  volinfo.append({'id':pid, 'pool': vol[0].split('/')[3], 'text':vol[0].split('/')[4]})
  pid += 1
 return volinfo

def getpools():
 global pooldict, leaderip
 pools = get('pools/','--prefix')
 poolinfo = []
 pid = 0
 for pool in pools:
  poolinfo.append({'id':pid, 'owner': pool[1], 'text':pool[0].split('/')[1]})
  pid += 1
  pooldict[pool[0].split('/')[1]] = {'id': pid, 'owner': pool[1] }
 return poolinfo

@app.route('/api/v1/volumes/connections', methods=['GET','POST'])
@login_required
@audit_command
def getconns(data):
 global leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # QSD5.344 (test 658 QX-059 step 3): every node writes the clients of its volumes (CIFS, NFS, iSCSI) to
 # connections/<node> = {"stamp", "node", "connections": [...]} (pace/activeusers.py from zfsping, ~30 s). A node whose stamp
 # is older than 90 s (dead node, stopped collector) is left out. Before, connections/user and connections/dev were read,
 # which nothing wrote.
 conndict =  {}
 conndict['connections'] = []
 now = timestamp()
 for node in get('connections/','--prefix'):
  try:
   nodeconns = json.loads(node[1])
   if now - float(nodeconns['stamp']) > 90:
    continue
   for conn in nodeconns['connections']:
    conn['device'] = conn.get('client','')	# the field of the old answer
    conndict['connections'].append(conn)
  except Exception:
   continue
 conndict['response'] = data['response']
 return conndict 


@app.route('/api/v1/software/setversion', methods=['GET','POST'])
@login_required
@audit_command
def setversion(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # test 3005 QX-427 step 3 (F-080): changing the version is the Firmware privilege (Uploadch), as software/update (F-069)
 if not has_privilege('Uploadch', data['response']):
  logmsg.sendlog('Priv1004', 'error', 'system', str(data['response']))
  return jsonify({'response': data['response'], 'error': 'noprivilege'}), 403
 versions = getversions()
 if data['version'] in versions['versions'] and data['version'] not in versions['current']:
  cmdline = '/TopStor/updateversion '+data['version']
  postchange(cmdline)
 return data 

@app.route('/api/v1/software/versions', methods=['GET','POST'])
@login_required
@audit_command
def versions(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 res = getversions()
 res['response'] = data['response']
 return res

@app.route('/api/v1/software/apply', methods=['GET','POST'])
@login_required
@audit_command
def swapply(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 # test 3005 QX-427 step 2 (F-080): any logged-in user ran systemcheckout.sh (moved the cluster to another version)
 if not has_privilege('Uploadch', data['response']):
  logmsg.sendlog('Priv1004', 'error', 'system', str(data['response']))
  return jsonify({'response': data['response'], 'error': 'noprivilege'}), 403
 cmdline = '/TopStor/systemcheckout.sh '+data['version'].split(',')[0]+' '+data['response']+' '+'hi1'
 postchange(cmdline)
 # test 3007 QX-429 step 3 (F-082): versions(data) is the decorated route: the same request went through the debounce a
 # second time and the answer was "duplicate" although the apply ran; the versions are read directly
 versionlst = getversions()
 versionlst['response'] = data['response']
 return versionlst


#@app.route('/api/v1/hosts/info', methods=['GET','POST'])
def hostsinfo():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts
 allhosts = Hostsconfig.getall()
 return jsonify(allhosts)

@app.route('/api/v1/hosts/allinfo', methods=['GET','POST'])
@login_required
@audit_command
def hostsallinfo(data):
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 hostsinfo()
 hostslost()  
 hostspossible()
 return jsonify({'all': allhosts, 'active': activehosts, 'ready':readyhosts, 'possible':possiblehosts, 'lost':losthosts})


#@app.route('/api/v1/hosts/ready', methods=['GET','POST'])
def hostsready():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts, leaderip
 hosts = get('ready','--prefix')
 readyhosts = []
 hid = 0
 for host in hosts:
  name = host[0].replace('ready/','')
  ip = host[1]
  readyhosts.append({'name':name, 'ip': ip, 'id': hid}) 
  hid +=1
 return jsonify(readyhosts)

#@app.route('/api/v1/hosts/active', methods=['GET','POST'])
def hostsactive():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts, leaderip
 hosts = get('ActivePartners','--prefix')
 activehosts = []
 hid = 0
 for host in hosts:
  name = host[0].replace('ActivePartners/','')
  ip = host[1]
  activehosts.append({'name':name, 'ip': ip, 'id': hid}) 
  hid +=1
 return jsonify(activehosts)


@app.route('/api/v1/hosts/syncnow', methods=['GET','POST'])
@login_required
@audit_command
def hostssyncnow(data):
 # "Nodes Not in Sync" -> Sync now: every ready node applies the pending sync requests at once (the step its
 # syncrequestlooper repeats on its own), so the cluster does not wait for the next round of the loop
 global leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 asked = []
 for host in get('ready','--prefix'):
  name = host[0].replace('ready/','')
  postchange('/pace/checksyncs.py syncrequest '+leaderip+' '+name+' '+host[1], name)
  asked.append(name)
 data['syncnow'] = asked
 return data

@app.route('/api/v1/hosts/discover', methods=['GET','POST'])
@login_required
@audit_command
def discover(data):
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    cmndstring = '/TopStor/getdiscovery.sh '
    postchange(cmndstring)
    return data 

#@app.route('/api/v1/hosts/possible', methods=['GET','POST'])
def hostspossible():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts, leaderip
 hosts = get('possible','--prefix')
 possiblehosts = []
 hid = 0
 for host in hosts:
  name = host[0].split('/')[1]
  ip = host[1]
  possiblehosts.append({'name':name, 'ip': ip, 'id': hid}) 
  hid +=1
 return jsonify(possiblehosts)

#@app.route('/api/v1/hosts/lost', methods=['GET','POST'])
def hostslost():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts
 hostsready()
 hostsactive()
 losthosts = []
 hid = 0
 for active in activehosts:
  if active['name'] not in str(readyhosts): 
   losthosts.append({'id': hid, 'name': active['name'], 'ip': active['ip']})
  hid += 1
 return jsonify(losthosts)

# QSD5.326, test 633 (QX-034) step 2: pools/delpool only queues DGdestroyPool on the owner and answers at once; the pool and
# its disks stay in 'host current' for some 30-40 s (DGst5 .. DGsu5 .. putzpool).  A newpool/addtopool sent right after the
# delete found 0 free disks, newraids() had no key for the layout and dgsinfo['newraid'][redundancy] raised KeyError -> 500.
# delpool now remembers the pools it queued for deletion (this process only: the API runs on the leader) and the pool calls
# wait (bounded) for those pools to leave the inventory before they compute the free layouts.
POOLDEL_WAIT = 90                    # longest wait of one pool call for a pending delete (s)
POOLDEL_POLL = 3                     # inventory refresh interval while waiting (s)
POOLDEL_FORGET = 300                 # a delete still not visible after this is forgotten (failed or refused, DGfa5)
_pooldel_pending = {}                # pool -> time its delete was queued
_pooldel_lock = threading.Lock()

def _pooldel_busy():
 # pools whose queued delete is not finished in the current inventory (the pool or one of its disks is still listed)
 now = timestamp()
 with _pooldel_lock:
  for pool, queued in list(_pooldel_pending.items()):
   still = pool in allinfo.get('pools', {}) or any(str(d.get('pool', '')) == pool for d in allinfo.get('disks', {}).values())
   if not still or now - queued > POOLDEL_FORGET:
    _pooldel_pending.pop(pool, None)
  return sorted(_pooldel_pending)

def _useable(value):
 # useable arrives as a string ("64.2") from the API clients while the size keys of newraids() are floats
 try:
  return float(value)
 except (TypeError, ValueError):
  return value

def _sizeavailable(newraid, redundancy, useable):
 return redundancy in newraid and len(newraid[redundancy]) > 0 and useable in newraid[redundancy]

def _newraid_after_pooldel(redundancy, useable):
 # newraids() of the inventory; while the exact layout/size is missing and a delete is pending, refresh and wait (bounded).
 # Returns (newraid, busy pools); busy is not empty only when the wait ran out.
 newraid = newraids(_diskinventory())
 waited = 0
 busy = _pooldel_busy()
 while busy and not _sizeavailable(newraid, redundancy, useable) and waited < POOLDEL_WAIT:
  _poolop_sleep(POOLDEL_POLL)
  waited += POOLDEL_POLL
  getalltime('yes')
  newraid = newraids(_diskinventory())
  busy = _pooldel_busy()
 if _sizeavailable(newraid, redundancy, useable):
  busy = []
 return newraid, busy

def _pooldel_conflict(busy):
 return jsonify({'response': 'error', 'pools': busy,
                 'message': 'requested layout/size not available (disks busy: pool delete in progress)'}), 409

# QSD5.330 (test 637 QX-038 step 3): Flask serves requests in threads; two parallel newpool calls ran the disk selection at the
# same time (fastselect keeps its working state in module globals -> one call raised -> HTTP 500), and neither call knew the
# disks the other had just queued (the new pool is in the inventory only after DGsetPool ran), so both could pick the same disks.
# Now newpool/addtopool/delpool run one at a time (_poolop_lock, from the inventory refresh to postchange; released while
# _newraid_after_pooldel sleeps), and the disks a create/add queued are left out of later selections until the inventory shows
# them in a pool (or POOLNEW_FORGET passed: the create failed). A layout that does not fit then is a deliberate 409.
POOLNEW_FORGET = 300                 # a queued create whose disks are still free after this is forgotten (s)
_poolnew_pending = {}                # disk -> time a create/add with it was queued
_poolop_lock = threading.Lock()
_poolop_ctx = threading.local()      # .held: this thread holds _poolop_lock

def _pool_serialised(f):
 @wraps(f)
 def decorated_function(*args, **kwargs):
  with _poolop_lock:
   _poolop_ctx.held = True
   try:
    return f(*args, **kwargs)
   finally:
    _poolop_ctx.held = False
 return decorated_function

def _poolop_sleep(seconds):
 # sleep without blocking the other pool calls (the caller holds _poolop_lock)
 if getattr(_poolop_ctx, 'held', False):
  _poolop_lock.release()
  try:
   sleep(seconds)
  finally:
   _poolop_lock.acquire()
 else:
  sleep(seconds)

def _poolnew_busy():
 # disks of a queued create/add that the inventory does not show in a pool yet
 now = timestamp()
 disks = allinfo.get('disks', {})
 with _pooldel_lock:
  for disk, queued in list(_poolnew_pending.items()):
   seen = disks.get(disk)
   inpool = seen is not None and 'free' not in str(seen.get('raid', 'free'))
   if inpool or now - queued > POOLNEW_FORGET:
    _poolnew_pending.pop(disk, None)
  return set(_poolnew_pending)

def _poolnew_queued(disks):
 with _pooldel_lock:
  for disk in disks:
   _poolnew_pending[disk] = timestamp()

def _diskinventory():
 # allinfo['disks'] without the disks of queued creates/adds
 busy = _poolnew_busy()
 return {disk: info for disk, info in allinfo['disks'].items() if disk not in busy}

def _poolnew_conflict(busy):
 return jsonify({'response': 'error', 'disks': sorted(busy),
                 'message': 'requested layout/size not available (disks busy: pool create in progress)'}), 409

@app.route('/api/v1/pools/dgsinfo', methods=['GET','POST'])
@login_required
@audit_command
def dgsinfo(data):
 global allinfo 
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 getalltime()
 dgsinfo = {'raids':allinfo['raids'], 'pools':allinfo['pools'], 'disks':allinfo['disks']}
 dgsinfo['newraid'] = newraids(allinfo['disks'])
 return jsonify(dgsinfo)

@app.route('/api/v1/pools/delpool', methods=['GET','POST'])
@login_required
@audit_command
@_pool_serialised
def dgsdelpool(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 # a pool that still holds volumes (NFS/CIFS/HOME/iSCSI) is not destroyed: their share containers and targets use its
 # datasets, so the forced export/destroy would hang (container flavour) or cut running clients
 if any(vinfo.get('pool') == data['pool'] for vinfo in allinfo['volumes'].values()):
  logmsg.sendlog('DGfa25','error','system',data['pool'])
  data['error'] = 'poolhasvolumes'
  return jsonify(data)
 data['owner'] = allinfo['pools'][data['pool']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 datastr = data['pool']+' '+data['user'] 
 cmndstring = '/TopStor/DGdestroyPool '+leaderip+' '+datastr
 if postchange(cmndstring,data['owner']) == 'queued':
  with _pooldel_lock:
   _pooldel_pending[data['pool']] = timestamp()
 # QX-037 step 3: the disks of a create stay in _poolnew_pending until an inventory read sees them in a pool (or 300 s);
 # a pool made and deleted between two reads left its disks "busy", so the next newpool missed the offered size. The
 # disks of a pool being deleted were clearly in a pool: forget their queued create.
 with _pooldel_lock:
  for dsk, dinfo in allinfo.get('disks', {}).items():
   if dinfo.get('pool') == data['pool']:
    _poolnew_pending.pop(dsk, None)
 for dsk, dinfo in allinfo.get('disks', {}).items():
  if dinfo.get('pool') == data['pool']:
   dels('manualdisks/'+dsk)
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return jsonify(data)

# QSD5.332: the vdev type a redundancy of addtopool adds ('raid6plus' before 'raid6', 'raid60'/'raid50' share their prefix);
# None = not known here (the request goes on as before)
def _addlayout(redundancy):
 r = str(redundancy)
 if 'volset' in r or 'single' in r:
  return 'stripe'
 if 'mirror' in r or 'raid10' in r:
  return 'mirror'
 if 'raid6plus' in r:
  return 'raidz3'
 if 'raid6' in r:
  return 'raidz2'
 if 'raid5' in r:
  return 'raidz1'
 return None

# the vdev types of a pool's data groups (allinfo['pools'][pool]['raids'] is in zpool status order: the data groups come
# before the logs/cache/spares/special/dedup sections, whose own mirrors are not data groups). Empty = not known.
def _pooldatalayouts(poolinfo):
 layouts = []
 if not poolinfo:
  return layouts
 for raid in poolinfo.get('raids', []):
  name = str(raid)
  if name.startswith(('log', 'cache', 'spare', 'special', 'dedup')):
   break
  if name.startswith('mirror'):
   layout = 'mirror'
  elif name.startswith('raidz3'):
   layout = 'raidz3'
  elif name.startswith('raidz2'):
   layout = 'raidz2'
  elif name.startswith('raidz'):
   layout = 'raidz1'
  elif name.startswith('stripe'):
   layout = 'stripe'
  else:
   continue
  if layout not in layouts:
   layouts.append(layout)
 return layouts

@app.route('/api/v1/pools/addtopool', methods=['GET','POST'])
@login_required
@audit_command
@_pool_serialised
def dgsaddtopool(data):
 global allinfo, myhost, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime('yes')
 keys = []
 dgsinfo = {'raids':allinfo['raids'], 'pools':allinfo['pools'], 'disks':allinfo['disks']}
 # QSD5.332 (test 639 QX-040 step 4): the requested group must have the layout of the pool's data groups; a single/volset
 # (stripe) group on a mirror/raidz pool removed its redundancy (volset: zpool add -f) or crashed (single: HTTP 500)
 wanted = _addlayout(data['redundancy'])
 poollayouts = _pooldatalayouts(dgsinfo['pools'].get(data['pool']))
 if wanted and poollayouts and wanted not in poollayouts:
  poollayout = '+'.join(poollayouts)
  requested = data['redundancy']+'('+wanted+')'
  logmsg.sendlog('DGfa26','error',data['user'],data['pool'],poollayout,requested)
  return jsonify({'response': 'error', 'error': 'mismatchedredundancy', 'pool': data['pool'], 'poollayout': poollayout,
                  'requested': data['redundancy'],
                  'message': 'mismatched redundancy: pool '+data['pool']+' is '+poollayout+', the requested '+requested
                             +' group does not match its layout; group not added'}), 400
 data['useable'] = _useable(data['useable'])
 dgsinfo['newraid'], busy = _newraid_after_pooldel(data['redundancy'], data['useable'])
 if busy:
  return _pooldel_conflict(busy)
 freedisks = _diskinventory()
 if not dgsinfo['newraid'].get(data['redundancy']) and _poolnew_busy():
  return _poolnew_conflict(_poolnew_busy())
 if not dgsinfo['newraid'].get(data['redundancy']):
  return jsonify({'response': 'error',
                  'message': 'No eligible data disks are available for this configuration'}), 400
 if data['useable'] not in dgsinfo['newraid'][data['redundancy']]:
  keys = list(dgsinfo['newraid'][data['redundancy']].keys())
  keys.append(float(data['useable']))
  keys.sort()
  diskindx = keys.index(float(data['useable'])) + 1
  if diskindx == len(keys):
   diskindx = len(keys) - 2 
  data['useable'] = keys[diskindx]
 disks =  dgsinfo['newraid'][data['redundancy']][data['useable']]
 if 'single' in data['redundancy']:
  selecteddisks = disks
 elif 'raid10' in data['redundancy']:
  bestdisks = selectraid10(leaderip,disks,freedisks,data['pool'])
  if len(bestdisks) < 1:
    return jsonify(data)
  selecteddisks = bestdisks.split(',')
 elif 'raid50' in data['redundancy']:
  bestdisks = selectraid50(leaderip,disks,freedisks,data['pool'])
  if len(bestdisks) < 1:
    return jsonify(data)
  selecteddisks = bestdisks.split(',')
 elif 'raid60' in data['redundancy']:
  bestdisks = selectraid60(leaderip,disks,freedisks,data['pool'])
  if len(bestdisks) < 1:
    return jsonify(data)
  selecteddisks = bestdisks.split(',')
 else:
  print('#########################')
  print('disks',disks)
  print('#########################')
  bestdisks = selectdisks(leaderip,disks,freedisks,data['pool'])
  print('bestdisks',bestdisks)
  print('#########################')
  if len(bestdisks) < 1:
    return jsonify(data)
  selecteddisks = bestdisks.split(',')
 data['owner'] = allinfo['pools'][data['pool']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 diskstring = ''
 for dsk in selecteddisks:
  diskstring += dsk+":"+dsk[-5:]+" "
 if 'mirror' in data['redundancy']:
  datastr = 'addmirror '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'volset' in data['redundancy']:
  datastr = 'addstripeset '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid5' in data['redundancy'] and 'raid50' not in data['redundancy']:     # 'raid5' is a substring of 'raid50': a RAID50 request used to be created as one big single-parity group (QSD5.269)
  datastr = 'addparity '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid6plus' in data['redundancy']:
  datastr = 'addparity3 '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid10' in data['redundancy']:
  datastr = 'addraid10 '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid50' in data['redundancy']:
  datastr = 'addraid50w'+str(raidwidthof('raid50',selecteddisks,allinfo['disks']))+' '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid60' in data['redundancy']:
  datastr = 'addraid60w'+str(raidwidthof('raid60',selecteddisks,allinfo['disks']))+' '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid6' in data['redundancy']:
  datastr = 'addparity2 '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 else:
  # no add command for this layout (e.g. 'single'): a deliberate 400, never an unhandled 500
  return jsonify({'response': 'error', 'error': 'unsupportedredundancy', 'requested': data['redundancy'],
                  'message': 'unsupported redundancy for adding to a pool: '+str(data['redundancy'])}), 400
 cmndstring = '/TopStor/DGsetPool '+leaderip+' '+datastr
 if postchange(cmndstring,data['owner']) == 'queued':
  _poolnew_queued(selecteddisks)
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return jsonify(data)
 
@app.route('/api/v1/pools/cachespares', methods=['GET', 'POST'])
@login_required
@audit_command
def dgscachespares(data):
    global allinfo, myhost, leaderip

    if 'baduser' in data['response']:
        return {'response': 'baduser'}

    try:
        cache_disks = data.get('cache_disks', [])
        if not cache_disks:
            return jsonify({'response': 'success', 'message': 'No disks to add.'})

        disk_ids_to_store = []
        for disk_id in cache_disks:
            if disk_id.startswith('/dev/disk/by-id/'):
                disk_ids_to_store.append(disk_id.split('/')[-1])
            else:
                disk_ids_to_store.append(disk_id)

        disks_str = " ".join(disk_ids_to_store)
        cmndstring = f"/TopStor/cachedisks.py add {leaderip} {disks_str}"
        postchange(cmndstring)

        return jsonify({
            'response': 'success',
            'message': f'Queued adding of {len(disk_ids_to_store)} spare cache disks.'
        })

    except Exception as e:
        return jsonify({
            'response': 'error',
            'message': f'Failed to process spare cache list via etcd: {str(e)}'
        }), 500

@app.route('/api/v1/pools/delcachespares', methods=['GET', 'POST'])
@login_required
@audit_command
def dgsdelcachespares(data):
    global allinfo, myhost, leaderip

    if 'baduser' in data['response']:
        return {'response': 'baduser'}

    try:
        disks_to_remove = data.get('cache_disks', [])

        if not disks_to_remove:
            return jsonify({'response': 'error', 'message': 'No disks provided'}), 400

        disks_str = " ".join(disks_to_remove)

        cmndstring = f"/TopStor/cachedisks.py del {leaderip} {disks_str}"
        postchange(cmndstring)

        return jsonify({
            'response': 'success',
            'message': f'Queued removal of {len(disks_to_remove)} cache disks'
        })

    except Exception as e:
        print(f"Error processing request: {e}")
        return jsonify({
            'response': 'error',
            'message': f'Failed to queue cache disk removal: {str(e)}'
        }), 500

@app.route('/api/v1/pools/newpool', methods=['GET','POST'])
@login_required
@audit_command
@_pool_serialised
def dgsnewpool(data):
    global allinfo, myhost, leaderip

    if 'baduser' in data['response']:
        return {'response': 'baduser'}

    getalltime('yes')

    # QX-038 step 1: validate before anything is queued. A disk named twice reached DGsetPool, which ran zpool create -f
    # seven times (rewriting the disk's label) before failing; unknown disks, a bad layout or useable ended in HTTP 500.
    def _refuse(msg, code=400):
        return jsonify({'response': 'error', 'message': msg}), code
    redundancy = str(data.get('redundancy', '') or '')
    if redundancy not in ('mirror', 'raid10', 'raid5', 'raid50', 'raid6', 'raid60', 'raid6plus', 'single', 'volset'):
        return _refuse('unknown redundancy: '+redundancy)
    reqdisks = data.get('disks')
    if reqdisks and not isinstance(reqdisks, list):
        reqdisks = [reqdisks]
    if reqdisks:
        if len(set(reqdisks)) != len(reqdisks):
            return _refuse('a disk is listed twice in disks')
        for dsk in reqdisks:
            dinfo = allinfo['disks'].get(dsk)
            if dinfo is None:
                return _refuse('no such disk: '+str(dsk))
            if 'free' not in str(dinfo.get('raid', '')) and 'free' not in str(dinfo.get('status', '')):
                return _refuse('disk is not free: '+str(dsk)+' (pool '+str(dinfo.get('pool', ''))+')', 409)
        data['disks'] = reqdisks
    else:
        if str(data.get('useable', '') or '').strip() == '':
            return _refuse('missing parameter: useable')
        try:
            float(data['useable'])
        except (TypeError, ValueError):
            return _refuse('parameter must be a number: useable')

    manual_cache = data.get('cache')
    if not isinstance(manual_cache, list):
        manual_cache = []
    excluded_disks = ','.join(manual_cache)

    if data.get('disks'):
        selecteddisks = data['disks']
        busy = _poolnew_busy() & set(selecteddisks)
        if busy:
            return _poolnew_conflict(busy)
    else:
        keys = []
        dgsinfo = {'raids':allinfo['raids'], 'pools':allinfo['pools'], 'disks':allinfo['disks']}
        data['useable'] = _useable(data['useable'])
        dgsinfo['newraid'], busy = _newraid_after_pooldel(data['redundancy'], data['useable'])
        if busy:
            return _pooldel_conflict(busy)
        freedisks = _diskinventory()
        if not dgsinfo['newraid'].get(data['redundancy']) and _poolnew_busy():
            return _poolnew_conflict(_poolnew_busy())
        if not dgsinfo['newraid'].get(data['redundancy']):
            return jsonify({
                'response': 'error',
                'message': 'No eligible data disks are available for this configuration'
            }), 400

        if data['useable'] not in dgsinfo['newraid'][data['redundancy']]:
            # QX-037 step 3: a size that is not offered was replaced by another one without a word (42.80 GB asked,
            # a 22.47 GB pool built). Only a rounding difference (within 1 %) is matched; anything else is refused.
            keys = list(dgsinfo['newraid'][data['redundancy']].keys())
            want = float(data['useable'])
            near = [k for k in keys if want > 0 and abs(float(k) - want) <= 0.01 * want]
            if not near:
                return jsonify({
                    'response': 'error',
                    'offered': sorted(float(k) for k in keys),
                    'message': 'requested layout/size not available: '+str(data['redundancy'])+' '+str(data['useable'])+' GB (reload the Disk Groups page)'
                }), 409
            data['useable'] = min(near, key=lambda k: abs(float(k) - want))

        disks = dgsinfo['newraid'][data['redundancy']][data['useable']]

        if 'single' in data['redundancy']:
            selecteddisks = [disk for disk in disks if disk not in manual_cache][:1]
        elif 'raid10' in data['redundancy']:
            bestdisks = selectraid10(leaderip, disks, freedisks, '', excluded_disks)
            if len(bestdisks) < 1:
                return jsonify({
                    'response': 'error',
                    'message': 'No eligible data disks are available for this configuration'
                }), 400
            selecteddisks = bestdisks.split(',')
        elif 'raid50' in data['redundancy']:
            bestdisks = selectraid50(leaderip, disks, freedisks, '', excluded_disks)
            if len(bestdisks) < 1:
                return jsonify({
                    'response': 'error',
                    'message': 'No eligible data disks are available for this configuration'
                }), 400
            selecteddisks = bestdisks.split(',')
        elif 'raid60' in data['redundancy']:
            bestdisks = selectraid60(leaderip, disks, freedisks, '', excluded_disks)
            if len(bestdisks) < 1:
                return jsonify({
                    'response': 'error',
                    'message': 'No eligible data disks are available for this configuration'
                }), 400
            selecteddisks = bestdisks.split(',')
        else:
            bestdisks = selectdisks(leaderip, disks, freedisks, '', excluded_disks)
            if len(bestdisks) < 1:
                return jsonify({
                    'response': 'error',
                    'message': 'No eligible data disks are available for this configuration'
                }), 400
            selecteddisks = bestdisks.split(',')

    if not selecteddisks:
        return jsonify({
            'response': 'error',
            'message': 'No eligible data disks are available for this configuration'
        }), 400

    diskstring = ''
    for dsk in selecteddisks:
        diskstring += dsk+":"+dsk[-5:]+" "

    data['owner'] = allinfo['disks'][selecteddisks[0]]['host']
    ownerip = allinfo['hosts'][data['owner']]['ipaddress']

    cachestring = ''
    if str(data.get('cache_bool')).lower() == 'true':

        if manual_cache and isinstance(manual_cache, list) and len(manual_cache) > 0:
            cachestring = "cache "
            for dsk in manual_cache:
                cachestring += dsk+":"+dsk[-5:]+" "

        else:
            cache_candidates = []
            if 'raids' in allinfo:
                for raid_data in allinfo['raids'].values():
                    if raid_data.get('status') == 'cache':
                         for d in raid_data.get('disks', []):
                             disk_info = allinfo['disks'].get(d)
                             if disk_info and disk_info.get('host') == data['owner']:
                                 cache_candidates.append(d)

            available_cache = [d for d in cache_candidates if d not in selecteddisks]
            if available_cache:
                cid = available_cache[0]
                cachestring = "cache " + cid + ":" + cid[-5:] + " "
            else:
                print(f"LOG: Cache requested for host {data['owner']}, but no matching disks found in Spare Cache List.")

    print('#############################3')
    print(';;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;')
    print(selecteddisks)
    print('#########################333')

    data['owner'] = allinfo['disks'][selecteddisks[0]]['host']
    ownerip = allinfo['hosts'][data['owner']]['ipaddress']

    if 'single' in data['redundancy']:
        datastr = 'Single '+data['user']+' '+data['owner']+" "+selecteddisks[0]+" "+selecteddisks[0][-5:]+" "+cachestring+" "+" nopool "+data['user']+" "+data['owner']
    elif 'mirror' in data['redundancy']:
        datastr = 'mirror '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" "+"nopool "+data['user']+" "+data['owner']
    elif 'volset' in data['redundancy']:
        datastr = 'stripeset '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid5' in data['redundancy'] and 'raid50' not in data['redundancy']:     # see addtopool: raid50 must not be taken for raid5
        datastr = 'parity '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid6plus' in data['redundancy']:
        datastr = 'parity3 '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid10' in data['redundancy']:
        datastr = 'raid10 '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid50' in data['redundancy']:
        datastr = 'raid50w'+str(raidwidthof('raid50',selecteddisks,allinfo['disks']))+' '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid60' in data['redundancy']:
        datastr = 'raid60w'+str(raidwidthof('raid60',selecteddisks,allinfo['disks']))+' '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid6' in data['redundancy']:
        datastr = 'parity2 '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']

    cmndstring = '/TopStor/DGsetPool '+leaderip+' '+datastr+' '+data['user']
    if postchange(cmndstring, data['owner']) == 'queued':
        _poolnew_queued(selecteddisks)
        # QX-038 step 2: disks the admin chose (disks[]) are kept as chosen: the optimizer (pace/selectspare.py) moved one
        # disk of a mirror made of two zfs2 disks to zfs1 within 15 s. manualdisks/<disk> tells it to leave the raid
        # alone (the healing of a failed disk still runs); disks the product picked itself lose the mark.
        for dsk in selecteddisks:
            if data.get('disks'):
                put(leaderip, 'manualdisks/'+dsk, data['user'])
            else:
                dels('manualdisks/'+dsk)

    return jsonify(data)

@app.route('/api/v1/pools/updatecache', methods=['GET','POST'])
@login_required
@audit_command
def dgsupdatecache(data):
    global allinfo, myhost, leaderip

    if 'baduser' in data['response']:
        return {'response': 'baduser'}

    getalltime('yes')

    pool = data.get('pool')
    if not pool or pool not in allinfo['pools']:
        return jsonify({'response': 'error', 'message': 'Pool not found'}), 400

    pool_data = allinfo['pools'][pool]
    old_cache_disks = []
    for raidId in pool_data.get('raids', []):
        if raidId.split('_')[0] == 'cache':
            old_cache_disks.extend(allinfo['raids'].get(raidId, {}).get('disks', []))

    data['owner'] = pool_data['host']

    new_cache = data.get('cache')
    if not isinstance(new_cache, list):
        new_cache = [new_cache] if new_cache else []
    # QX-032 step 6: no route removed a read cache. Now a call without `cache` (or cache=none) removes the pool's cache;
    # cache=auto keeps the old auto-selection of the smallest free disk on the owner
    autopick = new_cache in (['auto'],)
    removeonly = (not new_cache or new_cache in (['none'],)) and len(old_cache_disks) > 0
    if new_cache in (['none'],) and not old_cache_disks:
        return jsonify({'response': 'error', 'message': 'Pool '+pool+' has no read cache to remove'}), 400
    if autopick or new_cache in (['none'],):
        new_cache = []

    if removeonly:
        pass
    elif not new_cache:
        # Smart auto-selection: rather than a fixed size cutoff, look at
        # every free disk on this pool's owner node and treat whichever
        # ones sit at the smallest size tier - strictly smaller than the
        # rest - as the natural cache candidates (mirrors how a real
        # deployment usually mixes a few small fast disks in with a
        # majority of larger ones). If every disk on the host is the same
        # size, nothing stands out as "smaller than the rest", so there's
        # no candidate.
        free_disk_ids = allinfo['raids'].get('free', {}).get('disks', [])
        local_sizes = {}
        for did in free_disk_ids:
            disk_info = allinfo['disks'].get(did, {})
            if disk_info.get('host') != data['owner']:
                continue
            if did in old_cache_disks:
                continue
            try:
                local_sizes[did] = float(disk_info.get('size', 0))
            except (TypeError, ValueError):
                continue

        if local_sizes:
            smallest = min(local_sizes.values())
            largest = max(local_sizes.values())
            if smallest < largest:
                candidates = [d for d, s in local_sizes.items() if s == smallest]
                new_cache = [min(candidates, key=lambda d: local_sizes[d])]

    if not new_cache and not removeonly:
        return jsonify({
            'response': 'error',
            'message': f'No disk on {data["owner"]} is smaller than the rest to use as cache'
        }), 400

    new_cache = [d for d in new_cache if d not in old_cache_disks]
    if not new_cache and not removeonly:
        return jsonify({
            'response': 'error',
            'message': 'Selected disk is already this pool\'s cache'
        }), 400

    ownerip = allinfo['hosts'][data['owner']]['ipaddress']

    oldstring = ''
    for dsk in old_cache_disks:
        oldstring += dsk+":"+dsk[-5:]+" "
    newstring = ''
    for dsk in new_cache:
        newstring += dsk+":"+dsk[-5:]+" "

    datastr = 'updatecache '+data['user']+' '+data['owner']+' '+pool+' old '+oldstring+'new '+newstring+'nopool'
    cmndstring = '/TopStor/DGsetPool '+leaderip+' '+datastr+' '+data['user']
    postchange(cmndstring, data['owner'])

    return jsonify(data)

@app.route('/api/v1/volumes/stats', methods=['GET','POST'])
@login_required
@audit_command
def volumestats(data):
 global allinfo 
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 getalltime()
 volstats = allvolstats(leaderip, deepcopy(allinfo))
 return jsonify(volstats)

@app.route('/api/v1/volumes/volumelist', methods=['GET','POST'])
@login_required
@audit_command
def volumeslist(data):
 global allinfo 
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 getalltime()
 volumes = []
 vid = 0
 for vol in allinfo['volumes']:
  volumes.append({'id':vid, 'text':vol.split('_')[0], 'fullname':vol,'pool':allinfo['volumes'][vol]['pool']})
  vid += 1
 return jsonify(volumes)

@app.route('/api/v1/tenants/tenantinfo', methods=['GET','POST'])
@login_required
@audit_command
def tenantsinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 alltenants = gettenants()
 # test 3015 QX-437 (F-089): allpools is filled only by volumes/poolsinfo; after a fapi restart this was a NameError (HTTP 500)
 alltenants.append({'id':len(getpools()), 'text':'Cluster'})
 return jsonify({'results':alltenants})



@app.route('/api/v1/volumes/poolsinfo', methods=['GET','POST'])
@login_required
@audit_command
def volpoolsinfo(data):
 global allpools
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 allpools = getpools()
 return jsonify({'results':allpools})


@app.route('/api/v1/volumes/snapshots/snapshotsinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumessnapshotsinfo(data):
 global allvolumes, alldsks, allinfo
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 snaplist = {'Once':[], 'Minutely': [], 'Hourly': [], 'Weekly':[], '-':[]}
 periodlist = {'Minutely': [], 'Hourly': [], 'Weekly':[], 'Trend': []}
 getalltime()
 allgroups = getgroups()
 alllist = []
 snappriods = []
 for snap in allinfo['snapshots']:
  allinfo['snapshots'][snap]['date'] = datetime.strptime(allinfo['snapshots'][snap]['creation'], '%a %b %d %Y').strftime('%d-%B-%Y')
  print('#####################################33')
  print(allinfo['snapshots'][snap])
  print('#####################################33')
  snaplist[allinfo['snapshots'][snap]['snaptype']].append(allinfo['snapshots'][snap].copy())
  alllist.append(allinfo['snapshots'][snap].copy())
 for period in allinfo['snapperiods']:
  snappriods.append(allinfo['snapperiods'][period].copy())
  periodlist[allinfo['snapperiods'][period]['periodtype']].append(allinfo['snapperiods'][period].copy())
 return jsonify({'allsnaps':alllist, 'Once':snaplist['Once'], 'Hourly':snaplist['Hourly'], 'Weekly':snaplist['Weekly'], 'Minutely':snaplist['Minutely'] ,'allperiods':snappriods, 'Minutelyperiod':periodlist['Minutely'], 'Hourlyperiod':periodlist['Hourly'], 'Weeklyperiod':periodlist['Weekly']})

def volumesinfo(prot='all'):
 global allvolumes, alldsks, allinfo
 getalltime()
 allgroups = getgroups()
 volgrouplist = []
 volumes = []
 if prot == 'all':
   prot = 'S'
   prot2 = 'H'
 else:
  prot2 = prot
 for volume in allinfo['volumes']:
  if prot in allinfo['volumes'][volume]['prot'] or prot2 in allinfo['volumes'][volume]['prot']:
   volgrps = []
   # test 3033 QX-462 (F-104b): homes too; a home's own access is its user's name, not a listed group: kept as the name
   if prot in ['CIFS','NFS','HOME']:
    print('##################')
    print(allinfo['volumes'][volume])
    print('##################')
    try:
        volgrouplist =  deepcopy(allinfo['volumes'][volume]['groups'])
    except:
        volgrouplist=[]
    if type(volgrouplist) != list:
      volgrouplist = volgrouplist.split(',')
    for group in allgroups:
     if group[0] in volgrouplist:
      volgrps.append(group[1])
    if prot == 'HOME':
     known = [group[0] for group in allgroups]
     volgrps += [g for g in volgrouplist if g and g not in known and g != 'NoGroup']
   volumes.append(deepcopy(allinfo['volumes'][volume]))
   volumes[-1]['groups'] = deepcopy(volgrps)
   if 'chappas' in volumes[-1]:   # the iSCSI CHAP secret is in no answer (test 653 QX-054)
    volumes[-1]['chappas'] = chap_shown(volumes[-1]['chappas'])
 return volumes


@app.route('/api/v1/volumes/CIFS/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumescifsinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo('CIFS') 
 return jsonify({'allvolumes':volumes})

@app.route('/api/v1/volumes/ISCSI/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumesiscsiinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo('ISCSI') 
 return jsonify({'allvolumes':volumes})

@app.route('/api/v1/volumes/NFS/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumesnfsinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo('NFS') 
 return jsonify({'allvolumes':volumes})

@app.route('/api/v1/volumes/HOME/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumeshomeinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo('HOME') 
 return jsonify({'allvolumes':volumes})

# S3 buckets: there is no S3 backend, so the list is empty (no volume has prot S3); the route answered 404 and the
# S3 Buckets page showed a console error every 10 s (test 657 QX-058 step 1)
@app.route('/api/v1/volumes/S3/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumess3info(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo('S3') 
 return jsonify({'allvolumes':volumes})

@app.route('/api/v1/volumes/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumesallinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo() 
 return jsonify({'allvolumes':volumes})



@app.route('/api/v1/pools/poolsinfo', methods=['GET','POST'])
@login_required
@audit_command
def poolsinfo(data):
 global allpools
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 allpools = getpools()
 allpools.append({'id':len(allpools), 'text':'-------'})
 return jsonify({'results':allpools})

@app.route('/api/v1/groups/groupchange', methods=['GET','POST'])
@login_required
@audit_command
def pgroupchange(data):
 global leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 if data.get('name') == EVERYONE:
  data['error'] = 'everyonefixed'     # all users are always members of Everyone: nobody changes it
  return data
 usrs = data.get('users')
 usrstr = ''
 if len(usrs) < 1:
  usrstr = 'NoUser'
 else:
  for usr in usrs.split(','):
   for suser in allusers:
    if str(suser['id']) == str(usr):
     usrstr += suser['name']+',' 
  usrstr = usrstr[:-1]
 cmndstring = '/TopStor/UnixChangeGroup '+leaderip+' '+' '+data.get('name')+' users'+usrstr+' '+data['user']+' '+'change'
 postchange(cmndstring)
 return data

@app.route('/api/v1/replication/addpartner', methods=['GET','POST'])
@login_required
@audit_command
def partneradd(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 cmndstring = '/TopStor/PartnerAdd.py '+data.get('partnerip')+' '+data.get('partneralias')+' '+data.get('replitype')+' '+data.get('repliport')+' '+data.get('phrase')+' '+data.get('user')
 postchange(cmndstring)
 return data

@app.route('/api/v1/users/userchange', methods=['GET','POST'])
@login_required
@audit_command
def userchange(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # F-091 (test 3017 QX-441): any logged-in user could change a user's groups or an NFS tenant user; that is the Users &
 # Groups privilege (Box_Users), as userdel (F-090) and tenant/adduser (F-088). A missing tenant= means the cluster.
 if not has_privilege('Box_Users', data['response']):
  logmsg.sendlog('Priv1004', 'error', 'system', str(data['response']))
  return jsonify({'response': data['response'], 'error': 'noprivilege'}), 403
 data['tenant'] = data.get('tenant') or 'Cluster'
 grps = data.get('groups')
 groupstr = ''
 if 'Cluster' not in data['tenant']:
     volinfo = nfs_tenant(data['tenant'])   # F-092
     if volinfo is None:
      return {'response': data['response'], 'error': 'notnfs'}
     data['owner'] = 'leader'
     if 'NFS' in volinfo[0]:
        data['owner'] = volinfo[0].split('/')[2]
        pool = volinfo[0].split('/')[3]
        if len(grps) < 3:
            grps = 'NoGroup'
     cmndstring = '/TopStor/TenantChangeUser '+leaderip+' '+data['name']+' groups'+grps+' '+pool+' '+data['tenant']+' '+data['response']
     postchange(cmndstring,data['owner'])
     return data
 groupstr, bad = resolve_groups(grps, getgroups())
 if bad:
  # a clear refusal (HTTP 400, so the UI queue counts it as failed) instead of an unhandled exception and HTTP 500
  data['response'] = 'error'
  data['error'] = 'invalid group: '+','.join(bad)
  return jsonify(data), 400
 groupstr = with_everyone(groupstr)
 cmndstring = '/TopStor/UnixChangeUser '+leaderip+' '+data.get('name')+' groups'+groupstr+' '+data['user']+' '+'change'
 postchange(cmndstring)
 return data


 
@app.route('/api/v1/info/onedaylog', methods=['GET','POST'])
@login_required
@audit_command
def getonedaylog(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 result = onedaylog() 
 return result 
@app.route('/api/v1/info/logs', methods=['GET','POST'])
@login_required
@audit_command
def getalllogs(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 notif = getlogs(keynames=apikey_names())   # QC-FIX F-021: key users shown as 'apikey <name>'
 return jsonify({'alllogs': notif})

@app.route('/api/v1/info/commandlog', methods=['GET','POST'])
@login_required
@audit_command
def getcommandlog(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 commands = get_command_log(data['user'])
 return jsonify({'response': 'Ok', 'commands': commands})


@app.route('/api/v1/login/renewtoken', methods=['GET','POST'])
@login_required
@audit_command
def renewtoken(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 user = loggedusers[data['token']]['user']
 setlogin(leaderip,myhost, user,'!',data['token'])
 return data


@app.route('/api/v1/info/cversion', methods=['GET','POST'])
@login_required
@audit_command
def getcversion(data):
    global leaderip, leader, myhost
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    #cmdline='/TopStor/getcversion.sh '+leaderip+' '+leader+' '+myhost
    #subprocess.run(cmdline,stdout=subprocess.PIPE)
    #postchange(cmdline)
    cversions = get('cversion/'+myhost)[0]
    return { 'response':'Ok', 'cversion': str(cversions)}



@app.route('/api/v1/info/notification', methods=['GET','POST'])
@login_required
@audit_command
def getnotification(data):
 global leaderip, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 notifbody = get('notification')[0].split(' ')[1:]
 isinsync = get('isinsync')[0]
 with open('/root/tmptmp','a') as f:
    f.write(str(notifbody))
 requests = get('request','--prefix')
 requestdict = {}
 for req in requests:
  reqname = req[0].split('/')[1]
  reqhost = req[0].split('/')[2]
  reqstatus = req[1]
  if reqname not in requestdict:
   requestdict[reqname] = {}
  requestdict[reqname][reqhost] = reqstatus
 try:
    msg = logdict[notifbody[3]]
 except:
    msg = logdict['NotSupported']
    logmsg.sendlog('NotSupported','warning','system',str(notifbody))
    return { 'isinsync': isinsync, 'response': 'Ok' }
    
   
 msgbody = '.'
 notifc = 6
 for word in msg[4:]:
  if word == r'\:':
   # an escaped colon in msgsglobal.txt is a literal ':' in the text, not a placeholder (e.g. Priv1004)
   msgbody = msgbody[:-1]+' :.'
  elif word == ':':
   try:
    msgbody = msgbody[:-1]+' '+notifbody[notifc]+'.'
   except:
    msgbody = str(msgbody) +' '+str(notifbody)+'parseerror.'
    with open('/root/fapierror','w') as f:
     f.write(msgbody+'\n'+str(msg))
    print('notification parse error')
    print('############################')
   notifc += 1
  elif len(word) > 0:
   msgbody = msgbody[:-1]+' '+word+'.' 
 notif = { 'isinsync': isinsync, 'importance':msg[0].replace(':',''), 'msgcode': notifbody[3], 'date':notifbody[0], 'time':notifbody[1],
	 'host':notifbody[2], 'type':notifbody[4], 'user': keyuser(notifbody[5], apikey_names()), 'msgbody': msgbody[1:],'requests':requestdict, 'response':'Ok'}
 return jsonify(notif)

# QSD5.348 (test 663 QX-064): volumes/snapshots/create had no parameter check: a missing key, an unknown snapsel or owner was a
# KeyError (HTTP 500 "internal error"), a bad Once name or a bad every/keep went on to the scripts (which clamp 0/-1/abc to 1).
# snapcreate_guard() checks the call against the leader's cached info (allinfo) before anything is queued; it returns the
# refusal text or None. Only the keys of the chosen snapsel are checked; extra keys stay accepted.
SNAPCREATE_KEYS = {'Once': ['pool', 'volume', 'name'], 'Minutely': ['pool', 'volume', 'every', 'keep'],
                   'Hourly': ['pool', 'volume', 'sminute', 'every', 'keep'], 'Weekly': ['pool', 'volume', 'stime', 'every', 'keep']}
SNAPCREATE_NAME = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,63}$')
SNAPCREATE_DAYS = ('sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat')

def snapcreate_guard(data, info):
 def missing(key):
  return str(data.get(key, '')) == ''
 def whole(key, low, high=None):
  value = str(data[key])
  if not re.match(r'^[0-9]{1,9}$', value):
   return False
  return int(value) >= low and (high is None or int(value) <= high)
 for key in ('snapsel', 'owner'):
  if missing(key):
   return 'missing parameter: '+key
 snapsel = data['snapsel']
 if snapsel not in SNAPCREATE_KEYS:
  return 'invalid parameter: snapsel (Once, Minutely, Hourly, Weekly)'
 for key in SNAPCREATE_KEYS[snapsel]:
  if missing(key):
   return 'missing parameter: '+key
 if data['owner'] not in info.get('hosts', {}):
  return 'no such node: '+data['owner']
 if data['pool'] not in info.get('pools', {}):
  return 'no such pool: '+data['pool']
 volume = info.get('volumes', {}).get(data['volume'])
 if not isinstance(volume, dict) or volume.get('pool') != data['pool']:
  return 'no such volume: '+data['volume']
 if snapsel == 'Once':
  if not SNAPCREATE_NAME.match(data['name']):
   return 'invalid character in parameter: name'
  return None
 if snapsel == 'Hourly' and not whole('sminute', 0, 59):
  return 'invalid parameter: sminute'
 if snapsel == 'Weekly':
  stime = re.match(r'^([0-9]{1,2}):([0-9]{2})$', str(data['stime']))
  if not stime or int(stime.group(1)) > 23 or int(stime.group(2)) > 59:
   return 'invalid parameter: stime'
  # for Weekly 'every' is the day of the week (the UI sends its sday, e.g. Sat): the cron day-of-week field
  if str(data['every']).lower() not in SNAPCREATE_DAYS and not whole('every', 0, 7):
   return 'invalid parameter: every'
 elif not whole('every', 1):
  return 'parameter must be a positive number: every'
 if not whole('keep', 1):
  return 'parameter must be a positive number: keep'
 return None

@app.route('/api/v1/volumes/snapshots/create', methods=['GET','POST'])
@login_required
@audit_command
def volumesnapshotscreate(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 datastr = ''
 getalltime()
 refusal = snapcreate_guard(data, allinfo)
 if refusal:
  return jsonify({'response': 'error', 'message': refusal}), 400
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 data['leaderip'] = leaderip
 # QSD5.345 (test 660 QX-061 step 5): a Once snapshot is stored as <name>.<epoch>, so a repeated name on the same volume
 # made a second snapshot; refuse it here (nothing queued). The same name on another volume is allowed.
 if data['snapsel'] == 'Once':
  for snap in allinfo['snapshots'].values():
   if snap.get('fullname','').split('@')[0] != data['pool']+'/'+data['volume']:
    continue
   base = snap.get('name','')
   if '.' in base and base.rsplit('.',1)[1].isdigit():
    base = base.rsplit('.',1)[0]
   if base == data.get('name'):
    return jsonify({'response': 'error', 'error': 'snapexists',
                    'message': 'Snapshot name already exists on volume '+data['volume']+': '+data['name']}), 400
 switch = { 'Once':['snapsel','leaderip', 'name','pool','volume'], 'Minutely':['snapsel', 'leaderip', 'pool', 'volume', 'every', 'keep'],
	'Hourly':['snapsel', 'leaderip', 'pool', 'volume', 'sminute', 'every', 'keep'], 
	'Weekly':['snapsel', 'leaderip', 'pool', 'volume', 'stime', 'every', 'keep'] }
 datastr = ''
 for param in switch[data['snapsel']]:
  datastr +=data[param]+' '
 #datastr = data['name']+' '+data['pool']+' '+data['volume']+' '+data['user']
 if 'receiver' not in data:
   datastr += 'NoReceiver'
 else:
   datastr += data['receiver']
 print('#############################')
 print(masksecrets(data))   # QC-FIX F-040
 print(datastr)
 print('###########################')
 cmndstring = '/TopStor/SnapshotCreate'+datastr+' '+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return data


# iSCSI CHAP (QSD5.341, test 653 QX-054): volumes/create and volumes/config replaced the request's chapuser/chappas with one
# built-in pair, the same on every installation, and returned it in the answer; the scripts set it on the TPG only, with
# authentication=0, so CHAP was never asked. Now the requested pair is checked here (HTTP 400, nothing queued, when bad), the
# secret goes on encrypted (encthis.sh, as the CIFS domain password; the clear secret is decrypted only by
# /pace/iscsichap.sh, which writes it to the node ACLs in configfs) and no answer, trace or command log carries it.
# 'nochap' = no CHAP (no chapuser/chappas in the request); 'clearchap' (volumes/config chapuser=nochap) removes it.
CHAP_NONE = 'nochap'
CHAP_CLEAR = 'clearchap'
CHAP_SECRETS = ('chappas',)     # request keys never echoed nor written to cmdaudit.log
_CHAPUSER_CHARS = re.compile(r'[A-Za-z0-9._:-]*')      # fullmatch: '$' would let a final newline in
_CHAPPAS_CHARS = re.compile(r'[A-Za-z0-9._:@!-]*')

def chap_raw(data, key):
 # the value as it was sent: login_required removes blanks, so a secret with a blank must be refused, not shortened
 val = request.args.get(key)
 if val is None:
  val = data.get(key)
 return None if val is None else str(val)

def chap_check(user, secret):
 # None when good, else the message of the HTTP 400 (it never contains the secret)
 if user is not None:
  if not _CHAPUSER_CHARS.fullmatch(user):
   return 'invalid character in chapuser: use letters, digits and . _ : - (1 to 64 characters); nothing changed'
  if not 1 <= len(user) <= 64:
   return 'chapuser must be 1 to 64 characters (letters, digits and . _ : -); nothing changed'
 if secret is not None:
  if not _CHAPPAS_CHARS.fullmatch(secret):
   return 'invalid character in chappas: use letters, digits and . _ : @ ! - (12 to 16 characters); nothing changed'
  if not 12 <= len(secret) <= 16:
   return 'chappas must be 12 to 16 characters (letters, digits and . _ : @ ! -); nothing changed'
 return None

def chap_encrypt(user, secret):
 # the secret on stdin, not on the command line (ps, the cmdaudit command list); '/' cannot be in a '/' separated record
 try:
  out = subprocess.run(['/TopStor/encthis.sh', user, '-'], input=(secret+'\n').encode(), stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL).stdout.decode()
  enc = out.split('_result')[1].strip()
 except Exception:
  return None
 if not enc or not re.fullmatch(r'[A-Za-z0-9+/=]+', enc):
  return None
 return 'chapenc_'+enc.replace('/','@@sep')

def chap_refuse(message, err='invalidchap'):
 return jsonify({'response': 'error', 'error': err, 'message': message}), 400

# QC-FIX F-043 (test 2940 QX-237): one address is one TPG with one set of ACLs: every iSCSI volume on it must have the
# same CHAP user AND secret (F-037 compared the user only: a second secret for the same user rewrote the shared ACL and
# locked the other LUN's initiator out). The stored secrets are decrypted for the comparison only, never shown.
CHAP_RESERVED = ('nochap', 'clearchap', '-', 'null', 'none')
def chap_reserved(user):
 if user is not None and str(user).strip().lower() in CHAP_RESERVED:
  return 'invalid parameter: chapuser ('+str(user)+' is a reserved word, it would mean no CHAP); nothing changed'
 return None

def chap_decrypt(user, token):
 token = str(token or '')
 if not token.startswith('chapenc_'):
  return None
 try:
  out = subprocess.run(['/TopStor/decthis.sh', str(user), token[len('chapenc_'):].replace('@@sep', '/')],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode()
  m = re.search(r'_result(.*)_result', out)
  return m.group(1) if m else None
 except Exception:
  return None

def chap_nouser(u):
 return '' if str(u) in ('', CHAP_NONE, CHAP_CLEAR, 'None', 'MoatazNegm') else str(u)

def chap_peer_refusal(ipaddress, user, secret, token, skipname=''):
 """None, or the message why a volume with CHAP user/secret (secret clear, or None: compare token) may not be on ipaddress"""
 want = chap_nouser(user)
 mysecret = None
 for vname, vol in list(allinfo.get('volumes', {}).items()):
  if vname == skipname or not isinstance(vol, dict) or 'ISCSI' not in str(vol.get('prot', '')):
   continue
  if str(vol.get('ipaddress', '')) != str(ipaddress):
   continue
  have = chap_nouser(vol.get('chapuser', CHAP_NONE))
  pre = 'CHAP must be the same for every iSCSI volume on '+str(ipaddress)+': volume '+str(vname)+' '
  if have != want:
   return pre+('has no CHAP' if have == '' else 'has chapuser '+have)
  if want == '':
   continue
  if mysecret is None:
   mysecret = secret if secret is not None else chap_decrypt(want, token)
  other = chap_decrypt(have, vol.get('chappas', ''))
  if mysecret is None or other is None or other != mysecret:
   return pre+'has another secret for chapuser '+have
 return None

def chap_peer_refuse(data, name, ipaddress, message):
 logmsg.sendlog('ISCSIfa03','error',data.get('user','system'),str(name),str(ipaddress))
 return chap_refuse(message, 'chapmismatch')

def chap_reserved_refuse(data, name, message):
 logmsg.sendlog('ISCSIfa02','error',data.get('user','system'),str(name))
 return chap_refuse(message, 'invalidchap')

def chap_hide(data):
 for k in CHAP_SECRETS:
  if k in data:
   data[k] = '***'

def chap_shown(token):
 # what an answer shows of a stored secret
 return '' if str(token) in ('', CHAP_NONE, CHAP_CLEAR, 'None') else '***'

# (chapuser, chappas token) for volumes/create, or (None, message) when refused
def chap_create(data):
 user, secret = chap_raw(data, 'chapuser'), chap_raw(data, 'chappas')
 if user == '':
  user = None
 if secret == '':
  secret = None
 if user == CHAP_NONE and secret is None:
  user = None
 if user is None and secret is None:
  return CHAP_NONE, CHAP_NONE
 msg = chap_reserved(user) or chap_check(user, secret)
 if msg:
  return None, msg
 if user is None or secret is None or user == CHAP_NONE:
  return None, 'chapuser and chappas are given together (or neither, for no CHAP); nothing changed'
 token = chap_encrypt(user, secret)
 if token is None:
  return None, 'the CHAP secret could not be stored; nothing changed'
 return user, token

# the same for volumes/config: what is not sent stays as it is; chapuser=nochap removes CHAP
def chap_config(data, volume):
 curuser, curtoken = str(volume.get('chapuser', CHAP_NONE)), str(volume.get('chappas', CHAP_NONE))
 user, secret = chap_raw(data, 'chapuser'), chap_raw(data, 'chappas')
 # F-043: chapuser= chappas= sent and both empty switches CHAP off (was a silent no-op); not sent: unchanged
 if user == '' and secret == '' and chap_nouser(curuser) != '':
  return CHAP_NONE, CHAP_CLEAR
 if user == '':
  user = None
 if secret == '':
  secret = None
 if user is None and secret is None:
  return curuser, curtoken
 if user == CHAP_NONE and secret is None:
  return CHAP_NONE, CHAP_CLEAR
 msg = chap_reserved(user) or chap_check(user, secret)
 if msg:
  return None, msg
 if user == CHAP_NONE:
  return None, 'chapuser=nochap removes CHAP and takes no chappas; nothing changed'
 if secret is None:
  if user == curuser and curtoken.startswith('chapenc_'):
   return curuser, curtoken
  return None, 'a new chapuser needs its chappas; nothing changed'
 if user is None:
  if curuser in ('', CHAP_NONE, 'None') or chap_check(curuser, None):
   return None, 'chappas needs a chapuser (the volume has none); nothing changed'
  user = curuser
 token = chap_encrypt(user, secret)
 if token is None:
  return None, 'the CHAP secret could not be stored; nothing changed'
 return user, token



# the volume types that have a /TopStor/VolumeCreate<type> script
VOLCREATE_TYPES = ('CIFS', 'CIFSdom', 'HOME', 'ISCSI', 'NFS', 'NFS_non_container')

@app.route('/api/v1/volumes/create', methods=['GET','POST'])
@login_required
@audit_command
def volumecreate(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # only a type with a /TopStor/VolumeCreate<type> script: S3 (no backend) and unknown types were queued as a command
 # that does not exist and answered 200 as accepted; now HTTP 400, nothing read, created or queued (test 657 QX-058 step 4)
 voltype = str(data.get('type', ''))
 if voltype == 'S3':
  return jsonify({'response': 'error', 'error': 'nos3backend', 'message': 'Failed to create S3 bucket volume'}), 400
 if voltype not in VOLCREATE_TYPES:
  return jsonify({'response': 'error', 'error': 'badtype', 'message': 'Failed to create volume: unknown volume type '+voltype}), 400
 # QSD5.412 (test 655 QX-056 step 2): the Home Folders form sent active=Yes; VolumeCreateHOME stored status:mount=Yes and
 # cifs.py serves only records with 'active', so the home was created but never served (no container, no address).
 # Yes/yes/true/on/1 is 'active'; No/no/false/off/0 is 'disabled'.
 actv = str(data.get('active', '')).strip().lower()
 if actv in ('yes', 'true', 'on', '1'):
  data['active'] = 'active'
 elif actv in ('no', 'false', 'off', '0'):
  data['active'] = 'disabled'
 datastr = ''
 # the name as it was sent (login_required removes blanks, so 'q 1' would pass as 'q1'): volvalid.py, HTTP 400 and
 # nothing queued for a name the scripts cannot carry (test 647 QX-048 step 2)
 # blanks are not refused but taken out, as on every other route (test 703 QX-104 step 2: 'q104 n' -> q104n)
 rawname = request.args.get('name', data.get('name'))
 rawname = None if rawname is None else str(rawname).replace(' ', '')
 code, reason = check_volname_coded(rawname)
 if reason:
  logmsg.sendlog(code,'error',data.get('user','system'),vollogname(rawname))
  return jsonify({'response': 'error', 'error': 'invalidname', 'name': vollogname(rawname), 'message': reason}), 400
 # iSCSI CHAP: checked before anything is done; the secret is kept only encrypted (chaptoken), no answer shows it
 if 'ISCSI' in str(data.get('type', '')):
  chapuser, chaptoken = chap_create(data)
  chap_hide(data)
  if chapuser is None:
   if str(chaptoken).startswith('invalid parameter: chapuser'):
    return chap_reserved_refuse(data, data.get('name', ''), chaptoken)
   return chap_refuse(chaptoken)
 else:
  chap_hide(data)
 datatype = ip_context(data['type'], data.get('domname',''))
 if data['type'] == 'HOME':
  # a home is named after its user (VolumeCreateHOME takes the name as the user): it must be an existing user without a
  # home, not a name no user has (is_unique_name refused every home, test 655 QX-056 step 2); nothing queued when refused
  homeerr, homemsg, homepool = home_user_check(rawname)
  if homeerr == 'hashome':
   logmsg.sendlog('Unlin1028','warning',data.get('user','system'),vollogname(rawname),homepool or 'unknown')
  elif homeerr:
   logmsg.sendlog('Unlin1029','error',data.get('user','system'),vollogname(rawname))
  if homeerr:
   return jsonify({'response': 'error', 'error': homeerr, 'name': vollogname(rawname), 'message': homemsg}), 400
  nameuq = 0
 else:
  # test 2955 step 2 (F-061): a second volume with the short name of an existing one is refused here at once (HTTP 400,
  # IPnamuqfa); it was accepted (200) and only VolumeCreate<type> refused it later (Unlin1021vv).  A replica <name>_repli
  # is still not stopped by its own source volume.
  nameuq = int(is_unique_name(data['name'], vols=not str(data['name']).endswith('_repli')))
 isvu =  int(is_valid_ip(data['ipaddress']))+int(is_unique_ip(data['ipaddress'],datatype))+nameuq
 if isvu == 0:
    print('ip is valid')
 else:
    # refused: HTTP 400 with the reason (it answered 200 with the echoed request, only the log said why)
    # is_valid_ip gives 10, is_unique_ip 100, is_unique_name 1000
    if isvu % 100 >= 10:
        logmsg.sendlog('IPaddrfa','error','system',data.get('user','system'))
        err, msg = 'invalidip', 'invalid IP address in the request: '+str(data['ipaddress'])
    elif isvu % 1000 >= 100:
        logmsg.sendlog('IPadduqfa','error','system',data.get('user','system'))
        err, msg = 'ipinuse', 'the IP address is already in use: '+str(data['ipaddress'])
    else:
        logmsg.sendlog('IPnamuqfa','error','system',data.get('user','system'))
        err, msg = 'nameinuse', 'the name is already in use by a user, a group or a volume: '+str(data['name'])
    return jsonify({'response': 'error', 'error': err, 'message': msg}), 400
 getalltime()
 # QC-FIX F-037 (test 2938 QX-229 step 3) / F-043 (test 2940 QX-237): one CHAP (user and secret) per iSCSI address
 if 'ISCSI' in str(data.get('type', '')):
  why = chap_peer_refusal(data.get('ipaddress', ''), chapuser, chap_raw(data, 'chappas'), chaptoken)
  if why:
   return chap_peer_refuse(data, data.get('name', ''), data.get('ipaddress', ''), why)
 if data.get('pool') not in allinfo['pools']:
  # no pool chosen / unknown pool: a clean answer instead of a KeyError (HTTP 500)
  logmsg.sendlog('Volpool1','error',data['user'],str(data.get('name','')))
  data['error'] = 'nopool'
  return data
 # QSD5.419 (test 13 step 10): an ISCSI LUN bigger than the pool's free space was accepted and created (zvol without a
 # refusal). Refused here with the same answer shape as nopool; nothing is created.
 # QSD5.420 (test 15 step 8): the same for CIFS and NFS volumes (a 500G quota on a 9.5G pool was created).
 if data.get('type') in ('ISCSI', 'CIFS', 'CIFSdom', 'NFS', 'NFS_non_container'):
  # the web form sends the size with its unit (1G); a bare number is read as GB
  unitgb = {'T': 1024.0, 'G': 1.0, 'M': 1.0 / 1024}
  try:
   raw = str(data.get('size', '0')).strip().upper()
   mult = unitgb.get(raw[-1:], 1.0)
   wanted = float(raw[:-1] if raw[-1:] in unitgb else raw) * mult
   avail = float(allinfo['pools'][data['pool']].get('available', 0))
  except (TypeError, ValueError):
   wanted, avail = float('inf'), 0.0
  if wanted > avail:
   logmsg.sendlog('Volsize1','error',data['user'],str(data.get('name','')))
   data['error'] = 'sizetoobig'
   return data
 ownerip = allinfo['hosts'][allinfo['pools'][data['pool']]['host']]['ipaddress']
 data['owner'] = allinfo['hosts'][allinfo['pools'][data['pool']]['host']]['name']
 if 'groups' in data:
  # F-059: ids to names; an unknown group is refused (nothing created)
  data['groups'], badgroups = volume_groups(data['groups'])
  if badgroups:
   logmsg.sendlog('VolCfa01', 'error', data['user'], str(data.get('name', '')), 'invalidgroup')
   return jsonify({'response': 'error', 'error': 'invalid group: '+','.join(badgroups), 'name': str(data.get('name', ''))}), 400
 chapmask = None
 if 'ISCSI' in data['type']:
  # the requested CHAP (or none): it was replaced here by one built-in pair for every LUN (test 653 QX-054 step 1)
  data['chapuser'] = chapuser
  if chaptoken != CHAP_NONE:
   data['chappas'] = '***'
   chapmask = chaptoken
  datastr = data['pool']+' '+data['name']+' '+data['size']+' '+data['ipaddress']+' '+data['Subnet']+' '+data['portalport']+' '+data['initiators']+' '+chapuser+' '+chaptoken+' '+data['active']+' '+data['user']+' '+data['owner']+' '+data['user']
 elif 'CIFSdom' in data['type']:

  cmdline=['/TopStor/encthis.sh',data["domname"],data["dompass"]]
  data["dompass"]=subprocess.run(cmdline,stdout=subprocess.PIPE).stdout.decode().split('_result')[1].replace('/','@@sep')

  # Call resolve script if domsrv is passed and domip is not
  if data['domsrv']:
    cmdline = ['/TopStor/resolve_dns.sh', leaderip, data['domsrv']]
    result = subprocess.run(cmdline, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    output = result.stdout.decode().strip()

    resolved_ip = ""
    if output.startswith("RESOLVEDIP="):
     resolved_ip = output.split("=")[1]

    if resolved_ip and int(is_valid_ip(resolved_ip)) == 0:
     data['domip'] = resolved_ip
     data['domsrv'] = ''
    else:
     logmsg.sendlog('CIFS1033', 'error', 'system', data['name'],data["domsrv"])
     # QSD5.408 (test 649 QX-050 step 5): the reply was the request echo (HTTP 200, with the domain admin password in it),
     # so the form showed no error and reset; now an error answer that names the host and carries no request data
     return jsonify({'response': 'error', 'error': 'unresolvedhost',
                     'message': 'Failed to resolve the host name: '+str(data.get('domsrv', ''))}), 400

  datastr = data['pool']+' '+data['name']+' '+data['size']+' '+' '+data['ipaddress']+' '+data['Subnet']+' '+data['active']+' '+data['user']+' '+data['owner']+' '+data['user']+' '+ data["domname"]+' '+ data["domsrv"]+' '+ data["domip"]+' '+ data["domadmin"]+' '+ data["dompass"]

 elif 'NFS' in data['type']:
  datastr = data['pool']+' '+data['name']+' '+data['size']+' '+data['rootname']+' '+data['rootid']+' '+data['groupname']+' '+data['groupid']+' '+data['ipaddress']+' '+data['Subnet']+' '+data['active']+' '+data['user']+' '+data['owner']+' '+data['user']

 else:
  datastr = data['pool']+' '+data['name']+' '+data['size']+' '+data['groups']+' '+data['ipaddress']+' '+data['Subnet']+' '+data['active']+' '+data['user']+' '+data['owner']+' '+data['user']
 print('#############################')
 with open('/TopStordata/volcreate','a') as f:
    f.write(str(data)+'\n'+'owner '+str(data['owner'])+'\n')
 print(masksecrets(data))   # QC-FIX F-040
 print(datastr.replace(chapmask, '***') if chapmask else datastr)
 print('###########################')
 if 'ISCSI' not in data['type']:
  # data efficiency of the new volume: both on unless the request says off (the scripts read these two words anywhere on the line)
  datastr += ' compression='+('off' if str(data.get('compression','on')).lower() in ('off','false','no','0') else 'lz4')
  datastr += ' dedup='+('off' if str(data.get('dedup','on')).lower() in ('off','false','no','0') else 'on')
 cmndstring = '/TopStor/VolumeCreate'+data['type']+' '+leaderip+' '+datastr
 #z= cmndstring.split(' ')
 #msg={'req': 'Pumpthis', 'reply':z}
 #sendhost(ownerip, str(msg),'recvreply',myhost)
 postchange(cmndstring,data['owner'])
 return data

def masktoken(token):
 token = str(token or '')
 return (token[:4]+'...') if len(token) > 4 else '***'

def getlogin(token):
 global leaderip
 logindata = get('login',token)[0]
 if logindata == '_1':
  # QX-006 step 6: the API (login_required) accepts a live token from loggedusers; login/test, which every page load
  # calls, read only etcd and called the same session "no valid session" - one warning plus toast per reload, with the
  # session token itself in the message.  A live cached session now answers its user, and the warning never carries the
  # token (only its first 4 characters).
  cached = loggedusers.get(token)
  if isinstance(cached, dict) and cached.get('timestamp', 0) > timestamp():
   return cached.get('user', 'baduser')
  logmsg.sendlog('Lognno0','warning','system2',masktoken(token))
  return 'baduser'          # a plain string like every other branch (login/test answered a nested object here)
 oldtimestamp = logindata[1].split('/')[1]
 user = logindata[0].split('/')[1]
 if int(oldtimestamp) < int(timestamp()):
  dels('login',token)
  loggedusers.pop(token, None)
  logmsg.sendlog('Lognsa0','warning','system',user)
  print('isssss######ss##########33','baduser')
  return 'baduser'
 userdict, token = setlogin(leaderip, myhost,user,'!',token) 
 if token == 0:
  logmsg.sendlog('Lognsa0','warning','system',user)
  return 'baduser'
  print('#################33','baduser')
   
  return 'baduser'
 loggedusers[token] = userdict.copy()
 print('iamokkkkkkkkkkkkkkkkkk')
 return user 

@app.route('/api/v1/logout', methods=['GET','POST'])
def logout():
 global leaderip
 data = request.args.to_dict()
 # QC-FIX F-035 (QX-218): dels('login', token) deleted every login/<user> record whose key or value CONTAINED the token,
 # so logout?token=0 ended nearly every session; the token was echoed back and an API key was not refused.
 token = str(data.get('token', '')).strip()
 if token in ('', '0'):
  return {'response': 'error', 'message': 'missing parameter: token'}
 if token.startswith('qsk.'):
  return {'response': 'error', 'message': 'not allowed for an API key'}
 if not re.fullmatch(r'[0-9a-f]{32}', token):
  return {'response': 'error', 'message': 'invalid parameter: token'}
 for rec in get('login', '--prefix'):
  if isinstance(rec, (tuple, list)) and len(rec) > 1 and str(rec[0]).startswith('login/') \
     and str(rec[1]).split('/')[0] == token:
   dels(str(rec[0]), token+'/')
 loggedusers.pop(token, None)
 return {'response': 'ok'}

@app.route('/api/v1/login/test', methods=['GET','POST'])
def testlogin():
 data = request.args.to_dict()
 # QX-001 step 11 (test 600): no token is a bad user, not a KeyError turned into HTTP 500 by the global handler
 if not data.get('token'):
  return { 'response': 'baduser' }
 loginresponse = getlogin(data['token'])
 return { 'response': loginresponse }

@app.route('/api/v1/login', methods=['GET','POST'])
def login():
 data = request.args.to_dict()
 print('#######################')
 print(masksecrets(data))   # QC-FIX F-040
 print('#######################')
 # a request without user or pass is a failed login (it was a KeyError -> HTTP 500, QX-001)
 if not data.get('user'):
  return jsonify({'token':'baduser'})
 userdict, token = setlogin(leaderip,myhost, data['user'],data.get('pass',''))
 if token != 0:
  loggedusers[token] = userdict.copy()
  logmsg.sendlog('Lognsu0','info','system',data['user'])
  print('login okkkkkkk',loggedusers)
 else:
  print('login faileddddddddddddddddddd')
  logmsg.sendlog('Lognfa0','error','system',data['user'])
  token = 'baduser'
 return jsonify({'token':token})
@app.route('/api/v1/users/usersauth', methods=['GET','POST'])
@login_required
@audit_command
def usersauth(data):
 global allinfo
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # QSD5.321 (test 625 step 5): only an existing user (a well formed usersinfo/<user> row) can get privileges; before, any
 # name was queued to Priv.py, which wrote usersinfo/<name> = '_1/<privs>' and broke users/userlist for everybody
 tochange = str(data.get('tochange', '') or '')
 auths = str(data.get('auths', '') or '')
 if not tochange or not auths or not usersinfo_ok(get('usersinfo/'+tochange)[0]):
  logmsg.sendlog('Priv1005','error',data['user'],tochange if tochange else '-')
  return {'response': 'error', 'message': 'invalid or missing parameter'}
 cmndstring = '/TopStor/Priv.py '+leader+' '+leaderip+' '+myhost+' '+myhostip+' '+tochange+' '+auths.replace(',','/')+' '+data['user']
 postchange(cmndstring)
 return data

# QSD5.336 (test 645 QX-046 step 5): a quota sent to volumes/config, as the zfs size VolumeChange<type> applies: a number with
# K/M/G/T (a bare number is GB, the unit of the volume record and of volumesinfo), 0 or none = no quota (as VolumeCreateNFS).
# None = not a valid quota.
QUOTA_RE = re.compile(r'^\s*(none|[0-9]+(?:\.[0-9]+)?)\s*(?:([KMGT])(?:I?B)?)?\s*$', re.IGNORECASE)
def _quotaarg(value):
 m = QUOTA_RE.match(str(value))
 if not m:
  return None
 if m.group(1).lower() == 'none':
  return None if m.group(2) else 'none'
 if float(m.group(1)) == 0:
  return 'none'
 return m.group(1)+(m.group(2) or 'G').upper()

@app.route('/api/v1/users/userhomechange', methods=['GET','POST'])
@login_required
@audit_command
def userhomechange(data):
 # QSD5.411 (test 655 QX-056 step 4b): the Users page sends a home's quota and address here (topstorweb api/users.js
 # changeUserHome: name, tenant, Volsize?, HomeAddress?, HomeSubnet?) but the route did not exist (404, nothing changed).
 # It finds the user's home volume (HOME*/<user>_<id>) and applies the change through volumes/config (VolumeChangeHOME:
 # zfs quota, address); the size kept in usersinfo/<user> follows the new quota.
 global allinfo, leader, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 name = str(data.get('name', ''))
 if not name:
  return jsonify({'response': 'error', 'message': 'missing parameter: name'}), 400
 # test 2989 QX-404 step 3 (F-075): a home folder is the Home Folders privilege (HOME), not only Users & Groups
 if not (has_privilege('HOME', data['response']) or has_privilege('Box_Users', data['response'])):
  logmsg.sendlog('Priv1004','error','system',data['response'])
  return jsonify({'response': 'error', 'error': 'noprivilege', 'message': 'no privilege for this action'}), 403
 getalltime()
 homes = [ (vname, vol) for vname, vol in allinfo.get('volumes', {}).items()
           if isinstance(vol, dict) and str(vol.get('prot', '')).upper().startswith('HOME') and str(vname).rsplit('_', 1)[0] == name ]
 if not homes:
  # test 2950 step 1 (F-055): the refusal is logged (nothing was logged; HomCfa01 did not exist)
  logmsg.sendlog('HomCfa01', 'error', data.get('user', 'system'), name)
  return jsonify({'response': 'error', 'error': 'nohome', 'message': 'user '+name+' has no home folder'}), 400
 vname, vol = homes[0]
 cfg = {k: v for k, v in data.items() if k in ('token', 'user', 'response')}
 cfg['volume'] = vname
 cfg['type'] = 'HOME'     # HOME and HOMEE homes are both changed by VolumeChangeHOME
 size = str(data.get('Volsize', '') or '').strip()
 if size:
  if not re.match(r'^[0-9]+(\.[0-9]+)?$', size) or float(size) <= 0:
   # test 2950 step 2 (F-056): this route's refusal name is invalidsize (volumes/config keeps its badquota)
   # test 2991 QX-406 step 3 (F-077): the refusal is logged (HomQfa01)
   logmsg.sendlog('HomQfa01', 'error', data.get('user', 'system'), name, size)
   return jsonify({'response': 'error', 'error': 'invalidsize', 'message': 'invalid size '+size+': a number of GB'}), 400
  cfg['quota'] = size+'G'
 if str(data.get('HomeAddress', '') or '').strip():
  cfg['ipaddress'] = str(data['HomeAddress']).strip()
  cfg['Subnet'] = str(data.get('HomeSubnet', '') or vol.get('Subnet') or '24').strip()
 # test 3023 QX-448 step 2 (F-097): the home's own address and subnet with no size is nothing to change
 if 'quota' not in cfg and 'ipaddress' in cfg and cfg['ipaddress'] == str(vol.get('ipaddress', '')) and \
    str(cfg.get('Subnet', '')) == str(vol.get('Subnet', '') or '24'):
  return jsonify({'response': 'error', 'error': 'nothingtochange', 'message': 'nothing to change: the home already has this address and subnet'}), 400
 if 'quota' not in cfg and 'ipaddress' not in cfg:
  # test 2950 step 5 (F-058): the refusal has an error name like the others of this route
  return jsonify({'response': 'error', 'error': 'nothingtochange', 'message': 'nothing to change: send Volsize and/or HomeAddress'}), 400
 addr_sent = 'ipaddress' in cfg
 cfg['_internal'] = '1'   # F-076: volumeconfig names its address refusal (error) only for this internal call
 answer = inspect.unwrap(volumeconfig)(cfg)
 body = answer[0] if isinstance(answer, tuple) else answer
 code = answer[1] if isinstance(answer, tuple) and len(answer) > 1 else 200
 if code != 200:
  return answer
 # test 2949 step 1 (F-053): a refusal from volumes/config (error in its answer) is passed back; no success log for it
 if isinstance(body, dict) and (body.get('error') or body.get('response') == 'error'):
  # F-057: a clean refusal (HTTP 400, no copy of the request with its token)
  return jsonify({'response': 'error', 'error': str(body.get('error') or 'refused'), 'name': name, 'volume': vname,
                  'ipaddress': cfg.get('ipaddress', ''), 'message': 'home folder of '+name+' not changed'}), 400
 if size:
  try:
   prop = str(get('usersinfo/'+name)[0])
   parts = prop.split('/')
   if len(parts) > 3 and prop not in ('_1', '-1', 'None'):
    parts[3] = size+'G'
    put(leaderip, 'usersinfo/'+name, '/'.join(parts))
    stampv = str(int(timestamp()))
    put(leaderip, 'sync/priv/'+name+'/request', 'priv_'+name+'_'+stampv)
    put(leaderip, 'sync/priv/'+name+'/request/'+leader, 'priv_'+name+'_'+stampv)
  except Exception as e:
   print('userhomechange: usersinfo size not updated', e)
 # test 2949 step 1 (F-053): the change is logged (HomQsu01) and the answer carries Volsize (none was logged / sent)
 # test 2991 QX-406 (F-077): one readable row per change: the quota (HomQsu01) and the address (HomAsu01)
 if size:
  logmsg.sendlog('HomQsu01', 'info', data.get('user', 'system'), name, cfg.get('quota', ''))
 if addr_sent:
  logmsg.sendlog('HomAsu01', 'info', data.get('user', 'system'), name, cfg.get('ipaddress', ''))
 # test 2987 QX-402 step 1 (F-074): the answer says what was applied in the names the caller sent (HomeAddress,
 # HomeSubnet, Volsize); ipaddress and quota stay for the callers that read them
 ok = {'response': 'ok', 'name': name, 'volume': vname, 'quota': cfg.get('quota', ''), 'Volsize': size,
       'ipaddress': cfg.get('ipaddress', '')}
 if addr_sent:   # F-074b: only when the caller sent HomeAddress (volumeconfig fills the old address into cfg)
  ok['HomeAddress'] = cfg['ipaddress']
  ok['HomeSubnet'] = cfg.get('Subnet', '')
 return jsonify(ok)

@app.route('/api/v1/volumes/config', methods=['GET','POST'])
@login_required
@audit_command
def volumeconfig(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 # test 2948 step 3 (F-052): an unknown volume was a KeyError (HTTP 500, nothing logged): a clean answer, VolCfa01 logged
 if str(data.get('volume', '')) not in allinfo['volumes']:
  logmsg.sendlog('VolCfa01', 'error', data.get('user', 'system'), str(data.get('volume', '')), 'novolume')
  data['response'] = 'error'
  data['error'] = 'novolume'
  return data
 volume = allinfo['volumes'][data['volume']]
 # test 3033 QX-462 (F-103): a volume is only ever active or disabled; 'disable' and upper case are taken as such, any other
 # word (inactive, act/ive, empty) is refused and nothing changes
 if 'statusmount' in data:
  sm = str(data['statusmount']).strip().lower()
  sm = {'disable': 'disabled'}.get(sm, sm)
  if sm not in ('active', 'disabled'):
   logmsg.sendlog('VolCfa01', 'error', data.get('user', 'system'), str(data.get('volume', '')), 'invalidstatus')
   return jsonify({'response': 'error', 'error': 'invalidstatus', 'volume': str(data.get('volume', '')),
                   'statusmount': str(data['statusmount']), 'message': 'statusmount must be active or disabled; volume not changed'}), 400
  data['statusmount'] = sm
 # iSCSI CHAP (test 653 QX-054 step 5/6): checked first (HTTP 400, nothing changed); the secret is in no answer
 chapuser, chaptoken = None, None
 if 'ISCSI' in str(data.get('type', '')):
  newsecret = chap_raw(data, 'chappas') or None
  chapuser, chaptoken = chap_config(data, volume)
  chap_hide(data)
  if chapuser is None:
   if str(chaptoken).startswith('invalid parameter: chapuser'):
    return chap_reserved_refuse(data, data.get('volume', ''), chaptoken)
   return chap_refuse(chaptoken)
  # F-043: the address it will be on (new or the same) must keep one CHAP
  target_ip = data.get('ipaddress') or volume.get('ipaddress', '')
  why = chap_peer_refusal(target_ip, chapuser, newsecret if chaptoken not in (CHAP_NONE, CHAP_CLEAR) else None,
                          chaptoken, skipname=data['volume'])
  if why:
   return chap_peer_refuse(data, data.get('volume', ''), target_ip, why)
 chap_hide(data)
 # QSD5.336: $4 of VolumeChange<type> is the quota. Not sent: the stored GB number (e.g. 1.0, no unit) as before, which the
 # scripts leave alone. Sent: checked here (HTTP 400 if bad) and passed with its unit or as none, which the scripts apply.
 quotaarg = str(volume['quota'])
 if 'quota' in data and 'ISCSI' not in str(data.get('type', '')):
  quotaarg = _quotaarg(data['quota'])
  if quotaarg is None:
   return jsonify({'response': 'error', 'error': 'badquota', 'volume': data['volume'], 'quota': str(data['quota']),
                   'message': 'invalid quota '+str(data['quota'])+': use a size such as 2G, 500M or 1.5T (K/M/G/T; a bare'
                              +' number is GB) or 0/none for no quota; volume not changed'}), 400
  data['quota'] = quotaarg
 data['owner'] = volume['host']
 # test 2948 (F-051): .get - a volume without its volumes/ record and without an ip:addr has no 'ipaddress' (KeyError -> 500)
 if 'ipaddress' not in data:
   data['ipaddress'] = volume.get('ipaddress', '')
 else:
    datatype = ip_context(volume.get('prot', ''))

    if data['ipaddress'] != volume.get('ipaddress', ''):
        isvu =  int(is_valid_ip(data['ipaddress']))+int(is_unique_ip(data['ipaddress'],datatype))
        if isvu == 0:
            print('ip is valid')
        else:
            # test 2950 step 3 (F-057): the refusal carries an error name (it had none, so users/userhomechange took it
            # for a success: HTTP 200 'ok' and a false HomQsu01)
            if isvu < 100:
                logmsg.sendlog('IPaddrfa','error','system',data['user'])
                if data.get('_internal'):   # F-076: only for users/userhomechange; outside answers as before
                    data['error'] = 'invalidip'
            elif isvu > 10 and isvu < 120: 
                logmsg.sendlog('IPadduqfa','error','system',data['user'])
                if data.get('_internal'):   # F-076: only for users/userhomechange; outside answers as before
                    data['error'] = 'ipinuse'
            else:
                logmsg.sendlog('IPnamuqfa','error','system',data['user'])
                if data.get('_internal'):   # F-076: only for users/userhomechange; outside answers as before
                    data['error'] = 'nameinuse'
            return data
 if data['owner'] == leader:
  ownerip = leaderip
 else:
  ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 datastr = ''
 data['owner'] = allinfo['hosts'][allinfo['pools'][volume['pool']]['host']]['name']
 if 'ISCSI' in data['type']:
  # the requested CHAP, or the volume's own when none is sent (it was replaced here by one built-in pair, test 653 step 5)
  data['chapuser'] = chapuser
  if 'initiators' not in data:
   data['initiators'] = volume['initiators']
  if 'portalport' not in data:
   data['portalport'] = volume['portalport']
  for ele in data:
   if ele not in CHAP_SECRETS:
    volume[ele] = data[ele]
  volume['chappas'] = chaptoken
  datastr = volume['pool']+' '+volume['name']+' '+str(volume['quota'])+' '+data['ipaddress']+' '+str(volume['Subnet'])+' '+data['portalport']+' '+data['initiators']+' '+chapuser+' '+chaptoken+' '+volume['statusmount']+' '+data['user']+' '+data['owner']+' '+data['user']
 else:

  if 'groups' in data and len(data['groups']) < 1: 
   data['groups'] = 'NoGroup'
  if 'groups' in data:
   # F-059: ids to names; an unknown group is refused, nothing changed
   data['groups'], badgroups = volume_groups(data['groups'])
   if badgroups:
    logmsg.sendlog('VolCfa01', 'error', data.get('user', 'system'), str(data.get('volume', '')), 'invalidgroup')
    return jsonify({'response': 'error', 'error': 'invalid group: '+','.join(badgroups), 'volume': str(data.get('volume', ''))}), 400
  # test 2948 (F-052): a volume known only from its dataset (its volumes/ record lost, not yet re-written by VolumeCheck)
  # has no groups: that was a KeyError (HTTP 500); refused cleanly, nothing changed, retry once the record is back
  if 'groups' not in volume and 'groups' not in data:
   logmsg.sendlog('VolCfa01', 'error', data.get('user', 'system'), str(data.get('volume', '')), 'norecord')
   data['response'] = 'error'
   data['error'] = 'norecord'
   return data
  for ele in data:
   if ele != 'quota':   # the record's quota stays the GB number from zfs (putzpool), not the request's '2G'
    volume[ele] = data[ele]
  datastr = volume['pool']+' '+volume['name']+' '+quotaarg+' '+volume['groups']+' '+volume['ipaddress']+' '+str(volume['Subnet'])+' '+volume['statusmount']+' '+volume['host']+' '+volume['user']
  print('33333333333333333333333333333333333333333333333#############################')
  print('volume',volume)
  print('owner',ownerip)
  print('33333333333333333333333333333333333333333333333#############################')
 cmndstring = '/TopStor/VolumeChange'+data['type']+' '+leaderip+' '+datastr
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 #config(data)
 return data

@app.route('/api/v1/user/changepass', methods=['GET','POST'])
@login_required
@audit_command
def changepass(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 data['user'] = data['response']
 # a user changes only his own password; another user's password needs the privilege Box_Users (admin/system always).
 # Without this gate any logged-in user rewrote usershash/<other user> (test 613 step 6), while UnixChangePass skipped the OS part.
 # QX-019 step 5: the password of root or any other OS account (uid < 1000, reserved names) is never changed through
 # the API; admin (the appliance's own account) stays changeable
 from uservalid import is_system_account
 if str(data.get('username', '')) != 'admin' and is_system_account(data.get('username', '')):
  logmsg.sendlog('Unlinfa12','error',data['response'],str(data.get('username',''))[:32])
  data['error'] = 'reservedname'
  return data
 if str(data.get('username', '')) != str(data['response']) and not has_privilege('Box_Users', data['response']):
  logmsg.sendlog('Priv1004','error','system',data['response'])
  data['error'] = 'noprivilege'
  return data
 print('#############################')
 print(masksecrets(data))   # QC-FIX F-040
 print('###########################')
 config(leader, leaderip,myhost, data)
 return data



def alias_in_use(alias, me):
 # True when alias equals (case-insensitive) the host name or the alias of a node other than 'me'.
 # Names come from the local etcd: ready/<host>, ActivePartners/<host> and alias/<host> (so a node that is down
 # but keeps an alias still counts).
 new = alias.strip().lower()
 me = me.strip().lower()
 if new == '':
  return False
 def isplaceholder(v):
  v = str(v).strip()
  return v in ('', '-1') or re.fullmatch(r'_\d+', v) is not None
 for prefix in ('ready/', 'ActivePartners/'):
  for kv in get(prefix, '--prefix'):
   if not isinstance(kv, tuple) or not str(kv[0]).startswith(prefix):
    continue
   host = str(kv[0])[len(prefix):].strip().lower()
   if host != '' and host != me and host == new:
    return True
 for kv in get('alias/', '--prefix'):
  if not isinstance(kv, tuple) or not str(kv[0]).startswith('alias/'):
   continue
  host = str(kv[0])[len('alias/'):].strip().lower()
  if host == me or isplaceholder(kv[1]):
   continue
  if str(kv[1]).strip().lower() == new:
   return True
 return False

@app.route('/api/v1/hosts/config', methods=['GET','POST'])
@login_required
@audit_command
def hostconfig(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # Node Config is the privilege 'Error' (usersauth); it used to be only a hint for the UI
 if not has_privilege('Error', data['response']):
  logmsg.sendlog('Priv1004','error','system',data['response'])
  data['error'] = 'noprivilege'
  return data
 # alias: letters, digits, '.' and '-' only (the node start scripts use it unquoted in shell commands; '_' is the
 # sync-key separator); an empty alias is left to the old behaviour.  Refused before anything is stored.
 if data.get('alias','') != '' and not re.fullmatch(r'[A-Za-z0-9.-]{1,64}', str(data['alias'])):
  return jsonify({'response':'error','message':'invalid character in parameter: alias'}), 400
 # alias: not the host name or alias of ANOTHER node (case-insensitive; '', '-1' and the '_N' placeholders mean
 # "no alias").  The node's own name / current alias and an empty alias stay allowed.  Refused before anything is stored.
 if data.get('alias','') != '' and alias_in_use(str(data['alias']), str(data.get('name',''))):
  return jsonify({'response':'error','message':'alias already in use: '+str(data['alias'])}), 400
 # ntp (test 672 step 3): an IPv4 address or an RFC 1123 host name ('ntp..bad' was written to etcd and chrony.conf);
 # '' and '_1' (not set) stay allowed.  Refused before anything is stored.
 for key in ('ntp', 'ntpName'):
  val = str(data.get(key, '')).strip()
  if val in ('', '_1'):
   continue
  okv = all(re.fullmatch(r'(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}', e) or
            (len(e) <= 253 and not re.fullmatch(r'[0-9.]+', e) and
             all(re.fullmatch(r'[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?', l) for l in e.rstrip('.').split('.')))
            for e in re.split(r'[\s,]+', val) if e)
  if not okv:
   return jsonify({'response':'error','message':'invalid address or host name in parameter: '+key}), 400
 if 'ipaddr' in data:
    isvu =  int(is_valid_ip(data['ipaddr']))+int(is_unique_ip(data['ipaddr']))
    if isvu == 0:
        print('ip is valid')
    else:
        if isvu < 100:
            logmsg.sendlog('IPaddrfa','error','system',data['user'])
        elif isvu > 10 and isvu < 120: 
            logmsg.sendlog('IPadduqfa','error','system',data['user'])
        else:
            logmsg.sendlog('IPnamuqfa','error','system',data['user'])
        return data
 if 'cluster' in data:
    dataip = data['cluster'].split('/')[0]   
    isvu =  int(is_valid_ip(dataip))+int(is_unique_ip(dataip))
    if 'ipaddr' in data:
        if dataip == data['ipaddr']:
            isvu = 1
    if isvu == 0:
        print('ip is valid')
    else:
        if isvu == 1:
            logmsg.sendlog('IPaddrclufa','error','system',data['user'])
        elif isvu < 100:
            logmsg.sendlog('IPaddrfa','error','system',data['user'])
        elif isvu > 10 and isvu < 120: 
            logmsg.sendlog('IPadduqfa','error','system',data['user'])
        else:
            logmsg.sendlog('IPnamuqfa','error','system',data['user'])
        return data

 datastr = ''
 for ele in data:
  datastr += ele+'='+data[ele]+' '
 datastr = datastr[:-1]
 print('#############################')
 print(masksecrets(data))   # QC-FIX F-040
 print('###########################')

 if 'discovered' in data:
  dleaderip = leaderip
  dleader   = get(dleaderip, 'leader')[0]
  config(dleader, dleaderip, myhost, data)
  return data

 config(leader, leaderip, myhost, data)
 return data

@app.route('/api/v1/hosts/joincluster', methods=['GET','POST'])
@login_required
@audit_command
def hostjoincluster(data):
 global leaderip, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 data['user'] = data['response']
 if not has_privilege('Error', data['user']):
  logmsg.sendlog('Priv1004','error','system',data['user'])
  data['joinstatus'] = 'noprivilege'
  return data
 # optional changes made together with the join: they travel to the node in tojoin/<name>
 if data.get('ipaddr'):
  isvu = int(is_valid_ip(data['ipaddr']))+int(is_unique_ip(data['ipaddr']))
  if isvu != 0:
   if isvu < 100:
    logmsg.sendlog('IPaddrfa','error','system',data['user'])
   else:
    logmsg.sendlog('IPadduqfa','error','system',data['user'])
   data['joinstatus'] = 'invalid ip'
   return data
  if data.get('ipaddrsubnet') and not (str(data['ipaddrsubnet']).isdigit() and 1 <= int(data['ipaddrsubnet']) <= 32):
   data['joinstatus'] = 'invalid subnet'
   return data
 if data.get('alias') and ('|' in data['alias'] or '=' in data['alias']):
  data['joinstatus'] = 'invalid alias'
  return data
 discover()
 data['leaderip'] = leaderip
 data ['myhost'] = myhost
 Joincluster.do(data) 
 cmndstring = '/TopStor/promserver.sh '+leaderip+' from fapi'
 postchange(cmndstring)
 return data


@app.route('/api/v1/hosts/evacuate', methods=['GET','POST'])
@login_required
@audit_command
def hostevacuate(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 data['user'] = data['response']
 #with open('/root/Evacuate','w') as f:
  #f.write(" ".join([leaderip, myhost, data['name'], data['user']]))
 discover()
 Evacuate.do(leaderip, myhost, data['name'], data['user']) 
 return data

@app.route('/api/v1/volumes/snapshots/snaprollback', methods=['GET','POST'])
@login_required
@audit_command
def volumesnapshotrol(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 volume = allinfo['snapshots'][data['name']]['volume']
 pool = allinfo['snapshots'][data['name']]['pool']
 data['owner'] = allinfo['snapshots'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 cmndstring = "/TopStor/SnapShotRollback "+pool+" "+volume+" "+data['name']+" "+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
 print('##################################')
 print(masksecrets(data))   # QC-FIX F-040
 print('################################333')
# sendhost(ownerip, str(msg),'recvreply',myhost)
        		 
 return data


@app.route('/api/v1/volumes/snapshots/perioddelete', methods=['GET','POST'])
@login_required
@audit_command
def volumesnapshotperioddel(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 # QSD5.346 (test 661 QX-062 step 5): an unknown period (not in the leader's Snapperiod records) raised KeyError (HTTP 500)
 if data.get('name','') not in allinfo['snapperiods']:
  return jsonify({'response': 'error', 'error': 'noperiod', 'message': 'No such snapshot period: '+str(data.get('name',''))}), 400
 data['owner'] = allinfo['snapperiods'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 cmndstring = "/TopStor/SnapShotPeriodDelete "+leaderip+" "+data['name']+" "+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return data  


@app.route('/api/v1/volumes/snapshots/snapshotdel', methods=['GET','POST'])
@login_required
@audit_command
def volumesnapshotdel(data):
 global allinfo, myhost 
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 volume = allinfo['snapshots'][data['name']]['volume']
 pool = allinfo['snapshots'][data['name']]['pool']
 data['owner'] = allinfo['snapshots'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 cmndstring = "/TopStor/SnapShotDelete "+pool+" "+volume+" "+data['name']+" "+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
 print('##################################')
 print(masksecrets(data))   # QC-FIX F-040
 print('################################333')
# sendhost(ownerip, str(msg),'recvreply',myhost)
        		 
 return data

@app.route('/api/v1/volumes/volumeactive', methods=['GET','POST'])
@login_required
@audit_command
def volumeactive(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 pool = allinfo['volumes'][data['name']]['pool']
 prot = allinfo['volumes'][data['name']]['prot']
 data['owner'] = allinfo['volumes'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 cmndstring = "/TopStor/Volumeactive.py "+leaderip+" "+myhost+" "+pool+" "+data['name']+" "+prot+" "+data['active']+" "+data['user']
 postchange(cmndstring,data['owner'])
 print('##################################')
 print('volumeactive',cmndstring)
 print('##################################')
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return data



# A volume that has an etcd key volumes/<TYPE>/<host>/<pool>/<name> but no dataset (allinfo drops it), e.g. the leftover of a
# failed create (test 635: size=0G refused by zfs, the key kept the address, volumedel was a KeyError = HTTP 500).  An NFS key
# goes to VolumeDeleteNFS on the host of the key (it removes the keys, a container/address if any, and skips the zfs destroy);
# other types go to their VolumeDelete<TYPE> as before; an NFS key whose host is not ready is removed here.  No key at all: a
# clean answer (error novolume, NFS1001) instead of HTTP 500.
def volumedel_leftover(data):
 name = str(data.get('name', ''))
 user = data.get('user', 'system')
 keys = [k for k in get('volumes', '--prefix') if len(str(k[0]).split('/')) >= 5 and str(k[0]).split('/')[-1] == name] if name else []
 if not keys:
  logmsg.sendlog('NFS1001', 'error', user, name)
  data['error'] = 'novolume'
  return data
 for key in keys:
  _, vtype, host, pool = str(key[0]).split('/')[:4]
  data['owner'] = host
  # the script on the key's host decides (a dataset that exists after all, allinfo not refreshed yet, is deleted as usual)
  if postchange('/TopStor/VolumeDelete'+vtype+' '+leaderip+' '+pool+' '+name+' '+vtype+' '+user, host) != 'host is not ready' or vtype != 'NFS':
   continue
  logmsg.sendlog('NFS1000', 'info', user, pool+'/'+name)
  dels(key[0])
  for pfx in ('vol', 'replivol', 'size', 'tenant'):
   dels(pfx, name)
  stamp = 'volumes_'+str(int(timestamp()))
  put(leaderip, 'sync/volumes/'+pool+'_'+name+'/request', stamp)
  put(leaderip, 'sync/volumes/'+pool+'_'+name+'/request/'+myhost, stamp)
  logmsg.sendlog('NFS1002', 'info', user, pool+'/'+name)
 return data

@app.route('/api/v1/volumes/volumedel', methods=['GET','POST'])
@login_required
@audit_command
def volumedel(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 if data.get('name') not in allinfo['volumes']:
  return volumedel_leftover(data)
 pool = allinfo['volumes'][data['name']]['pool']
 data['owner'] = allinfo['volumes'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 cmndstring = "/TopStor/VolumeDelete"+data['type']+" "+leaderip+" "+pool+" "+data['name']+" "+data['type']+" "+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
 print('##################################')
 print(masksecrets(data))   # QC-FIX F-040
 print('################################333')
# sendhost(ownerip, str(msg),'recvreply',myhost)
        		 
 return data

# The groups of a share without <group> (exact names; 'NoGroup' when none is left, as volumes/config sends it).
def groups_without(groups, group):
 rest = [g for g in str(groups).split(',') if g and g not in ('NoGroup', 'nogroup', group)]
 return only_everyone(','.join(rest)) if rest else 'NoGroup'

# A group delete (test 627 step 3): UnixDelGroup removed only the unix group and usersigroup/<group>; the shares that listed
# the group kept it in etcd, in their smb conf (write list = <group>) and in the dataset ACL (group:<gid>:rwx, a numeric orphan
# once the gid is free), so a group created later with that name or gid got the old rights.  Before UnixDelGroup is queued,
# every CIFS / NFS / HOME share that lists the group is changed on the node that owns its pool with the command volumes/config
# sends (VolumeChange<type>), the group taken out: the scripts rewrite etcd, the smb conf / exports and the ACL (setfacl -b,
# then the remaining groups by name).  Domain shares (groups 'DOMAIN') and iSCSI have no group list and are left alone.
def volumes_drop_group(group, userreq):
 try:
  getalltime('yes')
  vols = list(allinfo['volumes'].values())
 except Exception as e:
  print('volumes_drop_group: no volumes info', e)
  return
 for volume in vols:
  prot = str(volume.get('prot', ''))
  if prot in ('CIFS', 'NFS'):
   vtype = prot
  elif 'HOME' in prot:
   vtype = 'HOME'
  else:
   continue
  if group not in str(volume.get('groups', '')).split(','):
   continue
  try:
   owner = allinfo['hosts'][allinfo['pools'][volume['pool']]['host']]['name']
   user = userreq if has_privilege(vtype, userreq) else 'system'
   datastr = volume['pool']+' '+volume['name']+' '+str(volume['quota'])+' '+groups_without(volume['groups'], group)+' '+\
             volume['ipaddress']+' '+str(volume['Subnet'])+' '+volume['statusmount']+' '+volume['host']+' '+user
  except Exception as e:
   print('volumes_drop_group: skipped', volume.get('name'), e)
   continue
  postchange('/TopStor/VolumeChange'+vtype+' '+leaderip+' '+datastr, owner)

@app.route('/api/v1/groups/groupdel', methods=['GET','POST'])
@login_required
@audit_command
def groupdel(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 if data.get('name') == EVERYONE:
  data['error'] = 'everyonefixed'
  return data
 if has_privilege('Box_Users', data['user']):
  volumes_drop_group(str(data.get('name')), data['user'])
 cmndstring = '/TopStor/UnixDelGroup '+leaderip+' '+data.get('name')+' '+data['user']
 postchange(cmndstring)
 return data

@app.route('/api/v1/partners/partnerdel', methods=['GET','POST'])
@login_required
@audit_command
def partnerdel(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 cmndstring = '/TopStor/PartnerDel.py '+data.get('name')+' no '+data['user']
 postchange(cmndstring)
 return data



def end_sessions(name):
 # every live session of user <name>: its tokens in loggedusers (login_required accepts them) and its etcd login key
 # login/<name> (getlogin() would otherwise take a token back into loggedusers); the next call answers 'baduser'
 global loggedusers
 name = str(name or '')
 if not name:
  return 0
 ended = 0
 for token, sess in list(loggedusers.items()):
  if isinstance(sess, dict) and str(sess.get('user', '')) == name:
   loggedusers.pop(token, None)
   ended += 1
 try:
  subprocess.run(['etcdctl', '--endpoints=http://'+leaderip+':2379', 'del', 'login/'+name], stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL, timeout=10, env=dict(os.environ, ETCDCTL_API='3'))
 except Exception as e:
  print('end_sessions: login/'+name+' not removed:', e, file=sys.stderr)
 return ended

@app.route('/api/v1/users/userdel', methods=['GET','POST'])
@login_required
@audit_command
def userdel(data):
 global allinfo
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # test 3016 QX-439 (F-090): any logged-in user could delete cluster users and NFS tenant users; removing users is the
 # Users & Groups privilege (Box_Users). A missing tenant= (KeyError, HTTP 500, test 2961) means the cluster.
 if not has_privilege('Box_Users', data['response']):
  logmsg.sendlog('Priv1004', 'error', 'system', str(data['response']))
  return jsonify({'response': data['response'], 'error': 'noprivilege'}), 403
 data['tenant'] = data.get('tenant') or 'Cluster'
 if data['tenant'] == 'Cluster':
    cmndstring = '/TopStor/UnixDelUser '+leaderip+' '+data.get('name')+' '+data['user']
    postchange(cmndstring)
    # QX-013 step 5: the deleted user's sessions end with the delete (a token from before kept working until it expired)
    if data.get('name') not in ('admin', 'Everyone', 'NoUser') and has_privilege('Box_Users', data['user']):
     end_sessions(data.get('name'))
    # the home folder of the user goes with the user (its dataset is <user>_<id>, protocol HOME)
    if data.get('name') not in ('admin', 'Everyone', 'NoUser'):
     getalltime()
     for volname, vol in list(allinfo['volumes'].items()):
      if vol.get('prot') in ('HOME', 'HOMEE') and volname.rsplit('_',1)[0] == data.get('name'):
       postchange('/TopStor/VolumeDeleteHOME '+leaderip+' '+vol['pool']+' '+volname+' HOME '+data['user'], vol['host'])
 else:
    r = TenantDelUser(data)
    if isinstance(r, dict) and r.get('error') == 'notnfs':   # F-092
     return r
 return data

@app.route('/api/v1/groups/UnixAddgroup', methods=['GET','POST'])
@login_required
@audit_command
def UnixAddGroup(data):
 global allusers, allgroups
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # QX-019 step 4: a group may not take the name of a system group (root, wheel, docker, ...): UnixAddGroup deletes the
 # existing group of that name first
 from uservalid import is_system_account
 if is_system_account(data.get('name', ''), 'group'):
  logmsg.sendlog('Unlin1027rs','error',data.get('user','system'),str(data.get('name',''))[:32])
  return jsonify({'response': 'error', 'error': 'reservedname', 'message': 'the group name is reserved for the system'})
 if data.get('name') == EVERYONE:
  data['error'] = 'everyonefixed'
  return data
 usrstr = ''
 usrs = data['users']
 if len(usrs) < 1:
  usrstr = 'NoUser'
 else:
  for usr in usrs.split(','):
   for suser in allusers:
    if str(suser['id']) == str(usr):
     usrstr += suser['name']+',' 
  usrstr = usrstr[:-1]

 if int(is_unique_name(data['name']))==1000:
    logmsg.sendlog('IPnamuqfa','error','system',data['user'])
    return data
 cmndstring = '/TopStor/UnixAddGroup '+leaderip+' '+data['name']+' '+' users'+usrstr+' '+data['user']
 postchange(cmndstring)
 return data

PARTNER_PORT_MIN = 3001
PARTNER_PORT_MAX = 8000

def partner_ports_used():
 # ports already given to a partner entry:  Partner/<alias>_<type> = <ip>/<type>/<port>/<phrase>
 used = set()
 try:
  for partner in etcdgetjson(leaderip,'Partner/','--prefix'):
   split = partner["prop"].split('/')
   if len(split) > 2:
    used.add(str(split[2]).strip())
 except Exception as e:
  print('partner_ports_used:', e)
 return used

def port_listening(port):
 # a listener of this node holds the port (ss), or it cannot be bound (bind test)
 try:
  out = subprocess.run(['ss','-ltnH'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10).stdout.decode('utf-8','replace')
  for line in out.split('\n'):
   cols = line.split()
   if len(cols) > 3 and cols[3].rsplit(':',1)[-1] == str(port):
    return True
 except Exception as e:
  print('port_listening ss:', e)
 sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
 try:
  sock.bind(('0.0.0.0', int(port)))
  return False
 except OSError:
  return True
 finally:
  sock.close()

def partner_port_free(port, used=None):
 try:
  port = int(str(port).strip())
 except (TypeError, ValueError):
  return False
 if port < PARTNER_PORT_MIN or port > PARTNER_PORT_MAX:
  return False
 if used is None:
  used = partner_ports_used()
 return str(port) not in used and not port_listening(port)

@app.route('/api/v1/partners/freeport', methods=['GET'])
@login_required
@audit_command
def api_partners_freeport(data):
 # a random free port in 3001..8000 for a new partner; no side effects
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 import random
 used = partner_ports_used()
 for _ in range(50):
  port = random.randint(PARTNER_PORT_MIN, PARTNER_PORT_MAX)
  if partner_port_free(port, used):
   return {'port': port}
 return {'port': 0, 'response': 'select another port'}

@app.route('/api/v1/partners/AddPartner', methods=['GET','POST'])
@login_required
@audit_command
def AddPartner(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'} 
 # test 674 step 7: the pass reached PartnerAdd.py with a trailing newline (the command line is split on blanks) and became
 # part of an etcd sync key; every key list read after it paired keys with the wrong values and checksyncs wrote marks
 # without end.  alias / type / pass go into the command line, the 'Partner/<alias>_<type>' key and the
 # '<ip>/<type>/<port>/<pass>' value: no blank, control character, '/', '_' or ':' in them.
 for key, pat in (('alias', r'[A-Za-z0-9.-]{1,64}'), ('type', r'[A-Za-z]{1,32}'), ('pass', r'[^\s/_:]{1,128}')):
  if not re.fullmatch(pat, str(data.get(key, ''))):
   return jsonify({'response':'error','message':'invalid character in parameter: '+key}), 400
 # QX-106 step 4 (F-031): an alias already held by a partner (any type) was overwritten (same key Partner/<alias>_<type>)
 # with no message; Partner1001 'Partner <alias> already exists' was never sent
 for rec in get('Partner', '--prefix'):
  if isinstance(rec, (tuple, list)) and str(rec[0]).split('/', 1)[-1].rsplit('_', 1)[0] == data['alias']:
   logmsg.sendlog('Partner1001','error',data['user'],data['alias'])
   return jsonify({'response':'error','message':'the partner alias is already in use: '+data['alias']}), 400
 isvu =  int(is_valid_ip(data['ip']))+int(is_unique_ip(data['ip']))
 if isvu == 0:
        print('ip is valid')
 else:
        if isvu < 100:
            logmsg.sendlog('IPaddrfa','error','system',data['user'])
        elif isvu > 10 and isvu < 120: 
            logmsg.sendlog('IPadduqfa','error','system',data['user'])
        else:
            logmsg.sendlog('IPnamuqfa','error','system',data['user'])
        # test 694 step 4: this answered 200 with the request echoed, so the UI reported 'Partner added successfully'
        # for a partner that was refused and never stored
        why = 'Invalid IP address' if isvu % 100 else 'The IP address is already in use'
        return jsonify({'response':'error','message':why}), 400

 # the port must be 3001-8000, not used by another partner and not listened on by this node: nothing is authorized otherwise
 if 'port' not in data or not partner_port_free(data['port']):
  logmsg.sendlog('Partnportfa','error','system',data['user'])
  return 'select another port'

 print('##########################33333')
 print(masksecrets(data))   # QC-FIX F-040
 print('##########################33333')
 cmdstring = '/TopStor/PartnerAdd.py '+data['ip']+' '+data['alias']+' '+data['type']+' '+data['port']+' '+data['pass']+' '+data['user'] + ' init'
 postchange(cmdstring)
 return data


# test 3020 QX-444 (F-094): an upload target in /TopStordata/uploads that is a symlink (or any existing non-regular file) is
# refused: save() opens the path for writing and would follow the link to its target
def upload_target_bad(name):
 p = os.path.join('/TopStordata/uploads', name)
 return os.path.islink(p) or (os.path.lexists(p) and not os.path.isfile(p))

# test 3018 QX-442 (F-092): a tenant is an NFS volume: the volumes/NFS/<host>/<pool>/<tenant> record (key, value) or None.
# A CIFS volume or an unknown name used to crash the tenant routes (UnboundLocalError / NameError, HTTP 500).
def nfs_tenant(tenant):
 try:
  for rec in get('vol', str(tenant)):
   if isinstance(rec, (tuple, list)) and len(rec) > 1:
    parts = str(rec[0]).split('/')
    if len(parts) >= 5 and parts[1] == 'NFS' and parts[-1] == str(tenant):
     return rec
 except Exception:
  pass
 return None

@app.route('/api/v1/tenant/adduser', methods=['GET','POST'])
@login_required
@audit_command
def TenantAddUser(data):
 global allgroups, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # test 3015 QX-437 (F-088): any logged-in user could add a tenant user (also uid 0) and restart the NFS container;
 # adding users is the Users & Groups privilege (Box_Users)
 if not has_privilege('Box_Users', data['response']):
  logmsg.sendlog('Priv1004', 'error', 'system', str(data['response']))
  return jsonify({'response': data['response'], 'error': 'noprivilege'}), 403
 volinfo = nfs_tenant(data.get('tenant'))
 if volinfo is None:
  return {'response': data['response'], 'error': 'notnfs'}
 data['owner']= 'leader' 
 if 'NFS' in volinfo[0]:
    data['owner'] = volinfo[0].split('/')[2]
    pool = volinfo[0].split('/')[3]
    grp = data['groups']
    if str(grp) != '0' and str(grp) != volinfo[1].split('_u_')[2].split(':')[0]:
        grp = 'NoGroup'
    cmndstring = '/TopStor/TenantAddUser '+leaderip+' '+data['response']+' '+pool+' '+data['tenant']+' '+data['name']+' '+data['userid']+' '+grp
 postchange(cmndstring,data['owner'])
 return data
 
def TenantDelUser(data):
 global allgroups, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 volinfo = nfs_tenant(data.get('tenant'))   # F-092
 if volinfo is None:
  return {'response': data['response'], 'error': 'notnfs'}
 data['owner'] = 'leader'
 if 'NFS' in volinfo[0]:
    data['owner'] = volinfo[0].split('/')[2]
    pool = volinfo[0].split('/')[3]
    cmndstring = '/TopStor/TenantDelUser '+leaderip+' '+data['response']+' '+pool+' '+data['tenant']+' '+data['name']
 postchange(cmndstring,data['owner'])
 return data



@app.route('/api/v1/users/UnixAddUser', methods=['GET','POST'])
@login_required
@audit_command
def UnixAddUser(data):
 global allgroups, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # Guards (uservalid.py): name of 3-32 letters/digits/-, not a system account, a real password, and no second
 # user with exactly the same name.  The answer says what happened in 'adduser': 'accepted' or 'rejected: <why>'.
 for field in ('name', 'Password', 'Volpool'):
  if field not in data:
   data['adduser'] = 'rejected: the field '+field+' is missing'
   return data
 # the values as they were sent: login_required removes every blank from the parameters, so a name or a password
 # with a blank would otherwise be accepted as a different one (and the user could not log in with what was typed)
 rawname = request.args.get('name', data.get('name'))
 code, reason = check_new_user_coded(rawname, request.args.get('Password', data.get('Password')))
 if reason:
  # every rejection is reported through logmsg, with a message that says what was wrong
  logmsg.sendlog(code,'error',data['user'],logname(rawname))
  data['adduser'] = 'rejected: '+reason
  data['response'] = 'rejected'
  return data
 if str(get('usersinfo/'+data['name'])[0]) not in ('_1', '-1', '', 'None'):
  logmsg.sendlog('Unlin1021uu','error',data['user'],data['name'])
  data['adduser'] = 'rejected: a user with this name already exists'
  data['response'] = 'rejected'
  return data
 pool = data['Volpool']
 if 'NoHome' in data['Volpool'] or '-' in data['Volpool']:
  pool = 'NoHome'
 else:
    isvu =  int(is_valid_ip(data['HomeAddress']))+int(is_unique_ip(data['HomeAddress'],'HOME'))
    if isvu == 0:
        print('ip is valid')
    else:
        if isvu < 100:
            logmsg.sendlog('IPaddrfa','error','system',data['user'])
        elif isvu > 10 and isvu < 120: 
            logmsg.sendlog('IPadduqfa','error','system',data['user'])
        else:
            logmsg.sendlog('IPnamuqfa','error','system',data['user'])
        return data


 if int(is_unique_name(data['name']))==1000:
    logmsg.sendlog('IPnamuqfa','error','system',data['user'])
    data['adduser'] = 'rejected: the name is already used by a user, a group or a volume'
    return data
    
 grps = data.get('groups') or ''
 groupstr = ''
 allgroups = getgroups()
 groupstr, bad = resolve_groups(grps, allgroups)
 if bad:
  data['adduser'] = 'rejected: invalid group: '+','.join(bad)
  data['response'] = 'rejected'
  return data
 groupstr = with_everyone(groupstr)
 cmndstring = '/TopStor/UnixAddUser '+leaderip+' '+data.get('name')+' '+pool+' groups'+groupstr+' ' \
     +data.get('Password')+' '+data.get('Volsize')+'G '+data.get('HomeAddress')+' '+data.get('HomeSubnet')+' hoststub'+' '+data['user']
 print('*************************************************************************')
 print(cmndstring)
 print('*************************************************************************')
 postchange(cmndstring)
 data['adduser'] = 'accepted'
 return data 

@app.route('/api/v1/volumes/grouplist', methods=['GET'])
@login_required
@audit_command
def api_volumes_groupslist(data):
 global allgroups, allusers
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 thegroup = [] 
 api_users_userslist(data)
 for group in allgroups:
  groupusers = []
  for user in allusers:
   if user['name'] in str(group[2]):
    groupusers.append(user['id'])
  if len(groupusers) < 1:
   groupusers=["NoUser"]
  thegroup.append({'text':group[0], 'id':group[1], 'users':groupusers})
 return jsonify({'results':thegroup})




@app.route('/api/v1/groups/grouplist', methods=['GET'])
@login_required
@audit_command
def api_groups_groupslist(data):
 global allgroups, allusers
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 thegroup = [] 
 api_users_userslist(data)
 for group in allgroups:
 # if group[0] == 'Everyone':
 #  continue

  groupusers = []
  for user in allusers:
   grpusrs = str(group[2]).split(',')
   for grp  in grpusrs:
    if user['name'] == grp:
     groupusers.append(user['id'])
#   if user['name'] in str(group[2]) :
#    groupusers.append(user['id'])
  if len(groupusers) < 1:
   groupusers=["NoUser"]
  thegroup.append({'name':group[0], 'id':group[1], 'users':groupusers})
 return jsonify({'allgroups':thegroup})

@app.route('/api/v1/users/userauths', methods=['GET'])
@login_required
@audit_command
def userauths(data):
 global allgroups, allusers, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 if  data['username'] == 'admin':
  return {'auths':'true','response':data['response']}
 userlst = etcdgetjson(leaderip,'usersinfo','--prefix')
 priv = ''    # QSD5.321: an unknown user or a malformed row answers no privileges, not an UnboundLocalError (HTTP 500)
 for user in userlst:
  username = user['name'].replace('usersinfo/','')
  if username == data['username']:
   if not usersinfo_ok(user.get('prop')):
    usersinfo_badrow(username, user.get('prop'))
    break
   priv = '/'.join(user['prop'].split('/')[4:])
   break
 return jsonify({'auths':priv, 'response':data['response']})

@app.route('/api/v1/partners/partnerlist', methods=['GET'])
@login_required
@audit_command
def api_partners_userslist(data):
 global leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 allpartners=[]
 partnerlst = etcdgetjson(leaderip,'Partner/','--prefix')
 for partner in partnerlst:
  alias =  partner["name"].split('/')[1] 
  split = partner["prop"].split('/') 
  allpartners.append({'alias': alias, "ip":split[0], "type":split[1], "port":split[2]})
 return { "allpartners":allpartners }

@app.route('/api/v1/users/userlist', methods=['GET'])
@login_required
@audit_command
def api_users_userslist(data):
 global allgroups, allusers, leaderip
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 if 'tenant' not in data:
    data['tenant'] = 'Cluster'
 alldict = dict()
 # built in a local list and published at the end: concurrent requests (two admin sessions) used to append to the
 # same global list, so users/userlist and groups/grouplist answered duplicated users (test 609 step 6)
 users = []
 if 'Cluster' not in data['tenant']:
    userlst = get('tenant',data['tenant']+'/users')[0][1].split('/')
    grplst = get('tenant',data['tenant']+'/group')[0][1].split('/')[1]
    grpusrs = grplst.split(':')[-1]
    group = grplst.split(':')[0]
    uid=0
    for user in userlst:
        username = user.split(':')[0]
        if username == '':
            continue
        userid = user.split(':')[1]
        if username in grplst:
            grp = [0] 
        else:
            grp = 'NoGroup'
        users.append({"name":username, 'id':uid, 'userid':userid, "pool":'na', "size":'na', "groups":grp, 'priv':'na'})
        uid += 1
    allusers = users
    alldict['allusers'] = allusers
    alldict['allgroups'] = [[group,0,grpusrs]]
    alldict['usersnohome'] = [] 
    return jsonify(alldict)
 userlst = etcdgetjson(leaderip,'usersinfo','--prefix')
 allgroups = getgroups()
 userdict = dict()
 for group in allgroups:
  groupid = group[1]
  grpusers = group[2].split(',')
  for grpuser in grpusers:
   if grpuser not in userdict:
    userdict[grpuser] = []
   userdict[grpuser].append(str(groupid))
 usersnohome = []
 nohomeid = 0
 uid = 0
 # QX-020 step 3/4: the list carried no home address, so the Users page showed "not set" and could not search or sort by
 # it.  The address of each user's home volume (HOME/HOMEE, named <user>_<id>) from the cluster info.
 homeaddr = {}
 try:
  getalltime()
  for vname, vol in (allinfo.get('volumes', {}) if isinstance(allinfo, dict) else {}).items():
   if isinstance(vol, dict) and str(vol.get('prot', '')).upper().startswith('HOME'):
    owner = str(vname).split('_')[0]
    ip = str(vol.get('ipaddress') or '')
    if ip and ip not in ('_1', 'None', 'NoAddress'):
     homeaddr[owner] = (ip, str(vol.get('Subnet') or vol.get('subnet') or ''))
 except Exception as e:
  print('userlist: no home addresses', e)
 for user in userlst:
  username = user['name'].replace('usersinfo/','')
  if not usersinfo_ok(user.get('prop')):
   usersinfo_badrow(username, user.get('prop'))    # QSD5.321: a malformed row is skipped, not an HTTP 500 for the whole list
   continue
  usersize = user['prop'].split('/')[3]
  userpool = user['prop'].split('/')[1]
  priv = '/'.join(user['prop'].split('/')[4:])
  if username not in userdict:
   groups = ['NoGroup']
  else:
   groups = userdict[username]
  row = {"name":username, 'id':uid, "pool":userpool, "size":usersize, "groups":groups, 'priv':priv}
  if 'NoHome' not in userpool and username in homeaddr:
   row['HomeAddress'], row['HomeSubnet'] = homeaddr[username]
  users.append(row)
  uid += 1
  if 'NoHome' in userpool:
   usersnohome.append({ 'id':nohomeid, 'text': username })
   nohomeid += 1 
 allusers = users
 alldict['allusers'] = allusers
 alldict['allgroups'] = allgroups
 alldict['usersnohome'] = usersnohome
 return jsonify(alldict)

@app.route('/api/v1/groups/userlist', methods=['GET'])
@login_required
@audit_command
def api_groups_userlist(data):
 global allusers
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 usr = []
 api_users_userslist(data)
 for user in allusers:
  usr.append({'id':user['id'],'text':user['name']})
 return jsonify({'results':usr})


@app.route('/api/v1/users/grouplist', methods=['GET'])
@login_required
@audit_command
def api_users_grouplist(data):
 global allgroups
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 grp = []
 if 'Cluster' not in data['tenant']:
    allgroups = [get('tenant',data['tenant']+'/group')[0][1].split('/')[1].split(':')[0]]
    for group in allgroups:
        grp.append({'id':0,'text':group})
 else:
    allgroups = getgroups()
    for group in allgroups:
        grp.append({'id':group[1],'text':group[0]})
 return jsonify({'results':grp, 'response':data['response']})


@app.route('/api/v1/pools/actionOnDisk', methods=['GET','POST'])
@login_required
@audit_command
def offlineOrOnlineDisk(data):
    global allinfo, myhost, leaderip
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    getalltime()
    action = data['action']
    pool = data['pool']
    disk = data['actualdisk'] # "scsi-*" format. 
    #disk = data['actualdisk'] # "sd*" format.
    # QX-035 step 4: replace takes an optional free disk (newdisk=<scsi id> on the same node as the disk it replaces, so a
    # mirror across the nodes stays balanced); without it the replace is in place (zpool replace <pool> <disk>)
    if action not in ('online', 'offline', 'replace'):
        return jsonify({'response': 'error', 'message': 'unknown action: '+str(action)}), 400
    if pool not in allinfo['pools']:
        return jsonify({'response': 'error', 'message': 'Pool not found'}), 400
    data['owner'] = allinfo['pools'][pool]['host']
    newdisk = str(data.get('newdisk', '') or '')
    if newdisk:
        if action != 'replace':
            return jsonify({'response': 'error', 'message': 'newdisk is only for action=replace'}), 400
        freedisks = allinfo['raids'].get('free', {}).get('disks', [])
        oldhost = allinfo['disks'].get(disk, {}).get('host', '')
        # QSD5.418 (test 12 step 28): a free disk of ANY cluster node may replace a mirror member; the other node's disks are
        # attached to the owner as iSCSI LUNs (sdX by-id), so zpool replace can use them. Same-node was too strict.
        if newdisk not in freedisks or not oldhost or not allinfo['disks'].get(newdisk, {}).get('host'):
            return jsonify({'response': 'error', 'message': 'newdisk must be a free disk of a cluster node'}), 400
    ownerip = allinfo['hosts'][data['owner']]['ipaddress']
    datastr = myhost + ' ' + data['user'] + ' ' + leaderip + ' ' + action + ' ' + pool + ' ' + disk + ' ' + (newdisk or '_')
    cmndstring = 'python /TopStor/actionOnDisk.py ' + datastr
    postchange(cmndstring,data['owner'])
#    z = cmdline.split(' ')
#    msg = {'req': 'Pumpthis', 'reply':z}
#    sendhost(ownerip, str(msg),'recvreply',myhost)
    return data

@app.route('/api/v1/hosts/getConfig', methods=['GET','POST'])
@login_required
@audit_command
def getNodeConfigFile(data):
    global leaderip, myhost
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    nodeName = data["nodeName"]
    getConfig(leaderip, nodeName)
    downloadConfig(leaderip, myhost)
    file_path = "/TopStordata/config_" + nodeName + ".txt"
    return send_file(file_path, mimetype='text/plain', as_attachment=True)

@app.route('/api/v1/hosts/getAllConfig', methods=['GET','POST'])
@login_required
@audit_command
def getAllConfigFiles(data):
    global leaderip, readyhosts
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    hostsready()
    configFiles = []
    zipfilePath = "/TopStordata/All_Configs.zip"
    getConfig(leaderip, myhost)
    downloadConfig(leaderip, myhost)
    for host in readyhosts:
        nodeName = host["name"]
        nodeip = host['ip']
        filePath = "/TopStordata/config_" + nodeName + ".txt"
        configFiles.append((filePath, 'config_'+nodeName + ".txt"))
    with zipfile.ZipFile(zipfilePath, "w") as zipF:
        for file in configFiles:
            zipF.write(file[0], file[1] ,compress_type = zipfile.ZIP_DEFLATED)
    return send_file(zipfilePath, as_attachment=True)

@app.route('/api/v1/software/update', methods=['GET','POST'])
@login_required
@audit_command
def updateSoftware(data):
    if data.get('response') == 'baduser':
        return {'response': 'baduser'}

    # test 2973 QX-375 (F-069): nothing was checked. Any logged-in user started a download; an unknown type, a missing source
    # ("--source None"), a missing nfs/cifs location, version or user, or a value with a blank shifted the positional options of
    # downloadSoftwareUpdate.sh ($5/$6 version, $7/$8 location, $9/$10 user). Refused here, before anything is queued.
    if not has_privilege('Uploadch', data.get('user')):
        logmsg.sendlog('Priv1004', 'error', 'system', str(data.get('user')))
        return jsonify({'response': 'error', 'error': 'noprivilege', 'message': 'the Firmware (Uploadch) privilege is needed'}), 403
    source_type = str(data.get('source-type') or '').strip()
    source = str(data.get('source') or '').strip()
    location = str(data.get('location') or '').strip()
    version = str(data.get('version') or '').strip()
    username = str(data.get('username') or '').strip()
    why = ''
    if source_type not in ('http', 'nfs', 'cifs', 'local'):
        why = 'source-type must be http, nfs, cifs or local'
    elif not source or source == 'None':
        why = source_type+' needs a source'
    elif source_type == 'nfs' and not (location and version):
        why = 'nfs needs location and version'
    elif source_type == 'cifs' and not (location and version and username):
        why = 'cifs needs location, version and username'
    elif any(re.search(r'[\s;&|`$<>()\\\'"]', v) for v in (source, location, version, username)):
        why = 'source, location, version and username may not hold blanks or shell characters'
    if why:
        logmsg.sendlog('SoftUpfa1', 'error', str(data.get('user')), why)
        return jsonify({'response': 'error', 'error': 'invalidsource', 'message': why}), 400

    command = ['./downloadSoftwareUpdate.sh', f'--source-type {source_type}', f'--source {source}']

    if version:
        command.append(f'--version {version}')

    if source_type == 'cifs':
        password = data.get('password')
        command.extend([
            f'--location {location}',
            f'--username {username}',
            f'--password {password}'
        ])
    elif source_type == 'nfs':
        command.append(f'--location {location}')

    command_string = ' '.join(command)
    postchange(command_string, 'leader')

    return {'data': command_string}

@app.route('/api/v1/software/localFileUpdate', methods=['GET','POST'])
@login_required
@audit_command
def localFileUpdate(data):
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    # test 3006 QX-428 (F-081): any logged-in user could save a file into /TopStordata; uploads are the Firmware privilege
    if not has_privilege('Uploadch', data['response']):
        logmsg.sendlog('Priv1004', 'error', 'system', str(data['response']))
        return jsonify({'response': data['response'], 'error': 'noprivilege'}), 403
    
    uploaded_file = request.files['file']
    if uploaded_file.filename != '':
        # test 3012 QX-434 (F-086): the name went straight into os.path.join('/TopStordata', name): '../TopStor/x' and
        # '/TopStor/x' wrote into the node's code tree. Base name only ('\\' is a separator too), blanks removed as before,
        # into the uploads folder.
        dirPath = '/TopStordata/uploads'
        isExist = os.path.exists(dirPath)
        if not isExist:
            os.makedirs(dirPath, mode=0o700)   # F-093
        filename = os.path.basename(uploaded_file.filename.replace(chr(92), '/')).replace(' ', '')
        if filename in ('', '.', '..') or upload_target_bad(filename):
            # test 3014 QX-436 step 1 (F-087): a name with nothing left is refused and logged; F-094: also a symlink
            logmsg.sendlog('Unlin1026', 'error', str(data['response']))
            return jsonify({'response': data['response'], 'error': 'badfilename'}), 400
        filePath = os.path.join(dirPath, filename)
        uploaded_file.save(filePath)
        os.chmod(filePath, 0o600)   # F-093 (test 3019 QX-443)
        return {"data": 'success'}
    return {"data": uploaded_file.filename}


@app.route('/api/v1/telemetry/heartbeat', methods=['POST', 'GET'])
def telemetry_heartbeat():
    # Write the current epoch time to a file
    try:
        with open('/tmp/ui_active_heartbeat', 'w') as f:
            f.write(str(int(time.time())))
        return {"status": "boost_active"}, 200
    except Exception as e:
        return {"error": str(e)}, 500


@app.route('/api/v1/info/summary', methods=['GET', 'POST'])
def get_service_summary():
    global leaderip # Use the globally defined leaderip from fapi.py
    
    try:
        # 1. Users and Groups (JSON data)
        # fapi.py native approach: etcdgetjson(leaderip, 'usersinfo', '--prefix')
        users_data = etcdgetjson(leaderip, 'usersinfo', '--prefix')
        users_count = len(users_data) if isinstance(users_data, list) else 0

        groups_data = etcdgetjson(leaderip, 'usersigroup', '--prefix')
        groups_count = len(groups_data) if isinstance(groups_data, list) else 0

        # 2. Pools (Standard data)
        # fapi.py native approach: get('pools/','--prefix')
        pools_data = get('pools/', '--prefix')
        pools_count = len(pools_data) if isinstance(pools_data, list) else 0

        # 3. Categorize Volumes (Standard data)
        # fapi.py native approach: get('vol', '--prefix')
        cifs_count = 0
        nfs_count = 0
        iscsi_count = 0

        volumes_data = get('vol', '--prefix')
        if isinstance(volumes_data, list):
            for vol in volumes_data:
                # vol is a tuple e.g., ('vol/NFS/poolname/volname', 'active')
                if isinstance(vol, (list, tuple)) and len(vol) > 0:
                    key = str(vol[0]).upper()
                    if '/CIFS' in key:
                        cifs_count += 1
                    elif '/NFS' in key:
                        nfs_count += 1
                    elif '/ISCSI' in key:
                        iscsi_count += 1

        # 4. Return the exact JSON structure React expects
        return jsonify({
            "users": users_count,
            "groups": groups_count,
            "pools": pools_count,
            "volumes": {
                "cifs": cifs_count,
                "nfs": nfs_count,
                "iscsi": iscsi_count
            }
        }), 200

    except Exception as e:
        print(f"Telemetry Summary Error: {traceback.format_exc()}")
        return jsonify({"error": str(e)}), 500
  
leaderip =0 
myhost=0
if __name__=='__main__':
    #leader = sys.argv[2]
    #leaderip = sys.argv[1]
    # start-up log: one line per step with the seconds since the process started (/TopStordata/fapistart.log,
    # rewritten at every start).  It answers "why did the API take N seconds to come back after a take over".
    import time as _t
    _t0 = _FAPI_T0
    def _mark(step):
        try:
            with open('/TopStordata/fapistart.log', 'a') as f:
                f.write('%s +%.1fs %s\n' % (_t.strftime('%H:%M:%S', _t.gmtime()), _t.time()-_t0, step))
        except Exception:
            pass
    try:
        open('/TopStordata/fapistart.log', 'w').close()
    except Exception:
        pass
    _mark('imports done (interpreter started at '+_t.strftime('%H:%M:%S', _t.gmtime(_FAPI_T0))+')')
    leaderip = get('leaderip')[0]
    myhost = get('clusternode')[0]
    myhostip = get('clusternodeip')[0]
    leader = get('leader')[0]
    _mark('leaderip, clusternode, clusternodeip, leader read from etcd')
    logmsg.initlog(leaderip,myhost)
    initallphy(leaderip)
    _mark('logmsg.initlog + initallphy')
    #myhost = sys.argv[2]
    getalltime()
    _mark('getalltime (disks, pools, volumes) -- starting the web server now')
   #myhostip = sys.argv[5]
    app.run(host="0.0.0.0", port=5001, debug=False, use_debugger=False, use_reloader=False)


