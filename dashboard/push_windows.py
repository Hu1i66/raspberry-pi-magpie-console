"""Windows scheduled feeder for the Pi. No prompts or raw customer data are sent."""
import http.client
import time
import json
from pathlib import Path
import os
import subprocess
import sys
from urllib.parse import urlsplit, parse_qs
import urllib.error
import urllib.request

ROOT=Path(__file__).resolve().parent
GIT_SSH=Path(os.environ.get('ProgramFiles', r'C:\Program Files'))/'Git/usr/bin/ssh.exe'

def connection(target, command):
    ssh = str(GIT_SSH) if GIT_SSH.is_file() else 'ssh'
    return subprocess.Popen([ssh,'-C','-T','-o','HostKeyAlias=192.0.2.10',
        '-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','ConnectTimeout=5','-o','ServerAliveInterval=8',
        '-o','ServerAliveCountMax=2','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+str(ROOT/'known_hosts'),'-i',str(ROOT/'usage-key'),
        'pi@'+target,command],stdin=subprocess.PIPE,stdout=subprocess.PIPE)

def send_usage(target):
    keys=json.loads((ROOT.parent/'data/caller-keys.json').read_text(encoding='utf-8-sig'))
    reader=next(k for k in keys if k.get('name')=='sp970-dashboard-readonly' and k.get('readOnly') and not k.get('off'))
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with connection(target,'push-usage-windows') as peer:
        try:
            peer.stdin.write((ROOT/'push-proof').read_bytes().strip()+b'\n')
            peer.stdin.flush()
            while line:=peer.stdout.readline(4097):
                path=line.decode('ascii').strip()
                target=urlsplit(path)
                params=parse_qs(target.query)
                if len(line)>4096 or target.path!='/v1/magpie/usage/requests' or set(params)!={'cursor','limit'} or params['limit']!=['500'] or len(params['cursor'])!=1:
                    raise ValueError('Invalid feed request')
                req=urllib.request.Request('http://127.0.0.1:3427'+path,headers={'Authorization':'Bearer '+reader['secret']})
                try: response=opener.open(req,timeout=20)
                except urllib.error.HTTPError as error: response=error
                with response:
                    body=response.read(8_000_001)
                    if len(body)>8_000_000: raise ValueError('Oversized feed')
                    peer.stdin.write(f'{response.code} {len(body)}\n'.encode()+body)
                    peer.stdin.flush()
        finally:
            peer.stdin.close()
            if peer.poll() is None and sys.exc_info()[0]: peer.terminate()
        return peer.wait()
def send_live(target):
    with connection(target,'push-routes-windows') as peer:
        try:
            peer.stdin.write((ROOT/'push-proof').read_bytes().strip()+b'\n')
            peer.stdin.flush()
            previous=None
            sent=0
            while peer.poll() is None:
                conn=http.client.HTTPConnection('192.0.2.12',3426,timeout=4,source_address=('127.0.0.1',0))
                try:
                    conn.request('GET','/v1/magpie/trace')
                    response=conn.getresponse()
                    if response.status!=200: return 1
                    trace=json.load(response)
                finally:
                    conn.close()
                fields=('id','seq','callerKeyName','model','effort','agent','provider','contentAt','done','status','time','ms')
                routes=sorted((x for x in trace['routes'] if x.get('callerKeyName')),key=lambda x:(bool(x.get('done')),-int(x.get('seq',0))))[:8]
                frame=json.dumps(dict(pid=trace['pid'],routes=[{k:r.get(k) for k in fields} for r in routes]),ensure_ascii=False).encode()+b'\n'
                if len(frame)<=8192 and (frame!=previous or time.monotonic()-sent>=3):
                    peer.stdin.write(frame)
                    peer.stdin.flush()
                    previous=frame
                    sent=time.monotonic()
                time.sleep(1)
        finally:
            peer.stdin.close()
            if peer.poll() is None: peer.terminate()
        return peer.wait()

def main():
    live=sys.argv[1:] == ['--live']
    while True:
        for target in ('192.0.2.10','192.0.2.10'):
            try:
                result=(send_live if live else send_usage)(target)
            except (OSError,ValueError,EOFError):
                result=1
            if result==0 and not live:return 0
        if not live: return 1
        time.sleep(8)

if __name__=='__main__':sys.exit(main())
