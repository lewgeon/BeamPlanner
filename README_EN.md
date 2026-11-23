[中文](README.md)

# Beamplanner radar observation workspace

Beamplanner helps an observatory scheduler select annual observation opportunities, evaluate new targets and approve changes to the equipment schedule. The demo covers one synthetic ground-based radar, asteroid targets and range/range-rate observations.

## Run and install

The local server requires Python 3.11 or newer and uses the standard library. Before first use, create a platform administrator on the host. Sign in and set a personal password to provision observer accounts and assign workspaces.

```powershell
python scripts/create_admin.py --username admin
python run.py
```

Open the [local workspace](http://127.0.0.1:8000/). For a separate desktop window, open the workspace in Microsoft Edge on Windows and use the app installation entry in the address bar or browser menu. The installed app connects to the original service address and needs a running server.

## Plan an observation

The four workspace sections appear across the top by default. On desktop, use the navigation layout button at the upper right to move the same sections to the left. The browser remembers the preference and uses top navigation in narrow windows. Catalogue search and pagination within a selected scope, event selection and schedule month changes update in place and support browser history.

1. **Set equipment capability.** Open the equipment editor to enter synthetic station coordinates, radar parameters and operating constraints. Save and generate a catalogue for the new profile. Published schedules retain their versions. Administrators can set `BEAM_EQUIPMENT_CONFIG` to the initial TOML file. It defaults to `configs/equipment_demo.toml`.
2. **Browse the annual catalogue.** Choose a target to see its UTC visibility dates. Select a date to see the intersecting windows and how long you would wait if you missed that day. Generate proposals for the selected day to compare observation times. The survey interval comes from the equipment configuration. The bundled example covers 2027.
3. **Compare proposal times and benefits.** Open a target row to review preparation, integration, required equipment time, and the source and calculation windows. The proposal also shows the distance used for its quality estimate, information gain, and energy assumptions. Quantitative proposals are ranked by utility. Proposals with uncertain gain have a separate feasibility and urgency view.
4. **Preview and publish.** Review proposed additions, removals, and equipment conflicts, then confirm by the publication deadline while the preview is valid. Choose **Reject this change** to close the preview and keep the published schedule. In a new workspace, confirmation publishes the first schedule. Scheduled proposals link directly to their observation date.
5. **Respond to a discovery.** Review the source's nominal window, its reference site, and the local assessment in the event inbox before choosing a proposal. Load synthetic examples from the demo section. The foreground app polls the platform every 30 seconds. Notifications link to their events, and users can enable desktop notifications in a supported browser.

## Data and services

The demo uses SQLite, synthetic two-body ephemerides and a synthetic schedule. A catalogue snapshot saves all coarse windows found during its scan. Fixture event windows use the DEMO-1 site as their reference. Equipment edits trigger a new assessment of current events. Other sites need their own event ephemerides, and the inbox shows the reason when such data are missing. G represents local Gaussian range/range-rate information gain. Energy and monetary estimates rely on the demo equipment power assumptions.

## Development

```powershell
python scripts/seed_demo.py --db data/demo.db --targets 8
$env:BEAM_DB_PATH = "data/demo.db"
python run.py
python -m unittest discover -s tests -v
```

`prepare_demo_workspace.py` prepares an empty workspace, while `seed_demo.py` prepares a populated demo database; both print the demo credentials on first run. To reuse an existing demo database, set `BEAM_DB_PATH` and start the service. The [user manual](docs/用户使用手册.md) covers account names, workspace handovers, deactivation and host-assisted password recovery.

See the [architecture](docs/架构与对象.md) and [data assumptions](docs/数据与假设.md).

Code is available under the [MIT licence](LICENSE).
