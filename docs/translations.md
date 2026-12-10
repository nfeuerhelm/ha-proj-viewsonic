# Translating the ViewSonic Projector integration

Thank you for helping! This guide explains which text can be translated, how to make a translation
file, and how to check it. You don't need to know Python.

## What can be translated

All the integration's text is in one file:
[`custom_components/viewsonic_projector/translations/en.json`](../custom_components/viewsonic_projector/translations/en.json).
Each language has its own copy, named after the language: `de.json` for German, `fr.json` for
French, and so on.

The file has three parts:

| Section | Where people see it |
|---|---|
| `config` | The form shown when adding the projector: title, description, field labels (`data`), help text under the fields (`data_description`), error messages (`error`) and why setup stopped (`abort`) |
| `options` | The form shown by **Configure** on an installed projector, and its error messages |
| `entity` | Names of the extra entities ("Connection", "Power status") and the states of Power status ("Warming up" and so on) |

Some things aren't in the file and stay as they are: projector model names (`px749-4k`), input
names (`HDMI1`, `USB-C`), and the media player's own name, which is whatever the user called the
projector.

## Making a translation

1. **Find your language code.** It's the code Home Assistant uses, such as `de`, `fr`, `es`, `nl`,
   `pt-BR`, `zh-Hans`. The full list is in
   [Home Assistant's frontend](https://github.com/home-assistant/frontend/blob/dev/src/translations/translationMetadata.json)
   (the keys of that file).
2. **Copy `en.json`** to `<code>.json` in the same folder, for example `translations/de.json`.
3. **Translate only the text on the right of each colon.** Leave everything on the left (the keys)
   exactly as it is.

   ```json
   "error": {
     "cannot_connect": "Verbindung zum Projektor fehlgeschlagen. ..."
   }
   ```

   - `cannot_connect` is a key: don't change it.
   - Keep anything in `{curly braces}` unchanged (there are none yet, but there may be later).
   - Keep `\"unknown\"` in the model help text as the English word: it's the name of an option in
     the model list, and that list isn't translated.
   - Keep the `\"` before and after quoted words: in this file, a quote mark inside text has to be
     written as `\"`.
4. **Leave out anything you don't want to translate.** Home Assistant shows the English text for any
   missing entry, so a partial translation is fine.

## Checking your file

The file has to be valid JSON. The usual mistakes are a missing comma between entries, a comma after
the last entry in a `{ }` block, or a plain `"` inside text. Any online JSON validator will spot
these.

If you have the development environment ([developer guide](development.md#setup)), this checks the
file against `en.json` too. It catches misspelled keys, empty text and changed placeholders:

```sh
scripts/test tests/test_translations.py
```

Otherwise, don't worry: the same check runs automatically when you open a pull request.

## Seeing it in Home Assistant

1. Copy your file into `custom_components/viewsonic_projector/translations/` on a Home Assistant
   install that has the integration.
2. Restart Home Assistant. It only reads translation files when it starts.
3. Choose your language under your user profile (click your name at the bottom left).
4. Open Settings → Devices & services → ViewSonic Projector to see the entities and the
   **Configure** form. **Add integration** shows the setup form.

## Sending it in

- **With a GitHub account:** open a pull request adding your file (GitHub lets you do this in the
  browser: open the `translations` folder, then **Add file → Create new file**).
- **Without one:** [open an issue](https://github.com/nfeuerhelm/ha-proj-viewsonic/issues/new) and
  attach the file or paste its contents.

When the English text changes later, the pull request that changes it says so, and translations
can be updated then. Until they are, Home Assistant keeps showing the old translation for changed
text, and English for new text.

## For developers

When you change UI text:

- Edit `en.json` only. Don't edit other languages beyond what's needed to keep them valid.
- If you **rename or remove a key**, remove or rename it in every translation file as well:
  `tests/test_translations.py` fails on keys that aren't in `en.json`.
- If you **change the meaning** of existing text, mention it in the pull request so translators know
  to update it. Old translations keep showing until they do.
- New error or abort codes in `config_flow.py` need text in `en.json`; the tests check that too.
- Entity names go under `entity.<platform>.<translation_key>.name`, matching the entity's
  `_attr_translation_key`. Icons go in `icons.json`, which isn't translated.
