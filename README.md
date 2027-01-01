# PrepGate

PrepGate checks a lender's data file before it goes near an AI model.
It finds personal data, runs data quality checks, and masks the file after a person has reviewed it.
Then it scores the file for each use case and writes an evidence pack as a PDF.

It runs on one laptop, with the network off. It is a pre-flight check, not a certification.

PrepGate by Suresh Kumar Rajendran.

## Quick start

**Synthetic data only.** Do not use real customer data with this version. The repo, its tests and its sample files hold made-up data, and PrepGate makes two sample files for you.

You need a Mac or Linux laptop with:

- Node.js 22.12 or later, from nodejs.org
- pnpm 11.2.2: `npm install --global pnpm@11.2.2`. If npm says the file already exists, use `corepack prepare pnpm@11.2.2 --activate`
- uv 0.10.6 or later, from docs.astral.sh/uv. It brings the right Python with it.
- Pango, which draws the PDF. On a Mac: `brew install pango`. On Debian or Ubuntu: `sudo apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0`

Get the code:

```
git clone https://github.com/hnchennai/prepgate.git
cd prepgate
```

Start PrepGate:

```
./prepgate
```

The first start needs the internet. It installs what PrepGate needs, builds it and makes the sample files. If something is missing, it says what, and how to get it. After that you can turn the network off, and a later start takes a few seconds.

When it says **PrepGate is running**, open http://127.0.0.1:3000 in your browser.

**Next:** [Try PrepGate in 10 minutes](docs/try-it.md) walks a sample loan book from upload to evidence pack.

**To stop:** press Ctrl-C in the terminal where you started it. Your runs stay on this laptop. To remove a run, open it and press **Delete this run**.

**A port is taken?** Start on others: `./prepgate --port 3001 --engine-port 8788`

**Where things are kept.** Your runs are in the store, the folder `.local/prepgate`. Set `PREPGATE_HOME` to a full path to keep them in another folder. The key that makes the tokens is not in the store. It is in your home folder, in `~/.prepgate/keys`, or in the folder that `PREPGATE_KEY_DIR` names. Keep it: without it, new tokens will not match old ones.

## What it will not do
- Send data anywhere. The engine and the web app listen only on this laptop's own address, `127.0.0.1`, and call out to nothing. CI runs the whole flow with the network off.
- Write a raw value to a log, an error or the evidence pack. Columns you keep are written unmasked in the masked export and its Parquet copy, apart from cells the last scan redacts. The run's `profile.json` also lists the common values of a code or category column with no personal data found, when 10 or more rows share the value.
- Use an LLM. There is none in v0.1.
- Keep the upload. The app deletes its copy after processing. The command line keeps the file unless you pass `--raw-retention delete` or change `config/retention/raw_file.yaml`.
- Make a credit decision.

## Limits, stated plainly
- **Detection is measured, not complete.** During the build, a reviewer wrote their own set of headers for 94 PII columns. 64% were tagged, and none of the missed ones was cleared for display. Four name words were added after that, and the set was not measured again. A missed column is hidden, not shown, but it is not masked either. Names and addresses inside free text are not detected. `engine/README.md` lists every known gap under "Limits".
- **The regulatory mapping is unverified.** Every row of `config/regulatory/rbi-dg-draft-2026-07.yaml` is a proposal, and the pack prints it as "Proposed, unverified". The RBI guidance is itself a draft. Check each row against the source text before you rely on it.
- **Tokens are a keyed hash.** Anyone with the workspace key can test candidate PAN, Aadhaar or mobile values. Equal values give equal tokens. Protect the key.
- **v0.1 is a single-user tool for one laptop.** No sign-in, no multi-tenant storage.

## What it rests on

PrepGate maps its results to the RBI guidance on data governance of July 2026. That guidance is still a draft, so the mapping can change. It is kept in files you can edit, in `config/regulatory/`.

## In this repo

- `docs/try-it.md`: the 10 minute walk.
- `docs/specs/v0.1.md`: the v0.1 spec.
- `CONSTITUTION.md`: the rules every change obeys.
- `DESIGN.md`: look and feel.
- `engine/`: the Python engine. It does all the work on the data. See [engine/README.md](engine/README.md).
- `web/`: the browser app. See [web/README.md](web/README.md).
- `synth/`: makes the synthetic loan files. See [synth/README.md](synth/README.md).
- `config/`: the checks, the gates and the mapping.

## Help, security and licence

- To report a security problem, follow [SECURITY.md](SECURITY.md). Please do not open a public issue for one.
- To change something, read [CONTRIBUTING.md](CONTRIBUTING.md) first.
- PrepGate is licensed under Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). The packages it installs, with their licences, are in [THIRD_PARTY.md](THIRD_PARTY.md).
