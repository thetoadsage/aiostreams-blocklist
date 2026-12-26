# Server updater

The updater runs on the owner's server as the `devon` user's systemd service. GitHub hosts the feed; GitHub Actions does not run updates.

Publishing, manual imports and tests require GNU `gzip` with `--rsyncable` on PATH. On macOS, put the Homebrew gzip formula's `bin` directory ahead of `/usr/bin`. The publisher uses `gzip --rsyncable -n` so Git can reuse unchanged compressed regions. A compression failure stops publication before the feed is replaced.

## Installed layout

- `/opt/docker/apps/aiostreams-blocklist/run-update.sh` — installed copy of `scripts/server-update.sh`.
- `health.py` — installed copy of `scripts/health.py`; records results and checks freshness.
- `repository.git/` — dedicated bare clone of this repository.
- `runs/` — temporary worktrees, removed after each run.
- `update.lock` — prevents overlapping runs.
- `last-run.json` — latest attempt, failure stage/count, and last successful time/commit.
- `~/.config/systemd/user/aiostreams-blocklist.{service,timer}` — copies of the units in this directory.
- `~/.config/systemd/user/aiostreams-blocklist-health.{service,timer}` — independent health check every 15 minutes.
- `~/.ssh/aiostreams_blocklist_deploy` — private, repository-specific GitHub deploy key. Keep this outside the repository and back it up securely.

Each run fetches current `main`, runs the unit tests and aggregation in a fresh worktree, and pushes changed output without force. Unchanged output creates no commit. A concurrent upstream change rejects the push instead of overwriting it; a later retry starts fresh. Code, sources and baseline are fetched on every run; changes to the installed runner or units require reinstalling those files.

The runner publishes the README counter and both growth charts in the same commit as the feed. `scripts/growth.py` uses the full first-parent Git history of `manifest.json` and `sources.json` and includes the pending feed count. Keep the server clone's history intact.

The runner keeps validated source snapshots in its private `source-cache/` directory. A failed fetch can reuse a snapshot for up to 48 hours after the last successful fetch. When there is no fresh snapshot, the runner logs the skipped source and continues with the usable sources and the checksum-verified previous feed. If every source is unavailable and none has a fresh snapshot, the runner keeps the existing feed and retries. Removing a URL from `sources.json` removes its snapshot on the next run.

`source-cache/source-report.json` records the latest attempt's fetch times, effective key counts, cache usage, and key additions and removals relative to each source's previous validated snapshot. Exclusive additions exclude previously published keys and keys present in the baseline, manual snapshot, or other active sources. A source that loses 20% or more of its previous keys triggers a journal warning. Both scheduled updates and manual imports preserve every key and provider scope in the checksum-verified previous feed, even when a source shrinks or is removed.

The timer runs at **00:23, 06:23, 12:23 and 18:23 UTC**, with one-second timer accuracy and no added random delay. `Persistent=true` catches up once after downtime. Failures are logged and retried after 15 minutes. The user's existing `Linger=yes` setting keeps the service manager running without an interactive login and starts it at boot. This is a user service, not a Docker container.

The separate health timer reports a failed attempt, unreadable state, or no successful check within **8 hours** as a failed `aiostreams-blocklist-health.service` and a journal message. A successful update with unchanged data counts as healthy. Alerts stay in server logs; nothing is sent externally. This detects a stopped updater timer while the server is running; it cannot report a powered-off or disconnected host.

## Check or run it

As the service user on the server:

```sh
systemctl --user list-timers aiostreams-blocklist.timer
systemctl --user status aiostreams-blocklist.service
journalctl --user -u aiostreams-blocklist.service -n 60 --no-pager
cat /opt/docker/apps/aiostreams-blocklist/last-run.json
systemctl --user status aiostreams-blocklist-health.service
journalctl --user -u aiostreams-blocklist-health.service -n 20 --no-pager
systemctl --user start aiostreams-blocklist-health.service
systemctl --user start aiostreams-blocklist.service
```

A completed oneshot service normally shows `inactive (dead)` with `Result=success`. The timer should remain `active (waiting)`.

To pause updates:

```sh
systemctl --user stop aiostreams-blocklist.timer aiostreams-blocklist.service aiostreams-blocklist-health.timer
```

To resume:

```sh
systemctl --user enable --now aiostreams-blocklist.timer aiostreams-blocklist-health.timer
```

The existing subscription URL is unchanged. No inbound server access or GitHub personal access token is required. The deploy key has write access only to this repository.

## Manual imports and deployment changes

`python3 scripts/update.py /path/to/export.ndjson` validates a native export and merges it with the checksum-verified original baseline and previous feed. Missing or corrupt inputs abort the import. The next scheduled run preserves the imported keys once they are published.

When updating installed files, wait for the update service to finish, back up the current runner/health script/units, install `health.py` before the runner, copy all four unit templates, run `systemd-analyze --user verify` on the units, and run `systemctl --user daemon-reload`. Enable both timers, run the updater once, and check both services and `last-run.json`. Code and source-list changes alone need no reinstall; each updater run fetches current `main`.

## Google Drive backup

The optional backup timer runs daily at **07:00 UTC**. It reads the last successful commit recorded by the updater and saves the compressed feed, manifest, source configuration, original baseline and manual snapshot in one archive. An existing archive for the same commit is reused and verified. After verification, the job keeps the five newest blocklist archives by Drive modification time and moves older ones to Drive Trash. Backup failures are recorded in the backup service journal, independently of publishing.

As the service user, configure a Google Drive remote in `rclone config`. Set the destination in `~/.config/aiostreams-blocklist-backup.env`. For example, with a remote named `gdrive`:

```sh
AIOSTREAMS_BACKUP_DESTINATION="gdrive:AIOStreams Blocklist Backups"
```

From the repository root, install and verify the backup before enabling its timer:

```sh
install -m 600 scripts/backup.py /opt/docker/apps/aiostreams-blocklist/backup.py
install -m 644 deploy/aiostreams-blocklist-backup.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user start aiostreams-blocklist-backup.service
journalctl --user -u aiostreams-blocklist-backup.service -n 20 --no-pager
systemctl --user enable --now aiostreams-blocklist-backup.timer
```

To restore, extract the archive into a scratch directory. Use its `blocklist-all.ndjson.gz` for a manual AIOStreams import. The manifest provides its checksum, and `commit.txt` identifies the corresponding repository revision.

Run `python3 scripts/backup.py restore ARCHIVE.tar.gz NEW_DIRECTORY` to reconstruct and verify both feed formats. The daily job downloads the verified archive and exercises this restore before retention runs.

## Source monitoring

Use `python3 scripts/source.py preview HTTPS_URL` against a current checkout before adding a contributor. Invalid data aborts the preview. The private source report includes observed peak keys, last content change, overlap, exclusives and keys absent from the published feed and permanent inputs. Overlap and exclusives require all sources to be available. HTTP 304 responses refresh the validated cache age. A jump of at least 10,000 keys to at least five times the previous size requires review. After independently verifying a legitimate expansion, move that source's snapshot aside under the update lock and rerun.

Health logs a degraded result for skipped or cached sources, identifies persistent failures after 12 attempts, and flags backup verification older than 36 hours. Degradation leaves publication enabled. Failed or overdue runs still fail the health unit.

The private `source-history.json` retains the last 120 attempts. Compare `size` and `size-pack` (KiB) and both feed byte counts in the updater journal to track storage growth.
