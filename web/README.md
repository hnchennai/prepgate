# PrepGate web

The browser app for the v0.1 demo. It runs on this laptop only, beside the engine, with the
network off (spec D30, D31). No sign-in, no database, no cloud service.

**To try PrepGate**, type `./prepgate` in the repo's folder. That one command installs, builds and
starts the engine and the web app. See [the quick start](../README.md). The rest of this file is for
work on the code.

## What you need
- Node 22.12 or later, and pnpm (the version is in `package.json`, `packageManager`).
- The engine set up as in `engine/README.md` (`uv sync --frozen` in `engine/`).

## Run the web app and the engine by hand
For work on the code. Two terminals, both from the repo root.

Terminal 1, the engine (listens on `127.0.0.1:8787`):

```sh
cd engine && uv run prepgate-engine serve
```

Terminal 2, the web app (listens on `127.0.0.1:3000`):

```sh
cd web
pnpm install --frozen-lockfile
pnpm build
pnpm start
```

Open `http://127.0.0.1:3000`. For work on the app itself, `pnpm dev` starts it with live reload
on the same address.

The page shows "Engine running, version X" when the web app can reach the engine. If it says
"Engine not running", start the engine and press "Check again".

## Pages
| Page | What it does |
|---|---|
| `/` | The runs, newest first. After a delete, one line says the run was deleted, read from the engine's delete record. Every delete that has not finished is listed too. |
| `/upload` | New run: the file and its details, one button "Upload and inspect". "Use a sample file" offers the two files `./prepgate` made, and fills in the form. It is not shown when they are not there. |
| `/runs/<run_id>` | Where the run is, what failed and what to do next. Asks which sheet for a workbook with more than one, and marks a sheet hidden in Excel. If the engine could not list the sheets (500), the run is untouched and Start Inspect lists them again. |
| `/runs/<run_id>/download/pack`, `/download/masked` | The evidence pack (PDF) and the masked file (CSV or XLSX) of a run whose Apply is done. Any other word is 404. |
| `/runs/<run_id>/profile` | One row per column. No cell value. Five percentiles for a column the review shows as cleared. If the review cannot be read, no column shows them. |
| `/runs/<run_id>/checks` | Every check result, and the total rows left out of row counts. Results are Inspect's: once Apply has run, the page says so once near the top and links to the readiness page. Each row has one stable anchor, on the row itself (`lib/check-anchors.ts`): `#check-<id>` on a check's first row, `#check-<id>-col-<position>` on a later row on that column, else `#check-<id>-row-<n>`. The row a link lands on is marked, opened and focused, on a hard load and on a client navigation, and says it is Inspect's result. |
| `/runs/<run_id>/readiness` | One card per scored use case, after Apply, in the order of `scores.json`: the verdict word with one line on why, the gates (failed first, each with what it needs), the score after Apply with before beside it and the checks that lost points, why Ready with fixes or the warnings, what this file cannot tell, and the config that scored it. Before Apply has finished, one line says when readiness is scored. The run page lists each verdict and links here, and so does the Score step once it is done. |
| `/runs/<run_id>/review` | The column review, once Inspect is done (the run page links to it). Two groups: Needs a decision, then every other column. Role, class, masking, keep reason and description per column. Each change saves at once. Apply starts here, after a summary. Read-only once Apply starts, the run expires, a job runs or the engine is busy. |

Once Apply is done, the run page shows the readiness verdicts and then the two downloads. Each file
is checked against the size and SHA-256 in `bundle/manifest.json` before a byte is sent, and the
file checked is the open file that is sent. A file that does not match is not sent. One edited while
it is sent breaks the download before its last piece. The masked
Parquet, lineage and JSON files are not offered: they are in the run's `bundle/` folder.

The run page shows a "Raw file" record once the uploaded file has gone: its SHA-256, size, the
time it was deleted (IST), why, and that the engine checked it is gone. It is read from the last
256 KB of `bundle/lineage.jsonl`, else from `raw_deletion.json`. When there is no such record, or
it says the file was not deleted, the page says that and shows no hash. When `raw/` cannot be read,
the page says that it is not known whether the file is there.

A `job.json` or `run.json` that is there and cannot be read is said as that. While a job may run, the
page offers nothing that starts, cancels or deletes, and reads again every 1.5 seconds.

"Delete this run" on the run page asks the engine to delete the whole run, after a confirm. It is
not offered while a job runs: cancel the job first. The web never deletes a file itself. Files
already downloaded stay where they were saved.

An upload is at most 50 MB. The browser refuses a larger file before it sends it. The server
refuses it again before anything is written, and refuses any request over 51 MB before a page
sees it. The web app stores the file as `raw/upload.csv` or `raw/upload.xlsx`: the uploaded file's
own name is never kept. It checks the engine is running before it writes anything.

The checks page says why each check matters and what it counts, from `config/checks/checks.yaml`
(keys `why` and `measures`). The readiness page names checks by that file's `name`, and shows
each failed gate's `needs` line from `config/readiness/<use_case>.yaml`. Both files are read from
the repo beside `web/`. The catalogue is read once per server process: restart the web app to see
an edit to it. A readiness config is read again when its modified time or size changes, and its
bytes are hashed: a needs line shows only when that SHA-256 is the one `scores.json` names for
the card. A config over 256 KiB is not read. Otherwise, or when the file cannot be read, the card
says the config cannot be matched to the run and shows no needs line. A needs value is read as
the engine reads it (a ` #` starts a comment) and must pass the engine's own text rule, or it is
not shown; so is a value that goes on to a deeper line.

The readiness page reads `bundle/scores.json` up to 8 MiB. A 1,000-column synthetic tape scored
for all three use cases writes about 1.2 MiB. A larger or unreadable file shows one fixed sentence
and no card.

The upload form also asks for an optional purpose and retention, and whether the file is
synthetic test data (ticked by default). They go into `inputs.json` for the evidence pack.

Keyboard path on the upload form: Tab moves through the fields in order. "Choose a file" opens the
file picker. Space ticks or unticks a box. Enter in a field sends nothing: only "Upload and
inspect" sends the form.

A request that declares a body size it never sends is held until the server's own timeout ends it.
Only a misbehaving client does that, and nothing is written. The web app does not cut it short.

## Settings
Both are read by the web server only. Neither reaches the browser.

| Variable | Default | What it is |
|---|---|---|
| `PREPGATE_HOME` | `<repo>/.local/prepgate` | The local run store. Runs live in `runs/<run_id>/`. Give an absolute path: the engine refuses a relative one. Set the same value for both. |
| `PREPGATE_ENGINE_URL` | `http://127.0.0.1:8787` | The engine. Only a plain `http` address on this laptop is accepted. |

Next.js telemetry is off in every script (`NEXT_TELEMETRY_DISABLED=1`).

**Settings of your own shell.** `./prepgate` passes on only the few it needs, so a proxy or a Python setting cannot change how it runs. `HTTP_PROXY`, `HTTPS_PROXY` and the certificate settings still work for the first start, which downloads.

## Checks
```sh
pnpm lint
pnpm typecheck
pnpm test          # unit tests
pnpm build
pnpm test:built    # tests on the build: client bundle and rendered pages
pnpm test:offline  # the whole flow on the real engine, with the network off
```

`pnpm test:built` starts the built app on a free port with a synthetic run store and a fake
engine. Run `pnpm build` first.

`pnpm test:offline` types `./prepgate` with every address but this laptop's shut off, and walks the
flow of `docs/try-it.md` over HTTP. Every label in that file must be on the page the person is on, and
every number must be one its step showed. The check does not know what a number is about: two right numbers swapped
on one page can pass, so a person still reads the file. The two times are held to the time measured here. When the machine had other work,
only a time far too long is found, and the output says so.
Run `../prepgate prepare` first: that needs the network, and the walk does not. On a Mac the network
is shut off with `sandbox-exec` (`tests/offline/mac.sb`) and a program that tries to reach out is
killed. The Mac's own log is read too, for a program that was killed while nobody waited for it. A Mac
drops reports when many come at once, so the Linux wall, which counts every packet, is the proof. That
one runs in CI on every change. `tests/unit/linux-wall.test.ts` runs its script with stand-ins for what Linux
has. On Linux it is a network namespace, which needs `sudo`. Name lookups count as reaching out.

On a busy Mac the check may refuse to start, with "The Mac's log does not show a try to leave it". The Mac
dropped the report of a try that was made on purpose. It asks again for about two minutes first. Nothing was walked and
nothing is wrong with PrepGate: run it again when the Mac is quiet.

## What the browser may load

Every page, file and download has a Content-Security-Policy (`lib/server/content-policy.ts`, set in
`proxy.ts`, which also says which two answers of Next.js have none): the page may load from, send to by
fetch or a form, and be framed by this app alone, and a script inside the page runs only with that response's nonce.
It does not stop a page that sends the browser to another address, nor WebRTC. No code here does either. So every page is rendered per request. `tests/built/every-page.test.ts`
holds each page to it.

## Accessibility
WCAG 2.2 AA (`DESIGN.md` section 10). `axe-core` checks every page in every state
(`tests/built/every-page.test.ts`), and the states a press reaches in the unit tests. It is a test
tool and never ships. Two of its rules are off, because jsdom draws nothing.
`color-contrast`: `tests/helpers/contrast.ts` reads each text's colours from the class names and
measures them instead. `target-size`: nothing here measures how large a control is. The same helper
file, `tests/helpers/axe.ts`, adds rules axe-core does not have: a place that scrolls has a name, a
column header says it is one, and a dialog opens on the button that changes nothing.

The keyboard keeps its place. After a page change the focus goes to the new page's title
(`components/shell/page-focus.tsx`), and so it does when a control with the focus goes away on the same
page. A button that stays takes the focus back when its work ends. A line
that only a screen reader reads says when a job runs and when it is done. Each page has its own title
in the browser's tab, in fixed words.
