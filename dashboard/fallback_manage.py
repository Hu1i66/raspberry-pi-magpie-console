"""Manage the Pi gateway's separately stored standby policy."""

import json
import os
import threading
from pathlib import Path


DATA = Path.home() / 'magpie-pi/bin/data'
LOCK = threading.Lock()


def _load_enabled_keys(data):
    keys = json.loads((data / 'caller-keys.json').read_text())
    return [key for key in keys
            if not key.get('off') and any(model.startswith('codex/gpt-') for model in key.get('models', []))]


def policy(change=None, data=DATA):
    path = data / 'pi-fallback.json'
    with LOCK:
        if not path.exists() and change is None:
            return {'configured': False}
        config = json.loads(path.read_text())
        keys = _load_enabled_keys(data)
        key_ids = set(config['keyIDs'])
        excluded = set(config['excludedKeyIDs'])
        if change is not None:
            enabled = change.get('enabled')
            key_id = change.get('id')
            if not isinstance(enabled, bool) or not isinstance(key_id, str):
                raise ValueError('无效的开关参数')
            if key_id == '':
                config['enabled'] = enabled
            elif key_id in excluded or not any(key['id'] == key_id for key in keys):
                raise ValueError('这个密钥没有保底权限')
            elif enabled:
                key_ids.add(key_id)
            else:
                key_ids.discard(key_id)
            config['keyIDs'] = sorted(key_ids - excluded)
            stage = path.with_suffix('.new')
            fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as file:
                json.dump(config, file, ensure_ascii=False)
            stage.replace(path)
        return {
            'configured': True,
            'enabled': bool(config['enabled']),
            'models': [target['model'] for target in config['targets']],
            'keys': [
                {'id': key['id'], 'name': key['name'], 'excluded': key['id'] in excluded,
                 'enabled': key['id'] in key_ids and key['id'] not in excluded}
                for key in keys
            ],
        }
