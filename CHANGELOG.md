Unreleased
==========

0.0.45 - 2026-12-29
===================

### Features
- The Dockerfile accepts a `KPTNCOOK_VERSION` build argument to install a
  specific kptncook version. Without it, the latest release is installed (#97).

### Fixes
- **Changed exit status:** `backup-favorites` lists favorites that KptnCook did
  not return and exits with status 1. Before, it reported success even when
  recipes were missing. The recipes it received are still saved, and a favorite
  saved by an earlier run does not count as missing. Scheduled backups can
  therefore fail where they reported success until now.
- `export-recipes-to-tandoor` writes files in the layout Tandoor's importer reads.
  Before, Tandoor could not read them: the recipe was not packed the way it
  expects, required fields were missing, and the ingredients were in a place it
  ignores. All ingredients are now on the first step, so the shopping list counts
  them once. The source link opens the recipe again. Export recipes again to get
  such files.
- `search-by-id` and the single-recipe exports accept links to recipe pages on
  `app.kptncook.com`, where KptnCook's shared links lead today. Before, they
  answered "Could not find recipe".
- Recipes are fetched in the language set with `KPTNCOOK_LANG`. Before, today's
  recipes, favorites and recipes saved by link or from a list always came in
  German, while headings and units followed the setting. Recipes that are already
  saved keep their language until they are fetched again.
- Exports without any saved recipe say that there was nothing to export. Before,
  they reported success, and Paprika's combined export wrote an empty file.
- When reading a large Mealie library takes too long, the sync error names the
  setting to raise, `MEALIE_INVENTORY_TIMEOUT_SECONDS`.
- Mealie imports set the number of servings the ingredient quantities are
  scaled to. Mealie 2.3 and later scale recipes from that number and showed the
  recipes as one serving, so the quantities looked too large. Recipes that were
  already imported do not change (#98).
- `save-todays-recipes` and `sync` always fetch today's recipes. Before, they
  silently skipped the fetch when any recipe, such as a favorite, had already
  been saved on the same day. They also print how many recipes were saved.
- `sync-with-mealie` and `sync` no longer refuse their own lock file on Windows,
  which reports no POSIX permissions. The other lock file checks still apply.
- Mealie imports state quantity 0 for ingredients without a quantity. Older
  Mealie versions (at least up to 3.0) showed these as "1 Salz". Recipes that
  were already imported do not change.
- `export-recipes-to-paprika --only-new` no longer records a recipe as exported
  when its cover download failed with a network or server error. The next
  `--only-new` run exports it again, with the cover if the download then works.
  Cover warnings name the recipe.
- Large collections export completely. Tandoor, Markdown and Paprika
  `--per-recipe` exports now apply the 100 MiB image and 256 MiB output
  allowances to each recipe instead of the whole run. Paprika's combined archive
  allows 1 GiB of images and 4 GiB of output; beyond that, the error points to
  `--per-recipe`.
- Mealie imports use an existing tag whose name differs only in spaces, hyphens,
  underscores or accents, such as `Main Dish` for KptnCook's `main_dish`. Before,
  every recipe with such a tag failed with HTTP 409 or 500. If Mealie refuses to
  create a tag, food or unit, the error names it.
- Step photos in Mealie before 3.27 no longer overwrite each other when KptnCook
  uses one file name for several steps. Recipes that were already imported do not
  change.
- Docker: Paprika and Tandoor exports are written to the mounted `/data`
  directory instead of being lost with the container. Rebuild the image. Recipes
  lost with `--only-new` still count as exported; the README's Docker section
  explains how to export them again.
- `kptncook setup --api-key` stores the given key in a new `.env`; before, the
  default key stayed. An existing key is still kept, and setup now says that it
  ignored the option.
- Errors from failed KptnCook requests no longer keep the original HTTP error as
  their cause. A traceback logged by a script that uses kptncook as a library
  showed the request URL with the API key. The CLI never printed it.
- Scripts that use kptncook as a library can import a Mealie recipe with
  `tags=None`. Before, `MealieApiClient.create_recipe` failed with a `TypeError`
  after it had already created missing units and foods. The CLI always sets a list.
- With `KPTNCOOK_LANG=en`, exports and Mealie imports name units in English, such
  as `2 tbsp olive oil` instead of `2 EL olive oil`. Amounts stay metric, and
  output in other languages does not change. Mealie gets the English units as new
  units if it does not have them yet; recipes that were already imported do not
  change.
- The first command after installation says that the new `.env` already holds the
  default API key and only asks to run the command again. Before, it asked for a
  key although none was missing.
- `list-recipes`, `ls` and `kptncook-today` say so when there are no recipes.
  Before, they printed nothing.
- Failed Mealie syncs name the setting to check: `MEALIE_URL` when it lacks `/api`,
  redirects or cannot be reached, otherwise the token, or the user name and
  password. Before, a wrong token ended as "HTTP 401 while contacting the server".
- When KptnCook refuses the access token, `backup-favorites`,
  `ingredients-popular` and `recipes-with-ingredients` say how to get a new one.
  A missing token gives the same advice.
- An export folder without write access, a full disk, a `KPTNCOOK_HOME` that
  cannot be created and an API URL with a query, fragment or user name end in a
  short error instead of a traceback.
- `search-by-id` and the single-recipe exports accept IDs and links with spaces
  around them.
- `kptncook setup` stores password manager commands that contain a backslash
  unchanged again. With python-dotenv 1.2.3 or newer, which new installations
  get, it doubled each backslash. Run `kptncook setup` again with the command
  options to correct a command stored that way.
- Paprika and Markdown exports follow redirects between KptnCook's image servers,
  as the Tandoor export and the Mealie import already did. Before, they left out
  the cover and step images of recipes whose image address redirects. Export such
  recipes again to get the images; with Paprika's `--only-new`, export them by ID.
- kptncook starts again after `pip install -U kptncook` in an environment with
  pydantic-settings older than 2.9. Before, pip kept the old version and every
  command ended with a `ModuleNotFoundError`; 0.0.43 and 0.0.44 are affected.
- The error about a missing API key names the command that adds the default key.
- The help of `search-by-id` and the exports explains the ID argument, and
  `kptncook help` shows the complete command name.

### Dependencies
- kptncook no longer installs `feedparser` and `jinja2`, which it did not use.
- Dependencies updated. kptncook now requires python-dotenv 1.2.3,
  pydantic-settings 2.9, pydantic 2.7, httpx 0.24 and pathvalidate 3, or newer.

### Documentation
- The README starts with the first steps: four commands that work without a
  KptnCook account. Commands can be copied as they are, without a leading `$`, and
  the full `.env` example works when pasted unchanged.
- The README says that there is no export of all KptnCook recipes and shows how
  to get chosen recipes into Tandoor through favorites or share links (asked in
  #96).

0.0.44 - 2026-12-15
===================

- Exported CLI functions now use ordinary Python defaults. In particular,
  direct calls to `delete_recipes` prompt before deleting by default.
  kptncook now requires Typer 0.16 or newer: older releases cannot register
  the annotated parameters or fail with current Click versions.
  `kptncook help <command>` and `kptncook help --all` also work with Typer
  releases that bundle their own Click.
- Markdown front matter includes per-serving nutrition. The README lists all CLI
  commands, and a successful recipe lookup prints its ID once.
- Updated the notebook development lock to nbconvert 7.17.2.
- Display titles, IDs, warnings and paths literally in CLI output, including
  the deletion confirmation preview and export results: no Rich markup, no
  line wrapping, and terminal control characters other than newlines,
  including tabs, appear as visible escapes such as `\x0d`.
- Filter locally saved recipes by displayed title with `list-recipes --title TEXT`
  or `ls --title TEXT`.
- Export one or all local recipes to Tandoor without downloading images using
  `export-recipes-to-tandoor --no-images`.
- `export-recipes-to-paprika --per-recipe` writes one `.paprikarecipes` file
  per recipe instead of one combined archive (proposed in #94).
- `export-recipes-to-paprika --only-new` skips recipes already exported by an
  earlier `--only-new` run, so re-imports no longer overwrite edits made in
  Paprika. The history is `paprika_exported.json` in the kptncook directory;
  delete it to start over. Exports without `--only-new` neither read nor write
  it (proposed in #94).

0.0.43 - 2026-12-09
===================

### Features
- `export-recipes-to-paprika --full-size-photos` also embeds each cover in
  `photos`/`photo_large`, as Paprika's own exports do, so Paprika keeps the
  full-resolution image instead of only a thumbnail. Opt-in because it doubles
  the image output counted against the batch output allowance, so roughly half
  as many recipes fit into one export.

### Security
- Update the notebook Mistune lock to 3.3.4 for CVE-2026-97698 and
  CVE-2026-97699, keeping the frozen runtime/development dependency audit clean.

### Refactoring
- Replace the `portalocker` dependency with a small standard-library lock helper
  (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows). Lock waits, busy
  messages and lock-file names are unchanged. A failed lock release still
  closes the lock file. The Mealie sync reports it as its cleanup warning;
  configuration writes and release preparation log a warning and keep their
  result or error; recipe repository writes raise the unlock failure as before.

### Fixes
- Encode recipe IDs as a single path segment in Markdown and Tandoor source
  links so slashes, query and fragment delimiters, and whitespace round-trip.
- Fix the first recipe save in a fresh `KPTNCOOK_HOME` on Windows when
  opening the drive root for directory sync reports “No such file or directory”
  ([#93](https://github.com/ephes/kptncook/issues/93)).
- Keep Paprika, Tandoor and Markdown file exports working on Windows. The
  unreleased same-directory publication below refused every export there with
  "Export publication requires directory-relative file operations." Platforms
  without directory-relative file operations now
  stage, link and sync the export by path in the destination directory,
  still staging exclusively and never overwriting an existing file
  ([#93](https://github.com/ephes/kptncook/issues/93)). Destination movement
  is detected only with directory-relative publication. Path-based
  publication leaves the export source in place; the exporters' own temporary
  directory, which already holds it, removes it afterwards.
- Make Paprika exports importable by Paprika 4, which refused them as an
  invalid file: recipe `uid`s are now stable uppercase UUIDs derived from the
  KptnCook ID, `photo_hash` is the uppercase SHA-256 of the cover image bytes,
  photo names are UUID-based, and the recipe `hash` is computed from the
  content (excluding the export time in `created`). `description` and
  `total_time` are now included as empty strings, and `image_url` is an empty
  string instead of `null`; `photo_large` stays `null` unless
  `--full-size-photos` is given.
  Migration: recipes imported into Paprika from earlier kptncook exports carry
  the old OID-based `uid`, so they appear once more as duplicates when a new
  export is imported. From then on, re-importing an export replaces the recipe
  in Paprika with the same `uid`, including edits made in Paprika.
- Paprika photo names keep only known image suffixes (`.jpg`, `.jpeg`, `.png`,
  `.webp`, `.gif`) and fall back to `.jpg` otherwise, so a cover name ending
  in a lone dot no longer yields a name and hash that differ by Python version.
- Stage, link and sync exports in the same open directory where the platform
  supports directory-relative file operations. Report destination movement
  after linking and preserve the export in the original directory.
- Abort export publication if the source changes during the copy and preserve
  a source replacement encountered during post-publication cleanup.
- Preserve the previous recovery backup when a save batch matches the current
  recipe store. Save counts include recipes already present in the store.
- Report confirmed Mealie creations, failed attempts and any unverified import
  when Ctrl-C interrupts a sync, preserving the interrupt.
- Reject unpaired Unicode surrogates in recipe keys and values before
  repository writes or file exports.
- Refuse nonfinite numbers in nested recipe data on repository reads and before
  writes can replace the recipe store or rotate its recovery backup.
- Omit unnamed Tandoor main ingredients and empty ingredient groups, and log
  the source row and recipe ID for each omission.
- Preserve the Paprika archive receipt or original export error when temporary
  staging cleanup fails, and log a cleanup warning.
- Verify recipe store and backup staging file ownership before replacement
  or cleanup, preserving substituted files.
- Abort incomplete recipe backup staging writes before replacing the recovery
  backup or primary store.
- Skip malformed recipe summary ID values and use valid sibling aliases when
  building recipe search payloads.
- Reject malformed identifiers on recognized recipe share routes and report
  the invalid link in the CLI.
- Use the final path identifier in recognized KptnCook recipe share URLs,
  including mobile links with short slugs.
- Find recipes under later discovery aliases when an earlier list is empty in
  the same nested wrapper.
- Warn when a Mealie PATCH response fails to confirm step image attachments,
  preserving the imported recipe without replaying the PATCH.
- Use downloaded image signatures for Mealie step asset extensions and
  multipart filenames, skipping unsupported images with a warning.
- Enforce Mealie inventory deadlines while streaming pages and sync details,
  closing expired responses before any sync writes.
- Share one Mealie sync inventory deadline from the first recipe page through
  the last detail read.
- Attempt each KptnCook recipe ID at most once per Mealie sync, keeping failed
  or unknown outcomes separate from confirmed creations.
- Stream Mealie inventory pages with per-page and cumulative byte limits,
  refusing oversized listings before they can drive creates.
- Refuse incomplete sibling staging copies before publishing recipe exports,
  preserving existing files.
- Abort recipe archive export on incomplete ZIP writes, including exports
  without a batch budget. Paprika's budgeted gzip members use the same check.
- Refuse incomplete recipe store staging writes and preserve both the current
  store and its recovery backup.
- Stop configuration updates when the initial `.env` staging write is incomplete,
  preserving the previous file.
- Try the recipe cover when the final step image is unusable in Markdown
  exports. Each distinct image is tried once within the shared batch allowance.
- Use the downloaded JPEG, PNG or WebP signature for Markdown image filenames
  and omit images with unrecognized signatures.
- Index Mealie organizer IDs per matching name to avoid repeated scans of large
  duplicate-name inventories.
- Refuse short Markdown image and note staging writes, preserving completed
  exports and cleaning up the failed recipe's image.
- Require a confirmed Mealie unit, food or tag ID before archive import. Check
  the inventory once if the create reply omits the ID.
- Set the Mealie cover extension from the downloaded JPEG, PNG or WebP
  signature and skip covers with unrecognized formats.
- Deduplicate normalized Markdown recipe tags while keeping their display order.
- Write an empty YAML tag list in Markdown exports when no display tags remain.
- Recover interrupted release preparation on retry and preserve conflicting edits.
- Sync release file directories after renames and report uncertain durability.
- Reject incomplete release staging and changelog recovery writes.
- Verify final export links after a filesystem error and keep Markdown assets
  when note publication cannot be confirmed.
- Preserve recipe image transfer results and report response and client close
  failures separately.
- Refuse recipe image bodies whose declared size exceeds the remaining export
  asset allowance before downloading them.
- Report oversized integers rejected by the recipe repository JSON decoder as
  invalid JSON without exposing the value.
- Recheck the recipe repository writer lock before publishing the backup and
  primary, and stop publication when the lock has been replaced.
- Close the recipe repository lock descriptor if stream setup fails and report
  the original failure as a repository lock error.
- Reject incomplete recipe repository reads before parsing JSON, while
  preserving complete snapshots across atomic replacement.
- Use one settings snapshot per Mealie recipe conversion, including translations,
  ingredient grouping and image URL preparation.
- Omit local exception messages from Mealie batch sync results and logs while
  retaining the exception class and recipe identity.
- Reject short dotenv reads and detected in-place edits before parsing and
  preserve complete reads across atomic replacement.
- Skip the permission fix-up on dotenv files that are already owner-only, so
  writers do not touch a freshly published file that readers may be checking.
- Retry a settings load whose failure was superseded by a cache clear, or
  return the settings already cached by another caller.
- Prevent in-flight settings loads from republishing values after a cache clear.
- Apply the regular-file and 64 KiB UTF-8 checks to runtime dotenv reads.
- Preserve the changelog's line-ending style during release preparation.
- Keep the Mealie sync receipt or original error when local lock release fails.
- Preserve the favorites backup receipt or the original backup error when
  logging a client cleanup warning fails.
- Keep the original error when a recipe or discovery read and client close
  both fail. Report standalone close failures with a short CLI error.
- Keep the `search-by-id` receipt or its original error when closing the
  KptnCook client fails.
- Show discovery list and popular ingredient IDs from later aliases when a
  preferred alias resolves to null.
- Show discovery lists and quick-search entries from the first nonempty alias
  in the same response object, even when an earlier alias is empty.
- Apply the 365-day duration limit to both step timer endpoints during recipe
  validation.
- Recover recipe labels and step units from later legacy variants when an
  earlier variant has no usable translation.
- Bound release metadata reads to regular files of at most 1 MiB in release
  preparation and notes generation.
- Recover from Ctrl-C during release preparation by restoring the changelog
  after a partial publication and keeping both files after a completed one.
- Reject incompatible popular ingredient responses with a short error while
  accepting empty lists and supported wrappers.
- Translate unreadable discovery screen replies to the standard user-facing
  response error in the discovery workflow.
- Preserve a valid KptnCook access token or the original login error when
  closing the login client fails.
- Continue Mealie sync and retain its created count, recipe failures and cleanup
  warning if a logging handler fails.
- Skip empty recipe image responses and responses with invalid, oversized, or
  mismatched declared lengths while retaining the recipe text.
- Connect directly to allowed recipe image hosts and ignore HTTPX proxy and CA
  settings from the environment.
- Preserve first-occurrence source tag order when substituting Mealie tag IDs
  for archive imports.
- Keep the Mealie import receipt and continue with later step images when
  logging an optional media warning fails.
- Sync the recipe store's parent directory links before the first publication,
  including when retrying in a directory created by a failed attempt.
  Unreadable pre-existing ancestors, such as traverse-only home directories,
  are skipped.
- Preserve the directory sync outcome when closing its read-only descriptor
  fails after publishing a file.
- Derive the API request's Host header from the admitted URL, overriding
  caller-provided Host values and injected HTTPX defaults.
- Preserve the operation error when an owned HTTP client also fails to close,
  and log a short cleanup warning without exception details.
- Keep published Markdown notes and images in the export receipt when staging
  directory cleanup fails, and continue the batch with a separate warning.
- Serialize direct repository backups with writes so an older snapshot cannot
  overwrite a writer's newer recovery backup.
- Return valid stored recipes even when logging a skipped row fails.
- Reject conflicting labels for the same ingredient group key, preserving group
  order for overrides and repeated identical labels.
- Report malformed responses for today's recipe list as short errors and stop
  sync before writing to the recipe store.
- Preserve saved favorites backup counts and primary errors when client cleanup
  fails, with a short warning that omits exception details.
- Refuse unsupported dailies response envelopes and whole lists containing
  non-object entries. Continue accepting empty recipe lists.
- Use one local import date per resolved search response, even across midnight.
- Deduplicate exact Tandoor keyword names across the default keyword, active
  tags, and recipe type while preserving first-seen order.
- Keep a published Tandoor archive in the export receipt and warn if temporary
  directory cleanup fails.
- Use the batch start date in every Markdown note, even when export crosses
  midnight.
- Encode Markdown notes once and stage the same UTF-8 bytes charged to the
  output allowance.
- Save guided setup's password-manager command overrides together and use the
  saved command pair when retrieving credentials.
- Preserve an API key initialized by a concurrent guided setup and report when
  the key is already set.
- Preserve export results and Markdown image references when a cleanup warning
  cannot be logged.
- Skip partial and other unexpected image responses before reading or staging
  image bytes, preserving the recipe text.
- Stage the legacy Paprika archive and its sidecars before replacing any
  output, preserving the previous bundle when preparation fails.
- Skip blank translations when choosing discovery list titles and quick-search
  labels so populated fallback translations can be shown.
- Skip blank quick-search aliases so later populated labels can be shown, and
  omit quick-search entries with no usable label.
- Refuse discovery screens with Unicode surrogate code points in displayed
  fields before formatting, with a short error.
- Refuse API base URLs with a query or fragment before sending requests and
  preserve reverse-proxy path prefixes when building Mealie endpoints.
- Refuse nonfinite numbers, including float overflow, in Mealie control replies
  before using them for follow-up writes or accepting an update receipt.
- Skip whitespace-only recipe translations during language fallback and retain
  surrounding whitespace on the chosen text.
- Refuse recipe batches with Unicode surrogate code points in keys or values
  before building recipe models or starting an export.
- Apply explicit wrapper timeouts to borrowed HTTPX clients while preserving
  per-request overrides and inherited timeouts when the wrapper has no policy.
- Resolve missing recipe query defaults from one settings snapshot per request.
- Read the configured API key immediately before guided login and refuse to save
  the resulting access token if the key changes before publication.
- Refuse credential updates whose serialized configuration exceeds 64 KiB,
  preserving the previous readable file and its permissions.
- Charge actual path-backed ZIP member bytes before compression and discard the
  staged archive when a growing file exhausts the output-work allowance.
- Stop consuming a Markdown recipe iterable as soon as it exceeds the batch
  count limit, before creating export directories or downloading images.
- Use the recipe cover in Markdown exports when the final step has no image URL.
- Sync the Markdown asset directory after rolling back an asset for a failed
  note and warn about uncertain cleanup while preserving the note failure.

0.0.42 - 2026-11-17
===================

### Security
- Report failed KptnCook requests in `kptncook-today`, `save-todays-recipes` and
  `sync` as short status/category errors instead of tracebacks that printed the
  request URL with the `kptnkey`; the CLI boundary also turns any other
  unhandled HTTP error into a value-free message. Disable traceback locals for
  both Typer apps, since Typer up to at least 0.16 shows them by default, and
  require `typer >= 0.6`, the first release that accepts that setting.

0.0.41 - 2026-11-17
===================

### Tests
- Add an offline composed export journey covering reordered ingredient groups,
  localized labels, duplicate IDs, serving counts and step associations through
  native Mealie ZIP import and Tandoor, Paprika and Markdown file exports.

### Fixes
- Bound file publication to 16 sequential and four random no-clobber names, with
  an actionable refusal after 20 collisions and unchanged durability receipts.
- Limit each file-export batch to 100 MiB of received assets and 256 MiB of
  cumulative output work, charging before retention/writes and preserving
  completed exports on refusal. Paprika reports all staged recipes as unpublished
  until its single archive completes; no partial final archive is exposed.
- Preserve small nonzero ingredient amounts and all admitted decimal places in
  Markdown/Paprika, and share nonempty ingredient-title fallback across file
  exporters so empty translations cannot hide a resolvable food name.
- Retain Tandoor and Markdown partial-batch receipts in library errors and CLI
  diagnostics: completed notes/archives/assets, failed recipe, untouched count
  and separately identified durability-uncertain current publications.
- Sync the credential file's parent with the shared portability policy. Report
  uncertain durability after publication in setup, token refresh and first-run
  scaffolding, preserving complete private credentials without exposing values.
- Keep settings diagnostics bounded and free of rejected credential values and
  validator context; hide inputs in validation exception formatting and avoid
  retaining raw validation errors in user-facing exception chains.
- Preserve completed Mealie sync counts and primary failures when closing the
  client fails; report a separate cleanup warning without rollback or replay.
- Deduplicate large delete selections with linear membership work, preserving
  preview order, diagnostics and confirmed-record comparison.
- Bind archive receipt slugs to fetched recipe slugs and valid server IDs before
  media writes; preserve imported identity after mismatched step PATCH replies.
- Retire cached organizer inventories after recipe creation failures so later
  independent recipes refresh stale IDs, without replaying an ambiguous import.
- Reject ambiguous source API JSON members and nonfinite constants before token,
  recipe and discovery interpretation, with private fixed decoder diagnostics.
- Bound recipe counts, per-recipe nesting, value/key work and text, and batch
  totals sized to the 64 MiB store limit before source and restored recipe model
  construction; refuse whole batches on overflow.
- Bound discovery-screen leaf lists to 4,096 combined raw entries and 262,144
  output text characters before summary construction; refuse the whole screen
  on overflow without partial results.
- Filter stored OID/UID identities before constructing full recipe models for
  selected lookups and exports. Read one raw snapshot, retain matching invalid
  record positions and duplicate-selection errors, and leave unrelated recipe
  diagnostics to full listings/exports.
- Compare deletion selections with their previewed store records under the writer
  lock. Refuse changed selections atomically, including with `--force`, while
  preserving unrelated updates and idempotent missing-ID handling.
- Keep ingredient grouping membership work linear while preserving configured and
  first-seen group order. Expand repeated Mealie step ingredient IDs only once,
  preserving every distinct row reference without repeated temporary lists.
- Escape source HTML metacharacters in Markdown, Tandoor and Mealie step text
  before inserting timer representations; preserve plain-text Paprika directions.
  Escaping covers whole steps, including source code spans (documented limitation).
- Sync export directories after final links and Markdown asset directories before
  publishing their referring notes. Report uncertain durability after publication
  without deleting visible notes or their assets.
- Keep complete comma-separated ingredient preparation notes in Mealie payloads.
- Limit legacy Paprika helper archives to exactly the requested recipe members,
  preserving unrelated files when reusing an export directory.
- Report real repository directory-sync failures with accurate publication
  outcomes; block primary replacement on backup failure and preserve visible
  data after a late failure with uncertain durability.
- Fence network refresh publication against pre-fetch local records under the
  writer lock; refuse entire conflicting batches while merging disjoint IDs.
- Refuse duplicate members in local store JSON before model validation, including
  escaped keys, without exposing source values or changing recovery snapshots.
- Bound repository writer lock admission to 30 seconds; report busy contention
  and retain stable lock identity checks and read-only access.
- Update the notebook Tornado lock to 6.6.1 for CVE-2026-126347, keeping the
  frozen runtime/development dependency audit clean.
- Refuse duplicate members in Mealie control JSON, including nested and escaped
  identity/instruction keys, with value-free domain errors before follow-ups.
- Bound discovery-screen searches with iterative depth/work admission and cycle
  detection; refuse malformed screens without rendering a partial listing.
- Admit Mealie sync locks without following links or blocking on special files;
  require a private regular single-link inode and verify its name after locking.
- Re-read Mealie recipe identity and complete instructions after step asset
  uploads; skip stale enrichment instead of overwriting concurrent edits.
- Serialize release preparations with a bounded stable lock, verify source
  generations before publication, and preserve competing changelog edits with
  a named recovery copy when compensation conflicts.
- Bind release version edits to TOML `project.version`, preserving surrounding
  text/comments and refusing unsupported layouts before changing either file.
- Keep API client requests on their configured origin, reject URL userinfo,
  and disable automatic redirects even on injected HTTPX pools so credentials
  cannot be forwarded to a second origin.
- Validate returned and directly supplied auth tokens before persistence or
  client state changes: 1–8,192 visible ASCII characters, unchanged on success.
  Preserve previous credentials/cache on refusal; blank optional configured
  KptnCook tokens remain unset.
- Bound iterative favorites/discovery envelope searches to 16 dictionary levels
  and 4,096 visited-value/key-probe operations, with cycle detection and no
  backup writes on refusal; preserve list precedence and empty-list behavior.
- Admit credential lock files without following links or blocking on special
  files; require a regular single-link file and recheck its named identity
  after acquisition, preserving resolved `.env` symlinks.
- Limit setup and credential-update reads to regular UTF-8 files of at most
  64 KiB; refuse corrupt or unreadable sources without replacing credentials.
- Bound competing credential-writer lock waits to 30 seconds and release
  handles on timeout or interruption; retry after the current writer finishes.
- Report refused stored tokens, login replies and recipe-list envelopes as
  short value-free CLI errors instead of tracebacks; `kptncook-access-token`
  logs in without the stored token so it can replace an invalid one. Guided
  setup reports a busy configuration once instead of waiting a second time.
- Close the guided setup authentication client on success and every failure,
  including malformed replies; save only a complete nonempty string token and
  preserve prior credentials when acquisition fails.
- Refuse nonfinite scaled ingredient quantities during recipe admission and
  export preflight, including step ingredients and Markdown serving overrides;
  preserve existing exports and ordinary zero/missing/fractional quantities.
- Bind recovery backups to the bounded primary snapshot read for each mutation;
  refuse changed source generations before publication instead of reopening an
  unchecked source path. Direct backup calls use the same file admission.
  Read-only access keeps returning the complete generation it opened while a
  cooperating writer atomically replaces the store.
- Admit repository mutation locks through nonblocking, no-follow descriptor opens;
  refuse special files and replaced lock identities without changing store or backup.
- Preserve unresolved `<timer>` instructions and punctuation in every export,
  including when a timer entry exists but contains no duration. Markdown,
  Tandoor and Mealie write them as a visible `` `<timer>` `` code span.
- Limit title-derived export filenames to 240 UTF-8 bytes, reserving space for
  complete ID/counter suffixes and extensions while keeping no-clobber publication.
  Retain full titles in recipe content, including Markdown's `title` front matter.
- Validate discovery list types and opaque list IDs consistently in the CLI and
  public client before authenticated requests; percent-encode admitted IDs.
- Refuse cyclic or overdeep recipe identifier wrappers with a bounded error
  before resolution or favorites backup writes, retaining supported shapes.
- Resolve share URLs from streamed headers only, close unused bodies, and refuse
  replies observed after the 15-second acquisition budget before recipe lookup.
- Bound competing Mealie sync lock waits to 30 seconds. Busy/interrupted runs
  close the client without reading or writing recipes; a later sync can retry.
  Locking failures other than contention are reported as lock errors, not busy.

0.0.40 - 2026-11-13
===================

### Security
- Update locked notebook dependency SoupSieve from 2.9 to 4.1 for
  CVE-2026-126190, retaining Beautiful Soup 4.14.3. Notebook tooling now requires
  Python 3.11.5+ to match SoupSieve; the recipe client still supports Python 3.10+.
  Cover ordinary selectors and deeply nested HTML with a bounded regression test.
- Redact secrets in httpx and httpcore log records. When logging is enabled,
  httpx's `HTTP Request: GET <url>` lines carried the `kptnkey` of KptnCook
  API and image URLs. Query values such as `kptnkey`, `token` and `api_key`,
  credentials in URLs and the values of headers such as `Authorization`,
  `Token` and `Cookie` are now replaced with `[REDACTED]` before any handler
  sees the record. Requests are unchanged.

### Documentation
- Add the `just clean-build` and `uv build` steps before `uv publish` to the
  release process, so a release never re-uploads the previous version's files.

0.0.39 - 2026-11-09
===================

### Fixes
- Allow recipe images on `images.kptncook.com` by default again. Since 0.0.38
  they were skipped as "not on an allowed image host", so Mealie imports and
  exports lost their images unless the host was added to
  `KPTNCOOK_IMAGE_HOSTS` (#91, thanks @roundabout5150).

0.0.38 - 2026-11-08
===================

### Tests
- Cover discovery and popular-ingredient CLI output, ingredient/onboarding
  selection and explicit saves, and Paprika/Tandoor/Markdown command dispatch,
  destinations, repository warnings and failure exits with synthetic workflows.
  Keep output assertions independent of terminal width and error coloring.

### Security
- Attach the KptnCook API key only to HTTPS image URLs on KptnCook's image CDN
  or a host listed in the new `KPTNCOOK_IMAGE_HOSTS` setting, and check every
  redirect target before requesting it. Images from other recipe URLs are
  skipped without logging the URL or key. Mealie covers are now downloaded by
  kptncook and uploaded, instead of asking Mealie to fetch the keyed URL.
- Audit the frozen runtime and development graph in CI with pinned pip-audit;
  document the identical local command and coverage.
- Refresh notebook/build tooling to setuptools 84.2.1 and Tornado 6.6.
  JupyterLab now installs on Python 3.11+ because the fixed Tornado drops 3.10;
  the recipe client and other development tools retain Python 3.10 support.

### Fixes
- Require every Mealie recipe detail read during sync to match its inventory
  row's server ID and requested slug. A mismatched or concurrently renamed
  recipe stops the sync before any write instead of silently replacing an
  imported identity and creating a duplicate.
- Refuse a recipe whose unit, food or tag name matches several existing Mealie
  organizers with different IDs (for example tags `Vegan` and `vegan`) before
  any write, instead of silently picking one by server order.
- Read Mealie's unit, food and tag inventories once per sync and reuse them,
  updated with this sync's own creates, instead of rereading every inventory
  for every created recipe.
- Publish complete export archives and Markdown notes atomically without
  overwriting existing files; finish Markdown assets before publishing notes.
  Fail safely if the destination filesystem does not support hard links.
- Serialize and compress Paprika exports one recipe at a time instead of
  retaining all cover images and recipe JSON in memory.
- Refuse repository writes exceeding the shared 64 MiB UTF-8 read limit before
  updating the primary or backup; retain both snapshots and explain recovery.
- Validate whole-recipe durations as strict nonnegative integer minutes, capped
  at 365 days; preserve unknown cooking time and explicit zero across exporters,
  including Paprika.
- Validate Mealie slugs before authenticated recipe routes and require unique,
  exact instruction correspondence before attaching step images; retain imported
  text and omit ambiguous optional media with a bounded warning.
- Limit shared HTTP diagnostics to status/action, static transport categories
  and allowlisted bounded JSON details; omit credential-bearing exceptions and
  arbitrary bodies, and escape error markup at CLI/setup boundaries.
- Preflight portable recipe-ID filename components before any local export
  write; retain Paprika text recipes when covers are missing or ambiguous.
- Compose authenticated image queries correctly and export Markdown images as
  bounded local relative assets, omitting unavailable images without exposing
  API keys or signed URLs in notes or asset filenames.
- Normalize recipe aliases on copied mappings, leaving caller-owned payloads
  unchanged even after failed validation; prefer the configured language across
  recipe text in all exporters with a consistent fallback order.
- Reject non-finite ingredient quantities, invalid timer bounds/ranges and
  nonpositive or coerced serving counts at model admission; retain max-only
  and ranged timers in Markdown.
- Bound regular-file store reads to 64 MiB, refuse corrupt UTF-8 through the
  repository/service error boundary, and deduplicate library deletion requests.
- Resolve local single-recipe Paprika, Tandoor and Markdown exports by stored
  short UID as well as OID, preserving missing/ambiguous selection errors.
- Preserve explicit portion counts across all exporters, with a two-portion
  fallback.
- Quote Markdown front-matter strings so tags and URLs retain punctuation and
  newlines without changing YAML structure.
- Close workflow-owned KptnCook clients after login, today/dailies, discovery,
  onboarding, ingredient queries and recipe search, including processing failures.
- Scale ingredient quantities in every exporter to the serving count it writes.
  KptnCook stores quantities per serving, so Paprika, Tandoor, Mealie and
  Markdown exports listed single-serving amounts under two (or the fixed)
  portions. Batch recipes such as cookies now list the whole batch, and
  `export-recipes-to-markdown --servings N` picks the Markdown serving count
  for standard recipes (thanks @lursyy).
- Bound Mealie inventory acquisition to a configurable elapsed budget (120 seconds
  by default, up to 86400 for large libraries) across pages
  and sync detail reads; cap request timeouts by the remaining budget and refuse
  late inventories before remote creates.
- Refuse duplicate stored/incoming OIDs, including identical duplicates, before
  ambiguous mutations; preserve main and backup bytes on refusal.
- Use the established portable repository lock backend and refuse writes on
  locking failure instead of silently running without ownership.
- Encode Mealie media URL path components and escape image attributes while
  retaining instruction markup; omit signed image URLs from conversion logs.
- Serialize same-user Mealie syncs per canonical target across inventory/create;
  release ownership on failure and fail closed when locking is unavailable.
- Reconcile explicit organizer uniqueness conflicts with one read and an
  unambiguous existing ID, without retrying POSTs or accepting unrelated errors.
- Require complete validated Mealie recipe inventories before sync writes; reject
  invalid rows and inconsistent/repeated pagination within finite page/item limits.
- Close factory-owned clients after failed Mealie authentication and on every
  sync/favorites-backup exit; retain caller ownership of healthy factory clients.
- Validate Mealie organizer page shapes and login tokens before consuming replies;
  preserve existing authorization after malformed login responses.
- Use consistent dotenv parsing in setup/runtime and quote saved values, updating
  spaced/export assignments while retaining unrelated comments and keys.
- Serialize cooperating configuration writers, including scaffolding and symlink
  targets, so concurrent key updates preserve each other.
- Bound Paprika, Tandoor, and Mealie image downloads to 10 MiB and a 60-second
  total deadline; skip failed images while preserving recipe text and cleanup.
- Recipe OIDs require exactly 24 ASCII hexadecimal characters; pasted OID URLs
  accept query strings and fragments while preserving short UID precedence.

0.0.37 - 2026-10-29
===================

### Documentation
- Add a README disclaimer: the tool is unofficial and not affiliated with
  KptnCook, uses an undocumented API, and is meant for personal use.

### Developer Experience
- `uv sync`, `uv run`, and `just check` work again when uv picks Python 3.15.
  The lock now has `rpds-py` 2026.9.1 (via jupyterlab → jsonschema) and
  `pydantic` 2.14.1 / `pydantic-core` 2.50.1, which ship 3.15 wheels, so these
  no longer fall back to source builds that failed. `cffi`, `librt`,
  `markupsafe`, and `pywinpty` were also updated to releases with 3.15 wheels.
  Python 3.10 keeps `rpds-py` 0.30.0. Lock-only change: the supported Python
  range (`>=3.10`) and the package's dependency ranges are unchanged.

0.0.36 - 2026-10-27
===================

### Breaking changes
- Remove `kptncook dailies --subscribed`. The client no longer sends
  `isSubscribed=true`; `KptnCookClient.list_dailies()` and the dailies
  workflow accept only `is_subscribed=False` or `None` and raise
  `ValueError` for `True`. `--not-subscribed` (sends `isSubscribed=false`, as
  the free app does) and the default (parameter omitted) are unchanged.
  Scripts that pass `--subscribed` now fail with a usage error.

### Security
- Update the locked certifi CA bundle to 2026.10.19 for the eMudhra/emSign CA compromise
  ([GHSA-6q48-6c7w-9gw2](https://github.com/certifi/python-certifi/security/advisories/GHSA-6q48-6c7w-9gw2)).
  Lock-only change; re-sync environments created from the lock.

### Fixes
- Paprika exports preserve JSON text faithfully and clean up temporary archive
  files on success and failure, without silently omitting serialization errors.
- Reject malformed incoming and stored identifiers with bounded repository errors, preserving
  primary and backup files during refused mutations.
- Release preparation validates both files before atomic replacement and restores
  the changelog if updating pyproject fails.
- Markdown exports preserve existing files and manual notes across invocations,
  appending the recipe id and then a counter and creating files exclusively.
- Repository recovery backups are flushed, fsynced and atomically replaced.
  Backup I/O failures preserve both existing files and report a repository error.

0.0.35 - 2026-10-09
===================

### Fixes
- #72 `sync-with-mealie` no longer creates duplicate recipes. Recipes are
  imported through Mealie's native ZIP endpoint (v1 and v2/v3), avoiding
  orphaned skeletons and supporting distinct KptnCook recipes with the same
  title. Preserve Mealie's assigned names and slugs, and leave ambiguous
  network outcomes for the next identity-based sync to resolve instead of
  deleting a potentially successful import. A Mealie version that does not
  report a release number (such as a development build) uses the v2/v3 import
  route. Reported by @joshinils, fixed by @drachenbach in #90.
- #90 Keep cover and step images as best-effort follow-ups, patching only step
  instructions rather than overwriting the imported recipe.
- #90 Report Mealie sync failures in CLI output and exit with a nonzero status,
  including name-collision errors previously treated as successful duplicates.
- The `.env` file is now written atomically and owner-only. `kptncook setup`,
  `kptncook kptncook-access-token` and the first-run scaffold used to truncate
  the file and rewrite it in place, then `chmod 0600` it: a crash or full disk
  in between left `.env` empty or partial (losing the Mealie password and API
  key stored there), and a newly created file was readable by other users
  until the `chmod`. The new content now goes to a 0600 temporary file in the
  same directory, which is fsynced and moved over `.env`, so the old file stays
  intact if the write fails. A symlinked `.env` keeps its link, and an
  unreadable `.env` is no longer replaced by one holding a single key.
- Paprika and Tandoor exports no longer overwrite existing files. Two recipes
  with the same title used to export to the same file name, so the second
  silently replaced the first (and any earlier export of that name was lost).
  The exporters now append the recipe id, then a counter, until the name is
  free, and report the names actually written.

### Security
- Refresh vulnerable locked dependencies flagged by `pip-audit`: anyio 4.14.2,
  bleach 6.4.0, click 8.3.3, idna 3.15, jupyter-server 2.21.0, jupyterlab
  4.5.11, mistune 3.3.3, nbconvert 7.17.1, pydantic-settings 2.14.2, pygments
  2.20.0, pytest 9.0.3, python-dotenv 1.2.2, requests 2.33.0, soupsieve 2.9.0,
  tornado 6.5.9 and urllib3 2.8.0.

0.0.34 - 2026-06-16
===================

### Fixes
- #87 Make guided setup reachable from the Docker entrypoint by exposing it as
  the `kptncook setup` subcommand (the standalone `kptncook-setup` command still
  works), and update the missing-configuration message to point at it (reported
  by @SimonBard).
- #87 Honor `KPTNCOOK_HOME` when locating the `.env` file so the config is read
  from and written to the same directory as the rest of kptncook's data. In the
  Docker image (`KPTNCOOK_HOME=/data`) the `.env` now lives in the mounted
  volume instead of an ephemeral `~/.kptncook/.env`.

0.0.33 - 2026-06-02
===================

### Features
- #85 Add a `export-recipes-to-markdown` command that writes one Markdown file
  per recipe (YAML front matter, ingredients, and instructions) to an
  `export_md` directory under the kptncook home. Section headings and image alt
  text are localized via `KPTNCOOK_LANG`, `<timer>` placeholders in steps are
  resolved to their durations, and the canned "mise en place" prep step is
  skipped (thanks @lursyy).

### Developer Experience
- Replace the project-local lines-of-code implementation with a `slopscope`
  backed `just loc` recipe during the `slopscope` pre-release phase, preserving
  `cloc` semantics when available while no longer counting the removed local
  counter implementation itself (51 files and 6867 code lines before migration,
  50 files and 6437 code lines after migration).

0.0.32 - 2026-04-28
===================

### Fixes
- #83 Fix Tandoor exports to use Tandoor's working/waiting time fields and
  keyword object payloads, and skip unnamed step ingredients that Tandoor
  rejects (thanks @brindor).

0.0.31 - 2026-04-26
===================

### Documentation
- Add a maintenance disclosure explaining that the repository is maintained
  primarily through coding-agent workflows under maintainer review.
- Document installing git hooks with `prek` and add a `just update-hooks`
  helper for refreshing hook revisions.

### Developer Experience
- Replace the `pre-commit` development dependency with `prek`, keeping the
  existing `.pre-commit-config.yaml` hook configuration and refreshing hook
  revisions, including the resulting hook-driven cleanup.

### Fixes
- #82 Treat missing or empty KptnCook `authorComment` fields as optional so
  older stored recipes are no longer skipped during sync and export workflows
  (thanks @TheZargs).

0.0.30 - 2026-04-06
===================

### Developer Experience
- Add `just check` command that runs lint, typecheck, and tests in one step.
- Add `just loc` command for Rich-formatted lines-of-code summary with area and
  directory breakdowns (uses cloc with Python fallback).
- Add GitHub Actions CI to run `just lint`, `just typecheck`, and `just test`
  on pushes and pull requests.
- Add release helper commands to prepare changelog/version updates, print
  release notes, and draft GitHub releases from the changelog.

### Refactoring
- Split CLI wiring and workflow/repository/error helpers out of
  `src/kptncook/__init__.py` into dedicated modules, keeping `__init__.py` as a
  thin entrypoint/export surface.
- Derive `kptncook.__version__` from package metadata so `pyproject.toml` is the
  single version source of truth.
- Replace import-time settings validation with a lazy `get_settings()` boundary
  so runtime modules can be imported safely and config errors are rendered at
  the CLI boundary instead of during import.
- Normalize the KptnCook and Mealie HTTP clients around explicit request
  methods, persistent `httpx.Client` instances, and bounded timeout defaults.
- Surface invalid stored recipe entries as explicit warnings in repository-backed
  workflows instead of silently skipping them.
- Make repository writes atomic with temp-file replacement, preserved backups,
  and lightweight advisory locking for concurrent writers on POSIX platforms.

### Documentation
- Update the README release process to bump the package version in one place and
  note that CI runs the standard local quality gates.
- Document that `kptncook-access-token` now saves the token into `~/.kptncook/.env`,
  that `.env` writes are permission-hardened where supported, and that password-manager
  commands run through the local shell and must be trusted.
- Document the new `just release-prepare`, `just release-notes`, and
  `just release-draft` workflow in the README release section.

### Fixes
- Stop printing the full KptnCook access token to stdout; save it to
  `~/.kptncook/.env` instead, and tighten `.env` permissions to owner-only
  read/write (`0600`) where supported.
- Stop echoing password-manager command stderr back to the terminal on failure,
  because it may contain secrets.
- #78 Send JSON payloads with the correct content type when syncing recipes to
  Mealie, fixing `422 Unprocessable Entity` errors on Mealie v3.12.0+ (thanks
  @TheZargs).
- #72 Match existing Mealie tags case-insensitively during sync so case-only
  tag differences do not trigger duplicate tag creation attempts (thanks
  @joshinils).
- #81 Fetch favorites from KptnCook's current `/accounts/me/favorites`
  endpoint so `backup-favorites` works again after the API move (thanks
  @ConConner).
- #80 Expand `<timer>` placeholders in exported recipe steps so timer values show
  up correctly in Mealie, Tandoor, and Paprika (thanks @joshinils).

0.0.29 - 2026-02-11
====================

### Features
- #68 Add a `help` command (with `--all`) and #71 an `ls` alias for `list-recipes`.

### Fixes
- #75 Only show ingredient group title ("You need" / "Pantry") on the first
  ingredient per section in Mealie export instead of on every ingredient.
- #64 Clarify first-run configuration messaging and note that commands should be
  re-run after scaffolding the `.env` file.
- #74 Skip step image upload failures during Mealie sync while still persisting
  recipe metadata for de-duplication.
- #69 Avoid printing recipe JSON when `--save` is used for discovery lists,
  ingredient-based searches, and onboarding.
- #73 Improve error handling when resolving share URLs in `search-by-id`.
- #70 Expand the `.env` template with commented Mealie settings and optional config.
- #72 Log non-duplicate Mealie creation errors instead of silently ignoring them.

0.0.28 - 2026-01-27
===================

### Fixes
- #66 Package the `kptncook-setup` entrypoint module so setup works after install.
- #67 Make favorites backup tolerant of API response shape changes and improve
  identifier extraction.

0.0.27 - 2026-01-24
===================

### Features
- Export step ingredient references to Mealie for cooking mode linking.
- Added `MEALIE_API_TOKEN` support as an alternative to username/password for Mealie sync.
- Added `kptncook-setup` helper to scaffold the `.env` file with the default API key
  and optionally fetch an access token.

### Fixes
- #61 Fix crash when `KPTNCOOK_HOME` is set by normalizing and expanding the configured root path
  (thanks @alexdetsch).
- #36 Handle recipes without cover images in Mealie sync (avoid crash).
- Improve first-run configuration errors by scaffolding `~/.kptncook/.env` and guiding
  missing `KPTNCOOK_API_KEY` setup.
- Provide clearer error messaging for access token retrieval failures.

0.0.26 - 2025-12-25
===================

### Features
- Added `discovery-screen` command to list discovery lists and quick search entries.
- Added `discovery-list` command to fetch discovery list recipes (latest/recommended or curated/automated list IDs).
- Added `dailies` command and API support to fetch full daily recipes with optional filters.
- Added `onboarding` command to fetch tagged onboarding recipes.
- Added `ingredients-popular` and `recipes-with-ingredients` commands with API support
  for ingredient discovery and ingredient-based recipe searches.
- Added an API helper to resolve recipe summary identifiers via `/recipes/search`.
- #54 Added `delete-recipes` command to remove recipes from the local repository by
  index or oid to avoid re-syncing unwanted items.
- #50 Added a Tandoor exporter module and `export-recipes-to-tandoor` command for
  recipe.zip generation (thanks @michael-arndt-gcx).
- Added step-ingredient models and recipe type keywords for Tandoor exports.
- #38 Added optional ingredient grouping by `ingredient.typ` across exporters with
  configurable labels (thanks @ValleBL).
- #41 Exported KptnCook active tags to Mealie and Tandoor, deduping the base
  kptncook tag while preserving recipe type keywords (thanks @Kadz93).

### Fixes
- Fixed discovery list fetching to use the correct API paths and show quick-search
  entries and ingredient names in the CLI output.
- Allow comma-separated onboarding tags in the CLI and de-duplicate inputs.
- #36 Handle Mealie 422 validation errors without masking the response (thanks @dvogt23).
- #60 Extend localized field fallbacks to handle singular/plural title payloads and
  fill missing ingredient titles more robustly.
- #55 Follow redirects when fetching KptnCook images for Mealie sync and avoid JSON parsing
  on non-JSON error responses.
- #818 Apply locale fallback (de -> en -> any) for exporter localized strings instead of
  hard-coding German.
- Use locale fallback when listing or deleting recipes in the CLI.
- Replaced raw debug prints with logging for cleaner CLI output during exports/sync.

### Infrastructure
- Added a justfile with common dev commands and beadsflow helpers.
- Added beadsflow configuration for local Beads automation.
- Added AGENTS.md for repo-specific workflow guidance.
- Added Ruff to dev dependencies to support `just lint`.
- Excluded notebooks from Ruff formatting and linting.
- Updated clean targets to skip `.venv/`, `.beads/`, and `.git/`.
- Added a GitHub-to-Beads importer script and just helper with dry-run support.
- Added a basic Dockerfile and .dockerignore for container builds.

### Documentation
- Added quick README examples for automated discovery lists and multi-tag onboarding saves.
- Clarified required `--tag` and `--ingredient-id` flags for onboarding and
  ingredient-based commands in the README usage section.
- Added quick usage snippets for discovery, dailies, onboarding, and ingredient
  commands in the README.
- Added curated and recommended discovery list examples to the README quick usage snippets.
- Documented discovery, dailies, onboarding, and ingredient-based commands with
  examples (including recipeFilter/zone) and required flags in the README.
- Documented discovery list short flags and onboarding tag slug examples in the
  README usage section.
- Added a discovery-screen -> discovery-list workflow example and clarified save
  options for dailies, discovery lists, and ingredient-based commands in the
  README usage section.
- Expanded README discovery and ingredient usage examples for automated lists
  and repeatable ingredient ids.
- Clarified discovery list output format and recipe summary resolution in the
  README usage section.
- Clarified required discovery list flags and popular ingredient output format
  in the README usage section.
- Updated the README intro and ingredient guidance for discovery, dailies,
  onboarding, and ingredient-based commands, and corrected the access-token
  helper name.
- Clarified README guidance on access-token requirements for ingredient-based
  commands and onboarding recipe resolution.
- Clarified discovery list type requirements and list-id usage in the README
  usage section.
- Documented Beads onboarding and `.beads/` commit policy.
- Documented required quality gates and beadsflow usage.
- Updated pre-commit install instructions to use `uv run`.
- Documented the GitHub issue import helper.
- Documented the `export-recipes-to-tandoor` command in the README.
- Added Docker usage instructions to the README.

0.0.25 - 2025-06-28
===================

### Fixes
- #57 Fixed the url for fetching the access token

### Documentation
- Clarified `.env` file setup instructions to prevent users from editing the executable
  - Added explicit directory and file creation steps
  - Added warning about correct file location
  - Added troubleshooting section for common configuration errors

0.0.24 - 2025-06-12
===================

### Features
- Added password manager integration for KptnCook authentication
  - Support for retrieving credentials via shell commands (1Password, pass, Bitwarden, etc.)
  - New environment variables: KPTNCOOK_USERNAME_COMMAND and KPTNCOOK_PASSWORD_COMMAND
  - Automatic fallback to interactive prompts if password manager commands fail

0.0.23 - 2025-06-12
===================

### Infrastructure
- Migrated build system from flit to uv
- Moved package to src layout (kptncook/ → src/kptncook/)
- Replaced Black, isort, and flake8 with Ruff for linting and formatting
- Updated all documentation to use uv commands instead of flit/pipx
- Changed from project.optional-dependencies to dependency-groups for dev dependencies

0.0.22 - 2025-02-21
===================

- #48 uid can also have a length of 7 @Nero3ooo
- Some minor fixes for pre-commit hooks / mypy etc @ephes
- #47 fix nutrition format @david-askari

0.0.21 - 2024-09-16
===================

- #39 fixed encoding issues on windows by setting utf-8 encoding as default @ephes

0.0.20 - 2024-09-13
===================

### Fixes

- #23 make recipe export skip invalid recipes @ephes
- #32 remove unescaped newlines from json for paprika export @ephes

0.0.19 - 2024-03-12
===================

### Fixes
- fix json for paprika export
    - #35 PR by @ton-An

0.0.18 - 2024-03-02
===================

### Fixes
- fix image synchronization
    - #34 PR by @alexdetsch

0.0.17 - 2023-12-10
===================

### Features
- Downloading more than 999 favorites from kptncook triggers timeout -> removed timeout
    - #30 issue reported by @brotkrume

0.0.16 - 2023-12-10
===================

### Features
- If a sharing link is provided, get the recipe id from the redirect location
    - #30 issue reported by @brotkrume

0.0.15 - 2023-11-06
===================

Paprika export was broken. Thanks to @patryk-31 for reporting.

### Fixes
- The paprika export template was missing -> moved the template into the export module
    - #29 issue reported by @m4um4u1

0.0.14 - 2023-10-30
===================

Forgot some lines in the last release :-( thanks to @ca-dmin for reporting.

0.0.13 - 2023-10-28
===================

Pydantic2 compatibility.

### Fixes
- Fixed missing default values for mealie Recipe model
    - #28 issue reported by @m4um4u1

0.0.12 - 2023-10-21
===================
Ignore pydantic DeprecationWarnings.

### Fixes
- Fixed broken `KptnCookClient.to_url` method
    - #23 use urljoin instead of f-string @ephes

0.0.11 - 2023-10-05
===================
Pydantic >= 2 compatibility and Python 3.12 support.

0.0.10 - 2023-02-26
===================
Export recipes to [Paprika Recipe Manager](https://www.paprikaapp.com/)

### Features
- Export recipes to Paprika Recipe Manager
    - #22 PR by @luebbert42

0.0.9 - 2022-12-12
==================
No soup for you!

### Fixes
- removed wrongfully added recipe yield reduction
    - #21  PR by @alexdetsch


0.0.8 - 2022-12-04
==================
Added units, foods, tags and step images

### Features
- Added units and food types  to recipe ingredients
    - #20  PR by @alexdetsch
- Added tags to recipes (only adds `kptncook` at the moment
   - #20 PR by @alexdetsch
- Added step images to recipe instructions
   - #20 PR by @alexdetsch

### Refactoring
- Review and refactoring
   - #20  PR by @ephes
- Updated pre-commit hooks
   - by @ephes

### Fixes
- Documented python / mealie version requirements
    - #20 PR by @alexdetsch


0.0.7 - 2022-05-05
==================
### Fixes
 - Increased fetch access token timeout to 60 seconds
    - #16 issue by @ephes

0.0.6 - 2022-04-25
==================
### Fixes
 - Better name "kptncook-today" for the command fetching the 3 kptncook recipes for today
    - #14 issue by @ephes
 - Fixed __all__ exports
    - #14 issue by @ephes

0.0.5 - 2022-04-20
==================
### Refactoring
 - use kptncook api client instead of repository like mealie
    - #11 issue by @ephes / @gloriousDan
### Features
 - new cli command `kptncook kptncook-access_token` fetches the access token from the kptncook api
    - #11 issue by @ephes / @gloriousDan
 - new cli command `kptncook list-recipes` lists all locally stored recipes
    - #11 issue by @ephes / @gloriousDan
 - new cli command `kptncook backup-favorites` fetches all favorites from the kptncook api and stores them locally
    - #11 issue by @ephes / @gloriousDan
 - new cli command `kptncook search-by-id` searches for a recipe by id (url, uid or oid) and stores it locally
    - #11 issue by @ephes / @gloriousDan

0.0.4 - 2022-04-08
==================
### Fixes
 - Ignore exception when recipe already exists in mealie
    - #7 issue by @ephes
 - Removed explicit dependency on click < 8.1 (fixed in typer 0.4.1)
    - #9 issue by @ephes

0.0.3 - 2022-03-30
==================
### Fixes
 - explicit dependency on click < 8.1
    - #5 issue by @ephes

0.0.2 - 2022-03-30
==================

### Features
 - make kptncook installable via pip (flit)
    - #1 issue by @ephes

0.0.1 - 2022-03-28
==================

### Features
 - initial commit by @ephes
