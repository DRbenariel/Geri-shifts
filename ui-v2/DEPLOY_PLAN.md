# Geri-shifts: deploying the new UI

Status (2026-10-26): **API deployed read-only** at `https://geri-api-987250474634.me-west1.run.app` (checklist steps 1–5 done). The site is still in demo mode until step 6 points the Worker at it.

Status (2026-10-19): **built, not yet deployed.** The UI is live on Cloudflare in demo mode; the API (`backend/api`) is complete (reads + writes, read-only by default) and the UI switches to it automatically once `/api` answers. Next step: **deploy the API to Cloud Run** (section "Next session: deploy checklist" below). Ben asked to hold this until the next session.

Route chosen by Ben: **Cloudflare (Workers static assets) + Google Cloud Run**, aiming for about $0 a month.

Earlier draft (2026-10-06) recommended Vercel Pro at $20/month. Dropped: Vercel Hobby is free but limited to non-commercial personal use, which a hospital department tool may not meet, and it gives the scheduler only 1 vCPU.

## Recommendation

- **Frontend:** the static Next.js export from this folder on **Cloudflare Workers with static assets** (free plan, commercial use allowed; static asset requests are free and unmetered). Cloudflare's dashboard no longer offers new Pages projects (checked 2026-10-18), so this replaces Pages; config is `ui-v2/wrangler.jsonc`.
- **API:** a small FastAPI service that reuses the existing scheduling logic, in a Docker image on **Google Cloud Run, region `me-west1` (Tel Aviv)**.
- **Data:** Google Sheets stays the database, same service account, same schema.
- Streamlit Cloud keeps running in parallel until the new site has proven itself.

Figures to verify on the providers' pricing pages before signing up (from memory, not re-checked on 2026-10-18):

| Item | Free allowance | Geri-shifts need |
|---|---|---|
| Cloudflare Workers static assets | unlimited static requests; Workers Builds has a monthly free build allowance | a few builds a week |
| Worker script (the `/api` proxy, below) | 100,000 requests/day on Workers free | far below |
| Cloud Run (request-based billing) | about 2M requests, 180,000 vCPU-seconds, 360,000 GiB-seconds per month per billing account; confirm `me-west1` is covered | about 20 users; CP-SAT runs of up to 38 s × 4 vCPU |
| Artifact Registry (the API image) | 0.5 GB storage | ortools + pandas image is likely 0.5 to 1 GB, so a few cents a month |

Expected cost: **about $0 to $1 a month, not exactly $0.** Cloud Run needs a GCP billing account (credit card) even inside the free tier. Add a $1 budget alert on day one.

## Architecture

```
browser ──HTTPS──> Cloudflare Worker  (one origin: geri-shifts.<account>.workers.dev or a custom domain)
                    ├─ static UI (ui-v2/out)
                    └─ /api/*  Worker script  ──proxy──> Cloud Run, me-west1
                                                        FastAPI (Python)
                                                         ├─ auth: login → signed httpOnly session cookie
                                                         ├─ role check on every route (server side)
                                                         ├─ geri_core/ (logic lifted from appy.py)    
                                                         └─ gspread ──> Google Sheets (unchanged schema)
GitHub Actions ── daily_report.py ──> Sheets   (unchanged)
Gmail SMTP <── API (absence notifications)      (unchanged)
```

### Why `/api` goes through the Worker

`*.workers.dev` and `*.run.app` are both on the Public Suffix List, so the UI and the API on their default URLs are different sites. A session cookie set by the API would be a third-party cookie, and Safari (every iPhone) blocks those: login would fail for most doctors.

Fix: a Worker script (`main` in `wrangler.jsonc`, with `run_worker_first` for `/api/*`) that forwards every `/api/*` request to the Cloud Run URL (stored in a Worker environment variable) and passes the response, including `Set-Cookie`, back unchanged. The browser only ever talks to one origin.

To verify before building:
- `_redirects` can't proxy to an external host (I believe it only redirects), which is why this needs a Worker script.
- Cloud Run domain mapping isn't available in every region, and `me-west1` may not have it. The alternative, a global load balancer, costs about $18/month. The proxy avoids both.

### Cloud Run settings

- **CPU for CP-SAT:** set `--cpu=4 --memory=2Gi` and `num_workers` to the same vCPU count (today 4). Keep the 28 s / 10 s time limits; the request timeout (default 300 s, max 60 min) covers them.
- **Background threads must go.** With request-based billing, CPU is throttled once the response is sent. `_save_async` (`appy.py:3059`), the analytics writes and the absence emails become synchronous calls inside the request.
- **Cold start:** with min-instances 0, the first request after idle loads ortools and pandas and takes several seconds. Accept that for the pilot; min-instances 1 removes it but costs money.
- **Credentials:** run the service as the existing `gerishifts` service account and use default credentials, so no JSON key is passed around. Fallback: the `GSHEETS_CREDENTIALS` variable that `daily_report.py` already reads, stored in Secret Manager.
- **Other secrets** (Secret Manager or Cloud Run env vars): `SPREADSHEET_URL`, `SMTP_USER` / `SMTP_PASSWORD`, `SESSION_SECRET`.
- Nothing secret goes in the repo. The JSON key file stays gitignored (checked: not tracked).

### Data residency

Computing in `me-west1` keeps processing in Israel. The data at rest stays in Google Sheets, exactly as today. The hospital IT question becomes narrower ("is the Sheet acceptable, as it already is?"), not gone.

## Backend port (phase 2, before any real user sees the new UI)

**Status (2026-10-14): logic extracted.** `backend/geri_core` holds the Streamlit-free port, with parity tests against the original functions (see `backend/README.md`). Remaining for this phase: the thin FastAPI layer (`backend/api/`), auth/session, and deployment config (Dockerfile for Cloud Run, the Worker `/api` proxy). The screen-by-screen plan, with the endpoint for each action, is in `SCREENS_PLAN.md`.

Unchanged by the hosting choice. The logic lives in `appy.py` and reads Streamlit's session state 534 times. Port it in this order. `daily_report.py` is already Streamlit-free and is the template.

1. **Data layer.**
   - A `DataContext` loads all sheets once per request: staff, schedule, requests, special_days, dept_rotation, absence_requests, work_schedule_daily, konenut, swap_requests, settings.
   - Writes go through one `save(sheet, df)`, based on `save_to_db`. Retry on 429, 500, 502, 503 and 504, not only 429; that gap caused a login crash before.
   - Pin every version in the API's `requirements.txt`. Unpinned installs caused two production crashes in August.
2. **Pure functions, lifted as-is:**
   - `check_assignment_validity` (`appy.py:3460`);
   - day-type helpers (`3432`);
   - `_absence_conflicts` (`1616`);
   - dept-name normalizers (`61-116`).
3. **Refactor to take a `DataContext`:**
   - `_derive_auto_status` (`1831`). This is the single source of truth for daily status; the mockup's `lib/logic.ts` mirrors its priority order.
   - `find_swap_candidates` (`3544`).
   - `run_smart_scheduling_cp` (`4502`) plus the greedy fallback (`3978`).
   - The absence workflow (`221-380`).
   - `_generate_work_schedule` (`382`).
4. **Exports return file bytes:** the Excel builders (`587-1340`) become download endpoints. "Open in Sheets" keeps creating the `WSD_` tab. Decide whether the "anyone with the link" sharing (`_export_dept_to_new_gsheet`, `911`) should stay.
5. **Auth, which today exists only in the UI:**
   - Login checks the unsalted SHA-256 hash, then re-hashes with bcrypt on success. Old hashes upgrade silently.
   - Every API route checks the role from the session, not from the client.
   - Login rate limit: a Cloudflare rate-limiting rule on `/api/login` (one rule is included in the free plan), plus a per-user lockout counter in the API.
6. **Analytics and email** move from background threads to inline calls (see Cloud Run settings). Same sheet columns, same SMTP.

Each endpoint gets a parity test: same input sheet → same output as the Streamlit function.

The mockup already defines the data shapes (`lib/mock.ts` mirrors `init_db`) and every screen. Wiring a screen means swapping `useStore()` mock calls for `fetch('/api/...')`.

## Rollout

| Step | What | Who | Exit criterion |
|---|---|---|---|
| 0 | Approve UI direction: mockup on the workers.dev link + the video | Ben | Go / changes |
| 1 | Backend port + parity tests; API deployed to Cloud Run; every push to a branch gets a preview URL | dev | All parity tests green |
| 2 | Superadmin screens on live data (read-only first, then writes), Streamlit still primary | Ben | Ben runs a full month cycle (open month, auto-schedule, approvals) in the new UI |
| 3 | Other roles: מתמחה, תורן חוץ, רופא בכיר, מנהל מחלקה, מנהל/ת (each gets the tabs from `ui_components.render_navbar`) | dev | Role screens pass the parity checklist |
| 4 | Pilot: 2 to 3 people per role use the new link for one month; both apps share the same Sheet | pilot group | No blocking bugs, feedback addressed |
| 5 | Switch: send everyone the new link; Streamlit stays up as fallback for one month, then is retired | Ben | One quiet month |

Both apps write the same sheets, so during steps 2 to 4 don't edit the same month from both at the same time. Streamlit's 10-minute read cache can show stale data.

## Next session: deploy checklist

Done so far (2026-10-19):
- Year no longer hard-coded in the live app (on `main`, verified in production by Ben).
- `backend/api`: login/session, read and write endpoints, server-side permissions, read-only gate, SHA-256 kept while Streamlit runs, Gmail mailer. 96+ tests pass.
- UI: every tab has a live version on the API; demo mode stays when no backend answers.
- Worker `worker/index.js` proxies `/api/*` to `API_ORIGIN`; unset today, so the site is still the demo.
- Google Cloud: project **`gerishifts`** (same project as the Sheets service account) is linked to a billing account; Ben set a budget alert of ₪5.

Steps, in order (nothing written to the Sheet; `API_READ_ONLY=1` throughout):
1. Install the gcloud CLI (Single User): installed at `C:\Users\User\AppData\Local\Google\Cloud SDK\google-cloud-sdk` (`bin\gcloud.cmd`); config dir `D:\Projects\gcloud-config` via the user variable `CLOUDSDK_CONFIG` (set 2026-10-26). `D:\Program Files` is not writable without admin, so the installer fails there with "Error opening unzip files".
2. Ben runs `gcloud auth login` once (browser → Allow) with the Google account that owns `gerishifts`; `gcloud config set project gerishifts`.
3. Enable APIs: Cloud Run, Cloud Build, Artifact Registry, Secret Manager.
4. Secrets in Secret Manager: `SESSION_SECRET` (random 48 chars), `GSHEETS_CREDENTIALS` (the service-account JSON already used by the app), `SPREADSHEET_URL`; optional `SMTP_USER` / `SMTP_PASSWORD` (same Gmail as Streamlit's `[email]` secrets).
5. First `cp daily_report.py backend/` (the manual problem scan runs its `analyze_month`; the copy is git-ignored and the Dockerfile needs it). Then `gcloud run deploy geri-api --source backend --region me-west1 --service-account scheduler-bot@gerishifts.iam.gserviceaccount.com --cpu 4 --memory 2Gi --min-instances 0 --max-instances 2 --timeout 300 --allow-unauthenticated --set-env-vars API_READ_ONLY=1,STREAMLIT_PARALLEL=1 --set-secrets SESSION_SECRET=SESSION_SECRET:latest,SPREADSHEET_URL=SPREADSHEET_URL:latest,GSHEETS_CREDENTIALS=GSHEETS_CREDENTIALS:latest,SMTP_USER=SMTP_USER:latest,SMTP_PASSWORD=SMTP_PASSWORD:latest` (Cloud Build builds `backend/Dockerfile`; no local Docker needed). Check: `/api/health`.
   - **Opening one screen at a time (B-10):** keep `API_READ_ONLY=1` and add `API_WRITE_SHEETS=<sheet>;<sheet>` (`;`-separated, because `--set-env-vars` splits on commas). Only those sheets take writes. The API refuses to start if a list opens a sheet without the sheets its actions also write (`REQUIRES` in `backend/api/config.py`: `absence_requests` ↔ `work_schedule_daily`, `schedule` ↔ `swap_requests`, `dept_rotation` → both absence sheets). `/api/health` shows the list. Every write reads the Sheet fresh and writes run one at a time per instance. Streamlit still writes whole sheets from its own copy, so a sheet opened here should be closed in Streamlit at the same time.
   - **Done 2026-10-26** (revision `geri-api-00002`). Secrets created in step 4 without SMTP (local `secrets.toml` has no `[email]`), readable by `scheduler-bot`. `--allow-unauthenticated` approved by Ben: the Worker forwards requests without Google identity; the API's own session + role checks protect the data.
   - The first revision took 14–21 s per request: it re-authenticated and read the 10 sheets one by one (~20 Sheets calls) even for a 401. Fixed in `d6ac5cf`: cookie checked before any read, one shared store, one `values.batchGet` (output verified identical on all 10 live sheets). Now a no-session request takes ~0.13 s, a Sheet load ~1–2 s.
   - Every request still loads all sheets on the same service account as Streamlit (60 reads/min per user). Add a short cache, cleared on writes, before the pilot (step 8).
6. Point the Worker at it: `npx wrangler secret put API_ORIGIN` (the run.app URL), redeploy. The site switches to live mode by itself.
   - **Done 2026-10-26:** `API_ORIGIN` is a plain var in `wrangler.jsonc` (not a secret, and a dashboard var would be dropped by the next Workers Builds deploy). Pushing `main` deploys it (`ui-v2-mockup` until 2026-11-10).
7. Ben logs in with his normal name and password and reviews every tab on real data (read-only). Watch: response time from Israel, Sheets read quota (each request loads all sheets: add a short cache if slow), cost after a few days.
8. Only after Ben approves: turn writes on screen by screen (`API_READ_ONLY=0`), Streamlit stays primary until the pilot ends (Rollout steps 2–5).

Decided by Ben (2026-10-26): hospital IT sign-off is not needed; "open in Sheets" keeps "anyone with the link" sharing; no forced password change from 1234.

## Cutover day: the new UI takes over from Streamlit

**Done 2026-11-02** (Streamlit `APP_MOVED = True` on `main`; API revision `geri-api-00015-sts`, `API_READ_ONLY=0`, `STREAMLIT_PARALLEL=1`, max 1 instance). Prepared 2026-10-31. Both steps go out together, so there is no time when both apps write.
Run from the repo root in PowerShell, with `$env:CLOUDSDK_CONFIG = "D:/Projects/gcloud-config"`.

1. **Close Streamlit.** In `appy.py` set `APP_MOVED = True` (top of the file). Commit on `main` and push. Streamlit Cloud redeploys and every page shows "המערכת עברה לכתובת חדשה" with the link, before login and before any Sheet access. Cherry-pick the same commit onto `ui-v2-mockup`. If the old page is still up after a few minutes, reboot the app from the Streamlit Cloud menu.
2. **Open every write in the new API**, on one instance (two instances can still race between their fresh read and save). On cutover day passwords stayed SHA-256 (`STREAMLIT_PARALLEL=1`) so a rollback still let everyone into Streamlit; since 2026-11-17 the command uses `STREAMLIT_PARALLEL=0` (Streamlit retired), so every redeploy keeps that:
   ```
   cp daily_report.py backend/
   & "C:/Users/User/AppData/Local/Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd" run deploy geri-api --source backend --region me-west1 --service-account scheduler-bot@gerishifts.iam.gserviceaccount.com --cpu 4 --memory 2Gi --min-instances 0 --timeout 300 --allow-unauthenticated --set-secrets SESSION_SECRET=SESSION_SECRET:latest,SPREADSHEET_URL=SPREADSHEET_URL:latest,GSHEETS_CREDENTIALS=GSHEETS_CREDENTIALS:latest,SMTP_USER=SMTP_USER:latest,SMTP_PASSWORD=SMTP_PASSWORD:latest,MCP_TOKENS=MCP_TOKENS:latest --quiet --max-instances 1 --set-env-vars API_READ_ONLY=0,STREAMLIT_PARALLEL=0
   ```
   Check: `/api/health` answers `"read_only":false`, and the site's "צפייה בלבד" banner is gone.
   Since PR #8 the command also passes `MCP_TOKENS` (the Claude connector). `--set-secrets` replaces the whole list, so a redeploy without it turns the connector off. The secret must exist first ("MCP connector" below).
3. **Smoke test on the real Sheet** (about 10 minutes, each action undone straight away):
   - Admin: add a special day and delete it.
   - Work schedule: change one cell and change it back.
   - Night schedule: assign one empty slot by hand and cancel it.
   - Employee: submit a day absence; as the manager, reject it.
   - Staff: open the table and save without changes (expect "נשמר").
   - Reports: run the problem scan.
4. **Tell the staff** the new address: https://geri-shifts.benariel.workers.dev (same user names and passwords).

E-mail (B-9, set up 2026-11-02): the API sends from Ben's Gmail (`SMTP_USER` / `SMTP_PASSWORD` in Secret Manager, an App Password; revoking it at myaccount.google.com/apppasswords stops sending). Only staff with an address in the staff sheet get mail.

**Rollback** (minutes, no data lost: both apps use the same Sheet). Since 2026-11-17 (`STREAMLIT_PARALLEL=0`) every login upgrades that user's password to bcrypt, which Streamlit cannot read, so a rollback to Streamlit now also needs a password reset (`reset_passwords.py`) for everyone who has logged in since:
```
& "C:/Users/User/AppData/Local/Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd" run deploy geri-api --source backend --region me-west1 --service-account scheduler-bot@gerishifts.iam.gserviceaccount.com --cpu 4 --memory 2Gi --min-instances 0 --timeout 300 --allow-unauthenticated --set-secrets SESSION_SECRET=SESSION_SECRET:latest,SPREADSHEET_URL=SPREADSHEET_URL:latest,GSHEETS_CREDENTIALS=GSHEETS_CREDENTIALS:latest,SMTP_USER=SMTP_USER:latest,SMTP_PASSWORD=SMTP_PASSWORD:latest --quiet --max-instances 2 --set-env-vars API_READ_ONLY=1,STREAMLIT_PARALLEL=1,API_WRITE_SHEETS=requests
```
then `APP_MOVED = False` in `appy.py`, push `main`. This returns to today's state: night constraints in the new UI (Streamlit keeps `CONSTRAINTS_MOVED = True`), everything else in Streamlit.

Redeploys with step 2's command:
- 2026-11-10: `geri-api-00018-nfc`, manager statuses חופש/202/אחר, PR #5.
- 2026-11-10: `geri-api-00019-9w6`, auto schedule keeps or recomputes existing automatic assignments; neutral future-leave email.
- 2026-11-17: `geri-api-00020-fss`, STREAMLIT_PARALLEL=0 (Streamlit retired: passwords upgrade to bcrypt on login); expired pending absences hidden; dept manager mailed when someone else adds an approved absence (PR #7).
- 2026-12-14: `geri-api-00021-d8z`, MCP connector for Claude at `/api/mcp` (PR #8, #10; secret `MCP_TOKENS`, one token for the `admin` staff row), rule check before night-shift changes, swap approval / admin swap execute fixed under pandas 3, `edit_log` audit sheet live, FastAPI 0.168.0 + Starlette 1.10.0 (PR #9).

### Automatic deploy (GitHub Actions, `.github/workflows/deploy.yml`)

On every push to `main` (and by hand: Actions → Deploy → Run workflow) the workflow runs three jobs, each one only if the previous one succeeded:
1. **Tests:** the backend suite.
2. **API:** the same `gcloud run deploy` as step 2 of Cutover day (same flags, secrets including `MCP_TOKENS`, env vars, `daily_report.py` copied into `backend/`). It then checks that `/api/health` answers `ok` with `read_only:false`.
3. **UI:** `next build` and `wrangler deploy` of the Worker.

So the UI never goes live before the server. Google sign-in uses Workload Identity Federation, with no key stored in GitHub. Only `main` of this repository can get a token.

The workflow stays dormant until the repository variable `DEPLOY_ENABLED` is `true`. One-time setup, in this order:

**1. Google Cloud** (PowerShell from the repo root):
```
$env:CLOUDSDK_CONFIG = "D:/Projects/gcloud-config"
$g = "C:/Users/User/AppData/Local/Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd"
& $g services enable iamcredentials.googleapis.com sts.googleapis.com --project gerishifts
& $g iam workload-identity-pools create github --project gerishifts --location global --display-name "GitHub Actions"
& $g iam workload-identity-pools providers create-oidc geri-shifts --project gerishifts --location global --workload-identity-pool github --display-name "Geri-shifts main" --issuer-uri "https://token.actions.githubusercontent.com" --attribute-mapping "google.subject=assertion.sub,attribute.repository_id=assertion.repository_id,attribute.ref=assertion.ref" --attribute-condition "assertion.repository_id=='1136359520' && assertion.ref=='refs/heads/main'"
& $g iam service-accounts create github-deployer --project gerishifts --display-name "GitHub Actions deploy"
& $g iam service-accounts add-iam-policy-binding github-deployer@gerishifts.iam.gserviceaccount.com --project gerishifts --role roles/iam.workloadIdentityUser --member "principalSet://iam.googleapis.com/projects/987250474634/locations/global/workloadIdentityPools/github/attribute.repository_id/1136359520"
foreach ($r in "roles/run.admin","roles/cloudbuild.builds.editor","roles/artifactregistry.writer","roles/storage.admin","roles/serviceusage.serviceUsageConsumer") { & $g projects add-iam-policy-binding gerishifts --member "serviceAccount:github-deployer@gerishifts.iam.gserviceaccount.com" --role $r --condition None }
& $g iam service-accounts add-iam-policy-binding scheduler-bot@gerishifts.iam.gserviceaccount.com --project gerishifts --role roles/iam.serviceAccountUser --member "serviceAccount:github-deployer@gerishifts.iam.gserviceaccount.com"
```
- `1136359520` is the repository's numeric id. It stays the same if the repository is renamed.
- `987250474634` is the project number, taken from the Cloud Run URL.
- **Roles:** these are the standard roles for `gcloud run deploy --source`: Cloud Run, Cloud Build, the Artifact Registry repository `cloud-run-source-deploy`, the source upload bucket, and setting `--allow-unauthenticated`. `serviceAccountUser` on `scheduler-bot` lets the deploy run the service as `scheduler-bot`. The deployer does not need to read the secrets; `scheduler-bot` already does.

**2. Cloudflare:**
- Create an API token: dashboard → My Profile → API Tokens → Create Token → template "Edit Cloudflare Workers", limited to this account.
- Copy the Account ID from Workers & Pages (right-hand column).

**3. GitHub** (repository → Settings → Secrets and variables → Actions):
- Secret `CLOUDFLARE_API_TOKEN`: the token from step 2.
- Variable `CLOUDFLARE_ACCOUNT_ID`: the account ID from step 2.

**4. Turn off Workers Builds for `main`** (Workers & Pages → geri-shifts → Settings → Build → disconnect the repository, or turn off automatic production builds). Otherwise Cloudflare still deploys the UI itself on push, without waiting for the API.

**5. Turn it on:** add the variable `DEPLOY_ENABLED` = `true`. Then run Actions → Deploy → Run workflow once and check that all three jobs pass. The job summary shows the new revision name.

**Rollback / stop:**
- Set `DEPLOY_ENABLED` to `false`. The manual command (Cutover day, step 2) keeps working as before.
- To return the UI to Cloudflare, reconnect Workers Builds.

### MCP connector (Claude, PR #8)

`/api/mcp` lets Claude act as one `מנהל על` without a browser (`backend/api/mcp.py`). One-time setup, PowerShell from the repo root, `$env:CLOUDSDK_CONFIG = "D:/Projects/gcloud-config"`, `$g = "C:/Users/User/AppData/Local/Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd"`:

1. `git pull`, then `python backend/scripts/mcp_token.py "<staff name exactly as in the sheet>" --secret-file mcp_tokens.json`. It prints the token **once**: paste it straight into Claude (step 4), keep no other copy. The file holds only its hash.
2. `& $g secrets create MCP_TOKENS --data-file=mcp_tokens.json`, then `& $g secrets add-iam-policy-binding MCP_TOKENS --member=serviceAccount:scheduler-bot@gerishifts.iam.gserviceaccount.com --role=roles/secretmanager.secretAccessor`, then `Remove-Item mcp_tokens.json`.
3. Redeploy with step 2's command (it includes `MCP_TOKENS`). Check: `/api/health`; Cloud Run logs must not show `MCP_TOKENS ignored`.
4. In Claude: Settings → Connectors → Add custom connector. URL `https://geri-shifts.benariel.workers.dev/api/mcp`; static token: Sign-in method → API key → Authorization: Bearer, or Request headers `Authorization` = `Bearer <token>`. Try it: ask for `whoami`.

New or replaced token: run step 1 with `--add-to` (an old file) or alone, `& $g secrets versions add MCP_TOKENS --data-file=mcp_tokens.json`, redeploy. To revoke: a new version without that hash, redeploy; removing the person from the staff sheet or changing their role cuts them off at once, without a redeploy.

**After a stable week (no rollback any more):** **Done 2026-11-17** (`geri-api-00020-fss`): step 2 redeployed with `STREAMLIT_PARALLEL=0`. Each login now upgrades that user's password to bcrypt, which Streamlit cannot read, so from here a rollback needs a password reset (`reset_passwords.py`) for everyone who has logged in since.

## What Ben needs to do

### Now: the mockup on Cloudflare Workers (step 0)

1. Create a free Cloudflare account (done 2026-10-18, signed in with GitHub).
2. Workers & Pages → Create application → **Continue with GitHub** → `DRbenariel/Geri-shifts`.
3. Build settings:
   - Build command: `npm run build`
   - Deploy command: `npx wrangler deploy` (reads `ui-v2/wrangler.jsonc`)
   - Path (root directory): `ui-v2`
   - Branch: `main` since 2026-11-10 (PR #6 merged `ui-v2-mockup` into it). Before that it was `ui-v2-mockup`, while `main` had no `ui-v2/` folder. Changed in Settings → Build → Branch control.
   - Build watch paths (Settings → Build, after the first build): include `ui-v2/*`, so commits to `appy.py` don't trigger builds.
4. The `*.workers.dev` link is **public by default**. The mockup holds only fictional data, but to restrict it, put **Cloudflare Access** in front (Zero Trust free plan, up to 50 users, email one-time PIN). ~~Required before any real data goes through it.~~ **Ben decided (2026-10-26) to skip Access:** anyone with the link may reach the login screen, as with Streamlit today; the API's login, role checks and read-only mode protect the data.

### Later: the API on Cloud Run (step 1)

1. In Google Cloud, use the project that owns the `gerishifts` service account, enable billing, add a $1 budget alert.
2. Enable Cloud Run, Artifact Registry and Secret Manager.
3. Decide the address: free `*.workers.dev`, or a custom domain (about $1 to 2 a month for a `.co.il`) added to the Worker.
4. Confirm with hospital IT that the current Google Sheets storage is acceptable for the new app too (see Data residency).

## Cost (monthly, at current usage of about 20 users)

| Item | Cost |
|---|---|
| Cloudflare Worker (static assets + `/api` proxy) + Access (≤50 users) | $0 |
| Cloud Run inside the free tier, min-instances 0 | $0 |
| Artifact Registry storage over 0.5 GB | a few cents |
| Google Sheets API, Gmail SMTP, GitHub Actions | $0 |
| Domain (optional) | about $1 to 2 |

## Previewing the mockup locally

```bash
cd ui-v2
npm ci
npm run build                                  # static export to ./out
python -m http.server 3100 --directory out     # open http://localhost:3100
npm install --prefix scripts                   # once: recording tools (playwright-core, ffmpeg-static)
node scripts/record.mjs                        # re-record review/version-b.mp4
```

The recording tools live in `scripts/package.json`, outside the site build, so Cloudflare builds don't download the 80 MB ffmpeg binary.
