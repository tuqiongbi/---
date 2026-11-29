"""A transaction stages JPEG evidence. The archiver copies immutable objects outside that transaction."""
import base64
import hashlib
import logging
import os
import sys
import time
import uuid
from functools import lru_cache
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from .db import database, secret

LOG=logging.getLogger("evidence")
BUCKET=os.getenv("EVIDENCE_BUCKET","inspection-evidence")

@lru_cache(maxsize=1)
def client():
    return boto3.client("s3",endpoint_url=os.getenv("S3_ENDPOINT") or None,
        aws_access_key_id=secret("S3_ACCESS_KEY") if os.getenv("S3_ACCESS_KEY_FILE") else None,
        aws_secret_access_key=secret("S3_SECRET_KEY") if os.getenv("S3_SECRET_KEY_FILE") else None,
        region_name=os.getenv("AWS_REGION","us-east-1"),
        config=Config(connect_timeout=3,read_timeout=15,retries={"total_max_attempts":2},s3={"addressing_style":"path"}))

def content(photo):
    raw=base64.b64decode(photo.split(",",1)[1],validate=True)
    return hashlib.sha256(raw).hexdigest(),raw

def stage(db,digest,raw):
    db.execute("INSERT INTO evidence(digest,staged) VALUES(%s,%s) ON CONFLICT DO NOTHING",(digest,raw))

def key(digest):
    return f"evidence/{digest[:2]}/{digest}.jpg"

def read(digest):
    with database() as db:
        row=db.execute("SELECT staged FROM evidence WHERE digest=%s",(digest,)).fetchone()
    if row is None: raise RuntimeError("Missing evidence reference")
    if row["staged"] is not None: return bytes(row["staged"])
    body=client().get_object(Bucket=BUCKET,Key=key(digest))["Body"]
    try: return body.read()
    finally: body.close()

def archive_one():
    token=uuid.uuid4().hex
    with database(True) as db:
        row=db.execute("""WITH chosen AS (
          SELECT digest FROM evidence WHERE staged IS NOT NULL AND available<=now()
          ORDER BY available LIMIT 1 FOR UPDATE SKIP LOCKED)
          UPDATE evidence e SET token=%s,available=now()+interval '2 minutes'
          FROM chosen c WHERE e.digest=c.digest RETURNING e.digest,e.staged""",(token,)).fetchone()
    if not row: return False
    digest=row["digest"]
    client().put_object(Bucket=BUCKET,Key=key(digest),Body=bytes(row["staged"]),ContentType="image/jpeg")
    with database(True) as db:
        db.execute("""UPDATE evidence SET staged=NULL,token=NULL,archived_at=now()
                      WHERE digest=%s AND token=%s""",(digest,token))
    return True

def main():
    logging.basicConfig(level=logging.INFO)
    while True:
        Path("/tmp/heartbeat").touch()
        try:
            if archive_one(): continue
        except Exception:
            LOG.exception("Evidence archive temporarily unavailable")
        time.sleep(2)

def init_bucket():
    for attempt in range(45):
        try:
            try:
                client().head_bucket(Bucket=BUCKET)
            except ClientError as error:
                if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404: raise
                client().create_bucket(Bucket=BUCKET)
            return
        except (BotoCoreError,ClientError):
            if attempt==44: raise
            time.sleep(2)

if __name__=="__main__":
    if sys.argv[1:]==["init-bucket"]: init_bucket()
    else: main()
