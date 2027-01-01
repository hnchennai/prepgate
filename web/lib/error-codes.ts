// What an engine code means, in fixed words, and what to do next (2b contract: a refusal is
// mapped by its token on the web side, never by the engine's sentence). No sentence takes a
// value: the engine's numbers stay in the engine. tests/unit/error-codes.test.ts holds every
// file refusal of engine/src/prepgate_engine/errors.py to a sentence here.

export interface CodeWords {
  what: string;
  next: string;
}

const NEW_RUN = "Start a new run with a fixed file.";

const WORDS: Record<string, CodeWords> = {
  // The file as it is cannot be checked (errors.py FILE_REFUSALS).
  FILE_TOO_LARGE: { what: "This file is over the 50 MB limit.", next: "Split the file, or save fewer columns, and start a new run." },
  FILE_EMPTY: { what: "This file is empty.", next: NEW_RUN },
  ROW_CAP_EXCEEDED: { what: "This file has more data rows than the limit of 5,00,000.", next: "Split the file and start a new run with each part." },
  TOO_MANY_COLUMNS: { what: "This file has more columns than the engine reads.", next: "Save the file with fewer columns and start a new run." },
  TOO_MANY_CELLS: {
    what: "This file has more cells, counted as rows times columns, than the engine reads. A cell far from the rest of the data counts every empty cell before it.",
    next: "Clear stray cells far from the data, or split the file, and start a new run.",
  },
  UNSUPPORTED_FILE_TYPE: {
    what: "This is not a CSV file or an XLSX workbook. Older .xls files and workbooks with macros (.xlsm) are not read.",
    next: "Save the sheet as .xlsx or .csv and start a new run.",
  },
  WORKBOOK_ENCRYPTED: { what: "This workbook is password-protected.", next: "Remove the password, save the workbook, and start a new run with it." },
  WORKBOOK_UNPACKED_TOO_LARGE: { what: "This workbook unpacks to more than the engine reads.", next: "Copy the sheet into a new workbook, or save it as CSV, and start a new run." },
  WORKBOOK_PART_TOO_LARGE: {
    what: "A part of this workbook is larger than the engine reads: its shared text, its styles, its list of sheets or its merged cells.",
    next: "Copy the sheet into a new workbook, or save it as CSV, and start a new run.",
  },
  WORKBOOK_TEXT_TOO_LARGE: { what: "The cells of this sheet hold more text than the engine reads.", next: "Save the sheet as CSV, or split it, and start a new run." },
  WORKBOOK_TOO_MANY_PARTS: { what: "This workbook is made of more parts than the engine reads.", next: "Copy the sheet into a new workbook and start a new run." },
  WORKBOOK_UNREADABLE: { what: "This workbook could not be read.", next: "Open it in a spreadsheet program, save it again as .xlsx, and start a new run." },
  ENCODING_UNSUPPORTED: { what: "The text encoding of this file is not supported.", next: "Save it as UTF-8 or Windows-1252 and start a new run." },
  CSV_UNREADABLE: { what: "This CSV file could not be read into rows in one clear way.", next: "Check its quotes and line breaks, then start a new run." },
  SHEET_CHOICE_REQUIRED: { what: "This workbook has more than one worksheet and none was picked.", next: "Start a new run and pick the sheet to read." },
  SHEET_NOT_FOUND: { what: "The chosen worksheet is not in this workbook.", next: "Start a new run and pick a sheet the workbook has." },
  HEADER_NOT_FOUND: { what: "No header row was found. The first full row looks like data, not column names.", next: "Add a header row and start a new run." },
  PREAMBLE_REFUSED: { what: "This file has rows above the header row.", next: "Remove them and start a new run." },
  NO_DATA_ROWS: { what: "This file has no data rows under its header.", next: NEW_RUN },
  OUTCOME_COLUMN_NOT_FOUND: { what: "The outcome column that was named is not in this file.", next: "Start a new run and name the outcome column as the file's header writes it." },
  REVIEWED_COLUMN_NOT_FOUND: { what: "The reviewed columns name a column that is not in this file.", next: "Start a new run." },

  // What was typed at upload.
  AS_OF_DATE_INVALID: { what: "The as-of date could not be read.", next: "Start a new run with the date picked from the form." },
  RUN_INPUT_INVALID: { what: "A run detail is missing, too long or not one of the allowed choices.", next: "Start a new run and check the details." },
  RUN_INPUT_WORDING: { what: "A run detail holds a word that claims more than a pre-flight check can.", next: "Start a new run and use other words." },

  // The job itself.
  INTERRUPTED: { what: "The job was stopped before it finished.", next: "Start a new run to check the file again." },
  RAW_FILE_MISSING: { what: "The run has no uploaded file to read.", next: "Start a new run." },
  RAW_DELETE_UNCONFIRMED: {
    what: "The job was ended before the engine could confirm the uploaded file was deleted.",
    next: "Check the run folder and delete the uploaded file if it is still there.",
  },
  RAW_DELETE_FAILED: {
    what: "The uploaded file could not be deleted, or the engine could not confirm that it is gone.",
    next: "If the file is still in the run folder, the engine tries again each minute while it is running. If it stays there, delete it by hand.",
  },
  CONFIG_INVALID: { what: "A config file of the engine is not valid.", next: "Fix the config file the engine log names, restart the engine, and start a new run." },
  CONFIG_VALUE_INVALID: { what: "A config file of the engine has a missing or wrong value.", next: "Fix the config file the engine log names, restart the engine, and start a new run." },
  CONFIG_FILE_NEEDED: { what: "A config file the engine needs is missing.", next: "Restore the config folder, restart the engine, and start a new run." },
  SECRET_MISSING: { what: "No masking key is set for this workspace.", next: "Set the workspace key as engine/README.md says, restart the engine, and start a new run." },
  SECRET_INVALID: { what: "The workspace masking key is not valid.", next: "Set the workspace key as engine/README.md says, restart the engine, and start a new run." },
  SECRET_FILE_PERMISSIONS: { what: "The workspace key file can be read by other users.", next: "Set its mode to 0600, restart the engine, and start a new run." },
  SECRET_DIR_PERMISSIONS: { what: "The workspace key folder can be written by other users.", next: "Set its mode to 0700, restart the engine, and start a new run." },

  // Apply is held to the rules Inspect ran with (engine/README.md, "Apply").
  APPLY_CONFIG_CHANGED: { what: "PrepGate's rule files changed after Inspect checked this file, so Apply did not start. No masked file was written.", next: "Start a new run with the same file. It is checked with the rules as they are now." },

  // HTTP answers of the engine server (0b ADR decision 10).
  HTTP_CONFLICT: { what: "The engine is busy with this run, or the step was already started.", next: "Wait for the running job to end, then look at this run again." },
  HTTP_NOT_FOUND: { what: "The engine does not have this run.", next: "Check the web app and the engine use the same run store folder, then start a new run." },
  HTTP_BAD_REQUEST: { what: "The engine did not read the request.", next: "Start a new run. If it fails again, restart the web app and the engine." },
  HTTP_PAYLOAD_TOO_LARGE: { what: "The engine did not read the request.", next: "Start a new run. If it fails again, restart the web app and the engine." },
  HTTP_FORBIDDEN: { what: "The engine refused the web app.", next: "Restart the engine with its default settings, which let this web app in." },
  HTTP_INTERNAL_ERROR: { what: "The engine server failed. Details are withheld.", next: "Restart the engine and try again." },
};

const FALLBACK: CodeWords = {
  what: "The engine stopped with an error. Details are withheld to keep data out of messages.",
  next: "Start a new run. If it fails again, restart the engine.",
};

export const KNOWN_CODES: readonly string[] = Object.keys(WORDS);

/** Fixed words for an engine code. An unknown code gets the fallback and is never echoed in it. */
export function describeCode(code: string | null): CodeWords {
  return (code !== null && Object.hasOwn(WORDS, code) ? WORDS[code] : undefined) ?? FALLBACK;
}
