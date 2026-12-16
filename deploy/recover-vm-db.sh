#!/usr/bin/env bash
set -euo pipefail

# Non-destructively recovers and merges ALL historical positions, orders, schedules,
# and saved static broker credentials from backups, quarantined corrupt DBs, and older
# user profiles on the VM into the active trader account without losing today's P&L.
# Usage: sudo bash deploy/recover-vm-db.sh [target_email]

TARGET_EMAIL="${1:-}"
DATA_DIR="${DATA_DIR:-/var/lib/algodesk}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/algodesk}"
APP_DIR="${APP_DIR:-/opt/algodesk}"
TARGET_DB="$DATA_DIR/gammadesk.db"

systemctl stop algodesk >/dev/null 2>&1 || true
sleep 1
mkdir -p "$DATA_DIR" "$BACKUP_DIR"

if [ -f "$TARGET_DB" ]; then
  SNAP="$BACKUP_DIR/before-recover-$(date +%F-%H%M%S).db"
  sqlite3 "$TARGET_DB" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 || true
  sqlite3 "$TARGET_DB" ".backup '$SNAP'" >/dev/null 2>&1 || cp -a "$TARGET_DB" "$SNAP" || true
  echo "Saved snapshot of current DB to $SNAP"
fi

# If no live DB exists at all, seed from the richest backup first
if [ ! -f "$TARGET_DB" ] || [ ! -s "$TARGET_DB" ]; then
  BEST_SEED="$(python3 - <<'PY'
import glob, os, sqlite3

candidates = []
for pattern in (
    "/var/backups/algodesk/**/*.db*",
    "/var/backups/algodesk/*.db*",
    "/opt/algodesk/data/gammadesk.db*",
    os.path.expanduser("~/algodesk/data/gammadesk.db*"),
):
    for p in glob.glob(pattern, recursive=True):
        if os.path.isfile(p) and not p.endswith(("-wal", "-shm", "-journal")):
            candidates.append(p)

best = None
best_sc = (-1, -1)
for p in sorted(set(candidates)):
    try:
        c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=3.0)
        pos = int(c.execute("SELECT COUNT(*) FROM positions").fetchone()[0])
        usr = int(c.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        c.close()
        sc = (pos * 100 + usr, os.path.getsize(p))
        if sc > best_sc and pos + usr > 0:
            best_sc = sc
            best = p
    except Exception:
        pass
if best:
    print(best)
PY
)"
  if [ -n "$BEST_SEED" ]; then
    sqlite3 "$BEST_SEED" ".backup '$TARGET_DB'" >/dev/null 2>&1 || cp -a "$BEST_SEED" "$TARGET_DB"
    echo "Seeded initial DB from $BEST_SEED"
  fi
fi

# Merge missing historical trades, orders, schedules, and static broker credentials
# across ALL user profiles inside TARGET_DB and across ALL backups on disk.
TARGET_DB="$TARGET_DB" TARGET_EMAIL="$TARGET_EMAIL" python3 - <<'PY'
import glob
import os
import shutil
import sqlite3
import subprocess
import tempfile

target_db = os.environ["TARGET_DB"]
target_email = os.environ.get("TARGET_EMAIL", "").strip().lower()

if not os.path.isfile(target_db):
    raise SystemExit("No target DB found at " + target_db)

dst = sqlite3.connect(target_db, timeout=15.0)
dst.row_factory = sqlite3.Row

users = dst.execute("SELECT id, email, full_name, created_at FROM users ORDER BY id ASC").fetchall()
if not users:
    raise SystemExit("No user profiles found in " + target_db)

target_uid = None
if target_email:
    for u in users:
        if str(u["email"] or "").strip().lower() == target_email:
            target_uid = int(u["id"])
            break

if target_uid is None:
    real_users = [
        u for u in users
        if str(u["email"] or "").lower() != "trader@gammadesk.in"
        and not any(tag in str(u["email"] or "").lower() for tag in ("verify", "diag_", "@example.com"))
    ]
    if real_users:
        target_uid = int(real_users[-1]["id"])
    else:
        target_uid = int(users[0]["id"])

target_row = dst.execute("SELECT email FROM users WHERE id = ?", (target_uid,)).fetchone()
print(f"Target active account: id={target_uid} ({target_row['email']})")

pos_cols = [r["name"] for r in dst.execute("PRAGMA table_info(positions)").fetchall() if r["name"] != "id"]
ord_cols = [r["name"] for r in dst.execute("PRAGMA table_info(orders)").fetchall() if r["name"] != "id"]
sch_cols = [r["name"] for r in dst.execute("PRAGMA table_info(schedules)").fetchall() if r["name"] != "id"]

existing_pos_keys = {
    (
        str(r["session_date"] or ""),
        str(r["strategy_slug"] or ""),
        str(r["mode"] or "PAPER").upper(),
        str(r["contract_symbol"] or ""),
        str(r["side"] or "BUY").upper(),
        str(r["entry_time"] or ""),
        round(float(r["entry_price"] or 0.0), 2),
    )
    for r in dst.execute("SELECT * FROM positions WHERE user_id = ?", (target_uid,)).fetchall()
}
existing_ord_keys = {
    (
        str(r["created_at"] or ""),
        str(r["strategy_slug"] or ""),
        str(r["contract_symbol"] or ""),
        str(r["side"] or "BUY").upper(),
        int(r["qty"] or 0),
        round(float(r["price"] or 0.0), 2),
    )
    for r in dst.execute("SELECT * FROM orders WHERE user_id = ?", (target_uid,)).fetchall()
}
existing_sch_keys = {
    (str(r["name"] or ""), str(r["time_hhmm"] or ""), str(r["deploy_mode"] or ""))
    for r in dst.execute("SELECT name, time_hhmm, deploy_mode FROM schedules WHERE user_id = ?", (target_uid,)).fetchall()
}

added_pos = 0
added_ord = 0
added_sch = 0

def merge_from_conn(src: sqlite3.Connection, source_label: str, skip_uid: int | None = None):
    global added_pos, added_ord, added_sch
    src.row_factory = sqlite3.Row
    s_tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

    if "positions" in s_tables:
        s_pos_cols = {r["name"] for r in src.execute("PRAGMA table_info(positions)").fetchall()}
        where = "WHERE user_id != ?" if skip_uid is not None else ""
        params = (skip_uid,) if skip_uid is not None else ()
        for p in src.execute(f"SELECT * FROM positions {where} ORDER BY session_date ASC, id ASC", params).fetchall():
            pd = dict(p)
            if str(pd.get("exit_reason") or "").upper() == "WEEKEND_VOID":
                continue
            key = (
                str(pd.get("session_date") or ""),
                str(pd.get("strategy_slug") or ""),
                str(pd.get("mode") or "PAPER").upper(),
                str(pd.get("contract_symbol") or ""),
                str(pd.get("side") or "BUY").upper(),
                str(pd.get("entry_time") or ""),
                round(float(pd.get("entry_price") or 0.0), 2),
            )
            if key in existing_pos_keys:
                continue
            existing_pos_keys.add(key)
            pd["user_id"] = target_uid
            vals = [pd.get(c, ("BUY" if c == "side" else "" if c in ("spread_group", "exit_time", "exit_reason") else 0.0 if c == "peak_ltp" else None)) for c in pos_cols]
            ph = ",".join("?" for _ in pos_cols)
            dst.execute(f"INSERT INTO positions ({','.join(pos_cols)}) VALUES ({ph})", vals)
            added_pos += 1

    if "orders" in s_tables:
        where = "WHERE user_id != ?" if skip_uid is not None else ""
        params = (skip_uid,) if skip_uid is not None else ()
        for o in src.execute(f"SELECT * FROM orders {where} ORDER BY id ASC", params).fetchall():
            od = dict(o)
            key = (
                str(od.get("created_at") or ""),
                str(od.get("strategy_slug") or ""),
                str(od.get("contract_symbol") or ""),
                str(od.get("side") or "BUY").upper(),
                int(od.get("qty") or 0),
                round(float(od.get("price") or 0.0), 2),
            )
            if key in existing_ord_keys:
                continue
            existing_ord_keys.add(key)
            od["user_id"] = target_uid
            vals = [od.get(c) for c in ord_cols]
            ph = ",".join("?" for _ in ord_cols)
            dst.execute(f"INSERT INTO orders ({','.join(ord_cols)}) VALUES ({ph})", vals)
            added_ord += 1

    if "schedules" in s_tables:
        where = "WHERE user_id != ?" if skip_uid is not None else ""
        params = (skip_uid,) if skip_uid is not None else ()
        for sc in src.execute(f"SELECT * FROM schedules {where} ORDER BY id ASC", params).fetchall():
            sd = dict(sc)
            key = (str(sd.get("name") or ""), str(sd.get("time_hhmm") or ""), str(sd.get("deploy_mode") or ""))
            if key in existing_sch_keys:
                continue
            existing_sch_keys.add(key)
            sd["user_id"] = target_uid
            vals = [sd.get(c) for c in sch_cols]
            ph = ",".join("?" for _ in sch_cols)
            dst.execute(f"INSERT INTO schedules ({','.join(sch_cols)}) VALUES ({ph})", vals)
            added_sch += 1

    if "broker_connections" in s_tables:
        where = "WHERE user_id != ?" if skip_uid is not None else ""
        params = (skip_uid,) if skip_uid is not None else ()
        for b in src.execute(f"SELECT * FROM broker_connections {where}", params).fetchall():
            bd = dict(b)
            code = str(bd.get("broker_code") or "")
            if not code:
                continue
            dst.execute(
                """
                UPDATE broker_connections
                SET client_id = CASE WHEN client_id = '' THEN ? ELSE client_id END,
                    api_key = CASE WHEN api_key = '' THEN ? ELSE api_key END,
                    api_secret = CASE WHEN api_secret = '' THEN ? ELSE api_secret END,
                    password_pin = CASE WHEN password_pin = '' THEN ? ELSE password_pin END
                WHERE user_id = ? AND broker_code = ?
                """,
                (
                    str(bd.get("client_id") or ""),
                    str(bd.get("api_key") or ""),
                    str(bd.get("api_secret") or ""),
                    str(bd.get("password_pin") or ""),
                    target_uid,
                    code,
                ),
            )

# 1. Consolidate any older profiles inside the active DB into target_uid
merge_from_conn(dst, "in_db_other_users", skip_uid=target_uid)

# 2. Scan all backups & quarantined DBs on disk
candidate_files = []
for pattern in (
    "/var/lib/algodesk/gammadesk.db*",
    "/var/backups/algodesk/**/*.db*",
    "/var/backups/algodesk/*.db*",
    "/opt/algodesk/data/gammadesk.db*",
    os.path.expanduser("~/algodesk/data/gammadesk.db*"),
    os.path.expanduser("~/gammadesk.db*"),
):
    for p in glob.glob(pattern, recursive=True):
        if os.path.isfile(p) and not p.endswith(("-wal", "-shm", "-journal")):
            if os.path.realpath(p) != os.path.realpath(target_db):
                candidate_files.append(p)

for path in sorted(set(candidate_files)):
    tmp_path = None
    try:
        try:
            src = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3.0)
            src.execute("SELECT COUNT(*) FROM positions").fetchone()
        except Exception:
            fd, tmp_path = tempfile.mkstemp(suffix=".db")
            os.close(fd)
            res = subprocess.run(
                f"sqlite3 '{path}' '.recover' | sqlite3 '{tmp_path}'",
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if res.returncode != 0 or os.path.getsize(tmp_path) == 0:
                continue
            src = sqlite3.connect(f"file:{tmp_path}?mode=ro", uri=True, timeout=3.0)
        merge_from_conn(src, path)
        src.close()
    except Exception:
        pass
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)

# Recompute target user's paper_capital from all restored closed PAPER trades
paper_realized = float(
    dst.execute(
        "SELECT COALESCE(SUM(realized_pnl), 0.0) FROM positions WHERE user_id = ? AND mode = 'PAPER' AND status = 'CLOSED'",
        (target_uid,),
    ).fetchone()[0]
    or 0.0
)
dst.execute(
    "UPDATE users SET paper_capital = ? WHERE id = ?",
    (round(1000000.0 + paper_realized, 2), target_uid),
)
dst.commit()
dst.close()
print(f"Merged: +{added_pos} positions, +{added_ord} orders, +{added_sch} schedules into {target_row['email']}.")
PY

# Ensure schema migrations & default strategies exist cleanly
if [ -f "$APP_DIR/backend/db.py" ]; then
  DB_PATH="$TARGET_DB" python3 - <<'PY'
import sys
sys.path.insert(0, "/opt/algodesk/backend")
import db
db.init_db()
print("Schema and strategy migrations verified.")
PY
fi

chown -R algodesk:algodesk "$DATA_DIR" "$BACKUP_DIR"
systemctl start algodesk
echo "algodesk restarted with merged historical database."
