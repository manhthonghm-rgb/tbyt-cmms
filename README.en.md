# TBYT CMMS Community

[Tiếng Việt](README.md) · [18 modules and 50 screenshots](docs/GUIDE.md) · [Operations](docs/OPERATIONS.md) · [Coverage matrix](docs/coverage.csv) · [Validation](docs/VALIDATION.md) · [Drills](docs/DRILLS.md) · [Notices](NOTICE.md)

An equipment maintenance and asset management system for hospital engineering teams, departments and software developers. Follow a device from registration and department use through fault reporting, work orders, preventive maintenance, inspection and disposal. Each record connects its evidence, revisions and authorized actions.

**Evaluation build with a Vietnamese interface.** Choose an ephemeral demo or an independent empty installation. The software cannot certify equipment safety or authorize a return to service on behalf of qualified staff.

![Workload and equipment overview using synthetic records](docs/images/overview.jpg)

## Quick start

Use Docker with Linux containers and Compose v2 or later. Open a terminal in the directory containing `compose.yaml`. Copy [.env.example](.env.example) to `.env` if you need a custom organization name or local ports.

```sh
docker compose --profile demo up -d --build demo
docker compose --profile demo ps
docker compose --profile demo exec -T demo cat /tmp/demo-pass
```

Open the [demo welcome page](http://127.0.0.1:18791/welcome), click **Mở bản minh họa** and sign in as `qa-admin` with the temporary password just displayed. Start with the 101 synthetic devices. Filter by department, open a logbook and review upcoming maintenance. Never enter real records into the demo.

For a blank installation, follow [setup, configuration, backups and recovery](docs/OPERATIONS.md). Create the initial administrator in a trusted terminal. Keep unscanned files quarantined. Read [security guidance](SECURITY.md) before deployment.

## Workflows

| Area | Navigation entries | Main functions |
|---|---|---|
| Management | Dashboard, Reports | Charts, seven report groups, date and scope filters, Excel, Word summary and print to PDF |
| Equipment | Asset register, Linked records, Device logbook | Two identifiers, model, serial, system components, acquisition cost, versions, attachments and QR labels |
| Operations | Department equipment, Faults and repairs, Team assignments | Observations, tickets, work orders, independent checks and handover |
| Scheduled work | Preventive maintenance, Inspections and certification | Reminders, deadlines, device groups, certificates, radiation equipment and area surveys |
| Supplies and retirement | Parts and accessories, Contracts and warranties, Disposal register | Compatibility, installed positions, replacements, demand, coverage exceptions and retirement |
| Governance | Departments and staff, Accounts and access, Policies and evidence, Reconciliation and backups, Audit log | Imports, identity and scope, source approvals, backup, recovery and audit trail |

Availability depends on role, deployment mode and activation. The [illustrated guide](docs/GUIDE.md) maps the Vietnamese navigation to English instructions and [coverage records](docs/coverage.csv).

| Find a device | Follow repairs |
|---|---|
| [![Serial filter](docs/images/filter.jpg)](docs/images/filter.jpg) | [![Repair work queue](docs/images/orders.jpg)](docs/images/orders.jpg) |

## From fault report to assignment

In the demo, use `qa-reporter` to select an in-scope device, describe the issue and submit a ticket. Sign out and use `qa-dispatcher` to review its scope, assign a technician and confirm the new status. Reporting does not grant dispatch rights. See the [workflow and denied actions](docs/GUIDE.md).

| Department report | Dispatch confirmation |
|---|---|
| [![Describe the issue](docs/images/faultform.jpg)](docs/images/faultform.jpg) | [![Assignment recorded](docs/images/dispatchdone.jpg)](docs/images/dispatchdone.jpg) |

Where independent inspection is required, retain the specialized route and authorized departmental confirmation. Review local policy before enabling the two-party path.

## Architecture

- `web.py` runs setup and the application service. `app.py` serves HTTP, API routes and UI assets.
- `cmms/` contains business rules, permissions, file processing and SQLite access. `static/` uses plain HTML, CSS and JavaScript.
- `config/`, `templates/` and `sources/` contain example configuration and blank forms. Demo and test code are excluded from the default runtime target.
- A dedicated volume stores persistent records and attachments. Restore to a new destination and validate current access before switching services.

## Contributing and terms

Run `docker compose --profile test build check` followed by `docker compose --profile test run --rm --no-deps check`. Read [contribution guidelines](CONTRIBUTING.md). Original project code is available under the [MIT License](LICENSE), including commercial use with the required notices. [Third-party terms](docs/THIRD_PARTY.md) remain in effect.
