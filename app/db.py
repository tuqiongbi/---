import os
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

def secret(name):
    filename=os.getenv(name+"_FILE")
    return Path(filename).read_text().strip() if filename else os.environ[name]

@lru_cache(maxsize=1)
def pool():
    return ConnectionPool("",min_size=0,max_size=int(os.getenv("DB_POOL_MAX","3")),timeout=5,
        kwargs=dict(host=os.getenv("PGHOST","db"),port=os.getenv("PGPORT","5432"),
                    dbname=os.getenv("PGDATABASE","inspection"),user=os.getenv("PGUSER","inspection"),
                    password=secret("PGPASSWORD"),connect_timeout=4,row_factory=dict_row,
                    application_name=os.getenv("SERVICE_NAME","inspection"),
                    options="-c statement_timeout=15000 -c idle_in_transaction_session_timeout=20000 "+os.getenv("PGOPTIONS","")))

@contextmanager
def database(write=False):
    with pool().connection() as conn, conn.transaction():
        yield conn

def init():
    schema=(Path(__file__).with_name("schema.sql")).read_text()
    with database(True) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(719331)")
        conn.execute(schema)
