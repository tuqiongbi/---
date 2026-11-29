import argparse
import json
from .db import database, init

def stats():
    with database() as db:
        states={r["state"]:r["n"] for r in db.execute("SELECT state,count(*) n FROM jobs GROUP BY state")}
        queue=db.execute("""SELECT coalesce(extract(epoch from now())::bigint-min(created),0) oldest_seconds
                            FROM jobs WHERE state='queued'""").fetchone()
        pending=db.execute("""SELECT count(*) photos,coalesce(sum(octet_length(staged)),0)::bigint bytes
                              FROM evidence WHERE staged IS NOT NULL""").fetchone()
    return dict(jobs=states,queue=queue,archive_backlog=pending)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["migrate","stats"])
    args=parser.parse_args()
    if args.action=="migrate":
        init()
    else: print(json.dumps(stats()))
