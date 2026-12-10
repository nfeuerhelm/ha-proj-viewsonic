# Developer guide

How to set up a development environment, run Home Assistant with the integration, test changes and
cut a release. For translations, see [translations.md](translations.md).

## Contents

- [Repository layout](#repository-layout)
- [Setup](#setup)
- [Running Home Assistant locally](#running-home-assistant-locally)
- [The mock projector](#the-mock-projector)
- [How the integration works](#how-the-integration-works)
- [Testing](#testing)
- [Linting](#linting)
- [Common changes](#common-changes)
- [Releasing](#releasing)
- [Troubleshooting](#troubleshooting)

## Repository layout

| Path | What it is |
|---|---|
| `custom_components/viewsonic_projector/` | The integration. This folder is all that the Marketplace (or HACS) installs. |
| `mock_projector/` | A fake projector speaking the LAN control protocol, for tests and local development. Standard library only. |
| `tests/` | Unit tests: a real Home Assistant core in-process, talking to an in-process mock projector. |
| `tests_integration/` | End-to-end tests: Home Assistant and the mock projector in Docker, driven over HA's REST API. |
| `scripts/` | `setup`, `develop`, `test`, `test-integration`, `lint`. |
| `config/` | Home Assistant config for local development. Only `configuration.yaml` is tracked. |
| `dev/docker-compose.yml` | The development stack in Docker. |
| `RS-232 LAN Control Protocol Specification V1.5.pdf` | ViewSonic's protocol spec. |
| `proj_test.py` | Ad-hoc script for poking a real projector. Not used by the tests. |

## Setup

Requirements:

- Linux or macOS (on Windows, use WSL)
- [uv](https://docs.astral.sh/uv/), which manages Python and the virtual environment:
  `curl -LsSf https://astral.sh/uv/install.sh | sh` (or with `wget -qO-` instead of `curl -LsSf`)
- Docker with Compose, only for the integration tests and the Docker dev stack

Then:

```sh
scripts/setup
```

This creates `.venv` with the Python version in `.python-version`, plus Home Assistant, the test
tools and ruff, at the versions pinned in `uv.lock`. Home Assistant's version comes from the
`pytest-homeassistant-custom-component` pin in `pyproject.toml`.

In VS Code, accept the recommended extensions. The workspace settings point at `.venv`, so tests
show up in the Testing view, and `.vscode/launch.json` has debug configurations for Home Assistant,
the mock projector, and the current test file.

## Running Home Assistant locally

### Without Docker

```sh
scripts/develop            # Home Assistant + mock projector
scripts/develop --no-mock  # Home Assistant only, to use a real projector
```

Open <http://localhost:8123>, create the owner account, then add the integration under
Settings → Devices & services. With the mock projector, use host `127.0.0.1`.

Notes:

- State is kept in `config/` (git ignores everything there except `configuration.yaml`). Delete the
  other files to start from a fresh instance.
- Python changes need a restart: stop with Ctrl+C and run `scripts/develop` again.
- The first start installs Home Assistant's frontend into `.venv`, which takes a minute.
- Running natively logs a few errors about `ffmpeg`, `libturbojpeg` or `pymicro-vad`. They come
  from Home Assistant components that need system libraries, and don't affect this integration.

To debug, use the **Home Assistant + mock projector** launch configuration in VS Code instead.

### With Docker

```sh
docker compose -f dev/docker-compose.yml up -d
docker compose -f dev/docker-compose.yml restart homeassistant   # after code changes
docker compose -f dev/docker-compose.yml down                    # add -v to wipe the instance
```

This uses the official Home Assistant image, so it's the closest to a real install. Use host
`mock-projector` for the mock. The instance's state lives in a Docker volume, separate from the
native instance in `config/`. Only `config/configuration.yaml` and the integration are shared.
`HA_VERSION=beta docker compose ...` tries another release.

## The mock projector

`mock_projector/projector.py` implements the commands this integration uses (power, volume, mute and
source) from the protocol spec, not from the integration's constants. Disagreements with the spec
therefore show up as test failures. It behaves like the real projector where that matters:

- Turning on goes through `warming` and turning off through `cooling` (3 s each by default; `--warmup`
  and `--cooldown` change that). Power commands during those states get the "function disabled" reply.
- Volume, mute and source are disabled (the spec's `00 14 00 00 00 14` reply) unless it's fully on.

Run it on its own with `uv run python -m mock_projector --help`.

### Control API

When run as a program it also serves a small HTTP API (port 8080 by default; `scripts/develop` and
the compose files expose it on 18080):

| Request | Effect |
|---|---|
| `GET /state` | Current state, connection count and every command received (as hex) |
| `POST /state` with JSON | Change any of `power` (`off`/`on`/`warming`/`cooling`), `volume` (0–20), `mute`, `source` (e.g. `"HDMI2"`), `fault`, `warmup`, `cooldown`; `"commands": []` clears the log |
| `POST /reset` | Back to defaults: off, no fault, empty log |
| `POST /offline`, `POST /online` | Stop or start accepting connections, as if unplugged |
| `POST /drop` | Close open connections but keep listening, as if the projector dropped an idle connection |

```sh
curl localhost:18080/state
curl -X POST localhost:18080/state -d '{"power": "on", "source": "HDMI2"}'
curl -X POST localhost:18080/state -d '{"fault": "silent"}'
```

Faults, for testing error handling:

| `fault` | Behaviour |
|---|---|
| `null` | Normal |
| `silent` | Reads commands but never replies, so the client times out |
| `disabled` | Replies "function disabled" to everything |
| `ack` | Replies "command accepted" to everything, even queries |
| `garbage` | Replies with bytes that aren't a valid packet |
| `bad_checksum` | Replies normally, with a wrong checksum |
| `close` | Closes the connection when a command arrives |

In unit tests, use the `MockProjector` object directly: `projector.power = "on"`,
`projector.fault = "silent"`, `await projector.stop()`, `projector.commands`.

## How the integration works

### Modules

| Module | Role |
|---|---|
| `api.py` | `ViewSonicClient`: one persistent TCP connection, one command at a time. Standard library only. |
| `media_player.py` | The `ViewSonicProjector` entity. It owns the client, runs the polling timer, parses replies, and notifies the sensors after each poll. |
| `binary_sensor.py`, `sensor.py` | Connection and Power status. They read from the media player and update when it tells them to; they don't poll themselves. |
| `config_flow.py` | Setup form and Configure (options) form. |
| `__init__.py` | Entry setup and unload, reload on options change, config migration, unique-ID upkeep. |
| `const.py` | Command bytes, model source lists, source codes, timings. |
| `translations/`, `icons.json` | UI text and icons. |
| `brand/` | The integration's icon (`icon.png` 256×256, `icon@2x.png` 512×512), shown in the Marketplace and Home Assistant. Replaces the old copy in the home-assistant/brands repository, and is published to the Marketplace from the latest release. |

### Protocol essentials

Every packet is: type byte, `0x14`, `0x00`, payload length (2 bytes, little-endian), payload,
checksum. The checksum is the low byte of the sum of every byte except the first and itself.
Replies carrying a value have type `0x05`, with the value at byte 7. `03 14 00 00 00 14` means
"accepted", and `00 14 00 00 00 14` means "function disabled right now" (greyed out in the
projector's own menu, e.g. while warming up).

`api.send_recv` reads exactly one packet per command, checking the header and checksum. Any
timeout, malformed packet, bad checksum or closed connection drops the connection, so a late reply
can never be mistaken for the answer to the next command. The next command reconnects.

### Polling and state

- Every 5 s (30 s with "reduce traffic"), the media player queries power, and, if the projector is
  fully on, volume, mute and source. With "reduce traffic", it queries one of the three per poll,
  in turn.
- **Availability:** the entity becomes unavailable after 3 polls in a row get no reply to the power
  query, or after the first if it has never answered since startup. Any reply makes it available
  again. "Projector unavailable" and "available again" are each logged once.
- **Grace period:** after a successful turn on or off, the entity shows the requested state for up to
  60 s even if the projector still reports the old one.
- **Commands:** a command with no reply, or a "function disabled" reply, raises `HomeAssistantError`
  and leaves the state unchanged. An unknown source raises `ServiceValidationError`.

### Config entries

- Settings are stored in `entry.data` at setup. Changes from Configure go in `entry.options`, which
  override `data`. Option changes reload the entry.
- **Unique IDs:** entity and device IDs are built from the host given at setup and never change, so
  changing the host doesn't orphan entities. The config entry's unique ID follows the current host:
  it's updated on every setup, which is how duplicate checks see a projector that moved.
- **Version 1.2:** renamed the `"reduce traffic"` key to `reduce_traffic`. `async_migrate_entry`
  handles older entries.

## Testing

### Unit tests

```sh
scripts/test                                   # everything in tests/
scripts/test tests/test_config_flow.py -k host # one file, matching tests
scripts/test --cov --cov-report=term-missing   # with coverage
```

They run in a few seconds, using
[pytest-homeassistant-custom-component](https://github.com/MatthewFlamm/pytest-homeassistant-custom-component).
It runs a real Home Assistant core inside the test process, with HA's own test fixtures (`hass`,
`MockConfigEntry`, `async_fire_time_changed`, `freezer` and so on). Only the network is fake: the
integration's real socket code talks to a `MockProjector` on localhost.

Fixtures and helpers (`tests/conftest.py`):

| Name | What it gives you |
|---|---|
| `projector` | A started `MockProjector` on a free port, with the integration pointed at it |
| `make_entry(data=..., options=..., **kwargs)` | A `MockConfigEntry` for the mock, at the current config version |
| `setup_entry(hass, entry=None)` | Adds an entry and sets it up |
| `poll(hass, times=1)` | Advances time past the polling interval and waits for each poll to finish |
| `enable_all_entities` | Creates disabled-by-default entities (Power status) as enabled |
| `fast_intervals` (automatic) | No pauses between commands, and a 0.3 s socket timeout |

The test harness blocks network access except to 127.0.0.1, and a test that tries anything else
fails. Don't point entries that get set up at other addresses: add them with `add_to_hass` without
setting them up, or patch `async_can_connect`. Setting up the integration also sets up every other
entry already added for it.

The harness also fails a test that leaves timers, threads or sockets behind, so unload what you set
up when it matters, and stop anything you start.

### Integration tests

```sh
scripts/test-integration            # in Docker (starts and removes tests_integration/docker-compose.yml)
scripts/test-integration --native   # no Docker: Home Assistant from .venv, on port 18123
```

They take about a minute. They set the integration up through the real config flow in an unmodified
Home Assistant, then drive it over the REST API the way the UI and automations do, changing the mock
through its control API. They cover what unit tests can't: loading from the manifest, translations
and icons, the real polling timer, and errors as callers see them.

- Each test module gets its own config entry (the `entry` fixture). Turning the projector on or off
  starts the 60 s grace period, so power tests live in their own module.
- Waits follow the real 5 s poll interval; use `wait_for` and `wait_state` rather than sleeping.
- Logs are saved to `tests_integration/logs/` after each run.
- Environment variables (see `tests_integration/conftest.py`): `HA_VERSION` (image tag, default
  `stable`), `KEEP_STACK=1` (leave the containers running to poke at them), `MANAGE_STACK=0` (use a
  stack you started yourself).

The `-p no:homeassistant` that `scripts/test-integration` adds matters: the unit-test plugin blocks
network access, which these tests need.

### Continuous integration

`.github/workflows/tests.yaml` runs lint and unit tests, then the Docker integration tests against
Home Assistant `stable` and `beta`. Logs are uploaded when they fail. `hacs.yaml` and `hassfest.yaml`
validate the integration's metadata the way the Marketplace and Home Assistant do. The Marketplace,
built into Home Assistant since 2026.11, replaced HACS but still uses HACS's catalog
([hacs/default](https://github.com/hacs/default)), `hacs.json` and the `hacs/action` validation.

All three run on pull requests and on pushes to `main` (not on pushes to other branches, so an open
pull request isn't tested twice). To test a branch without a pull request, use **Run workflow** on
the workflow's page in the Actions tab.

### Supported Home Assistant versions

The minimum Home Assistant version in `hacs.json` is the version the unit tests run against, and
the two move together. The Marketplace (and HACS on 2026.10 and older) doesn't offer a release to
installs older than that, so
declaring a version that isn't tested would promise support nobody has checked. This is the usual
convention for custom integrations; supporting older versions would need a CI job with its own
Python version and test-package pin.

The unit tests run against the Home Assistant version pinned by
`pytest-homeassistant-custom-component` in `pyproject.toml`. Each release of that package targets
exactly one Home Assistant release (0.13.375 is 2026.10.4). To move to a newer one:

1. Bump the pin in `pyproject.toml` and run `uv lock`, then `scripts/setup`.
2. Check the Home Assistant version it installed: `uv run python -c "import homeassistant.const as c; print(c.__version__)"`.
3. Run `scripts/test` and fix anything that broke.
4. Set `"homeassistant"` in `hacs.json` to that version's `.0` release (for example `2026.12.0`),
   and update the version under Prerequisites in the README to match.
5. Mention the new minimum in the release notes.

The Docker integration tests use the `stable` and `beta` images, so they cover what users will run
next; the minimum version is covered by the unit tests.

## Linting

```sh
scripts/lint          # check
scripts/lint --fix    # apply safe fixes and format
```

`ruff check` covers everything (`pyproject.toml` has the rules). `ruff format` is enforced for
`tests/`, `tests_integration/` and `mock_projector/` only; the integration keeps its existing style.

## Common changes

**Adding a projector model:** add it to `PROJECTOR_MODELS` in `const.py` with its inputs (names must
be keys of `SOURCE_STATES` and have a `src_<name>` command in `CMD_LIST`), and to the README's model
list.

**Adding a source:** add its code to `SOURCE_STATES` and its command to `CMD_LIST` (`const.py`), and
to `SOURCE_CODES` in `mock_projector/projector.py`. Take the code from the spec. The checksum byte is
the low byte of the sum of the command's bytes after the first.

**Changing what's stored in a config entry:** bump `MINOR_VERSION` in `config_flow.py` (or `VERSION`
if older code couldn't read the new format), add a step to `async_migrate_entry` in `__init__.py`,
and add a migration test to `tests/test_init.py`.

**Adding or changing UI text:** edit `translations/en.json` and see
[translations.md](translations.md#for-developers).

## Releasing

1. Update `version` in `custom_components/viewsonic_projector/manifest.json`.
2. Check that `"homeassistant"` in `hacs.json` matches the version the unit tests pin (see
   [Supported Home Assistant versions](#supported-home-assistant-versions)).
3. Merge to `main` with CI green.
4. Tag `vX.Y.Z` and publish a GitHub release with notes. A tag alone isn't enough: the Marketplace
   and HACS offer the latest published release, and `version` in `manifest.json` must match its tag.
   The manual install steps in the README also use the release download.
5. Expect a delay of up to about 10 hours before users see the update: the catalog data is rebuilt
   every 4 hours, and the Marketplace refreshes it every 6.

Mention in the notes anything that changes stored config (a migration), since rolling back to an
older version won't undo it, and any change to the minimum Home Assistant version.

## Troubleshooting

| Problem | Fix |
|---|---|
| `uv: command not found` | uv installs to `~/.local/bin`; add it to `PATH` or open a new shell. The scripts look there too. |
| A unit test fails with "A test tried to use socket" | It tried to reach an address other than 127.0.0.1; see [Unit tests](#unit-tests). |
| `scripts/develop`: address already in use | Something else is on 8123 (HA), 4661 (mock) or 18080 (mock control API), e.g. the Docker dev stack. |
| Integration tests: `permission denied` on the Docker socket | Add yourself to the `docker` group and log in again. |
| Native HA logs errors about ffmpeg, turbojpeg or pymicro-vad | Harmless; see [Without Docker](#without-docker). |
