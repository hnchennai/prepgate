# SPDX-License-Identifier: Apache-2.0
"""Engine errors that are safe to show and to log.

No caller writes message text. An error is a code from `ErrorCode`, and its text
comes from `MESSAGES`. The only values a message can take in are whole numbers.
"""

import re
from enum import StrEnum

# What a name written in code looks like: a step, a code, a config path, a class name.
SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.:/-]{1,128}")


class ErrorCode(StrEnum):
    UNEXPECTED_ERROR = "UNEXPECTED_ERROR"
    INTERRUPTED = "INTERRUPTED"
    BACKGROUND_FAILURE = "BACKGROUND_FAILURE"
    THREADS_STILL_RUNNING = "THREADS_STILL_RUNNING"
    OUTPUT_LOST = "OUTPUT_LOST"
    USAGE = "USAGE"
    STEP_CONTRACT = "STEP_CONTRACT"
    PIPELINE_STEP_DUPLICATE = "PIPELINE_STEP_DUPLICATE"
    PIPELINE_STEP_UNKNOWN = "PIPELINE_STEP_UNKNOWN"
    RAW_FILE_MISSING = "RAW_FILE_MISSING"
    LINEAGE_VIOLATION = "LINEAGE_VIOLATION"
    LINEAGE_PARAMETER_REFUSED = "LINEAGE_PARAMETER_REFUSED"
    LINEAGE_EVENT_INVALID = "LINEAGE_EVENT_INVALID"
    LINEAGE_CHAIN_BROKEN = "LINEAGE_CHAIN_BROKEN"
    LINEAGE_PARTIAL_LINE = "LINEAGE_PARTIAL_LINE"
    LINEAGE_RUN_MISMATCH = "LINEAGE_RUN_MISMATCH"
    LINEAGE_NOT_FOUND = "LINEAGE_NOT_FOUND"
    LOG_EVENT_REFUSED = "LOG_EVENT_REFUSED"
    LOG_FIELD_REFUSED = "LOG_FIELD_REFUSED"
    STORAGE_PATH_ESCAPE = "STORAGE_PATH_ESCAPE"
    STORAGE_NOT_FOUND = "STORAGE_NOT_FOUND"
    STORAGE_EXISTS = "STORAGE_EXISTS"
    WORKSPACE_ID_INVALID = "WORKSPACE_ID_INVALID"
    SECRET_MISSING = "SECRET_MISSING"
    SECRET_INVALID = "SECRET_INVALID"
    SECRET_FILE_PERMISSIONS = "SECRET_FILE_PERMISSIONS"
    SECRET_DIR_PERMISSIONS = "SECRET_DIR_PERMISSIONS"
    CONFIG_DIR_MISSING = "CONFIG_DIR_MISSING"
    CONFIG_INVALID = "CONFIG_INVALID"
    CONFIG_VERSION_MISSING = "CONFIG_VERSION_MISSING"
    CONFIG_TOO_LARGE = "CONFIG_TOO_LARGE"
    CONFIG_SYMLINK = "CONFIG_SYMLINK"
    INPUT_NOT_FOUND = "INPUT_NOT_FOUND"
    OUTPUT_HOLDS_INPUT = "OUTPUT_HOLDS_INPUT"
    OUTPUT_NOT_EMPTY = "OUTPUT_NOT_EMPTY"
    APPLY_NEEDS_INSPECT = "APPLY_NEEDS_INSPECT"
    APPLY_INPUT_MISMATCH = "APPLY_INPUT_MISMATCH"
    APPLY_ALREADY_RUN = "APPLY_ALREADY_RUN"
    APPLY_INPUTS_CHANGED = "APPLY_INPUTS_CHANGED"
    CONFIG_FILE_NEEDED = "CONFIG_FILE_NEEDED"
    CONFIG_VALUE_INVALID = "CONFIG_VALUE_INVALID"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    FILE_EMPTY = "FILE_EMPTY"
    ROW_CAP_EXCEEDED = "ROW_CAP_EXCEEDED"
    TOO_MANY_COLUMNS = "TOO_MANY_COLUMNS"
    TOO_MANY_CELLS = "TOO_MANY_CELLS"
    UNSUPPORTED_FILE_TYPE = "UNSUPPORTED_FILE_TYPE"
    WORKBOOK_ENCRYPTED = "WORKBOOK_ENCRYPTED"
    WORKBOOK_UNPACKED_TOO_LARGE = "WORKBOOK_UNPACKED_TOO_LARGE"
    WORKBOOK_PART_TOO_LARGE = "WORKBOOK_PART_TOO_LARGE"
    WORKBOOK_TEXT_TOO_LARGE = "WORKBOOK_TEXT_TOO_LARGE"
    WORKBOOK_TOO_MANY_PARTS = "WORKBOOK_TOO_MANY_PARTS"
    WORKBOOK_UNREADABLE = "WORKBOOK_UNREADABLE"
    ENCODING_UNSUPPORTED = "ENCODING_UNSUPPORTED"
    CSV_UNREADABLE = "CSV_UNREADABLE"
    SHEET_CHOICE_REQUIRED = "SHEET_CHOICE_REQUIRED"
    SHEET_NOT_FOUND = "SHEET_NOT_FOUND"
    HEADER_NOT_FOUND = "HEADER_NOT_FOUND"
    PREAMBLE_REFUSED = "PREAMBLE_REFUSED"
    NO_DATA_ROWS = "NO_DATA_ROWS"
    OUTCOME_COLUMN_NOT_FOUND = "OUTCOME_COLUMN_NOT_FOUND"
    AS_OF_DATE_INVALID = "AS_OF_DATE_INVALID"
    RUN_INPUT_INVALID = "RUN_INPUT_INVALID"
    PROFILE_SHAPE_INVALID = "PROFILE_SHAPE_INVALID"
    CHECK_CATALOGUE_MISMATCH = "CHECK_CATALOGUE_MISMATCH"
    FINDINGS_SHAPE_INVALID = "FINDINGS_SHAPE_INVALID"
    CHECK_STAGE_INVALID = "CHECK_STAGE_INVALID"
    REVIEWED_COLUMNS_INVALID = "REVIEWED_COLUMNS_INVALID"
    REVIEWED_COLUMN_NOT_FOUND = "REVIEWED_COLUMN_NOT_FOUND"
    GATE_INPUT_INVALID = "GATE_INPUT_INVALID"
    GATE_BUNDLE_MISMATCH = "GATE_BUNDLE_MISMATCH"
    APPLY_CONFIG_CHANGED = "APPLY_CONFIG_CHANGED"
    APPLY_DETECTION_CHANGED = "APPLY_DETECTION_CHANGED"
    KEEP_NEEDS_REASON = "KEEP_NEEDS_REASON"
    KEEP_REASON_INVALID = "KEEP_REASON_INVALID"
    KEEP_REASON_HAS_PII = "KEEP_REASON_HAS_PII"
    TOKEN_COLLISION = "TOKEN_COLLISION"
    SHAPE_CHANGED = "SHAPE_CHANGED"
    RESIDUAL_PII_FOUND = "RESIDUAL_PII_FOUND"
    REVIEWED_FROM_OTHER_INSPECT = "REVIEWED_FROM_OTHER_INSPECT"
    SCORE_INPUT_INVALID = "SCORE_INPUT_INVALID"
    SCORE_CONFIG_MISMATCH = "SCORE_CONFIG_MISMATCH"
    SCORE_BUNDLE_INVALID = "SCORE_BUNDLE_INVALID"
    RAW_FILE_CHANGED = "RAW_FILE_CHANGED"
    RAW_DELETE_FAILED = "RAW_DELETE_FAILED"
    RAW_DELETE_REFUSED = "RAW_DELETE_REFUSED"
    RAW_FILE_HAS_LINKS = "RAW_FILE_HAS_LINKS"
    RUN_INPUT_WORDING = "RUN_INPUT_WORDING"
    KEEP_REASON_WORDING = "KEEP_REASON_WORDING"
    PACK_INPUT_INVALID = "PACK_INPUT_INVALID"
    PACK_FONTS_MISSING = "PACK_FONTS_MISSING"
    PACK_BUNDLE_INVALID = "PACK_BUNDLE_INVALID"
    # Slice 0b-1, fix round 1: the local server.
    RAW_DELETE_UNCONFIRMED = "RAW_DELETE_UNCONFIRMED"
    SERVER_PORT_UNAVAILABLE = "SERVER_PORT_UNAVAILABLE"
    SERVER_HOME_IN_USE = "SERVER_HOME_IN_USE"
    SERVER_HOME_NOT_ABSOLUTE = "SERVER_HOME_NOT_ABSOLUTE"
    # Slice 3b-1: the review routes, and a description per column (D60, D64).
    REVIEW_INVALID = "REVIEW_INVALID"
    REVIEW_INCOMPLETE = "REVIEW_INCOMPLETE"
    DESCRIPTION_INVALID = "DESCRIPTION_INVALID"
    DESCRIPTION_HAS_PII = "DESCRIPTION_HAS_PII"
    DESCRIPTION_WORDING = "DESCRIPTION_WORDING"


_WITHHELD = "Details are withheld to keep data out of messages."
_NOT_STORED = " Nothing was stored."
_NAMED_IN_LOG = "The log line before this one names the file."

MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.UNEXPECTED_ERROR: "The engine failed. " + _WITHHELD,
    ErrorCode.INTERRUPTED: "The run was interrupted.",
    ErrorCode.BACKGROUND_FAILURE: "Something failed outside the steps. " + _WITHHELD,
    ErrorCode.THREADS_STILL_RUNNING: (
        "A background thread was still running when the run ended. The process was stopped."
    ),
    ErrorCode.OUTPUT_LOST: (
        "The result could not be written to standard output. Do not treat this run as reported."
    ),
    ErrorCode.USAGE: "The command line is not valid.",
    ErrorCode.STEP_CONTRACT: "A step did not return the run context.",
    ErrorCode.PIPELINE_STEP_DUPLICATE: "Two steps in one phase have the same name.",
    ErrorCode.PIPELINE_STEP_UNKNOWN: "The step to insert after is not there.",
    ErrorCode.RAW_FILE_MISSING: "The run has no input file.",
    ErrorCode.LINEAGE_VIOLATION: (
        "A step changed {columns} column(s) or the column order without a lineage event. "
        "The run was stopped."
    ),
    ErrorCode.LINEAGE_PARAMETER_REFUSED: (
        "A lineage parameter has a type, a length or a character that is not allowed."
    ),
    ErrorCode.LINEAGE_EVENT_INVALID: "A lineage event has a field that is wrong.",
    ErrorCode.LINEAGE_CHAIN_BROKEN: (
        "The lineage log in the output folder does not verify. Nothing was added."
    ),
    ErrorCode.LINEAGE_PARTIAL_LINE: (
        "The lineage log ends in a partial line, so an earlier run crashed. "
        "That run is finished. Start a new run in a fresh output folder."
    ),
    ErrorCode.LINEAGE_RUN_MISMATCH: "The lineage log in the output folder belongs to another run.",
    ErrorCode.LINEAGE_NOT_FOUND: "The lineage file was not found.",
    ErrorCode.LOG_EVENT_REFUSED: "A log event is not in the list of log events.",
    ErrorCode.LOG_FIELD_REFUSED: "A log field has a name, a type or a value that is not allowed.",
    ErrorCode.STORAGE_PATH_ESCAPE: "A storage key points outside its folder.",
    ErrorCode.STORAGE_NOT_FOUND: "A file the engine needs is not in storage.",
    ErrorCode.STORAGE_EXISTS: "A file is already in storage and would have been overwritten.",
    ErrorCode.WORKSPACE_ID_INVALID: (
        "The workspace id must be 1 to 64 lower-case letters, digits or hyphens."
    ),
    ErrorCode.SECRET_MISSING: "No key is set for this workspace.",
    ErrorCode.SECRET_INVALID: "The workspace key is not 32 or more varied bytes of hex.",
    ErrorCode.SECRET_FILE_PERMISSIONS: (
        "The workspace key file can be read by other users. Set its mode to 0600."
    ),
    ErrorCode.SECRET_DIR_PERMISSIONS: (
        "The workspace key folder can be written by other users. Set its mode to 0700."
    ),
    ErrorCode.CONFIG_DIR_MISSING: "The config folder was not found.",
    ErrorCode.CONFIG_INVALID: (
        "A config file is not a clean YAML mapping. Anchors, aliases and repeated keys "
        "are refused. " + _NAMED_IN_LOG
    ),
    ErrorCode.CONFIG_VERSION_MISSING: (
        "A config file has no usable top-level version key. " + _NAMED_IN_LOG
    ),
    ErrorCode.CONFIG_TOO_LARGE: "A config file is over 1 MB. " + _NAMED_IN_LOG,
    ErrorCode.CONFIG_SYMLINK: "The config folder holds a symbolic link. " + _NAMED_IN_LOG,
    ErrorCode.INPUT_NOT_FOUND: "The input file was not found.",
    ErrorCode.OUTPUT_HOLDS_INPUT: "The output folder must not hold the input file.",
    ErrorCode.OUTPUT_NOT_EMPTY: (
        "The output folder is not empty. Inspect starts a run in a fresh, empty folder."
    ),
    ErrorCode.APPLY_NEEDS_INSPECT: (
        "The output folder does not hold a finished, intact Inspect. Run Inspect first."
    ),
    ErrorCode.APPLY_INPUT_MISMATCH: "The input file is not the file that Inspect read.",
    ErrorCode.APPLY_ALREADY_RUN: (
        "Apply was already started in this output folder. Start a new run in a fresh folder."
    ),
    ErrorCode.APPLY_INPUTS_CHANGED: (
        "The run inputs that Inspect saved are missing or were changed. Run Inspect again."
    ),
    ErrorCode.CONFIG_FILE_NEEDED: (
        "A config file the engine needs is not in the config folder. " + _NAMED_IN_LOG
    ),
    ErrorCode.CONFIG_VALUE_INVALID: (
        "A config file has a missing or wrong value. " + _NAMED_IN_LOG
    ),
    ErrorCode.FILE_TOO_LARGE: (
        "This file is {size_mb} MB. The limit is {limit_mb} MB." + _NOT_STORED
    ),
    ErrorCode.FILE_EMPTY: "This file is empty." + _NOT_STORED,
    ErrorCode.ROW_CAP_EXCEEDED: (
        "This file has more than {limit} data rows, which is the limit." + _NOT_STORED
    ),
    ErrorCode.TOO_MANY_COLUMNS: (
        "This file has more than {limit} columns, which is the limit." + _NOT_STORED
    ),
    ErrorCode.TOO_MANY_CELLS: (
        "This file has more than {limit} cells, counted as rows times columns, which is the "
        "limit. A cell far from the rest of the data counts every empty cell before it."
        + _NOT_STORED
    ),
    ErrorCode.UNSUPPORTED_FILE_TYPE: (
        "This is not a CSV file or an XLSX workbook. Older .xls files and workbooks with "
        "macros (.xlsm) are not read. Save the sheet as .xlsx or .csv." + _NOT_STORED
    ),
    ErrorCode.WORKBOOK_ENCRYPTED: (
        "This workbook is password-protected. Remove the password and try again." + _NOT_STORED
    ),
    ErrorCode.WORKBOOK_UNPACKED_TOO_LARGE: (
        "This workbook unpacks to more than {limit_mb} MB, which is the limit." + _NOT_STORED
    ),
    ErrorCode.WORKBOOK_PART_TOO_LARGE: (
        "A part of this workbook is larger than the engine reads: its table of shared text, "
        "its styles, its list of sheets or its merged cells. Copy the sheet into a new "
        "workbook, or save it as CSV, and try again." + _NOT_STORED
    ),
    ErrorCode.WORKBOOK_TEXT_TOO_LARGE: (
        "The cells of this sheet hold more than {limit_mb} MB of text when written out, "
        "which is the limit." + _NOT_STORED
    ),
    ErrorCode.WORKBOOK_TOO_MANY_PARTS: (
        "This workbook is a zip file with more than {limit} members, which is the limit. "
        "Copy the sheet into a new workbook and try again." + _NOT_STORED
    ),
    ErrorCode.WORKBOOK_UNREADABLE: "This workbook could not be read." + _NOT_STORED,
    ErrorCode.ENCODING_UNSUPPORTED: (
        "The text encoding of this file is not supported. Save it as UTF-8 or Windows-1252."
        + _NOT_STORED
    ),
    ErrorCode.CSV_UNREADABLE: (
        "This CSV file could not be read into rows in one clear way. Check its quotes and "
        "line breaks." + _NOT_STORED
    ),
    ErrorCode.SHEET_CHOICE_REQUIRED: (
        "This workbook has {sheets} worksheets. Say which one to read." + _NOT_STORED
    ),
    ErrorCode.SHEET_NOT_FOUND: "The chosen worksheet is not in this workbook." + _NOT_STORED,
    ErrorCode.HEADER_NOT_FOUND: (
        "No header row was found. The first full row looks like data, not column names. "
        "Add a header row and try again." + _NOT_STORED
    ),
    ErrorCode.PREAMBLE_REFUSED: (
        "This file has {rows} row(s) above the header row. Remove them and try again." + _NOT_STORED
    ),
    ErrorCode.NO_DATA_ROWS: "This file has no data rows under its header." + _NOT_STORED,
    ErrorCode.OUTCOME_COLUMN_NOT_FOUND: (
        "The outcome column that was named is not in this file." + _NOT_STORED
    ),
    ErrorCode.AS_OF_DATE_INVALID: (
        "Inspect needs an as-of date written as YYYY-MM-DD, for example 2026-10-31."
    ),
    ErrorCode.RUN_INPUT_INVALID: (
        "A run input is missing, too long or not one of the allowed choices."
    ),
    ErrorCode.PROFILE_SHAPE_INVALID: (
        "The profile held a field its tier does not allow. Nothing was written."
    ),
    ErrorCode.CHECK_CATALOGUE_MISMATCH: (
        "The check catalogue and the checks in code do not match: {no_code} catalogue "
        "entry(ies) have no code, {no_entry} check(s) in code have no entry and "
        "{wrong_slice} entry(ies) are marked for the wrong slice. " + _NAMED_IN_LOG
    ),
    ErrorCode.FINDINGS_SHAPE_INVALID: (
        "A finding held a field or a value its schema does not allow. No finding was written."
    ),
    ErrorCode.CHECK_STAGE_INVALID: "Checks run at one of three stages: inspect, before or after.",
    ErrorCode.REVIEWED_COLUMNS_INVALID: (
        "The reviewed columns file is not valid. It must be the columns.json that Inspect "
        "wrote, with a role from the dictionary or null for each column, and no role that "
        "one column may hold given to two."
    ),
    ErrorCode.REVIEWED_COLUMN_NOT_FOUND: (
        "The reviewed columns file names a column that is not in this file." + _NOT_STORED
    ),
    ErrorCode.GATE_INPUT_INVALID: (
        "The gate needs a finished Inspect bundle and a generator manifest with its data "
        "file and side files beside it. One of them is missing or does not fit."
    ),
    ErrorCode.GATE_BUNDLE_MISMATCH: (
        "The bundle was not made from the file the manifest describes, or with this config."
    ),
    ErrorCode.APPLY_CONFIG_CHANGED: (
        "The config is not the config that Inspect used. Run Inspect again. Apply did not start."
    ),
    ErrorCode.APPLY_DETECTION_CHANGED: (
        "PII detection gave {columns} column(s) another class than Inspect recorded. "
        "Run Inspect again. No masked file was written."
    ),
    ErrorCode.KEEP_NEEDS_REASON: (
        "Keep was chosen for {columns} column(s) that hold PII, a quasi-identifier or free "
        "text, with no typed reason. The first is column {column_index}. Apply did not start "
        "and nothing was written."
    ),
    ErrorCode.KEEP_REASON_INVALID: (
        "The keep reason of column {column_index} is empty, longer than {limit} characters or "
        "holds a control or format character (a soft hyphen, a zero-width space). Apply did "
        "not start and nothing was written."
    ),
    ErrorCode.KEEP_REASON_HAS_PII: (
        "The keep reason of column {column_index} holds something that looks like an ID. "
        "Type a reason without one. Apply did not start and nothing was written."
    ),
    ErrorCode.TOKEN_COLLISION: (
        "Two different values got the same token. The run was stopped and no masked file "
        "was written."
    ),
    ErrorCode.SHAPE_CHANGED: (
        "A step changed the number of rows, the columns or their order. The run was stopped."
    ),
    ErrorCode.RESIDUAL_PII_FOUND: (
        "{columns} masked column(s) still held a PII pattern after masking. The run was "
        "stopped and no masked file was written."
    ),
    ErrorCode.REVIEWED_FROM_OTHER_INSPECT: (
        "The reviewed columns file was made from an Inspect of another file or with "
        "another config. Start from the columns.json that Inspect wrote in this folder. "
        "Apply did not start and nothing was written."
    ),
    ErrorCode.SCORE_INPUT_INVALID: (
        "A file readiness reads (the findings, columns.json, run_inputs.json or the "
        "lineage log) is missing or not in the shape the engine wrote."
    ),
    ErrorCode.SCORE_CONFIG_MISMATCH: (
        "The check catalogue in this config is not the one the findings were made with. "
        "Score with the config of the run, changing only files under readiness/."
    ),
    ErrorCode.SCORE_BUNDLE_INVALID: (
        "The folder does not hold a finished, intact Apply: its lineage log or a file it "
        "names does not match the manifest. Nothing was scored."
    ),
    ErrorCode.RAW_FILE_CHANGED: (
        "The input file changed after Apply read it, so it was not deleted. The run was stopped."
    ),
    ErrorCode.RAW_DELETE_FAILED: (
        "The input file could not be deleted, or the engine could not confirm that it is "
        "gone. The run was stopped."
    ),
    ErrorCode.PACK_INPUT_INVALID: (
        "A file the evidence pack reads (run inputs, columns, findings, scores or the lineage "
        "log) is missing or not in the shape the engine wrote. No pack was written."
    ),
    ErrorCode.PACK_FONTS_MISSING: (
        "The fonts of the evidence pack are not installed with the engine. No pack was written."
    ),
    ErrorCode.PACK_BUNDLE_INVALID: (
        "The folder does not hold a finished, intact Apply: its lineage log or a file it "
        "names does not match the manifest. No pack was written."
    ),
    ErrorCode.RUN_INPUT_WORDING: (
        "A run input holds a word that claims more than a pre-flight check can, and the "
        "evidence pack never prints it. Use other words."
    ),
    ErrorCode.KEEP_REASON_WORDING: (
        "The keep reason of column {column_index} holds a word that claims more than a "
        "pre-flight check can, and the evidence pack never prints it. Use other words. "
        "Apply did not start and nothing was written."
    ),
    ErrorCode.RAW_FILE_HAS_LINKS: (
        "The input file has a second name on disk (a hard link), so deleting this name would "
        "not remove its contents. It was not deleted. Remove the other name, or run with keep."
    ),
    ErrorCode.RAW_DELETE_REFUSED: (
        "The input file can be deleted only when it is given by its own path, not through a "
        "link. Apply did not start and nothing was written."
    ),
    ErrorCode.RAW_DELETE_UNCONFIRMED: (
        "The run was ended before the engine could confirm that the input file was deleted. "
        "Check the run folder and delete the file if it is still there."
    ),
    ErrorCode.SERVER_PORT_UNAVAILABLE: (
        "The engine server could not listen on that port. Another program may be using it. "
        "Stop it, or pick another port with --port."
    ),
    ErrorCode.SERVER_HOME_IN_USE: (
        "Another engine server is using this home folder. Stop it first. Nothing was changed."
    ),
    ErrorCode.SERVER_HOME_NOT_ABSOLUTE: (
        "The home folder must be an absolute path. Give a full path with --home or PREPGATE_HOME."
    ),
    ErrorCode.REVIEW_INVALID: (
        "The review was not saved. Some choices were refused. Each one is listed by column "
        "position and field."
    ),
    ErrorCode.REVIEW_INCOMPLETE: (
        "Apply did not start. The saved review has a choice Apply would refuse, such as Keep "
        "with no reason. The raw file was kept and the review can still be changed."
    ),
    ErrorCode.DESCRIPTION_INVALID: (
        "The description of column {column_index} is longer than {limit} characters or holds "
        "a control or format character (a soft hyphen, a zero-width space). Apply did not "
        "start and nothing was written."
    ),
    ErrorCode.DESCRIPTION_HAS_PII: (
        "The description of column {column_index} holds something that looks like an ID. "
        "Type a description without one. Apply did not start and nothing was written."
    ),
    ErrorCode.DESCRIPTION_WORDING: (
        "The description of column {column_index} holds a word that claims more than a "
        "pre-flight check can, and the evidence pack never prints it. Use other words. "
        "Apply did not start and nothing was written."
    ),
}


# The file as it is cannot be checked, and the person can do something about it. Only the
# ingest step raises these. A file refused in Inspect leaves the output folder empty, so
# every one of these messages ends with "Nothing was stored." and a test holds the two
# lists together.
FILE_REFUSALS = frozenset(code for code, text in MESSAGES.items() if text.endswith(_NOT_STORED))


def exc_type_name(exc_class: type) -> str:
    """The class name of an exception, if it looks like a class name. Never its text."""
    name = exc_class.__name__
    return name if name.isidentifier() and SAFE_TOKEN.fullmatch(name) else "UnknownError"


def safe_token(value: str, default: str = "unnamed") -> str:
    return value if isinstance(value, str) and SAFE_TOKEN.fullmatch(value) else default


class EngineError(Exception):
    """An expected failure: a code, whole-number parameters and catalogue text.

    There is no way to hand this class a message. That is the point. Data libraries
    put cell values inside their exception text, and a free message invites copying it.
    """

    def __init__(self, code: ErrorCode, **params: int) -> None:
        if not isinstance(code, ErrorCode):
            raise TypeError("EngineError needs a code from ErrorCode.")
        if not all(type(value) is int for value in params.values()):
            raise TypeError("EngineError parameters must be whole numbers.")
        self.code = code
        self.params = params
        self.message = MESSAGES[code].format(**params)
        super().__init__(code.value + ": " + self.message)


class LineageViolation(EngineError):
    """A step changed, added, dropped or reordered columns without the lineage event."""

    def __init__(self, step: str, columns: tuple[str, ...], reordered: bool = False) -> None:
        super().__init__(ErrorCode.LINEAGE_VIOLATION, columns=len(columns))
        self.step = safe_token(step)
        self.columns = columns
        self.reordered = reordered


class StepFailed(EngineError):
    """A step raised something unexpected. Only the class name of it is kept."""

    def __init__(self, step: str, exc_class: type) -> None:
        interrupted = issubclass(exc_class, KeyboardInterrupt)
        super().__init__(ErrorCode.INTERRUPTED if interrupted else ErrorCode.UNEXPECTED_ERROR)
        self.step = safe_token(step)
        self.exc_type = exc_type_name(exc_class)
