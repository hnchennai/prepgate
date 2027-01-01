# SPDX-License-Identifier: Apache-2.0
"""Config preflight: every config file a run will read, checked before the run starts.

Some steps parse their config late: the readiness files in `score`, the regulatory
mapping and the cover credit in `pack`, which runs after `raw_file`. A file off its shape
found there fails Apply after the raw file is gone (a `delete` retention removes it at the
end of Apply or after a failure). The person must fix the config and run again, and has
no input left. So `run` parses every file here first, in Inspect and in Apply, and a bad
file stops the run before any step, any lineage line or any deletion.

The check reads config only, never the data. It writes no lineage event. On success it
logs nothing. A refusal is the loader's own: `CONFIG_VALUE_INVALID` (or the code of a
missing file), and the log names the file, never its text.
"""

from prepgate_engine.apply.standardise import load_safe_fixes
from prepgate_engine.checks import validate_catalogue
from prepgate_engine.config import LoadedConfig
from prepgate_engine.pack.config import load_pack_config
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.step import check_clearable_roles
from prepgate_engine.pii.tokens import load_masking_settings
from prepgate_engine.raw_file import load_idle_limit, load_retention
from prepgate_engine.readiness.config import load_use_case
from prepgate_engine.settings import (
    IngestSettings,
    load_dictionary,
    load_ingest_settings,
    load_parsing_settings,
    load_profile_settings,
)


def preflight_config(config: LoadedConfig) -> IngestSettings:
    """Parse every config file the run's steps parse later, or refuse the run.

    Returns the ingest settings, which the command line needs next. The order is the
    order the run reads them: ingest and the catalogue first, as before this check.
    """
    settings = load_ingest_settings(config)
    # Every check in config has code, and every check in code has an entry. Or no run.
    validate_catalogue(config)
    dictionary = load_dictionary(config)
    load_parsing_settings(config)
    load_profile_settings(config)
    recognisers = load_recognisers(config)
    check_clearable_roles(recognisers, dictionary)
    load_masking_settings(config)
    load_safe_fixes(config)
    load_retention(config)
    load_idle_limit(config)
    # Every use case the config knows, chosen at upload or not: a run with none chosen
    # scores them all, and a config is checked whole, not per run.
    for use_case in settings.use_cases:
        load_use_case(config, use_case)
    # The regulatory files, the classification and the optional cover credit.
    load_pack_config(config)
    return settings
