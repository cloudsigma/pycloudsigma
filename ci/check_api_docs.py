"""Compare public HTML fingerprints only. Never fetch an SDK/API endpoint."""
import argparse
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'api_contract'
SNAPSHOT = ROOT / 'documentation.json'
SPEC = importlib.util.spec_from_file_location('contract_update', ROOT / 'update.py')
UPDATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPDATE)


def inventory_hash():
    return UPDATE.digest((ROOT / 'operations.csv').read_bytes())


def contract_order_hash():
    contract = json.loads((ROOT / 'contract.json').read_bytes())
    return UPDATE.digest(UPDATE.encoded([row['operation_id'] for row in contract['operations']]))


def fingerprints():
    documents, _ = UPDATE.discover()
    return {url.removeprefix(UPDATE.BASE): doc['html_sha256'] for url, doc in documents.items()}


def changes(before, after):
    return {
        'added': sorted(after.keys() - before.keys()),
        'removed': sorted(before.keys() - after.keys()),
        'changed': sorted(page for page in before.keys() & after.keys() if before[page] != after[page]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', action='store_true', help='Print candidate JSON to stdout for review')
    args = parser.parse_args()
    try:
        pages = fingerprints()
    except Exception as exc:
        # Avoid echoing response content, request headers or redirect targets into CI.
        print('Documentation comparison incomplete:', type(exc).__name__, file=sys.stderr)
        return 2
    if args.candidate:
        candidate = {'review_date': datetime.now(timezone.utc).date().isoformat(),
                     'operations_sha256': inventory_hash(),
                     'contract_order_sha256': contract_order_hash(), 'pages': pages}
        print(UPDATE.encoded(candidate).decode(), end='')
        return 0
    snapshot = json.loads(SNAPSHOT.read_bytes())
    drift = changes(snapshot['pages'], pages)
    print(f"Public documentation since {snapshot['review_date']} ({len(pages)} pages):")
    print(json.dumps(drift, indent=2))
    return int(any(drift.values()))


if __name__ == '__main__':
    sys.exit(main())
