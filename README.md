# KptnCook

A small command line client for downloading [KptnCook](https://www.kptncook.com/) recipes, including today's picks, discovery screens and lists,
dailies, onboarding tags, and ingredient-based searches. It can also sync
to Mealie and export recipes to Paprika, Tandoor, or Markdown.

Thanks to [this blogpost](https://medium.com/analytics-vidhya/reversing-and-analyzing-the-cooking-app-kptncook-my-recipe-collection-5b5b04e5a085) for the url to get the json for today's recipes.

It's in pre alpha status and currently slightly unmaintained. If you want to step in, please let me know.

## Disclaimer

This is an unofficial tool. It is not affiliated with, endorsed by, or
supported by KptnCook. "KptnCook" is used only to describe which service the
tool works with.

- It talks to KptnCook's undocumented mobile API, which can change or stop
  working at any time.
- It is meant for personal use, such as backing up your own favorites into
  your own recipe manager. Recipe texts and images remain the property of
  their rights holders; do not republish them.
- You are responsible for how you use it, including complying with
  KptnCook's terms of service.

## Maintenance disclosure

This repository is maintained with substantial assistance from coding agents.
Most routine implementation, investigation, documentation, triage, and
release-preparation work may be performed through agent-assisted workflows.
Changes are still reviewed and accepted by the maintainer, and human
contributors are welcome.

# Dependencies
* Python >=3.10
* Mealie >=v1.0

# Installation

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```shell
uv tool install kptncook
```

If uv warns that its folder for installed tools is not on your `PATH`, run
`uv tool update-shell` and open a new terminal.

# First steps

No KptnCook account is needed for these commands:

```shell
kptncook setup --no-fetch-access-token
kptncook save-todays-recipes
kptncook ls
kptncook export-recipes-to-markdown
```

`setup` creates the configuration file `~/.kptncook/.env` with the default API
key. The other commands save today's recipes, list them and write them as
Markdown files to `~/.kptncook/export_md`. For your favorites or Mealie, add
your account data as described under [Environment](#environment).

# Docker

Build the image from this repository:

```shell
docker build -t kptncook .
```

Or build it straight from GitHub without cloning:

```shell
docker build -t kptncook "https://github.com/ephes/kptncook.git#main"
```

To install a specific kptncook version instead of the latest release, add
`--build-arg KPTNCOOK_VERSION=0.0.44`.

The container sets `KPTNCOOK_HOME=/data`. Mount that directory and provide the
required environment variables. Passing configuration with `-e` is the
recommended approach for Docker: it avoids the need for an interactive setup and
works the same on every run. For Mealie auth, set `MEALIE_API_TOKEN` or
`MEALIE_USERNAME`/`MEALIE_PASSWORD`:

```shell
docker run --rm -v ~/.kptncook:/data \
    -e KPTNCOOK_API_KEY=6q7QNKy-oIgk-IMuWisJ-jfN7s6 \
    -e MEALIE_URL=https://mealie.example.com/api \
    -e MEALIE_USERNAME=user \
    -e MEALIE_PASSWORD=pass \
    kptncook sync
```

Alternatively, set `MEALIE_API_TOKEN=...` instead of `MEALIE_USERNAME` and
`MEALIE_PASSWORD`.

To back up favorites, also set `KPTNCOOK_ACCESS_TOKEN` to your own token. The
interactive commands at the end of this section fetch and save one; then leave
out that line:

```shell
docker run --rm -v ~/.kptncook:/data \
    -e KPTNCOOK_API_KEY=6q7QNKy-oIgk-IMuWisJ-jfN7s6 \
    -e KPTNCOOK_ACCESS_TOKEN=your-access-token \
    kptncook backup-favorites
```

The container's working directory is `/data` too, so Paprika and Tandoor exports
end up in the mounted directory, here `~/.kptncook`:

```shell
docker run --rm -v ~/.kptncook:/data \
    -e KPTNCOOK_API_KEY=6q7QNKy-oIgk-IMuWisJ-jfN7s6 \
    kptncook export-recipes-to-paprika
```

Images built before this change wrote these files inside the container, where
`--rm` deleted them. Rebuild the image. Recipes lost with `--only-new` still count
as exported: export them again by ID without `--only-new`. If every `--only-new`
export was lost, delete `~/.kptncook/paprika_exported.json` instead. Do not
delete it if you imported some of those exports: the next `--only-new` run exports
every recipe again, and importing them replaces your edits in Paprika.

With Docker on Linux the container usually runs as root, and the exported files
are readable only by root. To own them yourself, add
`--user "$(id -u):$(id -g)" -e HOME=/data` to `docker run`. Files that an earlier
container run created as root need `sudo chown -R "$(id -u):$(id -g)" ~/.kptncook`
first.

The guided setup is available as the `kptncook setup` subcommand, so it is
reachable through the container's `kptncook` entrypoint. Because it prompts for
your KptnCook account credentials, run it with an interactive TTY (`-it`). The
`.env` it writes lives at `$KPTNCOOK_HOME/.env` (i.e. `/data/.env`), so the
mounted volume persists it across runs:

```shell
docker run --rm -it -v ~/.kptncook:/data kptncook setup
```

To fetch only the access token after the API key is already configured, use
`docker run --rm -it -v ~/.kptncook:/data kptncook kptncook-access-token`.

# Usage

## help

```shell
kptncook --help
```

```text
Usage: kptncook [OPTIONS] COMMAND [ARGS]...

Options:
  --install-completion          Install completion for the current shell.
  --show-completion             Show completion for the current shell, to copy it or customize the installation.
  --help                        Show this message and exit.

Commands:
  setup                       Interactive setup for kptncook configuration.
  help                        Show help for the CLI or a specific command.
  kptncook-today              List all recipes for today from the kptncook site.
  save-todays-recipes         Save recipes for today from kptncook site.
  dailies                     List daily recipes from the kptncook site.
  sync-with-mealie            Sync locally saved recipes with mealie.
  sync                        Fetch today's recipes, save them to disk and sync them with Mealie.
  backup-favorites            Store kptncook favorites in local repository.
  kptncook-access-token       Fetch and save the KptnCook access token.
  list-recipes                List locally saved recipes.
  ls                          Alias for list-recipes.
  discovery-screen            List discovery screen lists and quick search entries.
  discovery-list              List recipes from a discovery list.
  ingredients-popular         List popular ingredients.
  recipes-with-ingredients    List recipes that match ingredient ids.
  onboarding                  List onboarding recipes by tags.
  delete-recipes              Delete recipes from the local repository.
  search-by-id                Search for a recipe by id in kptncook api and add it to the local repository.
  export-recipes-to-paprika   Export one recipe or all recipes to Paprika app.
  export-recipes-to-tandoor   Export one recipe or all recipes to Tandoor.
  export-recipes-to-markdown  Export one recipe or all recipes to Markdown files.
```

The CLI displays recipe titles, IDs and export paths literally, including square
brackets, without wrapping long lines. Terminal control characters, including
tabs but not newlines, appear as visible escapes such as `\x0d`.

Recipe IDs can be short share UIDs or 24 ASCII hexadecimal characters (case
insensitive). Recognized KptnCook recipe URLs (share links and pages on
`app.kptncook.com`) use the UID or OID in the final path segment, with its
original case. Query strings and fragments can
accompany the link. A malformed identifier on a recognized share route is
reported as an invalid share URL by the CLI, without searching the other URL
segments for an ID. In other pasted text, short UIDs take precedence over
OIDs when both are present.

Use `kptncook ls --title "chili"` (or `list-recipes --title "chili"`) to search
the displayed local titles by case-insensitive substring, as shown (control
characters other than newlines as their visible escapes). Matching rows retain their list indices;
when nothing matches, the command prints `No matching recipes.` Without any saved
recipe, the unfiltered list prints `No saved recipes.`

Local single-recipe exports to Paprika, Tandoor and Markdown accept either the
stored short UID or OID (including parsed recipe URLs). A missing selector
match or multiple matching recipes produces an error; selection never fetches
from the network.
Selected OID/UID lookups read one raw repository snapshot and validate full
recipe models only for matching identities. Warnings concern malformed matching
records and retain their original store positions; unrelated malformed recipes
are reported by full listings/exports instead. The raw JSON store is still read
and checked in full, including its number and text checks and duplicate-OID
admission policy.
Repository library calls that log skipped rows still return the valid recipes
if a logging handler fails to deliver a warning.

`backup-favorites` saves every recipe KptnCook returns. If some favorites are
neither in that response nor saved locally by an earlier run, the CLI prints
"Backup incomplete" with their IDs and exits with status 1; so it does for
favorites without a usable recipe ID. The received recipes stay saved. Library
callers find the gaps in `missing_ids` and `unidentified_count` of the result.

If closing the KptnCook client fails after `backup-favorites` saves, the CLI
prints the completed counts and a short cleanup warning, then exits with status
1. The backup remains saved and needs no replay. Library callers receive the
counts and a `cleanup_warning` even if a log handler fails. If the backup
itself fails, its primary error still reaches the caller. The workflow tries
to log the cleanup warning in either case.

When a recipe or discovery read fails, the CLI reports the original error,
even if closing the client also fails. A close failure after a successful
read reports `KptnCook client cleanup failed.` and exits with status 1.
`search-by-id` behaves like `backup-favorites`: after a close failure that
follows a successful save it prints the added recipe and the cleanup warning,
then exits with status 1. The recipe remains saved.

When a library API client's context exits after an operation error, a failure
to close its owned HTTP client produces a short warning and the original error
reaches the caller. A standalone close failure propagates to the caller.
Injected HTTP clients remain open for their owners to close.

Library API clients send requests only to their configured HTTP(S) origin
(scheme, host and effective port), with no userinfo in the URL. Relative paths
and same-origin absolute URLs are supported, including an explicit default
port. Cross-origin requests are refused before transport. The Host header is
derived from the admitted URL and takes precedence over any Host value set on
the wrapper, the individual request, or the injected HTTPX client. Automatic
redirects are disabled even for injected HTTPX clients; requesting
`follow_redirects=True` is refused. Follow an intended Location explicitly
through the API client so it receives the same origin check.
Configure API base URLs, including `MEALIE_URL`, without a query or fragment.
Relative endpoints retain the base path, such as `/proxy/mealie/api` behind a
reverse proxy.

Every KptnCook JSON response rejects duplicate object members at any depth and
nonfinite JSON constants before interpreting tokens, identities or discovery
fields. Decoder errors report only "KptnCook returned an unreadable response."
and contain no response fragments, member names or keyed URLs.

`save-todays-recipes` and `sync` fetch today's recipes on every run, even if
recipes were already saved on the same day, and print the number of recipes
saved. Recipes identical to the stored records are counted but not rewritten.

If today's recipe list cannot be decoded or contains a non-object entry,
`kptncook-today`, `save-todays-recipes` and `sync` report a short error without
response details. A refused list leaves the local recipe store unchanged
and stops `sync` before contacting Mealie.

Before recipe models are built, today's recipes, dailies, resolved search results
and selected restored recipes must fit a recipe envelope. Each recipe may use 32
container levels, 262,144 visited values/keys and 8,388,608 text characters
(including keys and ignored metadata); a real recipe needs about 7,000 values/keys.
A whole batch may hold 4,096 recipes, 33,554,432 values/keys and 67,108,864 text
characters; the value/key and text totals cover any store within the 64 MiB
store limit, while stores with more than 4,096 recipes are refused. The same
walk checks keys and string values for Unicode surrogate code points and accepts
supplementary characters such as emoji. Cycles, overflow or surrogate code
points cause the whole batch to be refused before a favorites backup or export
starts. Selected local lookups apply the envelope to matching records; full
listings apply it to the complete set. These expanded-model limits are separate
from the envelope-search limits below.

Each recipe in a resolved search response receives the same local import date.
The client reads the date once after accepting the response.

Favorites and discovery-list envelope searches allow at most 16 dictionary
levels and 4,096 work units per response (each visited value or supported-key
probe costs one unit). Traversal is iterative, detects active dictionary cycles
for library inputs and stops before resolving or saving a backup on refusal.
Recipe lists are leaves, so this budget applies to finding the list, not its
records. For discovery-list endpoint responses, a top-level list selected by
key precedence is accepted even when empty. In nested wrappers, the search
continues through the remaining recognized aliases after an empty list,
including dictionaries nested under those aliases.
The `discovery-screen` presentation path also uses iterative traversal, limited
to 16 dictionary levels and 4,096 visited-value/key-probe operations per list
search (lists and quick search). Cycles, depth and work overflow produce a short
malformed-screen error with no partial listing; localized text, key precedence
and entry order are retained. Screen entry lists are leaves for these searches.
For lists and quick search, each dictionary uses its first nonempty supported
list alias. If all its list aliases are empty, the search skips that dictionary's
children and continues with its siblings. An explicit empty list at the root
ends that search when the root has no nonempty alias.
Localized discovery titles and quick-search labels skip empty and whitespace-only
translations in the usual key order and preserve the selected text verbatim.
A list with only blank title translations is shown without a title if it has an
ID or type. Quick search checks the aliases `title`, `name`, `label`, `text`
and `query` for nonblank strings in that order, then tries localized text in
`localizedTitle` and `title`. Blank standalone labels and entries without a
usable label are omitted.
Before constructing summaries, the complete screen must also fit 4,096 raw
entries across the selected lists and quick-search leaves (including entries
that would be ignored), and 262,144 characters across all displayed IDs, titles,
list types and quick-search labels. Displayed fields must contain valid Unicode
scalar text. Supplementary characters such as emoji are supported. Exceeding
either limit or encountering a surrogate code point in a displayed field
refuses the whole screen with a short error.

Share URLs are resolved using only the response headers, without reading bodies
or following redirects. Only 301/302 responses with a Location are accepted.
Resolution has a 15-second elapsed budget; a reply observed after it is discarded
before recipe lookup or storage. HTTPX socket timeouts are capped by the remaining
budget (connect at most 5 seconds); in-flight I/O follows HTTPX's per-operation
timeout rules. Transport diagnostics do not include the share URL or secrets.

## Quick examples

Short snippets for the discovery/dailies/onboarding/ingredient commands
(see the detailed sections below for flag descriptions). Replace the list ids
with ones from `discovery-screen` and the ingredient ids with ones from
`ingredients-popular`. The last two commands need an
[access token](#environment):

```shell
kptncook discovery-screen
kptncook discovery-screen --no-quick-search
kptncook discovery-list --list-type latest
kptncook discovery-list --list-type recommended
kptncook discovery-list --list-type curated --list-id 12345
kptncook discovery-list --list-type automated --list-id 67890
kptncook dailies --recipe-filter veggie --save
kptncook onboarding --tag rt:diet_vegetarian
kptncook onboarding --tag "low-carb,high-protein" --save
kptncook ingredients-popular
kptncook recipes-with-ingredients --ingredient-id 123,456 --save
```

### Can I export all KptnCook recipes?

No. `discovery-list` and `onboarding` return only part of the recipes you see in
the app, and there is deliberately no command that downloads the whole catalog.
To get the recipes you care about into Tandoor, mark them as favorites in the
app, then back them up and export them:

```shell
kptncook backup-favorites
kptncook export-recipes-to-tandoor
```

- `backup-favorites` needs a KptnCook account and `KPTNCOOK_ACCESS_TOKEN`; run
  `kptncook kptncook-access-token` once to set it.
- To add a single recipe without marking it as a favorite, pass its share link
  from the app: `kptncook search-by-id "<share link>"`.
- `discovery-list`, `onboarding`, `dailies` and `recipes-with-ingredients` only
  print recipes unless you add `--save`. Exports contain only saved recipes.

The same steps work for the Paprika and Markdown exports.

### Mealie sync

`sync-with-mealie` (and `sync`) creates every locally saved recipe that is not
yet in Mealie. Recipes are matched by the KptnCook id stored in the Mealie
recipe's extras (`source: kptncook`), not by name. A native ZIP import creates
the complete recipe with those identity extras already present. Distinct
KptnCook recipes with the same title can both be imported: Mealie assigns a
unique name and slug, which subsequent updates preserve.
Once Mealie acknowledges a creation, later rows with the same KptnCook ID are
skipped in that run. A failed attempt is reported separately and also prevents
another attempt for that ID in the same run. When the outcome is unknown, the
next sync checks the remote inventory before deciding whether to create it.
Ctrl-C during Mealie sync reports confirmed creations, failed attempts and the
KptnCook ID of any in-progress import whose outcome remains unverified. The
next sync checks the remote inventory before creating recipes. Library callers
can read the `mealie_sync_progress` receipt on the original `KeyboardInterrupt`.

Each Mealie recipe conversion uses one settings snapshot for its translations,
ingredient grouping, image host allowlist and default KptnCook API key.
A settings reload can affect the next recipe. Missing translations use the
usual fallback, and library callers can supply an explicit image API key.

Ingredient names are split at the first comma only: the food name precedes it,
and the complete remaining preparation note retains subsequent commas and
internal whitespace, with outer whitespace trimmed. Grouping and locale fallback
remain unchanged. Ingredients without a quantity are imported with quantity 0,
because older Mealie versions read a missing quantity as 1.

Step-media URL components are percent-encoded and the final HTML attribute is
escaped, so server-returned filenames remain data. Server-returned instruction
markup is preserved during image enrichment; source step HTML is escaped as
literal text before import. Conversion DEBUG logs contain only recipe identity
and counts;
cover and nested step image URLs (including API keys) are never logged there.
With logging enabled, the request lines of httpx and httpcore's DEBUG trace
show `[REDACTED]` in place of API keys, tokens, URL credentials and secret
header values. A failed KptnCook request (for example an HTTP 500 during
`kptncook-today`, `save-todays-recipes` or `sync`) ends with a short
`HTTP <status> while ...` or `Request failed: <category>` error, never with a
traceback naming the keyed request URL, and tracebacks never show local
variables on any supported Typer release (`typer >= 0.16`).

Mealie recipe slugs are admitted as single route components: nonempty Unicode
letters/numbers, hyphens and underscores only, percent-encoded when building
requests. Slash, backslash, dot segments, percent escapes, query/fragment
separators and controls are refused before authenticated follow-up requests.
An archive receipt must be a valid slug, and its detail reply must carry that
exact slug and a valid server recipe UUID before any media request. Matching
source extras alone do not establish route identity. Step-image PATCH replies
must retain the imported slug, UUID and identity extras; a mismatched reply keeps
the known core import result and emits a media warning without retry or deletion.
Step photos are uploaded only when the imported instructions have exactly the
same unique texts in the same order as the source. Missing, inserted, reordered
or repeated texts omit all step photos with a bounded warning, retaining the
imported text recipe and server-assigned instruction fields.

Cover and step images are best-effort follow-ups. The client keeps the core
import receipt and continues eligible media work even when logging a warning
fails. Step uploads use the downloaded JPEG, PNG or WebP signature for both
the Mealie extension and the multipart filename. Asset names start with the step
number (`step-05-...`), because KptnCook reuses file names within a recipe and
Mealie before 3.27 overwrites assets of the same name. Unsupported step images are
skipped with a warning. Step-image updates patch only the instructions.
Immediately before the instruction PATCH, the client re-reads recipe identity
and the complete instruction list. Changes to text, IDs, order, references or
other instruction fields during asset uploads skip enrichment with a warning.
Uploaded assets may remain unused. There is still a server race between this
GET and PATCH: the checked Mealie
[v1.12](https://github.com/mealie-recipes/mealie/blob/v1.12.0/mealie/routes/recipe/recipe_crud_routes.py#L389)
and [v3.28](https://github.com/mealie-recipes/mealie/blob/v3.28.0/mealie/routes/recipe/recipe_crud_routes.py#L624)
PATCH routes expose no conditional revision/ETag contract. An ambiguous PATCH
is never retried, and human edits are never rolled back. The PATCH response
must confirm each new image reference on the expected step, using server
step IDs when available. A missing or ambiguous acknowledgement produces a
media warning and preserves the original import receipt.
The summary means:

* `Created N recipes`: recipes newly created in Mealie.
* `Failed to sync N recipes`: each line names the recipe, its KptnCook id and
  the reason (HTTP status, connection error, timeout or local processing
  error). If Mealie refused to create a unit, food or tag, the reason names it. Other recipes are still synced, and the command exits with status 1.
  Name-collision errors are failures, not successful identity matches.

Local processing failures appear as `Local processing error (<exception class>)`
in sync results, CLI output and logs. These diagnostics omit exception messages,
which may contain recipe values.

The sync continues and retains its summary if a logging handler fails to deliver
a recipe or cleanup warning.

Client cleanup is attempted once even after a failed or interrupted sync. A lock
release or client close failure preserves the primary error or the result's created/failed
counts. A completed result carries a separate `cleanup_warning`; the CLI displays
it alongside those counts and exits with status 1. The count-only library wrapper
also reports the warning with completed counts. Cleanup failure does not undo
imports or trigger replay; reconcile unknown outcomes through the next sync's
identity inventory. Cleanup diagnostics omit exception messages and URLs.

Cooperating sync processes on this machine hold one advisory lock across the
complete inventory and create sequence. The lock covers all accounts on the same
canonical Mealie API target (host casing, default ports and trailing slashes are
normalized), including rotated tokens. Locks are per operating-system user,
independent of `KPTNCOOK_HOME`, under `~/.cache/kptncook/sync-locks/`. Keep these
stable files while syncs may be running. Lock admission refuses symlinks,
special files (including FIFOs), hardlinks, nonprivate permissions and files
owned by another user, and verifies the named inode again after acquisition.
On Windows, which has no POSIX permissions or owner IDs, the permission and owner
checks do not apply.
It never repairs or replaces an unsafe lock file. An uncooperative process
replacing lock names after admission is outside this advisory lock contract. A competing sync waits for the current
owner to finish for at most 30 seconds, then reports that sync is busy. Retry after
the current sync finishes. Timeout or interruption closes the authenticated client
without reading or modifying recipes. Lock admission errors stop sync before
inventory. This does not coordinate different machines or
manual Mealie clients and does not promise exactly-once delivery.

An organizer POST that returns Mealie's explicit uniqueness response (`409` with
`detail.message` equal to `This item already exists.`) triggers one inventory
refresh. A single matching organizer ID is reused (exact names for foods/units).
Tags match by the slug Mealie derives from the name: case, accents, spaces,
hyphens and underscores do not matter, so an existing tag `Main Dish` is used for
KptnCook's `main_dish`. Ambiguous or absent matches, generic conflicts, legacy
400 responses and transport failures remain failures; the POST is never retried.
A successful organizer POST with the expected name but no ID also triggers one
read-only inventory refresh. The recipe archive is submitted only if that
refresh finds one matching organizer with a valid ID. Existing matches
without IDs also stop the recipe before import.

Units, foods and tags are listed once per sync, not once per recipe. The lookup
is built only from a complete inventory and then updated with organizers this
sync created (or found through an inventory refresh). Each name's inventory
matches stay in listing order, with repeated IDs counted once and each entry
without an ID counted separately. Each new sync, login or token change reads
Mealie again. A recipe creation failure retires the
cached organizer inventories: the next independent recipe rereads them, allowing
remotely removed/recreated organizers to recover. The failed recipe/import is
never automatically replayed. If several existing organizers with
different IDs match one requested name (for example tags `Vegan` and `vegan`),
that recipe fails before any unit, food, tag or recipe is created, naming the
ambiguous organizer. Merge or rename the duplicates in Mealie, then sync again;
kptncook never deletes or merges remote organizers.

A timeout or malformed response may occur after Mealie committed the import.
The client does not retry or delete the recipe after such an ambiguous result.
Run the sync again: it first checks stored identity extras and skips any
recipe already imported. Do not delete a recipe merely because its import
response was lost.

Image downloads for Paprika and Tandoor covers, Markdown images and Mealie step assets are
limited to 10 MiB per image and 60 seconds for the entire transfer (including
redirects). Failed, oversized, or slow images are skipped; recipe text is
still exported or imported. Downloads request uncompressed responses; servers
that send compressed images despite that request are skipped to bound memory.
The final response must be HTTP 200 without a `Content-Range` header. Other
statuses and responses carrying range metadata are refused before reading the body.
A declared `Content-Length` must be valid and within the per-image limit before
streaming begins. An image is attached only when the body is nonempty and its
byte count matches any declared length.

The API key is attached only to image URLs on an allowed image host: HTTPS,
the default port, no user name or password in the URL, and a host name that
exactly matches one of KptnCook's image hosts (`d2am1qai33sroc.cloudfront.net`,
`images.kptncook.com`) or an entry in `KPTNCOOK_IMAGE_HOSTS`. Every redirect
target is checked the same way before it is requested. Images from any other
URL in recipe data are skipped with a warning that names neither the URL nor
the key; recipe text is still exported or imported. Mealie covers are downloaded through the same
checked downloader and uploaded as image bytes; Mealie is never asked to fetch
a keyed URL itself, since its scraper would follow redirects unchecked.
The downloaded JPEG, PNG or WebP signature determines both the cover filename
and the upload extension, including after redirects. An unrecognized format
is skipped and the imported recipe remains in Mealie.
Configured hosts must be names, not IP addresses in any spelling.

The image downloader requires direct HTTPS access to the allowed hosts. It
ignores HTTPX environment settings for proxies and CA certificates, including
`HTTPS_PROXY`, `ALL_PROXY`, `SSL_CERT_FILE` and `SSL_CERT_DIR`.
Deployments that require a forward proxy will skip images if direct access is
unavailable. Recipe image response and client close failures are reported as
short warnings. The transfer result still reflects the received body and its
validation, and a valid redirect can still be followed.

Sync requires a complete, validated remote recipe inventory, including every
recipe detail. An invalid recipe or unreadable imported identity stops the run
before any organizer or archive creates, with a bounded positional diagnostic.
Check the indicated upstream record and rerun; invalid records are never silently skipped.
Each recipe detail must describe the inventory row it was requested for: the
same server ID (when the row carries one) and the requested slug. A detail for a
different recipe, or a recipe renamed while the inventory is read, stops the run
before any write; run the sync again to read a consistent inventory.
Recipe and organizer inventories allow at most 1,000 pages and 50,000 items.
Listing pages and sync detail responses are streamed as uncompressed JSON.
Each page or detail may use up to 8 MiB, with at most 64 MiB across all
pages of one listing. An oversized or compressed response stops acquisition
before it can be used for creates.
Sync starts one monotonic deadline before pagination and shares it with
every recipe page and detail read. The default budget is 120 seconds.
The client caps request timeouts by the remaining budget and checks again
after headers, between body chunks and before accepting the inventory.
If a chunk arrives after the deadline, the client closes the response
without reading the rest. A blocking HTTPX operation can still take up
to its socket timeout.
Large libraries with sequential detail reads may need a larger budget: set
`MEALIE_INVENTORY_TIMEOUT_SECONDS=7200`, for example. This setting must be finite,
positive and at most 86,400 seconds. Rerunning a library that consistently exceeds
its budget needs a larger setting. Library users can pass `inventory_timeout=`
to `MealieApiClient` without loading KptnCook settings.
Changing totals, mismatched reported counts/page numbers, repeated identities and
empty pages in a multi-page inventory abort the acquisition before writes.

Mealie organizer pages must contain a list of objects and a nonnegative integer
`total_pages` (zero is allowed only for an empty inventory). Invalid pages abort
listing before organizer creation. Successful password login requires a nonempty
string token; malformed replies leave any existing authorization unchanged.
Mealie control JSON refuses duplicate object member names, including escaped
spellings of the same name, and nonfinite numbers at every nesting level before
identity checks or follow-up requests. Nonfinite numbers include `NaN`,
`Infinity`, `-Infinity` and numbers that overflow floating-point conversion.
This applies to login, inventories/details, import, organizer and media
responses, version discovery, PATCH replies and conflict details.
Repeated values in arrays remain valid. Decode failures use fixed diagnostics
without response fragments, member names or tokens; existing error-body limits
and inventory budgets still apply. A malformed response after a write does not
cause a retry or rollback.

Library callers own healthy clients returned by `get_mealie_client()` and should
close them or use a context manager. Failed authentication closes the new client.
Sync, favorites backup, login, today/dailies, discovery, onboarding, ingredient
queries and recipe search close their own clients on success and every failure;
closing a wrapper around a borrowed HTTPX client keeps that shared client usable.
Request headers with the same exact key override wrapper defaults. An explicit
per-request timeout takes precedence over an explicit `BaseHttpClient`
timeout, which takes precedence over the borrowed HTTPX client's timeout.
Without either override, a borrowed client keeps its configured timeout and an
owned client uses 10 seconds for connect and 30 seconds for read, write and
pool waits. `tests/client_ownership_test.py` checks these on real HTTPX requests
with a synthetic transport, including exceptional context exits.

### Export metadata

Exports to Mealie and Tandoor include KptnCook active tags. Tandoor
keeps the first occurrence of each exact keyword name, in order from the
`kptncook` keyword through the active tags to the recipe type. Spelling and
case are preserved. For Mealie, each source tag is replaced by the server tag with
the same slug (names without letters or digits match case-insensitively), so an
existing server tag keeps its own spelling. New tags are created verbatim. Each
server tag is listed once, in order of first occurrence.

All exporters preserve the recipe's explicit `fixedPortionCount`, falling back
to the standard two portions when it is absent. KptnCook stores ingredient
quantities for a single serving, also for fixed-portion recipes such as a batch
of cookies, so exporters scale them to the portion count they write. Explicit
portion counts must be positive integers (no booleans or coercion). Ingredient and step-ingredient quantities
must be finite, and their scaled results must also be representable as finite
floats. This includes step ingredients and Markdown `--servings` overrides.
Overflow is refused with a bounded field location before image downloads, file
publication or remote creates. Export batches are preflighted before writes;
previous exports remain intact. Zero, fractions and missing quantities remain
supported, with the same six-decimal rounding across adapters.
Whole-recipe preparation and cooking times are strict integer minutes from 0 to
525600 (365 days); booleans, strings and fractional values are refused.
Preparation time is required. Missing/null cooking time stays unknown; explicit
zero stays zero in every exporter. Tandoor requires a number, so its waiting time
is 0 in both cases. Each step timer endpoint is optional and must
be a strict integer in the same 0 to 525600 minute range when present. The
maximum must be at least the minimum when both are present.
Exact/zero, max-only and ranged timers are retained without
mutating source lists. Invalid numeric recipes are reported through the existing
invalid-stored-entry warnings and excluded from export/import.
Tandoor and Markdown use numeric `servings`,
Paprika uses a decimal string, and Mealie uses the string `<count> Portionen`
plus the numeric `recipeServings` it scales the quantities from.
The Markdown `link` and Tandoor `source_url` use the recipe UID, falling back
to the OID if the UID is missing or empty. Each exporter percent-encodes the
ID as one URL path segment, so an ID such as `AB12#CD` appears as `AB12%23CD`.
Markdown quotes front-matter strings as YAML scalars, preserving the encoded
link and punctuation or newlines in tags.
Tags are normalized and deduplicated in first-occurrence order, with the
`vegan` tag first for recipes of type Vegan.
Front matter uses `tags: []` when no display tags remain after filtering.

The Markdown export (`export-recipes-to-markdown`) writes one `.md` file per
recipe into an `export_md` directory under the KptnCook home, with YAML front
matter (full title, export date, servings, prep/cook time, link, image, tags)
followed by ingredients and instructions. All notes in a batch use the local
date at the start of the export. The output allowance counts the same UTF-8
bytes written to staging. Images are downloaded into its sibling `assets/` directory
with random filenames and relative references; copy that directory along with
the notes. The downloaded byte signature determines the extension (`.jpg`,
`.png`, or `.webp`). Markdown tries the final step image first. If its URL is
missing or disallowed, the download fails, or the signature is unrecognized,
Markdown tries the recipe cover when exactly one is available and its URL is
distinct. Both downloads share the recipe's asset allowance. Exhaustion stops
the batch. If neither image is usable, the note contains the recipe text
without image metadata or markup. Authentication keys and signed image URLs
appear only in download requests and are omitted from notes and asset names.
Library `render_recipe()` performs no image I/O and omits images unless passed
an explicit local `image_path`. It defaults to the current local date unless an
`export_date` is supplied. Image authentication preserves existing query
pairs/fragments and replaces any old `kptnkey` value.
Section headings and image alt text follow `KPTNCOOK_LANG`
(German, English, Spanish, French, and Portuguese are recognized; other
languages fall back to English). Recipe titles, comments, steps and ingredient
labels across all exporters prefer that same configured language. Missing,
empty and whitespace-only translations fall back in order to German, English,
Spanish, French, then Portuguese. A usable translation retains its surrounding
whitespace. For legacy variant maps, the first map in `singular`, `plural`,
`uncountable` order with a nonblank translation in a supported language is
used. Direct language maps and plain strings are also accepted.
Amounts are always metric. KptnCook names their units in German; English output
translates the known ones (`EL` to `tbsp`, `Zehe(n)` to `clove(s)`). Other units
and the other languages keep KptnCook's name.
`<timer>` placeholders in steps are replaced with their durations.
If a timer is missing or has no duration metadata,
the placeholder and its punctuation stay in every export: Paprika keeps the
literal `<timer>`, while the rendered Markdown, Tandoor and Mealie step texts
write it as the code span `` `<timer>` `` so renderers show it instead of
hiding it as an HTML tag. Later timers keep their positions; no duration is
invented.
Raw HTML in source steps is not supported formatting: Markdown, Tandoor and
Mealie escape source `&`, `<` and `>` before inserting trusted timer text or
visible unresolved markers. Literal tags and angle-bracket instructions therefore
remain visible and inert; other Markdown syntax still follows the destination
renderer. Because escaping covers the whole step, `&`, `<` and `>` inside a
source code span (and existing HTML entities such as `&amp;`) render as their
escaped text, for example `` `a<b` `` shows as `a&lt;b`. Paprika's plain-text directions retain literal source characters.
Check the source recipe for unresolved timing instructions before cooking.

Markdown is final cookbook text, so its serving count is configurable:
`kptncook export-recipes-to-markdown --servings 4` (or `-s 4`) scales standard
recipes to four servings instead of two. Recipes with a fixed portion count
keep that count. The `servings` front matter shows the count the quantities
were scaled to. The `nutritionPerServing` mapping contains the source calories,
protein, fat and carbohydrate for one serving at any export yield. Paprika and Markdown retain all admitted scaled decimal places
(up to six), including tiny nonzero kg/l quantities, without exponent notation.
Zero quantities remain omitted from ingredient text. All three file exporters
resolve food names from the first nonempty uncountable, localized or number
title, using the language fallback within each candidate; literal food-name
characters remain unchanged.

Existing Markdown files, including manual notes, are never overwritten:
repeated exports create new files. If a title is taken,
the recipe id and then a counter are appended (`Title-<recipe id>.md`,
`Title-<recipe id>-2.md`). Complete notes are published without replacing files, so concurrent exports
retain distinct names. Command output lists the actual paths.

Use `kptncook export-recipes-to-tandoor --no-images [ID]` to export from the
local collection without downloading covers. Omit the ID to export every locally
saved recipe.

Each recipe becomes one ZIP file. To import them, choose the "Tandoor" (or
"Default") importer in Tandoor, which accepts several files at once. The file
contains a `recipe.zip`, as in Tandoor's own exports, with `recipe.json` and, if
there is a cover, `image.jpg`. All ingredients are listed on the first step:
Tandoor adds up the ingredients of all steps, so repeating KptnCook's amounts per
step would double them in the shopping list.

`kptncook export-recipes-to-paprika --per-recipe` writes one `.paprikarecipes`
file per recipe instead of one combined archive, named like a single-recipe
export. If a file stops the batch, the files written before it remain and are
listed as completed exports.

`kptncook export-recipes-to-paprika --only-new` skips recipes that an earlier
`--only-new` run already exported, so a routine

```bash
kptncook backup-favorites
kptncook export-recipes-to-paprika --per-recipe --only-new
```

exports only the saved recipes (favorites or recipes saved by other commands)
that no earlier `--only-new` run exported. Re-importing a recipe replaces it in
Paprika, including edits made there, so skipping exported recipes keeps those
edits. The history is `paprika_exported.json` in the kptncook directory
(`KPTNCOOK_HOME`, by default `~/.kptncook`); only `--only-new` runs read or
write it. The first `--only-new` run therefore exports every saved recipe.
Delete the file to start over. The command reports how many recipes it
skipped; if nothing is new, it writes no file. To send a recorded recipe
again, export it by ID without `--only-new` (an ID together with `--only-new`
is refused). A recipe is recorded once its file is published: with
`--per-recipe` after each file, otherwise after the combined archive. An export
whose publication is uncertain is not recorded. Neither is a recipe whose cover
download failed with a network or server error (a transport error, HTTP 408, 429
or 5xx): it is exported without a cover, the command reports it, and the next
`--only-new` run exports it again. If you edit such a recipe in Paprika before
that, importing the later export replaces your edits. A cover that is missing
online (HTTP 404) or refused, for example as too large, does not lead to another
export. Concurrent `--only-new` runs
wait up to 30 seconds for each other, then stop with an error. An invalid
history is refused and left unchanged; if the history cannot be updated after
an export, the command names the written export and fails.

The Paprika and Tandoor exports write their files into the current directory
and never overwrite an existing file. If the preferred name (the asciified
recipe title, or `allrecipes.paprikarecipes` for a Paprika export of several
recipes) is taken, for example by an earlier export or by a second recipe with
the same title, the recipe id and then a counter are appended
(`Title-<recipe id>.zip`, `Title-<recipe id>-2.zip`, `allrecipes-2.paprikarecipes`).
The command output lists the names that were actually written.
Title-derived names are limited to 240 UTF-8 bytes, including extension and any
recipe ID/counter suffix. The display title stem is shortened on character
boundaries after transliteration, when applicable; suffixes remain intact and
collision attempts retain that byte limit. Long or localized titles stay complete
inside the recipe JSON and Markdown's quoted `title` front matter.
Each publication tries at most 16 sequential names, then four names with a random
16-hex identity suffix (20 link attempts total). If all collide, export stops with
an error asking you to move existing exports or choose another location. Existing
files remain unchanged; publication and directory-sync rules also cover fallback
names.
Archives, Markdown notes and their images are fully copied and flushed in sibling
staging before atomic no-clobber publication. An incomplete copy stops before
any final name is linked for that file, and existing files remain unchanged.
The copy verifies the opened regular file's size and generation through EOF.
After publication, source cleanup checks that the original path still names
the copied generation, preserving a replacement or a modified source.

ZIP archive creation checks every container write, including library exports
without a byte budget. Paprika's budgeted export also checks writes of its
gzip-compressed members. An incomplete write aborts before archive publication.

Markdown checks the initial staged byte count of each image and note before
publishing it. If a note write is incomplete,
the exporter attempts to remove that recipe's published image and reports
the failed recipe while preserving earlier exports. The exporter publishes
each Markdown asset and syncs its directory before publishing the note that
references it. Directory entries
for newly created Markdown export/assets directories are synced before use;
each final export directory is synced after its file is linked. Unsupported
directory-sync operations retain the portability fallback; real I/O errors are
reported. Sibling staging, linking and cleanup use one open destination
directory, and sync uses that same descriptor. Platforms without
directory-relative file operations (Windows) stage, link, sync and clean up
by path in the destination directory instead; staging stays exclusive and
linking never replaces an existing file, but a destination moved during
publication is not detected there. The destination filesystem must support
hard links (FAT/exFAT and some network mounts do not); otherwise export stops
with an error naming the directory and publishes no partial final file.
If a link reports an error after installing the export's staging inode at the
final name, the export verifies the link and proceeds with directory sync.
When the final name cannot be inspected, the export reports that publication
could not be confirmed and retains any assets the note may reference.
With directory-relative publication, if the destination path moves or refers
to a replacement directory after linking, the export reports the movement and
the linked filename in the original directory. The replacement directory is
left alone. Batch receipts list the requested path under `uncertain_paths` so
it can be checked before retrying. With path-based publication the export
source is left in place; the exporter's temporary directory that holds it is
removed afterwards.
Failures before note publication remove attempt-owned assets when safe and sync
the asset directory after removal. If either operation raises an I/O error,
the export attempts to log uncertain asset cleanup and reports the original note
failure even if logging raises. Warnings about a failed staging unlink are also
best-effort and preserve the publication result. Paprika, Tandoor and
Markdown also warn if a temporary staging directory cannot be removed. A
confirmed archive or Markdown note and its image still count as completed.
If staging failed earlier, the original export error reaches the caller.
A failure or interruption during post-link directory sync reports the published
path with uncertain durability, retaining all visible files and assets a
visible note references.
Tandoor and Markdown stop at the first failed recipe. Their CLI errors list
completed exports and Markdown assets, the failing recipe ID, and the count of
untouched recipes. The error separately lists current paths with uncertain
publication or durability and retained assets. Earlier completed exports are
never removed.
Library callers receive `BatchExportError` with `completed_paths`,
`completed_assets`, `failed_recipe_id`, `remaining_count`, `uncertain_paths` and
`retained_assets`; successful return types are unchanged. Counts exclude the
failing recipe. These receipts are bounded by the 4,096-recipe batch admission.
Inspect those files before retrying; a retry uses a free filename. Forced
termination may leave hidden `.kptncook-*` staging or complete unreferenced assets.
Final names contain complete files; power-loss durability depends on filesystem
support for file/directory sync.
Paprika serializes and compresses one recipe at a time, so cover/JSON memory
does not grow with the number of exported recipes. Its small single-recipe and
bulk serialization helpers remain available to library callers; the bulk helper
still materializes its results when called directly.
Exports that write one file per recipe (Tandoor, Markdown and Paprika with
`--per-recipe`) give each recipe a cumulative 100 MiB asset allowance and a
256 MiB output-work allowance, so their total size is not limited. Paprika's
combined archive has one allowance for all its recipes: 1 GiB of assets and
4 GiB of output work. If a collection exceeds it, the error suggests
`--per-recipe`. The 10 MiB per-image limit and the 4,096-recipe count ceiling
apply in addition. Markdown inspects at most 4,097 recipes from an iterable and
refuses an oversized batch before creating export directories or downloading
images. If Content-Length exceeds the remaining asset allowance,
the download stops before reading the body. Downloads charge each received
chunk before retaining it, including
chunks from failed or oversized optional images. The downloader may receive one
extra chunk to detect overflow. Exhausting an allowance stops the batch.

ZIP members read from disk are charged for each chunk before compression,
including bytes added after the source's initial stat. Output also charges other
data fed into compression, actual gzip/ZIP writes, staged Markdown notes/assets
and sibling publication copies before each write. Header rewrites count again;
hard links add no data bytes. These are cumulative work ceilings, not final
archive-size estimates; temporary copies consume allowance even when later
deleted. Allowances start anew for each recipe file or combined archive.
A limit error preserves earlier completed Tandoor/Markdown files and reports the
same partial-batch receipts above. By default, Paprika publishes one archive for
the whole batch: staged recipes are not completed exports, and a limit refusal before its
final link leaves all recipes unpublished. `BatchExportError.unpublished_count`
reports recipes without a completed export (including any uncertain current
publication), separately from the untouched count; final Paprika assembly errors
use `archive` as the failing identity. Inspect receipts before retrying. Direct rendering/serialization helpers do
not constitute a file-export batch; their existing return types are unchanged.
The library `PaprikaExporter.save_recipes` helper builds its archive from exactly
the requested IDs, including an empty archive for an empty request. Reusing its
work directory never includes stale or unrelated `.paprikarecipe` files; those
unrequested files are left untouched.
The helper stages all gzip sidecars and the ZIP before changing any destination
files. A failure while preparing a sidecar or the ZIP preserves the previous
archive and sidecars. Once ready, it replaces the requested sidecars one at a
time and then replaces the archive. A replacement failure may leave some
complete sidecars visible with the previous archive. A directory sync failure
after archive replacement reports uncertain durability and retains visible files.
Paprika preserves quotes, backslashes, whitespace and Unicode in recipe text.
All three local exporters preflight every recipe ID before writing any output:
IDs must be portable single filename components of at most 128 bytes (no slash,
backslash, NUL, dot segments, reserved names or overlong components). IDs do not
need to be 24-digit OIDs. Tandoor and Markdown keep valid opaque IDs unchanged in
recipe content. Paprika 4 only accepts UUIDs as recipe `uid`, so the Paprika
export derives a stable uppercase UUID (UUIDv5) from the ID; the archive member
name `recipe_<id>.paprikarecipe` keeps the original ID. Because the `uid` is
stable, importing a later export into Paprika replaces the recipe there,
including edits made in Paprika.
An unsafe ID refuses the batch before downloads or file creation. This check
covers ID components; other filesystem failures remain subject to the existing
export error behavior.
Absent or ambiguous Paprika covers are optional, like failed downloads: every
recipe's text remains in the archive with empty photo fields.
Paprika shrinks the embedded cover (`photo_data`) to a thumbnail on import and
keeps full resolution only for images in `photos`/`photo_large`.
`kptncook export-recipes-to-paprika --full-size-photos` embeds the cover there
as well, so Paprika keeps the full image. Each cover is then written twice,
which doubles the image output counted against the output allowance:
fewer recipes fit into one combined archive (roughly half with typical covers).
Photo names keep the cover's `.jpg`, `.jpeg`, `.png`, `.webp` or `.gif`
suffix; any other or missing suffix becomes `.jpg`.
Its temporary archive files are removed on success and failure; only the final
export persists. Export errors are reported instead of silently omitting recipes.

### HTTP diagnostics

HTTP failures display the status and caller-supplied action, or a fixed transport
category (timeout, connection, network, protocol or HTTP error). Raw exceptions,
request URLs and arbitrary response messages are omitted, so echoed API keys,
bearer tokens and signed URLs cannot enter diagnostics. Only a small allowlist
of known protocol details is displayed as plain text (for example
`missing_kptnkey` and recipe uniqueness messages). JSON details must fit in
16 KiB and use `application/json` or an `application/*+json` media type,
case-insensitively. Malformed, unexpected and oversized bodies are ignored.
CLI error boundaries escape Rich markup before rendering.

### Repository warnings

Incoming recipes are validated before any repository write.
Store reads accept regular files only (symlinks are refused) and are limited to
64 MiB of UTF-8 JSON, including files that grow while being read. Invalid encoding,
nonregular files and oversized stores stop reads and mutations without replacing
the primary or recovery snapshot. A missing store remains an empty repository.
Before parsing JSON, the reader verifies that the byte count matches the size of
the opened file. An incomplete read stops listings and mutations. A complete
read can still use the opened snapshot if a writer atomically replaces the file.
Integers that exceed Python's decimal digit limit are reported as invalid JSON
without exposing the value or replacing either snapshot.
Duplicate JSON object member names at every nesting level (including escaped
spellings) are refused before model validation, with no member names or values
in the diagnostic. Repeated array values are unaffected. The repository refuses
nonfinite numbers, including overflow to infinity, anywhere in a stored recipe
or before serializing a write. It also refuses unpaired Unicode surrogates in
recipe keys and string values. Paired JSON escapes and literal supplementary
characters are accepted. Errors identify the record position without quoting
its data. Refused reads prevent exports, and refused writes preserve the
primary and recovery backup.
Library deletion calls deduplicate requested IDs in encounter order, reporting
each deleted or missing ID once and committing at most once.
Identifier-based reads and mutations reject records whose `_id.$oid` is not a
nonempty string. The error identifies the record position without exposing its
payload; mutations leave the repository and recovery backup unchanged. Repair
the malformed record manually before retrying.

Repeated OIDs within a stored snapshot or an incoming batch are refused, even
when their payloads are identical. The bounded error identifies both positions;
mutations leave main and backup bytes unchanged. Errors distinguish incoming feed
batches from stored snapshots; a repeated daily/today feed is refused in full,
including exact copies. Check the feed and retry rather than editing the local
repository for an incoming-batch error. A single incoming record may
still replace its existing unique identity. Network-to-store commands (today,
favorites, ID lookup and browsing with `--save`) capture local records before
fetching. Under the writer lock, the complete saved record for each incoming ID
must still match that baseline (including absence). A concurrent insertion,
edit or deletion of one of those IDs refuses the entire fetched batch with a
refresh conflict before backup/publication. Fetch again to retry. Changes to
unrelated IDs are retained and do not conflict; network requests never hold the
writer lock. No remote response revision ordering is assumed. Direct library
`add`/`add_list` calls remain explicit replacements; pass `expected=` to
`add_list` or `save_recipe_entries` to bind a fetch to `list_by_id()` results.
After the conflict check, a batch whose complete records already serialize
identically to the stored records leaves the primary file and previous recovery
backup intact. Save counts
include all accepted input recipes, including those already saved.

Repository mutations use standard-library advisory locks: `fcntl.flock` on
POSIX systems and a `msvcrt.locking` lock on the first byte of the lock file on
Windows. Configuration, release and Mealie sync locks use the same helper. Every mutation must acquire the stable sibling
`kptncook.json.lock` before rereading and replacing data; lock failures refuse the
write with a repository error. Competing writers wait at most 30 seconds using
a monotonic deadline, then report a busy repository without modifying data or
backup. Retry after the current writer finishes. Use a local filesystem with working advisory locks,
and retain lock files while writers may run. Lock admission opens without following
symlinks or waiting on special files, requires a regular descriptor, and verifies
that its inode still owns the stable name after acquiring the lock. The writer
rechecks the lock identity immediately before replacing the recovery backup and
again before replacing the primary. A lock change detected before backup
publication preserves both snapshots. If detected after backup publication,
the refreshed backup remains and the primary stays unchanged. The application
retains the lock file after use. If opening the lock stream fails, the writer
closes the descriptor and reports a repository lock error before touching either snapshot.
Read-only recipe/export access remains available when locking fails.

Repository-backed commands now warn if `kptncook.json` contains stored entries
that can no longer be parsed into full recipes. The command continues with the
valid recipes instead of silently dropping the bad entries. If you need to
recover, inspect `~/.kptncook/kptncook.json` and the previous snapshot in
`~/.kptncook/kptncook.json.backup`.

Writes serialize complete UTF-8 staging within the same 64 MiB limit as reads
before touching the primary or recovery backup. Over-capacity additions fail
without changing either snapshot; export and remove unneeded recipes, then retry
the smaller batch. An incomplete write to the staging file stops the mutation
before either snapshot is replaced. Every successful write remains reloadable.

Before replacing the repository, the exact bounded bytes admitted for the mutation
are copied to a sibling temporary backup, flushed and fsynced, then atomically
moved over `.backup`. An incomplete backup staging write aborts the operation
and preserves both existing files. The primary generation (device, inode, type, size and
modification/change timestamps) is checked after reading, before backup publication
and before primary replacement. A changed, removed or newly appeared primary
refuses the mutation; reload and retry after external editing has finished.
Read-only access (listing, exports, sync checks) does not take that pathname
check: a reader returns the complete generation it opened, even when a writer
atomically replaces the file meanwhile.
Backup copying never reopens an unchecked pathname or follows a substituted symlink
or FIFO. Direct library `create_backup()` calls use the same bounded regular-file
admission and acquire the same writer lock, with the same 30-second wait
budget. A direct backup holds the lock from snapshot selection through
publication and directory sync. External editors must avoid replacing files
during publication.
Backup and primary publication sync their containing directory where the OS
supports it. Genuine directory open and sync errors stop the write. If closing
the read-only sync descriptor fails, the tool attempts a short cleanup warning
and preserves the sync outcome for exports, configuration and recipe storage.
Before the first primary file is published, the store also syncs the resolved
parent chain, including directories left visible by a failed attempt.
Pre-existing ancestors the user cannot open for reading (such as a mode 0711
home directory) are skipped. On Windows, the first save also skips syncing
the drive root if opening it reports “No such file or directory”.
A genuine ancestor sync failure leaves the first primary
unpublished. Failure before backup
replacement leaves both snapshots intact. Failure syncing an already replaced
backup leaves the primary unchanged
and reports uncertain backup durability. Failure syncing an already replaced
primary reports that the new primary is published with uncertain durability;
it is never rolled back or deleted. Inspect/reload the visible primary and
backup before retrying; do not blindly restore the backup. Before renaming a
staging file, the writer verifies that its name still points to the file it
opened and synced. It also checks the primary stage before publishing the backup.
On failure, cleanup removes the writer's own staging files and preserves any
replacement at a staging name. A later primary-write failure retains the
completed backup.

## Delete recipes

Use indices from `kptncook list-recipes` or pass one or more `--oid` values.
Previews deduplicate IDs with linear membership work, retaining first-occurrence
order across indexes followed by explicit OIDs. Repeated IDs do not change
missing-ID or invalid-index reporting.

```shell
kptncook delete-recipes 0 2
kptncook delete-recipes --oid 635a68635100007500061cd7 --oid 635a68635100007500061cd8
```

The command shows the recipes and asks before deleting. `--force` skips the
question, for example `kptncook delete-recipes 0 --force`.

Python callers can omit optional CLI arguments. Calling `delete_recipes([0], [])`
prompts for confirmation unless the caller passes `force=True`.

The preview and selected store records come from one snapshot. After confirmation,
the writer lock protects a comparison of each still-present selected record with
that snapshot, including stored metadata. If any changed, the entire deletion is
refused with a reload message; no selected recipes are deleted. Reload and select
again before retrying. Unrelated recipe changes do not block deletion. Selected
IDs already removed by another writer are reported as missing; remaining unchanged
selections can still be deleted. `--force` skips the prompt and retains the same
snapshot comparison. Library callers can pass the preview's `RecipeInDb` records
as `expected={oid: record}` to `delete_by_ids`; omitting `expected` keeps the
unconditional, idempotent ID-based API.

## Dailies

Filter dailies by API fields such as recipeFilter (for example `veggie`) and
zone (timezone offset like `+02:00`). Add `--save` to store the daily recipes
in the local repository.

Dailies accepts a recipe list directly or under `recipes`, `dailies` or
`items`. Empty lists are valid. Unsupported envelopes or any non-object
list entries cause the entire response to fail before recipes are saved.

Recipe API requests that use language, store and preference defaults read all
missing values from a single settings snapshot. Library calls that supply all
three explicitly skip the settings lookup for those query parameters.

By default, no subscription status is sent. `--not-subscribed` sends
`isSubscribed=false`, as the free KptnCook app does; in a comparison on
2026-10-27 this changed only the retailer data in the response, which no
exporter uses. There is no option to claim a subscription.

```shell
kptncook dailies
kptncook dailies --zone +02:00 --recipe-filter veggie --save
kptncook dailies --not-subscribed --save
```

## Discovery

Use `discovery-screen` to list discovery list ids and types. `discovery-list`
requires `--list-type` (`latest`, `recommended`, `curated`, `automated`).
List types are case-insensitive; short flags are `-t` for `--list-type` and
`-i` for `--list-id`. For `curated` and `automated`, pass the list id from
`discovery-screen` with `--list-id`. For `latest` and `recommended`, omit
`--list-id`.

The CLI and public client accept only these four list types. List IDs are single
opaque path components containing Unicode letters/numbers or `-._~`; `.` and `..`,
percent escapes, separators, controls and query/fragment markers are refused
before authenticated requests. Unicode IDs are percent-encoded in the route.
Outer spaces are trimmed, as in the CLI's other list input normalization.

Recipe identifiers retain the supported `identifier`, `uid`, `_id`/`$oid`,
`id`, `recipeId`/`recipe_id` and recipe/summary wrapper shapes, up to 16 dictionary
levels. Explicit `identifier` and `uid` values and typed ID pairs continue to
accept nonblank opaque strings. Values without a usable string or supported
wrapper are skipped so later aliases can resolve. If no usable ID remains,
no recipe search is sent. Cycles or deeper wrappers stop resolution with a
payload-free error.
Favorites backup rejects the whole identifier batch before recipe search or
storage, including when another favorite is valid; no partial backup is saved.
Use `--no-quick-search` if you only want discovery list ids, and add `--save`
to `discovery-list` to store the resolved recipes locally.
Discovery screen entries are printed as `id | title | type` so you can copy the
list id into `discovery-list`. The screen uses the first non-null ID from `id`,
`_id`, `listId`, `list_id` and `oid`, in that order. Discovery list entries are
recipe summaries, which the CLI resolves to full recipes before printing or saving.
If `discovery-screen` receives unreadable JSON, including duplicate object
members, it exits with status 1 and a short error without rendering any entries.

```shell
kptncook discovery-screen
kptncook discovery-screen --no-quick-search
kptncook discovery-list --list-type recommended
kptncook discovery-list --list-type latest
kptncook discovery-list -t curated -i 12345 --save
kptncook discovery-list --list-type automated --list-id 67890
```

## Ingredients

Ingredient discovery and ingredient-based recipes require
`KPTNCOOK_ACCESS_TOKEN`. Ingredient ids can be repeated or comma-separated. Copy
the ID from `kptncook ingredients-popular`, which prints `id | name` and selects
the first non-null ID from `_id`, `id`, `ingredientId`, `ingredient_id` and `oid`,
in that order. Use `kptncook kptncook-access-token` to generate a token.
Popular ingredient replies may be a list of objects or contain such a list
under `ingredients`, `items` or `data`. The first list in that order is used.
An empty list reports "No popular ingredients found." Unreadable JSON, a
missing list or a non-object list entry makes the command exit with status 1
and the standard unreadable-response error before printing any entries.

The `--ingredient-id` flag is required and repeatable for
`recipes-with-ingredients` (`-i` is the short flag).
Add `--save` to `recipes-with-ingredients` to store matched recipes locally.
Recipes are resolved to full recipe payloads before printing or saving.

```shell
kptncook ingredients-popular
kptncook recipes-with-ingredients -i 123 -i 456 --save
kptncook recipes-with-ingredients --ingredient-id 123,456
```

## Onboarding recipes

The `--tag` flag is required and repeatable; tags accept repeated values or
comma-separated lists. Tags are KptnCook tag slugs (for example
`rt:diet_vegetarian`). Recipes are resolved to full recipe payloads before
printing or saving.

```shell
kptncook onboarding --tag rt:diet_vegetarian
kptncook onboarding --tag "low-carb,high-protein" --save
```

## Environment

Create the configuration file `~/.kptncook/.env` with the setup helper. It fills in
the default API key:

```shell
kptncook setup --no-fetch-access-token
```

With a KptnCook account, leave out the option: setup then also asks for your email
address and password and saves an access token, which favorites and ingredient
searches need. Setup is also installed as the separate command `kptncook-setup`.

```shell
kptncook setup
```

The `.env` is written to `$KPTNCOOK_HOME/.env` when `KPTNCOOK_HOME` is set,
otherwise to `~/.kptncook/.env`. Guided setup owns and closes its authentication
client on success and every failure, before attempting to save the token. Only a
complete successful response containing an admitted access token is saved.
A key given with `--api-key` goes into a newly created `.env` instead of the
default key. In an existing `.env`, setup initializes a missing or blank API key
under the configuration write lock. If a key is already set there, setup keeps
it, reports that it is already set, and says so if it ignored a different
`--api-key`. To change the key, edit the file.
Setup saves `--username-command` and `--password-command` together in one
configuration update. Either option can be used on its own. When fetching a
token, setup runs explicit commands as supplied and reads any omitted command
from the configuration snapshot it just saved.
Setup reads the configured API key immediately before login and checks it again
under the configuration write lock. If the key changed during login, setup
preserves the current configuration and reports that setup should be rerun.
KptnCook and Mealie tokens must contain 1–8,192 visible ASCII characters
(`!` through `~`); whitespace, controls, non-ASCII text and oversized tokens
are refused before persistence or changes to authenticated client state.
Valid opaque tokens are kept unchanged. The optional blank
`KPTNCOOK_ACCESS_TOKEN=` in the starter configuration means no token.
HTTP, transport and malformed-response failures preserve an existing token and
report a bounded diagnostic without response payloads.

Configuration is validated lazily. If you run a command before configuring the
API key, kptncook will scaffold the `.env` file with the default API key when that
command first needs settings and then exit; just re-run the command. `help`
and other non-config commands do not force `.env` validation up front.
Invalid settings produce at most 16 field diagnostics with safe error codes and
format guidance; rejected values, URLs and validator context are never printed.
Correct the named setting in your shell or `.env` and re-run the command.
Direct `Settings` validation also hides inputs in normal exception formatting;
Pydantic's programmatic `errors()` data remains sensitive and should not be logged.
Runtime settings read `.env` only from a regular UTF-8 file of at most 64 KiB,
the same admission rule used by setup. An unreadable, oversized, invalid UTF-8
or special file stops runtime configuration with a short error before client
setup. A short read or a detected in-place change is refused before parsing.
When an atomic replacement leaves the already-open file intact, the reader
can still use that complete snapshot. Missing files are treated as empty.
For library callers, `Settings(_env_file=path)` selects a different file and
`_env_file=None` disables dotenv. Constructor values take precedence over shell
variables, which take precedence over dotenv values.

Library callers can use `clear_settings_cache()` to reload settings on the next
access through `get_settings()`. An in-flight load reuses settings already
cached by another caller, even if its own load raised `SettingsError`. After a
cache clear, an in-flight load retries if the cache is still empty. A
`SettingsError` from the current generation reaches the caller when the cache
is empty. Overrides on the lazy `settings` proxy carry over to the current
cached instance.

Then set environment variables in the `~/.kptncook/.env` file (or directly in your shell). At least `KPTNCOOK_API_KEY` must be set; setup has already filled in the default key, `6q7QNKy-oIgk-IMuWisJ-jfN7s6`. If you want to sync the recipes with Mealie, set `MEALIE_URL` and either `MEALIE_API_TOKEN` or `MEALIE_USERNAME`/`MEALIE_PASSWORD`.

When kptncook creates or updates `~/.kptncook/.env`, it applies owner-only read/write permissions (`0600`) where the platform supports it, because the file may contain access tokens, passwords, or trusted shell commands. Updates are written to an owner-only temporary file next to `.env`, synced and then moved into place. Failures before replacement leave the previous file intact.
An incomplete write of the initial UTF-8 text stops the operation before any
settings are applied to the temporary file.
The containing directory is synced after replacement. Unsupported directory sync
uses the shared portability fallback; real disk errors (such as I/O failure or
full storage) exit with a value-free "Configuration was published; durability is
uncertain" diagnostic, including during first-run scaffolding. The complete new
private file stays visible; it is never rolled back or deleted. Keep that file,
check storage health and verify the configuration locally before retrying setup
or refreshing a token. Library callers receive `ConfigurationPublishedError`
(an `OSError`); scaffold calls also raise it rather than returning `False`.

Cooperating setup/token writers hold an OS file lock across rereading and atomic
publication, so concurrent updates preserve other keys. Paths are resolved before
locking, including symlink targets. The stable sibling `.<filename>.lock` (for
`.env`, `..env.lock`) is retained after use; do not delete it while writers may
be running. Manual editors must coordinate separately. Setup and runtime use python-dotenv
syntax, including single/double quotes, `export`, spaced assignments and inline
comments. Updates quote literal values (including backslashes, quotes, spaces,
`#` and newlines) and preserve unrelated lines. Normal python-dotenv `${VAR}`
interpolation still applies when reading configuration. Scaffolding uses the same
lock and does not overwrite an existing nonempty configuration. If the filesystem
cannot provide a lock, updates fail without replacing the configuration.
Lock files must be regular files with exactly one hard link; symlinks, special
files and a lock name replaced during acquisition are refused. A competing
credential writer waits at most 30 seconds, then reports a busy configuration
(guided setup reports it once instead of waiting again); retry after the current
writer finishes. Timeout or interruption closes the lock
handle without changing credentials.

Setup and credential updates read one regular UTF-8 configuration file of at
most 64 KiB, including when `.env` is a symlink to the configuration target.
Growing files are subject to the same byte limit. Updates must also fit 64 KiB
after quoting and UTF-8 encoding. An oversized update preserves the previous
file and its permissions. Only a missing file counts as empty. Unreadable,
invalid UTF-8, oversized and special files stop setup before credential
replacement. Repair the file and retry.

**Important:** The `.env` file must be created in the `~/.kptncook/` directory, NOT in the installation directory or by editing the `kptncook` executable.

If you want to back up your favorite recipes from KptnCook, you have to set the `KPTNCOOK_ACCESS_TOKEN` variable as well. You can obtain the access token by running `kptncook kptncook-access-token`; the command fetches the token and saves `KPTNCOOK_ACCESS_TOKEN` into `~/.kptncook/.env` instead of printing the raw token to stdout. It logs in without the stored token, so it also replaces an invalid one; other commands stop with a short error naming the invalid setting (never its value). A login reply without a valid token, or a recipe-list reply whose wrapper is too deep or too large, ends as a short error instead of a traceback. But you need a kptncook account to do that.
Beware: If you don't have a kptncook account, you'll lose all your favorites by creating a new one.

If closing the login client fails, `kptncook-access-token` still saves a valid
token or reports the original login error. It attempts to log a short cleanup
warning without credential or exception details.

Optional API defaults for discovery/dailies/onboarding requests:

- `KPTNCOOK_LANG` (default `de`): language of recipes, section headings and units;
  `de`, `en`, `es`, `fr` or `pt`. KptnCook sends each recipe in one language, so
  recipes that are already saved keep theirs until they are fetched again.
- `KPTNCOOK_STORE` (default `de`)
- `KPTNCOOK_PREFERENCES` (for example `rt:diet_vegetarian,`)

Optional image hosts:

- `KPTNCOOK_IMAGE_HOSTS`: comma-separated extra host names allowed to receive
  the API key with image downloads (for example `images.example.org`), in
  addition to KptnCook's image hosts. Entries are bare host names: no scheme,
  port, path, user name or IP address.

### Password Manager Integration

You can retrieve KptnCook credentials from a password manager instead of typing them interactively. Set these environment variables:

- `KPTNCOOK_USERNAME_COMMAND`: Shell command to retrieve username
- `KPTNCOOK_PASSWORD_COMMAND`: Shell command to retrieve password

Example for 1Password CLI:
```dotenv
KPTNCOOK_USERNAME_COMMAND="op read op://Personal/KptnCook/username"
KPTNCOOK_PASSWORD_COMMAND="op read op://Personal/KptnCook/password"
```

Example for pass (password-store):
```dotenv
KPTNCOOK_USERNAME_COMMAND="pass show kptncook/username"
KPTNCOOK_PASSWORD_COMMAND="pass show kptncook/password"
```

These commands are executed through your local shell. Only configure commands you trust and fully control, and treat the `.env` file as sensitive because it can contain shell commands as well as tokens and passwords.

### Ingredient Grouping (Optional)

To split ingredient lists by `ingredient.typ` (e.g., "regular" vs "basic") across
all exporters, set the toggle below. You can also customize the section labels.

```dotenv
KPTNCOOK_GROUP_INGREDIENTS_BY_TYP=true
KPTNCOOK_INGREDIENT_GROUP_LABELS="regular:You need,basic:Pantry"
```

The built-in groups appear first in `regular`, `basic` order. Overriding their
labels keeps those positions. Additional configured groups appear in the order
they are first listed, followed by other groups in first-seen order. Ingredients
retain their original order within each group. Group keys ignore case and outer
whitespace. Repeating a key with the same trimmed label is allowed. Conflicting
labels for a key cause a configuration error naming
`KPTNCOOK_INGREDIENT_GROUP_LABELS` before exporting.
Group ordering uses linear membership work even with many distinct upstream
types. Mealie step references expand each distinct source ingredient ID
once per step and retain first-occurrence reference order. Repeated IDs do not
multiply expansion work or duplicate references; distinct rows sharing one source
ID each retain their own reference.

Grouping does not change quantities: each real ingredient row is scaled exactly
once to the exported serving count. Section headings are presentation metadata,
never food or step-reference targets (Tandoor headers carry zero amount and
`no_amount`). Mealie links a step's source ID to every matching real row, including
duplicate IDs in different groups. Tandoor gets every ingredient once, on the first
step; Paprika and Markdown retain instruction text. Tandoor
omits main ingredients without a resolvable name and logs their recipe ID and
one-based row number in the source ingredient list. Groups are shown when at
least one ingredient remains. The offline
`tests/grouped_export_journey_test.py` checks these contracts together through the
native Mealie ZIP import and Tandoor/Paprika/Markdown file exporters.

### Full Configuration Example

Only the API key is required. Remove the `#` in front of the settings you want to
use and put in your own values. For Mealie, choose either the token or the user
name and password: if both are set, the token is used.

```dotenv
KPTNCOOK_API_KEY=6q7QNKy-oIgk-IMuWisJ-jfN7s6

# Favorites and ingredient searches; `kptncook kptncook-access-token` sets this
# KPTNCOOK_ACCESS_TOKEN=your-access-token

# Mealie
# MEALIE_URL=https://mealie.example.com/api
# MEALIE_API_TOKEN=your-mealie-api-token
# MEALIE_USERNAME=user
# MEALIE_PASSWORD=password

# Mealie inventory budget in seconds (positive, finite, at most 86400)
# MEALIE_INVENTORY_TIMEOUT_SECONDS=120

# API defaults
# KPTNCOOK_LANG=de
# KPTNCOOK_STORE=de
# KPTNCOOK_PREFERENCES=rt:diet_vegetarian,

# Password manager
# KPTNCOOK_USERNAME_COMMAND="op read op://Personal/KptnCook/username"
# KPTNCOOK_PASSWORD_COMMAND="op read op://Personal/KptnCook/password"

# Ingredient grouping
# KPTNCOOK_GROUP_INGREDIENTS_BY_TYP=true
# KPTNCOOK_INGREDIENT_GROUP_LABELS="regular:You need,basic:Pantry"
```

# Troubleshooting

## Common Issues

### "SyntaxError: invalid decimal literal" after defining API key

This error occurs if you accidentally edited the `kptncook` executable file instead of creating a `.env` file.

**Solution:**
1. Restore the original `kptncook` executable (reinstall if needed)
2. Create the `.env` file: `kptncook setup --no-fetch-access-token`
3. Add your environment variables to `~/.kptncook/.env`

### "Missing required configuration."

This happens when the `.env` file (`~/.kptncook/.env`) exists but has no `KPTNCOOK_API_KEY`, or when your shell sets that variable to an empty value. Remove the empty variable from your shell; `kptncook setup --no-fetch-access-token` adds the default key to the `.env` file.

### "check that MEALIE_URL ends in /api"

`MEALIE_URL` is the address of Mealie's API, for example `https://mealie.example.com/api`, not of its web page. Use the final address: kptncook does not follow redirects, such as from `http` to `https`.

# Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md) for notes on how this repository uses
coding-agent assisted maintenance.

## Install Development Version

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and
[just](https://just.systems/man/en/packages.html), then check out the repository
and install the development environment:

```shell
git clone https://github.com/ephes/kptncook.git
cd kptncook
uv sync
```

Run the checked-out version with `uv run`:

```shell
uv run kptncook --help
```

uv chooses an interpreter that matches `requires-python` (3.10 or newer,
including 3.15) through its interpreter discovery: it reuses an existing
project `.venv` when that still matches, and otherwise picks a Python based on
its discovery rules (for example a `.python-version` file or the order of
interpreters on `PATH`), so the version can differ between machines. To use a
specific interpreter, pass it explicitly, for example `uv sync -p 3.13`; uv
recreates `.venv` if it was built for a different Python. The locked compiled
dependencies ship prebuilt
wheels for these versions, so no Rust toolchain is needed; a few small packages
(such as `pyyaml` on 3.15 or `watchdog` on macOS) are still built locally.

Install the git hooks:
```shell
uv run prek install -f
```

## Quality Gates (Required)

```shell
just check
```

This runs `just lint`, `just typecheck`, and `just test` in sequence. You can
also run each step individually.

The same three gates run in GitHub Actions when the workflow is started manually (`workflow_dispatch`).

Update hook revisions:

```shell
just update-hooks
```

Target a test file or a single test in it (`tests/some_test.py::test_name`):

```shell
just test-one tests/cli_browsing_test.py
```

## Run Tests (Direct)

Run tests using uv:

```shell
uv run pytest
```

CLI browsing and export contracts run without accounts, network services or
export files. Run `uv run pytest tests/cli_browsing_test.py` to exercise the
registered commands with synthetic workflow results: discovery display and
`--no-quick-search`, ingredient/tag normalization, explicit `--save`, export
format and optional recipe ID dispatch, warnings and failure exits. Assertions
use a fixed console width and strip error styling to work on colored CI consoles.

## Disposable Mealie Integration Tests

The default local suite includes `tests/mealie_local_export_test.py`, which
imports through real loopback HTTP into a synthetic fake Mealie archive receiver
without credentials. It verifies complete ingredient notes and literal step HTML
in the final imported archive. It does not validate a real Mealie release.

`tests/mealie_integration_test.py` exercises real HTTP against an externally
provisioned **disposable** Mealie instance. It is skipped by default and requires
all three variables below; never point it at your personal or production server.
Run `read` on its own first, paste the server's token and press Enter.
The URL is the API base (including `/api`), and the token must permit recipe
creation, inventory reads, media uploads, and deletion.

```shell
read -rs MEALIE_TEST_TOKEN
```

```shell
export MEALIE_TEST_URL=http://127.0.0.1:19001/api
export MEALIE_TEST_TOKEN
export MEALIE_TEST_DISPOSABLE=1
uv run pytest -q tests/mealie_integration_test.py
unset MEALIE_TEST_TOKEN MEALIE_TEST_URL MEALIE_TEST_DISPOSABLE
```

Run the same tests separately against pinned
`ghcr.io/mealie-recipes/mealie:v1.12.0` and
`ghcr.io/mealie-recipes/mealie:v3.28.0` instances. For example, start an isolated
SQLite container on a localhost-only port (use another name/port for the other
version):

```shell
docker run -d --name kptncook-mealie-v1-test \
    -p 127.0.0.1:19001:9000 \
    -e DB_ENGINE=sqlite -e ALLOW_SIGNUP=false \
    ghcr.io/mealie-recipes/mealie:v1.12.0
```

Wait until `GET /api/app/about` succeeds before obtaining a token from the
instance's login/API-token UI. The upstream installation checklists for
[v1.12.0](https://github.com/mealie-recipes/mealie/blob/v1.12.0/docs/docs/documentation/getting-started/installation/installation-checklist.md)
and [v3.28.0](https://github.com/mealie-recipes/mealie/blob/v3.28.0/docs/docs/documentation/getting-started/installation/installation-checklist.md)
list the initial login as `changeme@example.com` / `MyPassword` (unless overridden).
The client discovers the server version via
`GET /app/about`; no test-specific version override is needed. Keep tokens out of
logs, shell history, and tracked files. No KptnCook account or external KptnCook
media is used: repository/conversion fixtures are local, and a tiny step image is
served from an ephemeral localhost HTTP server.

Coverage includes same-title recipes with distinct KptnCook identities, a
second sync with no writes, ingredients/tags/instructions/nutrition roundtrip,
and step-media enrichment via PATCH. A real HTTP transport also injects a read
timeout **after** the server successfully commits an archive import; the next
sync must discover the persisted identity without deleting or retrying it.
Extras assertions allow Mealie to add ownership metadata.

A `finally` inventory cleanup deletes only recipes carrying the exact randomly
generated test identities, even when a committed response is lost. Recipe tags,
foods, and units may remain, so discard the whole instance after testing. Stop
and remove every test container (including after a failed run):

```shell
docker rm -f -v kptncook-mealie-v1-test
docker rm -f -v kptncook-mealie-v3-test
```

## Lines of Code

Show a Rich-formatted summary of lines by language, area (src, tests, scripts,
tooling), and directory:

```shell
just loc
```

This runs `slopscope` from PyPI; set `SLOPSCOPE_SPEC` to use another version or a
local checkout. It uses `cloc` when available and falls back to Python physical-line
counting when `cloc` is not installed. Compared to the previous project-local
counter, totals no longer include that removed counter implementation itself;
for example, the previous `cloc` total was 51 files and 6867 code lines, while
the migrated `slopscope` report is 50 files and 6437 code lines.

## Release Process

Use the helper commands below from a clean worktree:

1. Prepare the release metadata:
   ```shell
   just release-prepare <version>
   ```
   Preparation reads regular UTF-8 files only. Each source and each replacement
   may be at most 1 MiB. Preparation checks the input type and size and
   validates both replacement texts before publishing either file. An incomplete
   staging write aborts preparation before either source file changes.
   The changelog keeps its line-ending style (LF, CRLF or CR). A changelog
   with mixed line endings uses its first line ending throughout the prepared file.
   Preparations sharing the named changelog's directory serialize on the
   stable `.kptncook-release.lock` (30-second wait; keep this file). Both source
   generations are checked before publication and each atomic replacement.
   If publication fails or Ctrl-C interrupts it after the changelog is replaced
   and before the project file is replaced, only this attempt's changelog
   generation is restored. A conflicting edit is preserved and the error names
   a private `CHANGELOG.md.recovery-*` copy of the original for manual
   reconciliation if the copy was written in full. An incomplete recovery copy
   is removed and reported as a failed write. Ctrl-C still interrupts the command. If both replacements
   already completed, the prepared files are kept. The helper syncs the
   containing directories after publication, rollback or creation of a recovery
   copy where directory sync is supported. If a sync fails, it reports the
   visible change and uncertain durability (after Ctrl-C as a warning); a rollback still restores the
   changelog when only its recovery record cannot be synced. Inspect the named
   files before retrying. If the error names `.kptncook-release.intent`, rerun
   preparation to settle it before editing either file.
   Before the first rename, preparation records both source and staged
   generations in `.kptncook-release.intent`. After a process dies, rerun
   preparation with the same files and version. The helper first finishes the
   recorded partial release under the lock. With the same version it reports the
   recorded date; with another version it names the recovered release and
   stops so you can review it. If publication
   never started or rollback already restored the pair, preparation starts
   again. If a source or required stage differs from the recorded generations,
   the helper preserves the files and reports a recovery conflict. Inspect the
   named files and retained stages, reconcile the pair manually, then remove
   the intent before retrying. An interruption before the intent is written
   can leave unused `.kptncook-release-stage-*` files. Recovery compares
   device and inode numbers, so a filesystem that renumbers them after a
   reboot reports a recovery conflict instead.
   The advisory lock coordinates release helpers. Editors can still write
   between the final generation check and a rename.
   The TOML parser validates `project.version`; only an ordinary single-line
   string assignment in an explicit `[project]` table is supported. Quoted
   keys/strings and inline comments are preserved. Other layouts are refused
   before either file changes. Invalid inputs preserve both original files.

   This moves the current `Unreleased` section into a dated changelog entry and
   bumps `version` in `pyproject.toml`. `kptncook.__version__` is derived from
   package metadata, so no second version file needs updating.
2. Run quality gates:
   ```shell
   just check
   ```
3. Review the generated release notes if needed. Both the notes and draft
   helpers require a regular UTF-8 changelog of at most 1 MiB.
   ```shell
   just release-notes <version>
   ```
4. Commit the release prep and create a tag:
   ```shell
   git commit -am "release: v<version>"
   git tag -a v<version> -m "v<version>"
   ```
5. Push commits and tags:
   ```shell
   git push
   git push --tags
   ```
6. Draft the GitHub release from the matching changelog section:
   ```shell
   just release-draft <version>
   ```
7. Publish the GitHub release, then rebuild and publish the package as
   described in [Publish Packages](#publish-packages).

## Publish Packages

After running `just check`, rebuild the distributions for the new version and
publish them to PyPI using uv:

```shell
just clean-build
uv build
uv publish --token your_token
```

`uv publish` uploads whatever is in `dist/`, so skipping the rebuild re-uploads
the previous release's files instead of the new version.

## Development dependency checks

Run `uv sync --frozen`, then `just lint`, `just typecheck`, and `just test`.
The recipe client supports Python 3.10+. Notebook tooling (JupyterLab in the
`dev` group) requires Python 3.11.5+; older interpreters install the other
development tools without JupyterLab. Smoke-check notebooks with
`uv run --frozen python -c "import jupyterlab, tornado, setuptools"` on Python 3.11.5+.

`just test-lowest` runs the tests with the oldest versions of the direct
dependencies that `pyproject.toml` allows. Run it after changing a lower bound
or using a newer feature of a dependency: `pip install -U kptncook` keeps an
installed version that satisfies the bound, so a bound that is too low breaks
existing installations.

The notebook dependency graph locks SoupSieve 4.1 for CVE-2026-126190, with
Beautiful Soup 4.14.3. SoupSieve requires Python 3.11.5+, so the notebook marker
keeps older interpreters from falling back to an obsolete Beautiful Soup release.
The recipe client continues to support Python 3.10+.

The notebook/build lock uses setuptools 84.2.1 and Tornado 6.6.1 to address
PYSEC-2026-3447, GHSA-xmj3-9gf7-h52w, CVE-2026-116577/115927/116578 and
CVE-2026-126347. [Tornado 6.6.1 release notes](https://www.tornadoweb.org/en/stable/releases/v6.6.1.html)
cover the additional security fixes.
These findings concern development tools; they do not establish a recipe API exploit.

Run the same frozen dependency audit as CI with
`uv run --frozen python scripts/audit_python.py` (Python 3.13 in CI).
It exports runtime dependencies and all dependency groups, including the default
`dev` group's notebook/build tooling; there are no optional extras. The pinned
pip-audit 2.10.1 checks registry packages applicable to the active interpreter
and platform. This does not audit other interpreter/platform marker branches or
separate build-backend/hook environments. Export errors and advisory findings
both fail the command; it never updates the lock. CI has read-only repository
permissions and a ten-minute audit timeout.
