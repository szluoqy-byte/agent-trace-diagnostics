"""The same stable Agent identity drives inspection criteria and quality comparisons."""

from hashlib import sha256


def agent_key(identity):
    key = (identity or {}).get('key')
    return sha256(key.encode()).hexdigest() if key else 'unknown'


def standard_for(db, key):
    row = db.execute('SELECT standard,revision FROM quality_standards WHERE agent=?', (key,)).fetchone()
    return dict(row) if row else {'standard': '', 'revision': 0}
