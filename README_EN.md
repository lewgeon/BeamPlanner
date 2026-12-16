[中文](README.md)

# Beamplanner radar observation workspace

Beamplanner helps an observatory scheduler select annual observation opportunities, evaluate new targets and approve changes to the equipment schedule. The demo covers one synthetic ground-based radar, asteroid targets and range/range-rate observations.

## Run and install

The local server requires Python 3.11 or newer and uses the standard library. Before first use, create a platform administrator on the host. Sign in and set a personal password to provision observer accounts and assign workspaces.
Copy `.env.example` to `.env` in the project root and fill in the target source, database path and listener settings. Use `--env-file <path>` to select a different configuration file.

```powershell
python scripts/create_admin.py --username admin
python run.py
```

Open the [local workspace](http://127.0.0.1:8000/). For a separate desktop window, open the workspace in Microsoft Edge on Windows and use the app installation entry in the address bar or browser menu. The installed app connects to the original service address and needs a running server.

## Plan an observation

The four workspace sections appear across the top by default. On desktop, use the navigation layout button at the upper right to move the same sections to the left. The browser remembers the preference and uses top navigation in narrow windows. Catalogue search and pagination within a selected scope, event selection and schedule month changes update in place and support browser history.

1. **Set equipment capability.** Open the equipment editor to enter synthetic station coordinates, radar parameters and operating constraints. Save and generate a catalogue for the new profile. Published schedules retain their versions.
2. **Browse the annual catalogue.** The window chart marks dates with scheduled observations. Expand the published agenda in the date view to check equipment occupancy. Choose a target and UTC date, then select the plan action to generate or load candidates and compare time slots, durations, predicted quality, and schedule status. The bundled example covers 2027.
3. **Review a proposal.** In the panel, check preparation, integration, and required equipment time. Expand the published schedule to see tasks and overlaps on the relevant UTC dates. The calculation window, quality, benefit, and cost evidence can also be expanded.
4. **Preview and publish.** Review proposed additions, removals, and equipment conflicts in the panel. Rejecting the preview returns to the proposal and preserves the schedule. Confirming opens the observation date in the newly published schedule, creating the first version in an empty workspace.
5. **Respond to a discovery.** Review the station's computed window and assessment in the event inbox before choosing a proposal. Load synthetic examples from the demo section. The foreground app polls the platform every 30 seconds. Notifications link to their events, and users can enable desktop notifications in a supported browser.

## Data and services

We use Huawei Cloud RDS for PostgreSQL to store application data and Huawei Cloud Redis to cache observation windows in the annual catalogue. The local demo runs on SQLite and requires neither service.

Open **All targets** in the annual catalogue to inspect target records and station assessments. In real mode, `scripts/init_targets.py` stores a JPL CAD snapshot and SBDB details for a fixed sample. Workspaces then generate catalogues for their own equipment. See `scripts/init_targets.py` for the initialization entry and data conventions.

The demo uses synthetic two-body ephemerides and a synthetic schedule. A coarse scan finds catalogue windows, and local refinement sets their boundaries to minute resolution. The date view and daily planning share a rescan for continuous visible segments. Event windows are calculated from the event's orbital snapshot and the current station configuration. Equipment edits trigger a new assessment, and the inbox reports missing orbital data or a search with no visible windows. G represents local Gaussian range/range-rate information gain. Energy and monetary estimates rely on the demo equipment power assumptions. Model-generated scientific explanations are wired into the proposal page; configure `BEAM_LLM_ENDPOINT / BEAM_LLM_API_KEY / BEAM_LLM_MODEL` to enable them, otherwise the page shows configuration guidance only.

## Development

```powershell
python scripts/demo_scenario.py full --targets 8
python run.py --env-file configs/demo.env
python -m unittest discover -s tests -v
```

`demo_scenario.py empty` prepares an empty workspace. `demo_scenario.py full` prepares a database with synthetic targets and a schedule. Both print the demo credentials on first run. To replay the demo separately, copy `configs/demo.env` to `tmp/replay.env` and set `BEAM_DB_PATH=tmp/demo/replay.db` there. Pass `--env-file tmp/replay.env` to setup, injection and startup. The [user manual](docs/用户使用手册.md) covers account names, workspace handovers, deactivation and host-assisted password recovery.

See the [architecture](docs/架构与对象.md) and [data assumptions](docs/数据与假设.md).

Code is available under the [MIT licence](LICENSE).
