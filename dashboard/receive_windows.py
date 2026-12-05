"""Forced SSH command; accepts only incremental metadata from the Windows station."""
import hmac
import fcntl
import os
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT/'usage'))
from app import DashboardState, load_config
from store import utc_iso

def main():
    if (os.environ.get('SSH_CONNECTION','').split()[:1] not in (['192.0.2.12'], ['192.0.2.12'])
            or os.environ.get('SSH_ORIGINAL_COMMAND') != 'push-usage-windows'):
        raise SystemExit(1)
    proof=sys.stdin.buffer.readline(100).strip()
    if not hmac.compare_digest(proof, (ROOT/'state/push-proof').read_bytes().strip()):
        raise SystemExit(1)
    with (ROOT/'state/windows-sync.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        config=load_config(ROOT/'usage/config.json')
        collector=DashboardState(config,ROOT/'state/usage.sqlite3',standalone=False).data_collector
        source=next(x for x in config['sources'] if x['id']=='windows')
        try:
            collector._sync_gateway_usage(source,utc_iso())
        except Exception:
            collector.store.record_failure('windows',utc_iso(),'工位同步未完成')
            raise

if __name__=='__main__':
    main()
