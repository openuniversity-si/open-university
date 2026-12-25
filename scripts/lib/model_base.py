"""What every part of the engineering model shares: its roots, reading a record, making an object, git and the day.

A part of scripts/lib/model.py (D-367), which names everything here again: import `model`, not this module."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import json_schema  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent

MODEL_DIR = 'config/model'
CONTRACTS_DIR = 'contracts/model'
FRONT = re.compile(r'^---\n(.*?)\n---\n', re.DOTALL)


class ModelError(ValueError):
    pass


def _read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise ModelError(f'{path}: {error}') from None


def fingerprint(text):
    """The content fingerprint of an object's source, which a link records to tell when its target changed."""
    return hashlib.sha256(text.encode()).hexdigest()[:len('0123456789ab')]


def body_fingerprint(body, raw_text):
    """Content fingerprint of a declared JSON object excluding `target_fingerprints`, so stamping links converges in
    one pass and never invalidates incoming links from other objects (even across mutual depends-on cycles)."""
    if isinstance(body, dict):
        stripped = {key: value for key, value in body.items() if key != 'target_fingerprints'}
        return fingerprint(json.dumps(stripped, sort_keys=True, ensure_ascii=False))
    return fingerprint(raw_text)


def _obj(id, type, state, source, text, links=()):
    return {'id': id, 'type': type, 'state': state, 'source': source, 'fingerprint': fingerprint(text),
            'links': [dict(link) for link in links]}


def _slug(text):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')


def _declared(root, pattern, contract, kind, links_of):
    """Objects of one kind read from one file each, validated against their contract."""
    root = Path(root)
    schema = _read_json(root / CONTRACTS_DIR / contract)
    found = []
    for path in sorted(root.glob(pattern)):
        text = path.read_text()
        body = _read_json(path)
        problems = list(json_schema.validate(schema, body))
        if isinstance(body, dict) and body.get('id') != path.stem:
            problems.append(f'its id must equal the file name {path.stem}')
        if problems:
            found.append({**_obj(f'{kind}:{path.stem}', kind, body.get('state', '') if isinstance(body, dict) else '',
                                 path.relative_to(root).as_posix(), text), 'problems': problems})
            continue
        stamps = body.get('target_fingerprints') or {}
        links = [{**link, **({'fingerprint': stamps[link['target']]} if link['target'] in stamps else {})}
                 for link in links_of(body)]
        item = _obj(body['id'], kind, body.get('state', 'defined'), path.relative_to(root).as_posix(), text, links)
        item['fingerprint'] = body_fingerprint(body, text)
        item['body'] = body
        found.append(item)
    return found


JUDGED_ENV = 'TOWER_JUDGED'  # what verify-commit judges: MAIN_JUDGED for the whole suite on main, else the base's sha
MAIN_JUDGED = 'main'


def _git(root, *args):
    run = subprocess.run(['git', *args], cwd=root, capture_output=True, text=True)
    return run.stdout if run.returncode == 0 else ''


def utc_today():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).date().isoformat()
