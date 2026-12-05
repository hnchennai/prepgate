# SPDX-License-Identifier: Apache-2.0
"""Column role suggestions from header text. The engine suggests, a person confirms."""

from prepgate_engine.roles.match import HeaderInput, RoleResult, suggest_roles
from prepgate_engine.roles.normalise import (
    HeaderVocabulary,
    header_vocabulary,
    normalise_header,
    tokens_of,
)

__all__ = [
    "HeaderInput",
    "HeaderVocabulary",
    "RoleResult",
    "header_vocabulary",
    "normalise_header",
    "suggest_roles",
    "tokens_of",
]
