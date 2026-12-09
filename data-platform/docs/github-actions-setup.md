# Setting up the daily run (GitHub Actions + keyless Google sign-in)

One-time setup, all done in web consoles. When it's finished, the workflow in
[`.github/workflows/daily-refresh.yml`](../../.github/workflows/daily-refresh.yml) runs every
morning: it generates and loads yesterday's data, rebuilds dbt, and saves a run record to
`data-platform/run-records/` on the **`records` branch** (not `main`; see part M).

**How the sign-in works (no keys):** GitHub gives each workflow run a short-lived identity token
saying "I am a run of repository 2Wake/empire-city-taxi-grc". Google trusts that token (through a
*Workload Identity pool*) and lets the run act as one service account, `ect-pipeline`, for about an
hour. No password or key file exists anywhere, so there is nothing to leak or rotate.

**What the pipeline can do (least privilege):** run BigQuery jobs, and edit data in `raw`, `staging`
and `marts` only. It can't change settings, billing or anything else.

---

## A. Turn on three Google APIs

Google Cloud console → **APIs & Services → Library**. Search for each name, open it, click **Enable**:
1. **Identity and Access Management (IAM) API**
2. **IAM Service Account Credentials API**
3. **Security Token Service API**

## B. Create the service account

**IAM & Admin → Service Accounts → + Create service account**
1. Name: `ect-pipeline`. The ID fills in as `ect-pipeline`. Description: `Daily data refresh (GitHub Actions)`. Click **Create and continue**.
2. **Grant this service account access to project** → Role: **BigQuery Job User**. Click **Continue**, then **Done**.
3. Note the email: `ect-pipeline@empire-city-taxi.iam.gserviceaccount.com`.

> ⚠️ Don't create a key for it (no "Keys → Add key"). Keyless sign-in replaces keys.

## C. Give it access to the three datasets

**BigQuery** → Explorer → click the dataset **`raw`** → **Share** (or **Sharing → Permissions**) → **Add principal**
- New principal: `ect-pipeline@empire-city-taxi.iam.gserviceaccount.com`
- Role: **BigQuery Data Editor** → **Save**

Repeat for **`staging`** and **`marts`**.

> ⚠️ Grant it on the datasets, not on the whole project, which would be broader than needed.

## D. Create the Workload Identity pool and provider

**IAM & Admin → Workload Identity Federation → Create pool** (or **Get started**)
1. **Pool:** name `github`, Pool ID `github`. Click **Continue**.
2. **Provider:** select **OpenID Connect (OIDC)**.
   - Provider name `github-actions`, Provider ID `github-actions`
   - Issuer (URL): `https://token.actions.githubusercontent.com`
   - Audiences: **Default audience**
   - Click **Continue**.
3. **Provider attributes:** add three mappings:

   | Google | OIDC |
   |---|---|
   | `google.subject` | `assertion.sub` |
   | `attribute.repository` | `assertion.repository` |
   | `attribute.repository_owner` | `assertion.repository_owner` |

4. **Attribute conditions → Add condition:**
   ```
   assertion.repository == "2Wake/empire-city-taxi-grc"
   ```
   This makes Google accept tokens from **this repository only**.
5. Click **Save**.

## E. Let the pool use the service account

On the `github` pool's page → **Grant access** → **Grant access using service account impersonation**
- Service account: `ect-pipeline`
- Select principals: attribute name **repository**, attribute value `2Wake/empire-city-taxi-grc`
- Click **Save**. If a "Configure your application" box appears, **Dismiss** it. No file is needed.

## F. Tell GitHub which pool and account to use

GitHub repo → **Settings → Secrets and variables → Actions → Variables** tab → **New repository variable**

| Name | Value |
|---|---|
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | `projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/github/providers/github-actions` |
| `GCP_SERVICE_ACCOUNT` | `ect-pipeline@empire-city-taxi.iam.gserviceaccount.com` |

`<PROJECT_NUMBER>` is the number on the Google Cloud console **Dashboard** (Project info card), not the project ID.

> These are identifiers, not secrets, so **Variables** is correct. Nothing goes in **Secrets**.

## G. Test it

GitHub repo → **Actions** → **Daily data refresh** → **Run workflow** → **Run workflow**.

A green check means it worked: a new file appears in `data-platform/run-records/` on the `records` branch
(Code tab → branch menu, top left → `records`). If a step is
red, open it and share the error.

---

## H. The log reader account for the daily security review (POL-09)

The daily run also reviews yesterday's Google Cloud audit logs (`ect-security-review`). It reads them as
a **separate account, `ect-monitor`**, that can only read logs, so the pipeline never reads the audit
trail about itself (POL-09 statement 8). Same keyless sign-in as `ect-pipeline`: no key.

### H1. Create the account

**IAM & Admin → Service Accounts → + Create service account**
1. Name: `ect-monitor`. Description: `Daily security review: reads audit logs (POL-09)`. Click **Create and continue**.
2. **Grant this service account access to project** → Role: type `Private Logs Viewer` and pick
   **Private Logs Viewer** (under Logging). Click **Continue**, then **Done**.

> ⚠️ Pick **Private** Logs Viewer, not plain **Logs Viewer**: plain Logs Viewer can't see Data Access
> logs (who read which table), which most of the checks need. Neither role can delete logs.
> ⚠️ Don't create a key for it.

### H2. Let the workflow use it

**IAM & Admin → Workload Identity Federation** → pool **`github`** → **Grant access** →
**Grant access using service account impersonation**
- Service account: `ect-monitor`
- Select principals: attribute name **repository**, attribute value `2Wake/empire-city-taxi-grc`
- Click **Save**. If a "Configure your application" box appears, **Dismiss** it.

### H3. Tell GitHub the account name (a variable)

GitHub repo → **Settings → Secrets and variables → Actions → Variables** tab → **New repository variable**

| Name | Value |
|---|---|
| `GCP_MONITOR_SERVICE_ACCOUNT` | `ect-monitor@empire-city-taxi.iam.gserviceaccount.com` |

### H4. Tell GitHub who the maintainer is (a secret)

Same page → **Secrets** tab (not Variables) → **New repository secret**

| Name | Value |
|---|---|
| `ECT_MAINTAINER_PRINCIPAL` | the Google account email you sign in to the console with |

The logs name you by your email. The review uses this secret to show you as `maintainer` in the
public run record instead of an unknown identity. It's a **secret** so it's hidden in workflow logs
and never stored in a file.

### H5. Test it

**Actions → Daily data refresh → Run workflow.** In the run record, look for the **Security review
(POL-09)** section with `Status: ok`.

Expect the **first** run to fail at its last step, "Fail the run if the security review raised
alerts": it reviews the previous day, and that day contains your own setting changes (IAM and logging
changes), which are exactly what it's meant to catch. Each alert is triaged in Jira (POL-09
statement 15). The setup changes in H1 and H2 will show up in the next day's review the same way.

If the section says `Status: not_run`, the sign-in in H2 or the variable in H3 is missing.

## I. The watchdog

Nothing to set up. `.github/workflows/watchdog.yml` runs at 12:05 New York time and fails (GitHub
emails you) if there's no run record for today. To test it by hand: **Actions → Watchdog (daily run)
→ Run workflow**. Before noon it just says "Skipped".

## J. The Google-side watchdog (backup to part I)

The watchdog in part I runs on GitHub's scheduler, the same one as the daily run. On 2026-11-25 and
11-26 that scheduler started both 7 to 10 hours late, so a late run went unnoticed (GOV-123). This
backup runs on **Google's** scheduler as a BigQuery *scheduled query*. At 12:05 New York it checks
that yesterday's data has landed in `raw` and that every `marts` table was rebuilt today. If not,
the query fails on purpose, and a Cloud Monitoring alert emails you (J3).

It runs as **`ect-watchdog`** (BigQuery Job User and BigQuery Metadata Viewer only, no key). It reads
metadata (the partition list and table change times), never table contents. Cost: about 600 MB of
query a month, inside the free tier. The SQL is in [`../sql/watchdog_check.sql`](../sql/watchdog_check.sql).

### J1. Create the first schedule (16:05 UTC)

1. Console → **BigQuery** → **+** (new query tab). Paste the whole of `data-platform/sql/watchdog_check.sql`.
   Set **More → Query settings → Location** to **US (multi-region)** first: the schedule takes its
   location from the tab. Click **Run** once. It should say "Skipped: …" unless it's 12:xx in New York.
2. Click **Schedule** (or **More → Schedule**). In the "New scheduled query" pane:
   - **Name:** `ECT Watchdog - 16:05 UTC`
   - **Repeats:** **Custom**, and type `every day 16:05`. ⚠️ Custom times are **UTC**.
   - **Destination table:** leave it **unticked**. If the form insists on one, tell Claude before saving.
   - **Location:** `US` (multi-region). ⚠️ It can't be changed after saving; a wrong one means delete and recreate.
   - **Advanced options → Scheduled query credential / Service account:** `ect-watchdog`.
   - **Notification options:** tick **Send email notifications** (harmless, but see J3: it doesn't reach you).
3. Click **Save**.

### J2. Create the second schedule (17:05 UTC)

Repeat J1 with **Name** `ECT Watchdog - 17:05 UTC` and **Repeats** `every day 17:05`.

Two schedules are needed because Google stores schedules in UTC, which doesn't follow daylight
saving. 16:05 UTC is 12:05 New York in summer, and 17:05 UTC is 12:05 in winter. The query checks
only when it's 12:xx in New York; the other run just says "Skipped".

### J3. The alert email (Cloud Monitoring log alert)

**Why:** BigQuery's own failure email goes to the account the query runs as, here `ect-watchdog`,
not to you. The email test on 2026-11-27 confirmed it: the run failed and no email arrived (GOV-170). So a
Cloud Monitoring alert watches the scheduled-query logs and emails you on any error. The only
scheduled queries in the project are the watchdogs, so any error means either "the daily run is
late" or "the watchdog itself is broken", and both need you. Cost: free until at least September
2027, then about $0.35 a month.

1. **Make an email channel** (once): Console → **Monitoring → Alerting → Edit notification channels**
   → **Email → Add new**. Email address: the one you want alerts at. Display name: `Maintainer email`.
   **Save**. (Your address stays in Google Cloud; never put it in the repo.)
2. Console → **Logging → Logs Explorer**. Turn on **Show query** and replace the query box with:
   ```
   resource.type="bigquery_dts_config"
   severity>=ERROR
   ```
   Click **Run query**. You should see the failed test from 2026-11-27 10:12 UTC.
3. Click **Actions → Create log alert** (on some screens: **Create alert**).
   - **Alert policy name:** `ECT Watchdog failed`
   - **Documentation:** paste "Respond within 1 business day (POL-09 statement 18): read the error;
     if it says ECT WATCHDOG, follow setup part J5; otherwise the watchdog itself is broken: tell
     Claude. Record it in Jira."
   - **Choose logs to include:** already filled in from step 2. **Next**.
   - **Time between notifications:** `5 min`. **Incident autoclose duration:** `1 day`. **Next**.
   - **Notification channels:** tick `Maintainer email`.
4. Click **Save**.

### J4. Test that the alert email reaches you

1. Use the test copy `data-platform/sql/watchdog_check_TEST.sql`, which skips the 12:00 time check, as
   a scheduled query named `ECT Watchdog - TEST (delete me)` with **Repeats: On-demand** and the same
   location and account as J1. Click **Run now** while today's daily run hasn't finished.
2. Within about 5 minutes you should get a Google Cloud alert email "ECT Watchdog failed", and the
   run's error should start "ECT WATCHDOG SEV4".
3. Delete the test query afterwards: **BigQuery → Scheduled queries →** the test query **→ Delete**.
   Keep the 16:05 and 17:05 ones.

**Updating the SQL in a schedule that already exists** (for example after the 2026-11-27 fix):
**BigQuery → Scheduled queries →** the query **→ Edit** (pencil), replace the whole query text with
the new file, **Update** / **Save**. Name, schedule, location and account stay as they were.

### J5. What to do when it fires

Treat it like the GitHub watchdog (POL-09 statement 18): check **Actions → Daily data refresh**,
run it by hand if it hasn't run, and record the cause, the gap and the fix in Jira within 1
business day.

## K. The daily acknowledgment comment (Confluence)

After dbt, the daily run counts how many people have acknowledged the policies and DOC-04 and how
many are left (`ect-ack-summary`). It posts **one comment a day** on the announcement, Confluence
blog 950312, and a final count on the first run after each deadline. The counts always go in the run
record. The comment needs a Confluence API token. Until parts K1 and K2 are done, the run record
says "Not posted", and nothing fails.

The comments appear under your Atlassian name, signed "Jordan Ellis, Data Governance Manager" and
marked *[Simulated]*.

### K1. Create an API token

1. Go to **id.atlassian.com/manage-profile/security/api-tokens** (signed in to the Atlassian account
   that owns the `empire-city-taxi` site).
2. Click **Create API token** (not "Create API token with scopes").
3. **Name:** `ect-daily-run-ack-comment`. **Expires on:** pick the longest date offered (1 year).
   Write the expiry date in Jira GOV-107; an expired token stops the comments, and the run record
   will then say "Posting failed".
4. Click **Create**, then **Copy**. You can't see the token again after closing the box.

### K2. Give it to GitHub (two secrets)

GitHub repo → **Settings → Secrets and variables → Actions** → **Secrets** tab (not Variables) →
**New repository secret**, twice:

| Name | Value |
|---|---|
| `CONFLUENCE_USER` | the email you sign in to Atlassian with |
| `CONFLUENCE_API_TOKEN` | the token from K1 |

Secrets are hidden in workflow logs and never stored in a file. Easy mistake: pasting a space or a
line break at the end of the token. If posting fails with `HTTPError`, re-create the secret.

### K3. Test it

**Actions → Daily data refresh → Run workflow.** In the run record, the section "Policy
acknowledgments (simulated)" should end with `Comment: Posted: comment <number> on blog 950312`, and
the comment should appear at the bottom of the blog post. A second run on the same day says
"Already posted today" and doesn't post again.

## L. The monthly configuration check (read-only)

`.github/workflows/config-check.yml` runs `ect-config-check` on the 1st of each month as the log reader
account `ect-monitor`. It compares IAM roles, service account keys, the Data Access audit settings,
dataset labels and expiry, log retention, the `main` ruleset, action pinning and Dependabot alerts with the policies. Then it saves
`data-platform/config-checks/<date>.md` to the `records` branch. It only reads. Findings are recorded, never fixed by it.

### L1. Give `ect-monitor` read access (three roles)

Google Cloud console → **IAM & Admin → IAM** → find `ect-monitor@empire-city-taxi.iam.gserviceaccount.com` →
pencil icon (**Edit principal**) → **Add another role**, three times:

| Role | Why |
|---|---|
| **Security Reviewer** | read the project's IAM policy and list service account keys |
| **Logs Viewer** | read the `_Default` log bucket's retention |
| **BigQuery Metadata Viewer** | read dataset labels and settings (no table data) |

Keep **Private Logs Viewer**, which it already has. Click **Save**. Easy mistake: choose "Security Reviewer",
not "Security Admin" (Admin can change settings).

These three roles are expected by the check itself (`EXPECTED_PROJECT_BINDINGS`), so they won't show as findings.
Record the change in Jira GOV-159 (POL-07 5.9).

### L2. Test it

GitHub → **Actions → Monthly configuration check → Run workflow**. The new file in
`data-platform/config-checks/` (on the `records` branch) should show the checks as `ok` or `finding`. One check is always
`not_checked` in GitHub Actions: CFG-09 (Dependabot alerts on), because the workflow's token can't read that
setting. It is checked when the maintainer runs `uv run ect-config-check` locally. Until GOV-77 (ruleset) is set
up and the actions are pinned to commits (finding F14, GOV-126), the run ends red with 2 findings. That's
expected, and it's the evidence.

## M. Protect `main` and the `records` branch (GOV-77)

After this, `main` only changes through a pull request, with no exceptions. GitHub can't let GitHub Actions bypass
a ruleset on a personal repository, so the workflows save their evidence (run records, configuration-check results)
to a separate branch, `records`, through `.github/scripts/save-records.sh`. The first save creates the branch,
starting with the records already on `main` (records up to 2026-11-28 also stay on `main`). Workflows that read
earlier records copy them from `records` first (`get-records.sh`). A second ruleset stops `records` being deleted or
rewritten, but still lets the workflows add files to it.

### M1. Ruleset for `main`

GitHub repo → **Settings** → **Rules** → **Rulesets** → **New ruleset** → **New branch ruleset**.

1. **Ruleset name:** `protect-main`. **Enforcement status:** **Active**.
2. **Bypass list:** leave it empty.
3. **Target branches:** **Add target** → **Include default branch**.
4. **Rules:** tick **Restrict deletions**, **Block force pushes** and **Require a pull request before merging**.
   Under the pull request rule, set **Required approvals** to **0** (GitHub doesn't let you approve your own pull
   request; review is a PR comment under POL-07's small-team allowance). Leave every other rule unticked.
5. Click **Create**.

### M2. Ruleset for `records`

**New ruleset** → **New branch ruleset** again.

1. **Ruleset name:** `protect-records`. **Enforcement status:** **Active**. **Bypass list:** empty.
2. **Target branches:** **Add target** → **Include by pattern** → type `records` → **Add inclusion pattern**.
3. **Rules:** tick only **Restrict deletions** and **Block force pushes**.
   Easy mistake: don't tick **Require a pull request** or **Restrict updates** here, or the workflows can't save records.
4. Click **Create**.

### M3. Test it

**Actions → Monthly configuration check → Run workflow**. It creates the `records` branch (the first time) and
saves the result there. CFG-07 should now be `ok`. The run still ends red while CFG-08 (actions not pinned, F14)
is open. Record the change in Jira GOV-77 (POL-07 5.9).

## N. The Knowledge Catalog import (GOV-167)

The workflow `catalog.yml` runs as `ect-catalog`, which was created on 2026-11-25. It has two roles: Dataplex Catalog Editor and BigQuery Metadata Viewer. It has no key, and can't read table data. The only setup step left is to tell the workflow which account to use.

### N1. Repository variable (a GitHub setting)

GitHub repo → **Settings** → **Secrets and variables** → **Actions** → **Variables** tab → **New repository variable**.

- **Name:** `GCP_CATALOG_SERVICE_ACCOUNT`
- **Value:** `ect-catalog@empire-city-taxi.iam.gserviceaccount.com`
- Easy mistake: use the **Variables** tab, not **Secrets**. The workflow reads `vars.`, so a secret with the same name is invisible to it.

### N2. Runs, in order (each is **Actions → Knowledge Catalog (manual) → Run workflow**, then pick the command)

1. **`setup`** creates the `ect-governance` aspect type (11 fields) and the ECT Business Glossary (19 terms). Running it twice is safe: anything that already exists is left alone.
2. **`probe`** writes one column, `marts.dim_campaigns.campaign_id`, and reads it back. If it's refused, **stop**. The result says which permission was missing, and widening access is the owner's decision.
3. **`import`** first checks that all 551 register rows match a real table and column. If any don't, it writes **nothing**. If all do, it writes them all.
4. **`verify`** reads every column back and compares it with the register. It should report 551 matching, 0 missing and 0 different.

Each run's result is saved on the `records` branch in `data-platform/catalog-runs/`, and shown on the run's summary page.

### N3. The daily extract (no setup step unless it's refused)

From GOV-167 PR 2 onward, the daily run copies the catalog into `raw.catalog_column_metadata` and `raw.catalog_glossary_terms` before dbt, as `ect-pipeline`. The step never fails the run.

- **If the step shows a refusal for the glossary or the columns:** `ect-pipeline` needs read access to the catalog. This is an **owner decision**, and a cloud change you make in the console:
  1. Google Cloud console → **IAM & Admin** → **IAM** → find `ect-pipeline@…` → **Edit principal** (pencil) → **Add another role** → **Dataplex Catalog Viewer** → **Save**.
  2. Easy mistake: pick **Dataplex Catalog Viewer**, not *Dataplex Catalog Editor*. The pipeline must only read.
  3. The monthly configuration check already expects this binding (owner approved 2026-12-09; `EXPECTED_PROJECT_BINDINGS`), so it won't show as a finding. The day after the change, the security review raises one IAM_CHANGED alert for it: expected, triaged in a GOV ticket.
- **`import` is now refused** while the catalog holds classifications. The catalog is the official copy, and changes are made in it, never in the register.
