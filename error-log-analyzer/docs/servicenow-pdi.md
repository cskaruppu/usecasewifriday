# Connecting your ServiceNow developer instance (dev316857)

This guide connects the TCS AI-Driven Application Error Log Analyzer, running on your Windows laptop, to your ServiceNow Personal Developer Instance (PDI) at `https://dev316857.service-now.com`.

ServiceNow can play three parts. Use any of them:

| Part | What the analyzer does | Writes to ServiceNow? |
| --- | --- | --- |
| **Knowledge provider** | Reads published knowledge articles, resolved incidents, CMDB applications and change requests. They feed the guides' citations, the similar-incident matches, application owners and criticality, and the release guard. | No. Table API GET only. |
| **Event source** | Reads Event Management events (`em_event`, or `em_alert`) as log events. | No. Table API GET only. |
| **Hand-off target** | Creates one incident with the diagnosis when a person presses **Create ticket**. | Yes, one incident per press, nothing else. It never updates or closes tickets and never runs any resolution step. |

Secrets stay in environment variables. They never go in a config file.

## 1. Wake the instance

A PDI hibernates when it has not been used for a while. A hibernating instance does not answer API calls, and `check` then reports it as unreachable or timing out.

1. Sign in at <https://developer.servicenow.com> with the account that owns the PDI.
2. If the instance shows as hibernating, choose **Wake up instance** (on the instance card or in your profile's instance menu). Waking takes a few minutes.
3. Open `https://dev316857.service-now.com` in the browser and sign in as `admin` to check that it is awake.

A PDI that is not used for a longer period is released. The developer portal shows when that will happen; using the instance resets the clock.

## 2. Create an integration user

Do not use `admin` for the analyzer. Create a dedicated user:

1. In the PDI, open **User Administration > Users** and choose **New**.
2. Set **User ID** to `ela.integration`, set a first and last name, and tick **Web service access only** so the account cannot sign in to the UI.
3. Set **Time zone** to `UTC`. The Table API returns dates in the user's time zone, and the config below says `timezone: UTC`. If you leave the instance default, set `timezone:` in the config to match it (for example `America/Los_Angeles`).
4. Save, then use **Set Password** to give it a password.
5. On the **Roles** tab, add the roles for the parts you use:

| Part | Tables the analyzer reads or writes | Roles to add |
| --- | --- | --- |
| Knowledge provider | `kb_knowledge` (read), `incident` (read), `cmdb_ci_appl` and, with `cmdb_relations: true`, `cmdb_rel_ci` (read), `change_request` (read) | `itil` and `knowledge` (add `cmdb_read` if the CMDB reads fail) |
| Event source | `em_event` or `em_alert` (read) | `evt_mgmt_user` (Event Management) |
| Hand-off target | `incident` (create, and read back by sys_id), `sys_user` (read one row for **Test**) | `itil` |

Role names and what they grant can differ between releases and with the plugins installed, so check them on your instance under **User Administration > Roles** before you rely on this table. If you want the read side to be strictly read-only, use two users: one for the knowledge provider and event source, and a second one with `itil` for the hand-off.

Event Management is part of IT Operations Management. On a fresh PDI the `em_event` table may not exist until that plugin is activated; if **Test** says the table is not found, leave the event source out. The knowledge provider and the hand-off do not need it.

## 3. Set the environment variables

In the PowerShell window where you will start the analyzer:

```powershell
$env:SN_INSTANCE = "dev316857"
$env:SN_USERNAME = "ela.integration"
$env:SN_PASSWORD = "<the integration user's password>"
```

`$env:` lasts for this window only. To keep the values for new windows, also run:

```powershell
setx SN_INSTANCE "dev316857"
setx SN_USERNAME "ela.integration"
setx SN_PASSWORD "<the integration user's password>"
```

`setx` only affects windows opened afterwards, and it stores the value in your Windows user profile. For OAuth instead of a password, set `SN_TOKEN` and use `token: ${SN_TOKEN}` in place of `username` and `password` below.

`SN_INSTANCE` accepts `dev316857`, `dev316857.service-now.com` or `https://dev316857.service-now.com`.

## 4. Configure

Copy the starter config, if you have not already:

```powershell
copy config\live.example.yaml config\live.yaml
```

Then set the ServiceNow parts in `config\live.yaml`. All values come from the environment variables above.

```yaml
ui_url: http://localhost:8501          # hand-offs link back to the guide here

sources:
  # Event Management events as log events (only if Event Management is installed)
  - name: servicenow-events
    type: servicenow
    enabled: true
    instance: ${SN_INSTANCE}
    username: ${SN_USERNAME}
    password: ${SN_PASSWORD}
    table: em_event                    # or em_alert
    timezone: UTC                      # the integration user's time zone
    levels: [WARN, ERROR, FATAL]
    client: Demo client                # optional: default client (tenant) for these events
    cloud: on-prem                     # optional: default cloud for these events

knowledge:
  # Knowledge articles, resolved incidents, CMDB applications and changes (read-only)
  - name: servicenow
    type: servicenow
    enabled: true
    instance: ${SN_INSTANCE}
    username: ${SN_USERNAME}
    password: ${SN_PASSWORD}
    serves: [kb, incidents, cmdb, changes]
    timezone: UTC
    incident_days: 365                 # resolved incidents from the last year

handoff:
  # "Create ticket" on a guide creates one incident here (a person presses the button; nothing is automatic)
  servicenow:
    instance: ${SN_INSTANCE:-}
    username: ${SN_USERNAME:-}         # or a separate user with itil
    password: ${SN_PASSWORD:-}
    table: incident
    assignment_group: ""               # default group, e.g. Service Desk
    assignment_group_map: {}           # owner team from the CMDB -> group, e.g. {Payments Platform: Payments SRE}
    caller_id: ""                      # user name recorded as the caller (optional)
```

What the ticket contains: a title such as `[P1 Critical] payments-api: <first sentence of the summary>`, impact and urgency from the severity (P1 is 1/1, P2 1/2, P3 2/2, P4 3/3; set `priority_map` to change it), the category, service, client, probable root cause, confidence, impact, why the fix was chosen, the numbered resolution steps under the heading **FOR HUMAN EXECUTION ONLY — the analyzer has not run and will not run any of these steps**, the cited evidence ids, the hand-off note (in the work notes) and a link back to the guide. All text was masked when it was ingested. `correlation_id` is set to `ela:<cluster id>`; while a ticket for the same cluster is still open, pressing **Create ticket** again returns that ticket instead of creating a duplicate.

## 5. Check the connection

```powershell
python -m error_log_analyzer check --config config\live.yaml
```

Each source and knowledge provider prints `[ok]` or `[FAIL]` with the reason, for example:

```text
  [ok] servicenow:servicenow-events  ServiceNow https://dev316857.service-now.com: can read em_event
  [ok] knowledge servicenow:servicenow  ServiceNow https://dev316857.service-now.com: can read kb_knowledge, incident, cmdb_ci_appl, change_request
  Knowledge loaded: ... KB articles, ... incidents, ... apps
```

| Message | What to do |
| --- | --- |
| `is unreachable` or `timed out` | The PDI is hibernating (step 1), or a proxy blocks it: set `HTTPS_PROXY`, or `proxy:` on the entry |
| `returned 401` | Wrong user name or password, or the variables are not set in this window |
| `returned 403` | The user lacks a role for that table (step 2) |
| `em_event: ... not found` | Event Management is not installed: disable the event source |
| Dates an hour or more out | `timezone` does not match the integration user's time zone |

`check` does not test the hand-off target. Test it from the Integrations page (below), which reads one `sys_user` row and creates nothing.

Then start the analyzer:

```powershell
python -m error_log_analyzer start --config config\live.yaml
```

## 6. Put the demo knowledge into the PDI (optional)

A new PDI has little that matches the demo applications. The seeding script loads the analyzer's synthetic demo knowledge into it, so the guides can cite ServiceNow articles and incidents. **It writes to ServiceNow**, so it is separate from the analyzer and refuses any host that is not a `devNNNNN.service-now.com` developer instance.

Seeding creates records, which the read-only integration user cannot do. Run it with the PDI's `admin` account, set only for this command:

```powershell
$env:SN_USERNAME = "admin"
$env:SN_PASSWORD = "<the PDI admin password>"
python -m error_log_analyzer.demo.seed_servicenow --instance https://dev316857.service-now.com
```

Without `--yes` this is a dry run: it prints what it would create and creates nothing. Check the list, then run it again with `--yes`:

```powershell
python -m error_log_analyzer.demo.seed_servicenow --instance https://dev316857.service-now.com --yes
```

What it creates:

- One published `kb_knowledge` article per `data\kb\*.md` file (35 synthetic articles), in the knowledge base titled `IT` (change it with `--knowledge-base`). The article's signatures, applications, tags, category and local id go in the `meta` field, which the analyzer's connector reads back.
- One `cmdb_ci_appl` record for each service named by the incidents (`auth-gateway`, `order-service`, `payments-api`) if it does not exist yet. `--no-cis` skips this.
- One resolved incident (state 6) per entry in `data\incidents.json` (52 synthetic incidents), with `Service:`, `Error signature:`, `Category:` and `Local id:` lines in the description and the resolution in the close notes. The close code is `Solution provided`; on older releases pass `--close-code "Solved (Permanently)"`.

Records that already exist (same title) are skipped, so it is safe to run again. `--instance` can be left out when `SN_INSTANCE` is set. On some releases a business rule sets `resolved_at` to the current time; the incidents are still found, because the analyzer reads incidents resolved in the last `incident_days`.

Afterwards, set `SN_USERNAME` and `SN_PASSWORD` back to the integration user before you start the analyzer, then reload knowledge from the **Knowledge** page or restart.

## 7. Or use the Integrations page (no YAML)

Admins can add all three parts from the UI instead of editing `config\live.yaml`:

1. Sign in as `admin` and open **Integrations**.
2. Choose **Add**, then one of:
   - **ServiceNow knowledge, incidents, CMDB and changes** (knowledge provider),
   - **ServiceNow Event Management (events)** (event source),
   - **ServiceNow incident (hand-off)** (hand-off target).
3. Enter the instance (`dev316857`), the user name and the password. In the password field you can type the password itself, or a reference such as `${SN_PASSWORD}` to a variable that is already set.
4. Press **Test**. The knowledge provider reads one row of each table, the event source one row of `em_event`, and the hand-off target one row of `sys_user`. Nothing is saved or created.
5. Press **Save**. It takes effect at once, without a restart: the provider's knowledge is loaded, the event source is polled, and **Create ticket** appears on the guides.

The entry is saved in `state\integrations.yaml`, without the password. A password typed into the form is kept in the analyzer's environment for this run only, as `ELA_<NAME>_PASSWORD` (for the hand-off target, `ELA_HANDOFF_SERVICENOW_PASSWORD`), and the file stores `${ELA_..._PASSWORD}`. After saving, the page shows a `setx` command for each such variable. Run it with your password in place of `<value you entered>` so the integration still works after a restart.

Integrations that come from `config\live.yaml` are listed too, but can only be changed in that file.

## Security notes

- The knowledge provider and event source use Table API GET only. Their HTTP client refuses any other method in code, whatever the user's roles allow.
- The hand-off can only create a record in the configured ticket table (`incident`). It cannot update, resolve, close or delete anything, and it is only triggered by a person pressing the button. Every hand-off is in the audit log.
- Secrets are only in environment variables. They are masked in the UI, the API, logs and error messages, and never written to `state\integrations.yaml`.
