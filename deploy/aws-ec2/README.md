# Deploying on AWS EC2

One EC2 instance runs four containers from two images (the **backend** and the **frontend**), with
[`docker-compose.yml`](docker-compose.yml):

```
internet ─▶ caddy :443 ─▶ frontend :8080 ─┬─ dashboard files (nginx)
                                          └─ /api ─▶ backend :8000      worker (same image as backend)
```

| Container | Image | Role |
| --- | --- | --- |
| `caddy` | `caddy` | HTTPS on 80/443 with an automatic Let's Encrypt certificate for `$DOMAIN`; the only published ports |
| `frontend` | `testsphere-frontend` ([`frontend/Dockerfile`](../../frontend/Dockerfile)) | The dashboard on nginx; proxies `/api` to the backend |
| `backend` | `testsphere` ([`backend/Dockerfile`](../../backend/Dockerfile)) | The API (port 8000, reachable only from the frontend) |
| `worker` | `testsphere` (same as `backend`) | Pipeline runs (`PIPELINE_EXECUTION=worker`) and the scheduler, so an API restart never interrupts a scan; starts the sandbox for repository tests through `sandbox-gate` |
| `sandbox-gate` | `testsphere` (same as `backend`) | The only holder of the Docker socket: runs the sandbox's docker commands for the worker, and nothing else ([`app/sandbox_gate.py`](../../backend/app/sandbox_gate.py)) |

Supabase holds what the API and worker share: the PostgreSQL database (worker mode requires it), sign-in
(Supabase Auth) and run artifacts (a private Storage bucket). The backend and worker run with
`ENGINE_MAX_BROWSERS=1`, sized for a 2 GB instance; raise it on a larger one.

## Secrets

Secrets live in SSM Parameter Store under `/testsphere/` as SecureStrings, never in the repository.

- [`store-secrets.py`](store-secrets.py) (run locally) writes them from your `.env`: `DATABASE_URL`, `SUPABASE_URL`,
  `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY`, `TOKEN_ENCRYPTION_KEY` and the AI model keys.
- [`fetch-env.sh`](fetch-env.sh) (run on the instance) reads them with the instance role into `/opt/testsphere/secrets.env` (mode 600).

To add a secret, add its name to `KEYS` in `store-secrets.py`, run it, then rerun `fetch-env.sh` and `docker compose up -d` on the instance.

## Instance setup

- Ubuntu 24.04, an encrypted gp3 disk, 2 GB swap, Docker and the Compose plugin, the repository cloned to `/opt/testsphere/app`.
- Security group: inbound 80 and 443 only. There is no SSH. The instance is managed with **AWS Systems Manager** (Run Command / Session Manager) over HTTPS, so it also works from networks that block port 22.
- Instance role: `AmazonSSMManagedInstanceCore`, plus read access to `parameter/testsphere/*` only. Nothing else:
  the instance reaches Supabase with the keys in SSM, not with AWS credentials.
- IMDSv2 required; t3 CPU credits on *standard*, so bursts throttle instead of billing extra.
- `deploy/aws-ec2/.env` on the instance holds `DOMAIN=<elastic-ip-with-dashes>.sslip.io`, or your own domain once DNS points at the Elastic IP.
  It may also hold `SECURITY_ACTIVE_SCAN_USERS=<user-id>,…` (Supabase Auth user ids) to narrow active (DAST) scans to those accounts. Without it, any account may actively scan the sites whose ownership it verified (Security → Sites for active testing).

## Repository tests (CI and sandbox)

Each run reports the repository's own unit tests (stage *Repository tests*). For a GitHub repository it reads
the results of its CI on the run's commit, waiting up to `UNIT_TESTS_CI_WAIT` seconds; nothing runs here. When
there are no CI results, the **worker** runs the tests in a sandbox: throwaway Docker containers on the host's
Docker, started through `sandbox-gate`. Dependencies install on the `testsphere-sandbox`
network (bridge `ts-sandbox0`); the tests run with no network. Each container is capped (`SANDBOX_MEMORY`,
`SANDBOX_CPUS`, 512 processes), runs as nobody with every capability dropped and a read-only root filesystem,
and gets none of the server's settings or secrets.

**Before it runs anything, the worker checks that the sandbox network cannot reach the instance metadata service**
(where the instance role's credentials come from), and refuses until it cannot. Install the firewall once (as root,
for example through SSM Run Command); a unit re-applies it at every boot:

```sh
install -m 644 /opt/testsphere/app/deploy/aws-ec2/testsphere-sandbox-firewall.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now testsphere-sandbox-firewall
iptables -S DOCKER-USER | grep ts-sandbox0   # 5 rules: metadata, VPC and private ranges dropped
```

It also drops what the sandbox sends to private ranges (the VPC, other containers) and to this host.

**The Docker socket is root on the host, so the worker never holds it.** The worker drives Chromium on sites users
name; a browser exploit there must not become the host. Only `sandbox-gate` mounts the socket, and it:
- runs only the docker commands the sandbox makes, each rebuilt from its variable parts and compared whole
  (`unit_tests.refusal`): `--privileged`, a host mount, `--network host` or another image is a different command,
  refused and logged;
- has no secrets (no `env_file`), no browser, a read-only root filesystem, every capability dropped, 128 MB;
- is reachable only on the internal `sandbox-gate` network it shares with the worker (no way out).

A compromised worker can at most start another locked-down sandbox. The repository reaches the sandbox as a tar
stream (`docker cp -`), never as a path on the gate. CI runs the real sandbox through the real gate on every push.

To turn the sandbox off, add `SANDBOX_ENABLED=false` to this folder's `.env` and run `docker compose up -d`; CI
results are still read. The gate joins the host's `docker` group, whose id `cd/pull-deploy.sh` writes to `.env` as
`DOCKER_GID` (set it by hand when updating without CD: `getent group docker | cut -d: -f3`).

A 2 GB instance runs the sandbox (768 MB by default) or a browser test at a time, not both comfortably; on a
larger instance raise `SANDBOX_MEMORY`. The first sandbox run of each kind pulls its image
(`python:3.12-slim`, `node:22-slim` or `golang:1.23`).

## Artifacts

Screenshots, DOM snapshots, traces and visual baselines go to the private `testsphere-artifacts` bucket in
Supabase Storage (`ARTIFACT_STORE=supabase`, the compose default), so they survive a lost disk and are shared by
the API and the worker. Only the backend's secret key can read the bucket; the dashboard gets each file through
the API, which checks it belongs to the caller. The app deletes artifacts older than `ARTIFACT_RETENTION_DAYS`
(default 30) itself. The bucket and the listing function it uses are created by
[`supabase/migrations`](../../supabase/migrations).

## Disk and logs

Container logs are capped at 3 × 10 MB each (`logging:` in the compose file), and artifacts expire after
`ARTIFACT_RETENTION_DAYS`. A daily timer removes the Docker images and build cache every rebuild leaves behind,
and any leftover repository checkouts ([`housekeeping.sh`](housekeeping.sh)). Install it once:

```sh
sudo cp /opt/testsphere/app/deploy/aws-ec2/testsphere-housekeeping.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now testsphere-housekeeping.timer
systemctl list-timers testsphere-housekeeping.timer   # next run
```

Run it by hand with `sudo systemctl start testsphere-housekeeping` (output: `journalctl -u testsphere-housekeeping`).

## Backups and alarms

[`monitoring/setup.sh`](monitoring/setup.sh), run once from your machine with the AWS CLI
(`deploy/aws-ec2/monitoring/setup.sh <instance-id> <alert-email>`), sets up:

- **Snapshots:** daily snapshots of the instance's disks (Data Lifecycle Manager), the 7 newest kept. They hold the
  artifacts volume, Caddy's certificates and the `.env` files; secrets are in SSM anyway. To restore, create a volume
  from a snapshot (EC2 → Snapshots) and swap it in, or launch a new instance from it.
- **Alarms to your email (SNS):** a failed system check recovers the instance, a failed instance check reboots it,
  and disk over 80 %, memory over 90 % or a CPU credit balance under 20 (a *standard* t3 slows down when it runs
  out) send an alert.

Disk and memory come from the CloudWatch agent. Give the instance role the managed policy
`CloudWatchAgentServerPolicy`, then install and configure the agent over SSM:

```sh
aws ssm put-parameter --name AmazonCloudWatch-testsphere --type String --overwrite     --value file://deploy/aws-ec2/monitoring/cloudwatch-agent.json
aws ssm send-command --instance-ids INSTANCE_ID --document-name AWS-ConfigureAWSPackage     --parameters action=Install,name=AmazonCloudWatchAgent
aws ssm send-command --instance-ids INSTANCE_ID --document-name AmazonCloudWatch-ManageAgent     --parameters action=configure,mode=ec2,optionalConfigurationSource=ssm,optionalConfigurationLocation=AmazonCloudWatch-testsphere,optionalRestart=yes
```

**The database** is backed up by Supabase: daily backups on every paid plan (Database → Backups), and
point-in-time recovery as an add-on. On the free plan, take your own: `pg_dump "$DATABASE_URL" > testsphere.sql`.

Costs: about $1–2 a month (2 agent metrics, 5 alarms, incremental snapshots); `aws freetier
get-account-plan-state` shows whether the project is on the free or paid plan.

## Continuous deployment

Pull-based, so no AWS credentials leave AWS (this AWS project's managed policies do not allow GitHub to
federate into the account with OIDC, and a long-lived access key in GitHub would be the weaker option):

1. [`.github/workflows/deploy.yml`](../../.github/workflows/deploy.yml) runs after CI passes on `main`. It builds
   both images and publishes them to GitHub's container registry, with the workflow's own token:
   `ghcr.io/krishna201i/testsphere` (backend) and `ghcr.io/krishna201i/testsphere-frontend`, each as `:<commit>`,
   `:<short commit>` and `:main`. The backend's `:main` moves last. Nothing builds on the instance.
2. On the instance, `testsphere-deploy.timer` runs [`cd/pull-deploy.sh`](cd/pull-deploy.sh) every 2 minutes. When
   the backend's `:main` points at a new image it checks out that commit (for its compose file and Caddyfile), pulls
   the frontend image of **the same commit**, starts both, and waits for `https://$DOMAIN/api/health` (through
   Caddy, the frontend and the backend, so all three must work). If the new version is not healthy within 5
   minutes, it puts the previous images and commit back. Log: `journalctl -u testsphere-deploy`.

The instance pulls without a token, so both packages must be **public**. GitHub creates a new package as
private, so the first run that publishes `testsphere-frontend` stops before moving `:main` (the instance keeps
running the current version) and says so. Then, once: the repository owner's Packages → `testsphere-frontend` →
Package settings → Change visibility → Public, and re-run the failed Deploy run.

It stays off until the repository variable `DEPLOY_ENABLED` is `true`. One-time setup on the instance (as root,
for example through SSM Run Command):

```sh
git config --global --add safe.directory /opt/testsphere/app
cd /opt/testsphere/app && git fetch -q origin && git checkout -q --detach origin/main
install -m 644 deploy/aws-ec2/cd/testsphere-deploy.service deploy/aws-ec2/cd/testsphere-deploy.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now testsphere-deploy.timer
```

**Rollback:** Actions → Deploy → Run workflow with the earlier commit. Its image is republished as `:main` (not
rebuilt) and the instance rolls to it within a few minutes.

## Updating by hand

Without CD, run on the instance (Session Manager, or `AWS-RunShellScript` through Run Command):

```sh
cd /opt/testsphere/app && git fetch && git checkout --detach origin/main
cd deploy/aws-ec2 && ./fetch-env.sh && GIT_COMMIT=$(git rev-parse --short=7 HEAD) docker compose up -d --build
docker compose ps
```

Rollback: `git checkout --detach <previous-sha>` in `/opt/testsphere/app`, then the same `docker compose` command.
Once CD has run, `TESTSPHERE_IMAGE` and `TESTSPHERE_FRONTEND_IMAGE` in this folder's `.env` point at the published
ghcr.io images; delete those lines to build both on the instance again.

## Checking

```sh
docker compose ps                       # all five Up; backend, worker, sandbox-gate and frontend (healthy)
docker compose logs --tail 50 backend worker frontend
curl -s https://$DOMAIN/api/health      # {"status":"ok",...,"database":"ok","queued":0,"worker":"ok"}
```

After the first deploy, set Supabase → Authentication → URL Configuration: **Site URL** `https://$DOMAIN`, and
`https://$DOMAIN/**` under Redirect URLs (sign-in, email confirmation and password-reset links return there). The frontend
container serves the dashboard and proxies the API on the same origin, so `VITE_API_URL` and `CORS_ORIGINS` stay unset.

## Moving from another host

Copy the old host's environment variables into a file (for example `old-host.env`, kept out of git), then run
`python deploy/aws-ec2/store-secrets.py --env-file old-host.env --all` and reload on the instance. Keep
`TOKEN_ENCRYPTION_KEY` unchanged: GitHub tokens already in the database were encrypted with it.

## Moving from Firebase to Supabase

Once, for a server that ran on Firebase (Firestore, Firebase Authentication, artifacts in S3):

1. **Supabase project.** Apply the two schema migrations: `backend/app/database/schema.sql` (as
   `testsphere_document_store`) and [`supabase/migrations`](../../supabase/migrations) (the artifact bucket). Then in
   Authentication: enable Email, Google and GitHub under Sign In / Providers (Google and GitHub need an OAuth app
   each, with the callback `https://<project-ref>.supabase.co/auth/v1/callback`), turn on **Allow manual linking**
   (connecting GitHub for repositories), and set the URL Configuration above.
2. **Secrets.** Add `DATABASE_URL` (Connect → Session pooler), `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` and
   `SUPABASE_SECRET_KEY` to your local `.env` and run `python deploy/aws-ec2/store-secrets.py`.
3. **Data (optional).** Skip this step to start on an empty database: everyone signs up again. To copy the old
   users and data instead, from `backend/`, with those four variables set and the Firebase service-account key at hand:
   ```sh
   pip install -r scripts/requirements-migrate.txt
   python -m scripts.migrate_firebase_to_supabase --firebase-key key.json --dry-run      # see what would move
   python -m scripts.migrate_firebase_to_supabase --firebase-key key.json --artifacts-from-s3 <bucket>
   ```
   It is safe to run again (users are matched by email, documents replaced by id), so run it once more right
   before switching over to pick up the last changes. It writes `firebase-uid-map.json` (old uid → new id; holds
   email addresses, keep it private): use it to update `SECURITY_ACTIVE_SCAN_USERS` in this folder's `.env`.
4. **Switch.** Deploy this version (CI → Deploy) or `./fetch-env.sh && docker compose up -d` on the instance, and
   check `https://$DOMAIN/api/health` says `"database":"ok"`. (`ARTIFACT_STORE` / `ARTIFACT_BUCKET` in this folder's `.env`
   no longer apply: the compose file fixes them to the Supabase bucket.)
5. **Tell users.** If you skipped step 3, everyone creates a new account and reconnects GitHub; clear
   `SECURITY_ACTIVE_SCAN_USERS` in this folder's `.env` (it holds Firebase uids). Otherwise: Google and GitHub users just sign in. Password users choose a new password with **Forgot
   password?** (Firebase's password hashes cannot be moved). Guest accounts and phone-only accounts are not moved.
6. **Clean up**, once all is well: `python deploy/aws-ec2/store-secrets.py --remove-retired` deletes the Firebase
   settings (the service-account key included) from SSM; delete the instance role's `testsphere-artifacts` S3
   policy and, after you no longer need it, the S3 bucket and the Firebase project.
