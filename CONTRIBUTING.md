# Contributing

Contributions are welcome: bug reports, confirmations that a projector model works, fixes, features
and translations.

## Reporting a problem

[Open an issue](https://github.com/nfeuerhelm/ha-proj-viewsonic/issues/new) with:

- your projector model and Home Assistant version
- what you did, what you expected, and what happened
- debug logs, if you can: add this to `configuration.yaml`, restart, reproduce the problem, and copy
  the lines mentioning `viewsonic_projector` from Settings → System → Logs

  ```yaml
  logger:
    logs:
      custom_components.viewsonic_projector: debug
  ```

If the integration works with a model that isn't listed in the README, please open an issue to say
so, ideally with the inputs it has.

## Code changes

See the [developer guide](docs/development.md) to set up an environment, run Home Assistant with a
mock projector, and run the tests. In short:

```sh
scripts/setup              # once
scripts/develop            # try your change in Home Assistant
scripts/lint && scripts/test
scripts/test-integration   # needs Docker, or add --native
```

Before opening a pull request:

- Add or update tests for what you changed. `tests/` is the place for most changes.
- Run `scripts/lint` and `scripts/test`; CI also runs the integration tests.
- If you changed what's stored in a config entry, add a migration
  ([how](docs/development.md#common-changes)).
- If you changed UI text, edit `translations/en.json` and see
  [translations.md](docs/translations.md#for-developers).
- Update the README if users will notice the change.

## Translations

See the [translation guide](docs/translations.md). No programming needed.
