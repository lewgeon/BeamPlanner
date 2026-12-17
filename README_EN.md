[中文](README.md)

# BeamPlanner — Intelligent Observation Planning for Ground-Based Planetary Radar

An asteroid is visible tonight, but the station has only 40 minutes free. After setup, how much integration time would it take to meet the signal-to-noise threshold? How much would a few extra minutes improve the predicted signal-to-noise ratio (SNR)?

We built BeamPlanner to compare orbital data, station capabilities and existing bookings together. Researchers can plan from an annual catalogue or reassess the schedule when a new target appears. BeamPlanner shows candidate windows, expected gains and affected tasks. The researcher decides whether to publish a new schedule.

## Run the local demo

Use Python 3.11 or later and run these commands from the project root. The demo uses SQLite and the Python standard library. It runs offline without a language model.

```powershell
python scripts/demo_scenario.py full --targets 8
python run.py --env-file configs/demo.env
```

Open the [demo workspace](http://127.0.0.1:8010/). Sign in as `owner` with the temporary password printed when the first command creates the account. The demo includes eight synthetic targets, a 2027 catalogue and a sample schedule.

**To restart the demo, run only the second command.** Running `full` or `empty` again resets targets and related planning data in the demo database. Existing passwords stay unchanged. The [user manual](docs/用户使用手册.md) explains how to start with an empty workspace or a separate demo database.

## Plan an observation

1. **Check the station constraints.** Review the site, minimum elevation, setup time and SNR threshold under 设备能力. Regenerate the annual catalogue after changing the equipment settings.
2. **Find a time slot.** Under 年度机会目录 → 观测推荐, look up dates for a target or targets for a date. For example, enter 40 under 总机时上限（分钟） and select 查询观测推荐. Compare the predicted SNR and equipment time of the recommended plan with those of the shortest qualifying plan. Equipment time includes setup and integration.
3. **Review the proposal.** Check the observing window, predicted SNR margin, information gain and cost. Open 查看设备日程 to inspect bookings for the same period.
4. **Preview and publish.** Review additions, removals and conflicts. Locked bookings and maintenance block conflicting proposals. Confirmation publishes a new schedule version. Rejection leaves the schedule unchanged.

To try a short-notice observation, open 演示事件 in 新目标中心 and load a sample discovery or orbit update. Review the station's visibility windows and the resulting schedule changes.

## Use real orbital data

Real mode requires network access to JPL. For a first local setup, copy `.env.example` to `.env`. Keep `BEAM_TARGET_SOURCE=real` and a separate SQLite database path. If you already have a configuration file, edit it in place. All three commands read the same file.

```powershell
python scripts/create_admin.py --username admin
python scripts/init_targets.py
python run.py
```

With the example settings, open the [local platform](http://127.0.0.1:8000/), sign in with the administrator's temporary password and set a personal password. Create a user account and assign a workspace under 平台管理. Sign in as that user to configure the equipment and generate the catalogue.

The importer saves a snapshot of JPL CAD Earth close approaches and requests SBDB records for up to ten targets by default. Run `python scripts/init_targets.py --backfill-orbits` to retrieve missing orbits for the remaining targets. See `python scripts/init_targets.py --help` for query and resume options.

## Interpret the results

Station visibility and SNR are model estimates even when the input orbits come from JPL. Information gain G estimates how much range and range-rate measurements could reduce orbital uncertainty. Utility U weighs gain, urgency and costs according to the equipment policy. The real-target catalogue uses a common reference prior to compare proposals. The scores cannot establish the actual orbit accuracy for an individual asteroid.

The proposal page explains the local calculations. Set `BEAM_LLM_ENDPOINT`, `BEAM_LLM_API_KEY` and `BEAM_LLM_MODEL` in the startup configuration to query recommendations in natural language and request additional explanations. Local algorithms compute the windows, scores and rankings.

We use Huawei Cloud RDS for PostgreSQL to store application data and Huawei Cloud Redis to cache observation windows in the annual catalogue. To use PostgreSQL or Redis, install the clients with `python -m pip install -r requirements.txt`.

## Development and documentation

Run `python -m unittest discover -s tests -v` from the project root to run the Python tests.

- [User manual](docs/用户使用手册.md) (Chinese)
- [Architecture, data model and equations](docs/架构与对象.md) (Chinese)
- [Data, licences and assumptions](docs/数据与假设.md) (Chinese)

The code is available under the [MIT licence](LICENSE).
