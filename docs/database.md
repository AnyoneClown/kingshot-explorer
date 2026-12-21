# The database: copies and getting data back

The bot, the worker and the site share one database, `kingshot-db`, in CockroachDB Cloud
(a Basic cluster; `COCKROACHDB_URL`). Its schema is in `alembic/versions/`, its models in
`db/models.py`.

**The cluster is shared.** The databases of other projects live in it next to
`kingshot-db`. A managed backup is restored for a whole cluster only, so restoring one in
place takes those projects back too, and the cluster is down meanwhile. Restore into another
cluster and copy over what is missing instead.

## What copies there are

| Copy | How far back | What it can bring back |
|---|---|---|
| History in the database itself (`AS OF SYSTEM TIME`) | 75 minutes for certain (`gc.ttlseconds` = 4500); often longer, until old versions are cleaned up | Any table as it was at a moment |
| [Managed backups](https://docs.cockroachlabs.com/docs/cockroachcloud/managed-backups-basic) by CockroachDB Cloud | One every 24 hours, kept 30 days; neither can be changed on Basic | The whole cluster, into this one or another empty Basic cluster of the organization |
| A copy made by hand before a risky change (`BACKUP … INTO 'userfile:///…'`) | Until it is deleted; it lies in the same cluster and takes its storage | The database or single tables |

Not in the database: the pictures of the site (the `pictures` volume; the bot fetches
them again) and the job queue in Redis (requests in progress).

## Rows deleted or changed by mistake, noticed soon

Within the 75 minutes this is the fastest way, and it touches nothing else. First take the
old rows out, then look at them, then put them back:

```sql
CREATE TABLE redemptions_before AS
  SELECT * FROM gift_code_redemptions AS OF SYSTEM TIME '2026-12-21 21:29:50+00';

INSERT INTO gift_code_redemptions
  SELECT * FROM redemptions_before ON CONFLICT DO NOTHING;

DROP TABLE redemptions_before;
```

Do the first statement at once, even before finding out what happened: it stops the clock.
`ON CONFLICT DO NOTHING` puts back missing rows and leaves changed ones as they are; for
changed rows write an `UPDATE … FROM redemptions_before`.

## Something older, or the whole database

1. Stop what writes: `docker compose stop translator-bot-local worker web`.
2. Create a new Basic cluster in the same organization of CockroachDB Cloud (a restore needs
   an empty one).
3. In the Cloud Console open **the original cluster → Backup and Restore**, choose the
   backup, **Restore**, and pick the new cluster under "Restore to cluster". This needs the
   Cluster Admin or Cluster Operator role on both.
4. Check the new cluster (the queries below) and choose:
   - **some rows or tables are missing**: copy them from the new cluster into the old one;
   - **`kingshot-db` is lost as a whole**: create the bot's SQL user in the new cluster, put
     its address into `COCKROACHDB_URL` in `.env.local` and `.env.web`, and start again. The
     documentation does not say whether SQL users come with the backup.
5. `docker compose up -d`. `migrate` brings an older copy to the current schema first.
6. Delete the cluster that is no longer needed.

After a restore the bot fills Discord's names, members and roles again on its first pass,
and asks for the game data again by itself. Codes redeemed after the copy was made are
tried once more; the game answers that the account already has them, and nothing is lost.

## A copy before a risky change

Migrations only add things as a rule. Before one that drops or rewrites data:

```sql
BACKUP DATABASE "kingshot-db" INTO 'userfile:///before-change' AS OF SYSTEM TIME '-10s';
SHOW BACKUPS IN 'userfile:///before-change';
```

To use it, restore it under another name next to the live one, compare, and copy what is
needed:

```sql
RESTORE DATABASE "kingshot-db" FROM LATEST IN 'userfile:///before-change'
  WITH new_db_name = 'kingshot-restored';

INSERT INTO "kingshot-db".public.gift_code_redemptions
  SELECT * FROM "kingshot-restored".public.gift_code_redemptions ON CONFLICT DO NOTHING;
```

Drop `kingshot-restored` afterwards and delete the copy: both count towards the cluster's
storage. In a pattern `*` does not cross a `/`, so a copy takes a pattern for each
depth of its folders; `cockroach userfile list` shows whether anything is left:

```bash
for depth in '*/*/*/*/*' '*/*/*/*' '*/*/*'; do
  cockroach userfile delete "before-change/$depth" --url "$ADMIN_URL"
done
```

`BACKUP` and `RESTORE` need rights the bot's SQL user may not have; use the
cluster's admin user.

## Checking a copy

```sql
SELECT (SELECT count(*) FROM registered_players) AS players,
       (SELECT count(*) FROM gift_code_redemptions) AS redemptions,
       (SELECT count(*) FROM scheduled_reminders) AS reminders,
       (SELECT version_num FROM alembic_version) AS schema;
```

## Verification

- 2026-12-21, on a local CockroachDB 26.4 with 1,400 players and 60,000 redemptions: all
  redemptions deleted; brought back whole from the database's history, and again from a
  `userfile` copy restored under another name. The restored database has the same rows,
  constraints and indexes.
- 2026-12-21, read from production: `gc.ttlseconds` is 4500, and four projects' databases
  are in the cluster.
- **Not tried:** a restore of a managed backup in the Cloud Console. The steps are from
  CockroachDB's documentation.
