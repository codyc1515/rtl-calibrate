import json
import math
from pathlib import Path
import sqlite3
import time


def clean(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: clean(v) for k,v in value.items()}
    if isinstance(value, (list,tuple)):
        return [clean(v) for v in value]
    return value

class Storage:
    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path / 'history.sqlite3', check_same_thread=False, timeout=30)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, serial TEXT, timestamp REAL, status TEXT, json TEXT);
        CREATE TABLE IF NOT EXISTS measurements(id INTEGER PRIMARY KEY, run_id TEXT, serial TEXT, timestamp REAL, json TEXT);
        CREATE INDEX IF NOT EXISTS measurement_run ON measurements(run_id);
        CREATE INDEX IF NOT EXISTS run_serial_time ON runs(serial,timestamp);
        ''')

    def measurement(self, run_id, serial, row):
        self.db.execute('INSERT INTO measurements(run_id,serial,timestamp,json) VALUES(?,?,?,?)',
                        (run_id,serial,row['timestamp'],json.dumps(clean(row),allow_nan=False)))
        self.db.commit()

    def save(self, report):
        report = clean(report)
        encoded = json.dumps(report, allow_nan=False, sort_keys=True)
        self.db.execute('INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?)',
                        (report['id'],report['device']['serial'],report['timestamp'],report['status'],encoded))
        self.db.commit()
        target = self.path / f"{report['id']}.json"
        tmp = target.with_suffix('.tmp')
        tmp.write_text(encoded+'\n')
        tmp.replace(target)
        return report

    def previous(self, serial):
        row = self.db.execute("SELECT json FROM runs WHERE serial=? AND status='verified' ORDER BY timestamp DESC LIMIT 1",(serial,)).fetchone()
        return json.loads(row[0]) if row else None
