# Backups off the server and the restore drill

The daily dump (`deploy/backup-db.sh`, 16:00 IST) sits on the server's own disk. This adds a
copy in S3 in Mumbai and a restore drill that proves a dump can be used (ADR-0025).

## How it works

```
16:00 IST  algot-backup-db.service   pg_dump -> /srv/algot/backups/algot-<UTC>.dump (+ .sha256, + .roles.sql)
   on success -> algot-backup-offsite.service   deploy/backup-offsite.sh -> s3://<bucket>/db/
   on failure of either -> algot-notify@... -> Telegram CRITICAL
16:30 IST  watchdog: WARNING if no dump from today
```

- **No AWS keys on the server.** The EC2 instance gets an IAM role (`algot-backup-writer`)
  that may put, read and list objects under `db/` in one bucket, and nothing else. The bucket
  policy also denies that role every delete and every change to versioning, lifecycle or the
  policy, so a compromised server cannot erase the copies.
- **Versioning on** and a **lifecycle rule**: dumps expire after 30 days, overwritten versions
  after 7 more, unfinished uploads after 2 days. Nothing else deletes.
- The upload checks the local SHA-256 first, sends the dump, its `.sha256` and the roles file
  with an S3 SHA-256 checksum, then compares the object size with the local size. A marker in
  `backups/.offsite/` stops the same dump being sent twice. The AWS CLI runs as a pinned
  container image (`amazon/aws-cli:2.43.7@sha256:7c55...`), so nothing is installed on the host.
- The roles file (`pg_dumpall --roles-only --no-role-passwords`) is new: `pg_dump` leaves out
  roles, and a restore on a fresh server needs `algot_engine`, `algot_dashboard` and the others
  before the grants.

**Cost** (S3 Standard in ap-south-1, about USD 0.025 per GB-month on the AWS pricing page, check
it there): a dump is about 0.9 GB, 30 kept is about 27 GB, so about USD 0.7 a month (roughly
Rs 60) plus a few cents of requests. Upload inside the region is free. Download for a restore
test from the same region is free; to a PC it costs about USD 0.11 per GB. Record it in
`running_costs` with the VPS bill (gate A10).

Cheaper storage classes are not worth it here: Standard-IA and Glacier charge a 30 to 90-day
minimum per object and a retrieval fee, which a 30-day rotation of 1 GB files does not save.

## One-time setup (Raj, AWS console or CloudShell in ap-south-1; about 15 minutes)

CloudShell (the `>_` icon in the AWS console, region Asia Pacific (Mumbai)) has the AWS CLI and
Raj's console login, so no keys are created anywhere. Run from a checkout of this repository
there (`git clone https://github.com/apurvaRaj/k-trade && cd k-trade`), or paste the JSON files
from `deploy/aws/`.

```bash
export AWS_REGION=ap-south-1
BUCKET=algot-backups-$(openssl rand -hex 4)          # globally unique; note it down
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
INSTANCE_ID=i-...                                      # the AlgoT instance (EC2 console)

# 1. Bucket: private (block public access is on by default), versioned, lifecycle, TLS only
aws s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration LocationConstraint=ap-south-1
aws s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
aws s3api put-bucket-lifecycle-configuration --bucket "$BUCKET" --lifecycle-configuration file://deploy/aws/backup-lifecycle.json

# 2. Role for the instance, allowed only db/ in this bucket
aws iam create-role --role-name algot-backup-writer --assume-role-policy-document \
  '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
sed "s/BUCKET/$BUCKET/g" deploy/aws/backup-instance-policy.json >/tmp/p.json
aws iam put-role-policy --role-name algot-backup-writer --policy-name algot-backup-db --policy-document file:///tmp/p.json
aws iam create-instance-profile --instance-profile-name algot-backup-writer
aws iam add-role-to-instance-profile --instance-profile-name algot-backup-writer --role-name algot-backup-writer

# 3. Bucket policy: TLS only, and the server role can never delete or change retention
sed -e "s/BUCKET/$BUCKET/g" -e "s/ACCOUNT_ID/$ACCOUNT_ID/g" deploy/aws/backup-bucket-policy.json >/tmp/b.json
aws s3api put-bucket-policy --bucket "$BUCKET" --policy file:///tmp/b.json

# 4. Attach the role to the instance (works while it runs; no restart).
#    If the instance already has a role, add the policy of step 2 to that role instead.
aws ec2 describe-iam-instance-profile-associations --filters Name=instance-id,Values="$INSTANCE_ID"
aws ec2 associate-iam-instance-profile --instance-id "$INSTANCE_ID" --iam-instance-profile Name=algot-backup-writer

# 5. Containers reach the instance metadata service only with a hop limit of 2 (IMDSv2)
aws ec2 modify-instance-metadata-options --instance-id "$INSTANCE_ID" --http-tokens required --http-put-response-hop-limit 2
echo "bucket: $BUCKET"
```

Step 5 also turns on IMDSv2-only, which is the safe setting. The AWS CLI container runs with
host networking, so a hop limit of 1 often works too; 2 avoids surprises.

## On the server (after the close, with this version deployed)

```bash
echo "ALGOT_BACKUP_S3_URI=s3://<bucket>/db" | sudo tee /srv/algot/backup-offsite.env >/dev/null
sudo chmod 600 /srv/algot/backup-offsite.env
sudo deploy/systemd/install.sh                      # adds algot-backup-offsite.service
sudo ALGOT_HOST_DIR=/srv/algot deploy/backup-offsite.sh   # copies the newest dump now
```

Expected: `backup-offsite ok: s3://<bucket>/db/algot-...dump (9xxxxxxxx bytes)`. From then on
it runs after each 16:00 dump. Exit 3 means `backup-offsite.env` is missing; an AWS error
(AccessDenied, unable to locate credentials) means the role or the hop limit of setup step 4
or 5 is not in place.

Check on the server that the server's role cannot delete (it must fail with AccessDenied):

```bash
sudo docker run --rm --network host -e AWS_REGION=ap-south-1 amazon/aws-cli:2.43.7 \
  s3 rm s3://<bucket>/db/does-not-matter
```

## Restore drill (NFR-08)

Run once now, then monthly, after the close (the script refuses 09:00 to 15:45 IST on weekdays):

```bash
sudo ALGOT_HOST_DIR=/srv/algot deploy/restore-test.sh --from-s3   # newest copy in S3 (the real test)
sudo ALGOT_HOST_DIR=/srv/algot deploy/restore-test.sh             # newest local dump
```

It starts a throwaway PostgreSQL container with the live image, no network and one CPU,
applies the roles file, runs `pg_restore --exit-on-error`, compares the schema revision and the
row counts of `instruments`, `candles_1m`, `trading_calendar`, `orders`, `executions`,
`events` and `commands` with the live database, records the time taken, removes the container,
its volume and the download, writes a line to `/srv/algot/backups/restore-test.log` and sends
the result to Telegram. It needs 20 GB free (the 14 GB database plus margin; 36 GB were free on
13 Dec) and takes an estimated 20 to 40 minutes on this 2-vCPU server: start it by 16:15 so it
ends before the 17:00 stop, or run it on a weekend after starting the instance by hand.

Expected result: `restore-test ok: algot-<time>.dump restored in N s; revision 0005 (live 0005),
instruments ..., candles_1m 649xxxxx, ...`. The restored candle count is at most the live one
(the live database has grown since the dump).

## Full recovery on a new server (if the instance or its disk is lost)

1. Launch Ubuntu 24.04 in ap-south-1, install Docker, clone the repo, recreate `/srv/algot`
   folders as in docs/deploy.md and docs/marketdata.md, attach `algot-backup-writer`.
2. `docker compose -f deploy/docker-compose.yml up -d postgres`.
3. Download the newest dump, `.sha256` and `.roles.sql` from S3, check the checksum.
4. `docker compose ... exec -T postgres psql -U algot -d postgres < algot-<time>.roles.sql`
   (the "role algot already exists" error is expected), then
   `docker compose ... exec -T postgres pg_restore -U algot -d algot --exit-on-error < algot-<time>.dump`.
5. Recreate the Kite, Telegram and backup env files, build, start the engine, run
   `deploy/systemd/install.sh`. Data written after the last dump (at most one trading day) is
   lost until WAL archiving (NFR-08, M5) exists; the broker's own records are the reference
   for that day.
