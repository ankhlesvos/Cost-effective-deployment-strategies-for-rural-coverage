"""Single writer. Each M is committed with deterministic row and file checksums."""
import json
from .inputs import key, digest
from .model import METRICS
from .stats import scan

SCHEMA = {
    "sites": (
        "site_slot INTEGER,x_km REAL,y_km REAL,height_m REAL,site_id TEXT",
        "site_slot",
    ),
    "sectors": (
        "sector_id INTEGER,site_slot INTEGER,local_id INTEGER,azimuth_deg REAL,p_max_w REAL,gain_peak_dbi REAL,bandwidth_hz INTEGER",
        "sector_id",
    ),
    "snapshots": (
        """snapshot_id INTEGER,active_count INTEGER,satisfied_count INTEGER,
        area_coverage REAL,population_coverage REAL,user_satisfaction REAL,
        coverage_fail INTEGER,interference_fail INTEGER,resource_fail INTEGER,
        Q_unlimited REAL,total_rate_bps REAL,mean_interference_mw REAL""",
        "snapshot_id",
    ),
    "loads": (
        "snapshot_id INTEGER,sector_id INTEGER,candidate_count INTEGER,is_active INTEGER,load_fraction REAL CHECK(load_fraction BETWEEN 0 AND 1)",
        "snapshot_id,sector_id",
    ),
    "rates": (
        "snapshot_id INTEGER,resident_id INTEGER,rate_bps REAL",
        "snapshot_id,resident_id",
    ),
    "summary": (
        """metric TEXT,raw_mean REAL,n INTEGER,ci_half REAL,display TEXT,passed INTEGER,sat_precision_met INTEGER,
        coverage_fail_fraction REAL,interference_fail_fraction REAL,resource_fail_fraction REAL,mean_load REAL""",
        "metric",
    ),
}
FILES = ("prob.npy", "binary.npy", "prob.png", "binary.png", "diagnostics.json")


def setup(db):
    for name, (columns, pk) in SCHEMA.items():
        db.execute(
            f"""CREATE TABLE IF NOT EXISTS {name} (
            run_id TEXT,config_id TEXT,m INTEGER,{columns},
            PRIMARY KEY(run_id,config_id,m,{pk})) WITHOUT ROWID"""
        )
    db.executescript(
        """
    CREATE TABLE IF NOT EXISTS checkpoints(config_id TEXT,m INTEGER, checksum TEXT, PRIMARY KEY(config_id,m));
    CREATE TABLE IF NOT EXISTS scan_summary(run_id TEXT,config_id TEXT,metric TEXT,
        m95 INTEGER,peak REAL,peak_m INTEGER,reachable INTEGER,nearby_ci TEXT,
        PRIMARY KEY(run_id,config_id,metric));
    """
    )


def checksum(db, folder, m, ids):
    files = {f: digest(folder / f) for f in FILES}
    rows = {
        name: key(
            db.execute(
                f"SELECT * FROM {name} WHERE run_id=? AND config_id=? AND m=? ORDER BY {pk}",
                (*ids, m),
            ).fetchall()
        )
        for name, (_, pk) in SCHEMA.items()
    }
    return key([files, rows])


def valid(db, folder, m, ids):
    row = db.execute(
        "SELECT checksum FROM checkpoints WHERE m=? AND config_id=?", (m, ids[1])
    ).fetchone()
    return bool(
        row
        and all((folder / f).is_file() for f in FILES)
        and checksum(db, folder, m, ids) == row[0]
    )


def store(db, folder, ids, m, tables, r):
    expected = dict(
        sites=m,
        sectors=m,
        loads=m * r,
        snapshots=r,
        summary=4,
        rates=sum(row[1] for row in tables["snapshots"]),
    )
    with db:
        for name in SCHEMA:
            rows = tables[name]
            if len(rows) != expected[name]:
                raise ValueError(f"wrong row count: {name}")
            db.execute(
                f"DELETE FROM {name} WHERE run_id=? AND config_id=? AND m=?", (*ids, m)
            )
            if rows:
                marks = ",".join(["?"] * (3 + len(rows[0])))
                db.executemany(
                    f"INSERT INTO {name} VALUES ({marks})",
                    [(*ids, m, *row) for row in rows],
                )
        db.execute(
            "INSERT OR REPLACE INTO checkpoints VALUES (?,?,?)",
            (ids[1], m, checksum(db, folder, m, ids)),
        )


def scan_rows(db, ids, formal):
    if not formal:
        return
    for metric in METRICS:
        rows = db.execute(
            "SELECT m,raw_mean,ci_half FROM summary WHERE run_id=? AND config_id=? AND metric=? ORDER BY m",
            (*ids, metric),
        ).fetchall()
        if [x[0] for x in rows] != list(range(1, 101)):
            raise ValueError("incomplete scan")
        a = scan([x[0] for x in rows], [x[1] for x in rows])
        hit = a["m95"]
        nearby = [
            [m, x - h, x + h] if h is not None else [m, None, None]
            for m, x, h in rows
            if hit and abs(m - hit) <= 1
        ]
        if nearby:
            center = next(row for row in nearby if row[0] == hit)
            for row in nearby:
                row.append(
                    None
                    if center[1] is None or row[1] is None
                    else max(row[1], center[1]) <= min(row[2], center[2])
                )
        yield (
            *ids,
            metric,
            hit,
            a["peak"],
            a["peak_m"],
            int(hit is not None),
            json.dumps(nearby),
        )


def finish(db, ids, formal):
    with db:
        db.execute("DELETE FROM scan_summary WHERE run_id=? AND config_id=?", ids)
        db.executemany(
            "INSERT INTO scan_summary VALUES (?,?,?,?,?,?,?,?)",
            scan_rows(db, ids, formal),
        )


def verify_summary(db, ids, formal):
    rows = db.execute(
        "SELECT * FROM scan_summary WHERE run_id=? AND config_id=? ORDER BY metric", ids
    ).fetchall()
    if rows != sorted(scan_rows(db, ids, formal)):
        raise ValueError("Invalid scan_summary; use --resume")


def verify_scope(db, ids, ms):
    """A run directory owns one database. Refuse mixed or unexpected rows."""
    marks = ",".join("?" for _ in ms)
    for table in (*SCHEMA, "checkpoints", "scan_summary"):
        terms = ["config_id IS NOT ?"]
        params = [ids[1]]
        if table != "checkpoints":
            terms.append("run_id IS NOT ?")
            params.append(ids[0])
        if table != "scan_summary":
            terms.append(f"m IS NULL OR m NOT IN ({marks})")
            params.extend(ms)
        if db.execute(
            f"SELECT 1 FROM {table} WHERE " + " OR ".join(terms) + " LIMIT 1", params
        ).fetchone():
            raise ValueError(f"Unexpected run, config or deployment in {table}")
