"""Apply the deployment's account-to-project mapping after schema migration."""
import json
import os
from pathlib import Path

from app.db import database, init


def synchronize(memberships):
    if not isinstance(memberships, dict) or not memberships:
        raise ValueError("项目账号清单为空。")
    for actor, entry in memberships.items():
        if not actor or not isinstance(entry, dict) or not entry.get("site") or entry.get("role") not in ("inspector", "officer"):
            raise ValueError("项目账号或角色无效。")
    with database(True) as db:
        db.execute("LOCK TABLE memberships IN EXCLUSIVE MODE")
        db.execute("REVOKE INSERT, UPDATE ON memberships FROM inspection")
        for actor, entry in memberships.items():
            db.execute("""INSERT INTO memberships(actor, site, officer) VALUES (%s, %s, %s)
                          ON CONFLICT (actor) DO UPDATE SET site=EXCLUDED.site, officer=EXCLUDED.officer
                          WHERE (memberships.site, memberships.officer)
                                IS DISTINCT FROM (EXCLUDED.site, EXCLUDED.officer)""",
                       (actor, entry["site"], entry["role"] == "officer"))
        db.execute("DELETE FROM memberships WHERE NOT (actor = ANY(%s))", (list(memberships),))


if __name__ == "__main__":
    init()
    synchronize(json.loads(Path(os.environ["MEMBERSHIPS_FILE"]).read_text()))
