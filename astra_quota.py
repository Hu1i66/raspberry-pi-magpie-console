"""Attach workshop caller keys to native Magpie per-person Astra budgets."""

import argparse
import fcntl
import json
import os
import secrets
import tempfile
from pathlib import Path


MODEL = "codex/gpt-6.2-astra"
DAILY_TOKENS = 50_000_000
PREFIX = "workshop-astra-quota-"

def budget_key(key_id, person, token_cap, existing=None):
    # Magpie includes the budget key's label in its native HTTP 429 message.
    return {
        "id": key_id,
        "name": f"{person} · Astra 达到限额时请改用 GPT-6.2 Sol 或其他模型",
        "secret": existing["secret"] if existing else "sk-magpie-" + secrets.token_urlsafe(32),
        "quotas": True,
        "limit": {"period": "day", "tokens": token_cap, "cacheReads": True, "models": [MODEL]},
    }


def quota_keys(keys, groups, remove=False):
    by_name = {row["name"]: row for row in keys}
    by_id = {row["id"]: row for row in keys}
    if len(by_name) != len(keys) or len(by_id) != len(keys):
        raise ValueError("Caller identifiers and names must be unique")
    for group_id, person, names in groups:
        key_id = PREFIX + group_id
        old = by_id.get(key_id)
        if old is not None and old != budget_key(key_id, person, DAILY_TOKENS, old):
            raise ValueError(f"Unexpected settings on the existing quota key for {person}")
        for name in names:
            caller = by_name[name]
            if caller.get("issuer") not in (None, "", key_id):
                raise ValueError(f"{name} already belongs to a different issuer")
            if remove:
                if caller.get("issuer") == key_id:
                    caller.pop("issuer")
                continue
            if MODEL not in (caller.get("models") or []) or any(caller.get(k) for k in ("admin", "memory", "issues", "lan")):
                raise ValueError(f"Review the existing permissions for {name}")
            caller["issuer"] = key_id
        if remove and old is not None:
            if any(row.get("issuer") == key_id for row in keys):
                raise ValueError(f"Another caller still uses the quota key for {person}")
            keys.remove(old)
        elif not remove and old is None:
            keys.append(budget_key(key_id, person, DAILY_TOKENS))
    return keys


def update(path, transform):
    # Share Magpie's advisory lock and replace the original only after validation.
    with path.with_suffix(".json.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        before = path.read_text(encoding="utf-8")
        rows = json.loads(before)
        original = json.loads(before)
        updated = transform(rows)
        if updated == original:
            return False
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            json.dump(updated, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("caller_keys", type=Path)
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--groups", type=Path, required=True, help="JSON list of [group ID, label, key names]")
    args = parser.parse_args()
    groups = json.loads(args.groups.read_text(encoding="utf-8"))
    changed = update(args.caller_keys, lambda keys: quota_keys(keys, groups, args.remove))
    print("updated" if changed else "already configured")


if __name__ == "__main__":
    main()
