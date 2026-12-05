# SPDX-License-Identifier: Apache-2.0
"""Coarse numbers for the cleared tier (fix round 1, B4).

A statistic of a cleared column is written with two significant figures. A percentile of
a few hundred rows is close to one row's value, and two figures do not pin a row down.
"""

SIGNIFICANT_FIGURES = 2


def two_figures(value: float) -> float:
    """`value` rounded to two significant figures. 304279.3 becomes 300000.0."""
    return float(f"{value:.{SIGNIFICANT_FIGURES - 1}e}")
