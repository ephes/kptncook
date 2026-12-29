# Architecture

How the code is divided, and the plan of the December 2026 refactoring. Commands
and guarantees for users are in the [README](../README.md).

## Layers

| Layer | Modules | Responsibility |
| --- | --- | --- |
| Command line | `cli.py`, `setup.py`, `terminal_output.py` | Options, output and exit codes. Catches `UserFacingError` and prints its text. |
| Workflows | `services/workflows.py`, `services/mealie_sync.py` | One function per task: fetch, save, delete, export; the Mealie sync with its lock and receipts. Turns failed requests into short errors. |
| KptnCook | `api.py`, `http_client.py`, `http_errors.py`, `services/discovery.py` | Requests, checks and unwrapping of responses. |
| Store | `services/repository.py`, `repositories.py`, `filelock.py`, `durability.py` | The local JSON file, its lock, backup and atomic replacement. |
| Mealie | `mealie_models.py`, `mealie_conversion.py`, `mealie_organizers.py`, `mealie_step_images.py`, `mealie.py` | Data, conversion of a recipe without requests, matching of units, foods and tags, step images in instruction texts, and the API client that imports a recipe. |
| File exports | `paprika.py`, `tandoor.py`, `markdown_exporter.py`, `paprika_history.py` | One module per format. |
| Export rules | `exporter_utils.py`, `export_publication.py`, `image_download.py` | Texts and names taken from a recipe; safe file names, byte limits and publication without lost or replaced files; bounded image downloads. |
| Release | `release.py` | Changelog and version for a release, changed together or not at all. |

`RepositoryServiceError` is a `UserFacingError`, so store errors reach the command
line without being translated on the way.

## Refactoring plan, December 2026

Behavior, commands, options, environment variables, stored recipes and export
formats stay the same. Each step works on its own; the most useful comes first.

1. **Workflows: one path for each kind of error (done).** Eleven functions translated HTTP
   errors by hand, seven wrapped store errors, four selected a recipe by ID, and
   four commands repeated "show or save". A change to one was easy to miss in
   the others; the API key in tracebacks was such a case.
2. **Mealie: separate conversion, organizers and client (done).** `mealie.py` mixed the
   data models, the conversion of a recipe, the matching of units, foods and tags,
   and the HTTP client. The conversion needs no HTTP. The matching passed the same
   endpoint, model and name rule through six methods.
3. **Mealie sync: a module of its own (done).** Login, inventory, lock, import loop
   and receipts of the sync made up a third of `services/workflows.py` and shared
   almost nothing with the rest.
4. **Exports: separate recipe text from file publication (done).** `exporter_utils.py`
   held both. Paprika and Markdown also contained the same function for an
   ingredient line, and all three formats their own staging directory.

Left alone on purpose:

- `release.py` is long but has one job. Its steps depend on each other's order,
  so spreading them over files would make them harder to follow.
- `repositories.py` waits for a decision about the size limit and the storage
  format, and `tandoor.py` for one about a single file for all recipes instead of
  one file per recipe.
- The sync, the release and the store each open their lock file themselves. The
  checks look alike but differ in owner, mode and error texts.
