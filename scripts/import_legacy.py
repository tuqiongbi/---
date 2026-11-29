"""Offline one-time import of a stopped v2 SQLite database into an empty PostgreSQL database."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import evidence, store

def import_file(path,site):
    source=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)
    source.row_factory=sqlite3.Row
    try:
        if source.execute("PRAGMA user_version").fetchone()[0]!=2:
            raise ValueError("请提供完整的 v2 SQLite 备份。")
        with store.database(True) as db:
            db.execute("LOCK TABLE jobs IN ACCESS EXCLUSIVE MODE")
            if db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone(): raise ValueError("目标工单库必须为空。")
            for r in source.execute("SELECT * FROM jobs ORDER BY seq"):
                digest,raw=evidence.content(r["photo"])
                evidence.stage(db,digest,raw)
                state="queued" if r["state"]=="running" else r["state"]
                db.execute("""INSERT INTO jobs(id,site,actor,idem,digest,created,state,attempts,report)
                            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",(r["id"],site,r["actor"],r["idem"],digest,r["created"],state,r["attempts"],r["report"]))
            for r in source.execute("SELECT * FROM rectifications"):
                digest,raw=evidence.content(r["photo"])
                evidence.stage(db,digest,raw)
                db.execute("INSERT INTO rectifications VALUES(%s,%s,%s)",(r["job"],r["revision"],digest))
            for r in source.execute("SELECT * FROM audit ORDER BY rowid"):
                db.execute("INSERT INTO audit(job,event,actor,at,details) VALUES(%s,%s,%s,%s,%s::jsonb)",tuple(r))
    finally: source.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("file",type=Path)
    parser.add_argument("--site",required=True)
    args=parser.parse_args()
    import_file(args.file,args.site)
