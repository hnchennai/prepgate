// `./prepgate proof`: what the generator planted in a sample file, and what Inspect found of it (D76).
// The comparing is the engine's own gate (`prepgate-engine gate`). This picks the run, gives the gate a
// copy of the two Inspect records it needs, and prints its counts. Counts and fixed words only: never
// a cell value and never a column name. The run's own folder is read and never written.
import { copyFileSync, existsSync, lstatSync, mkdtempSync, readdirSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { CONFIG, ENGINE, readJson, SAMPLE_FILES, SAMPLES_DIR, say, Stop, storeFolder } from "./common.mjs";
import { enginePython, manifestOf, runStep } from "./prepare.mjs";
import { listenForStop } from "./stopping.mjs";

const RUN_ID = /^[0-9a-f]{32}$/;

const CLASSES = { pan: "PAN", aadhaar: "Aadhaar", mobile: "Mobile", email: "Email", ifsc: "IFSC", bank_account: "Bank account", name: "Name", address: "Address" };

const MISSED = {
  column_not_tagged: "the column was not marked as PII",
  column_scanned_not_masked: "it was read as free text, and this cell was not marked",
  partial_cover: "only part of the value was marked",
  format_not_supported: "it is written in a form PrepGate does not look for",
};

const ALARMS = {
  "lookalike:ticket_12_digits": "12-digit ticket numbers",
  "lookalike:date_followed_by_number": "a date with a number after it",
  "lookalike:loan_id_in_text": "loan numbers",
};

const NOT_LOOKED_FOR = {
  name_in_text: "Names of people inside free text",
  address_in_text: "Addresses inside free text",
  bank_account_bare_in_text: "Bank account numbers alone inside free text",
  landline: "Landline numbers",
  pan_with_inner_spaces: "PANs typed with spaces inside",
  upi_id: "UPI IDs",
};

const number = (n) => n.toLocaleString("en-IN");
/** Rounded down, so 99.99% never reads as 100%. */
const percent = (share) => (share === null ? "" : `${Math.floor(share * 100 + 1e-9)}%`);

function table(head, rows) {
  const widths = head.map((title, i) => Math.max(title.length, ...rows.map((row) => row[i].length)));
  const line = (cells) => `  ${cells.map((cell, i) => (i === 0 ? cell.padEnd(widths[i]) : cell.padStart(widths[i]))).join("   ")}`.trimEnd();
  say(line(head));
  say(`  ${widths.map((w) => "-".repeat(w)).join("   ")}`);
  for (const row of rows) say(line(row));
}

const isFolder = (at) => lstatSync(at, { throwIfNoEntry: false })?.isDirectory() ?? false;
const isFile = (at) => lstatSync(at, { throwIfNoEntry: false })?.isFile() ?? false;

/** The run asked for, or the newest one. */
function findRun(store, asked) {
  const runs = path.join(store, "runs");
  if (asked !== undefined) {
    if (!RUN_ID.test(asked)) throw new Stop("A run id is 32 letters and digits. It is the last part of the run page's address.");
    if (!isFolder(path.join(runs, asked))) throw new Stop("There is no run with that id in the store.");
    return path.join(runs, asked);
  }
  const names = isFolder(runs) ? readdirSync(runs).filter((name) => RUN_ID.test(name) && isFolder(path.join(runs, name))) : [];
  const dated = names.map((name) => ({ name, at: Date.parse(readJson(path.join(runs, name, "run.json"))?.created_at) || 0 }));
  if (dated.length === 0) throw new Stop("There is no run yet. Upload a sample file first.");
  return path.join(runs, dated.reduce((newest, run) => (run.at > newest.at ? run : newest)).name);
}

function print(report, sample) {
  const at = (level) => Object.fromEntries(report.rows.filter((row) => row.level === level).map((row) => [row.class, row]));
  const [columns, cells, spans] = [at("columns"), at("structured_cells"), at("text_spans")];
  const planted = (rows) => Object.keys(CLASSES).filter((id) => (rows[id]?.planted ?? 0) > 0 || (rows[id]?.false_alarms ?? 0) > 0);

  say(`Sample file: ${sample}. The generator planted the PII below. This is what Inspect found.`);
  say("\nColumns that hold PII");
  table(
    ["Class", "Columns planted", "Found", "Missed", "Cells planted", "Found", "Missed"],
    planted(columns).map((id) => {
      const [column, cell] = [columns[id], cells[id]];
      const counts = cell ? [number(cell.planted), number(cell.found), number(cell.missed)] : ["whole column", "", ""];
      return [CLASSES[id], number(column.planted), number(column.found), number(column.missed), ...counts];
    }),
  );
  say("\nPII inside free text");
  const inText = planted(spans);
  if (inText.length === 0) say("  None was planted in this sample.");
  else
    table(
      ["Class", "Planted", "Found", "Missed", "Marked in error", "Share of marks that were right"],
      inText.map((id) => [CLASSES[id], number(spans[id].planted), number(spans[id].found), number(spans[id].missed), number(spans[id].false_alarms), percent(spans[id].precision)]),
    );

  say("\nMissed, and why");
  if (report.missed_why.length === 0) say("  Nothing PrepGate looks for was missed.");
  for (const miss of report.missed_why) say(`  ${CLASSES[miss.class] ?? "Another class"}: ${number(miss.count)}. Why: ${MISSED[miss.reason] ?? "not known"}.`);

  if (report.false_alarm_why.length > 0) {
    say("\nMarked in error, and why. These are masked too, so the text loses them.");
    for (const alarm of report.false_alarm_why) say(`  ${CLASSES[alarm.class] ?? "Another class"}: ${number(alarm.count)}. What they were: ${ALARMS[alarm.reason] ?? "other text or numbers"}.`);
  }

  // What the gate counts and holds to no limit. A person must hear it from us, not find it.
  const left = new Map();
  for (const item of report.not_gated) if (item.outcome === "not_masked") left.set(item.item, (left.get(item.item) ?? 0) + item.count);
  if (left.size > 0) {
    say("\nPlanted, and not looked for by PrepGate yet. These stay in the masked file unless the column is masked or dropped.");
    for (const [item, count] of left) say(`  ${NOT_LOOKED_FOR[item] ?? "Another kind"}: ${number(count)}`);
  }
}

export async function proof(asked) {
  const store = storeFolder();
  const run = findRun(store, asked);
  if (!existsSync(enginePython)) throw new Stop("The engine is not installed yet. Run ./prepgate prepare first.");
  const profile = path.join(run, "bundle", "profile.json");
  // Apply writes columns.json again with what it masked, and keeps Inspect's own beside the bundle.
  const columns = [path.join(run, "inspect_columns.json"), path.join(run, "bundle", "columns.json")].find(isFile);
  if (!isFolder(path.join(run, "bundle")) || !isFile(profile) || columns === undefined) throw new Stop("This run has no finished Inspect. Wait for it to end, then try again.");

  const samples = path.join(store, SAMPLES_DIR);
  const read = readJson(profile)?.file?.raw_sha256;
  const sample = SAMPLE_FILES.find((name) => typeof read === "string" && readJson(path.join(samples, manifestOf(name)))?.file?.sha256 === read);
  if (sample === undefined) throw new Stop("This run is not of a sample file, so nothing was planted in it and there is nothing to compare. Choose a sample on the upload page, or give a sample run's id.");

  listenForStop();
  const copy = mkdtempSync(path.join(os.tmpdir(), "prepgate-proof-"));
  try {
    copyFileSync(profile, path.join(copy, "profile.json"));
    copyFileSync(columns, path.join(copy, "columns.json"));
    const file = path.join(copy, "report.json");
    // Exit 1 with a report: a count is below its limit. Exit 1 without one: it could not compare.
    await runStep(enginePython, ["-I", "-m", "prepgate_engine", "gate", "--bundle", copy, "--manifest", path.join(samples, manifestOf(sample)), "--config", CONFIG, "--report", file], { cwd: ENGINE });
    const report = readJson(file);
    if (report === null) throw new Stop("The comparison could not be made. The sample or the detection rules changed after this run. Start PrepGate again, upload the sample again, then try again.");
    print(report, sample);
    if (report.passed) return 0;
    say("\nThis is below the limits in config/pii/gate.yaml.");
    return 1;
  } finally {
    rmSync(copy, { recursive: true, force: true });
  }
}
