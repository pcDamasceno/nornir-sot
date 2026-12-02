"""
collectors/scrapli.py - The Scrapli backend as a plugin.

Sends 'show' commands and parses them with Genie, falling back to TextFSM. The
operations in tasks/collect.py are one command each, shaped the way the
contract expects.
"""

from __future__ import annotations

import nornir_sot.tasks.collect  # noqa: F401 - registers the scrapli operations
from nornir_sot.operations import OperationCollector


class ScrapliCollector(OperationCollector):
    """Collect over Scrapli, parsing CLI output with Genie or TextFSM."""

    name = "scrapli"
    description = "Scrapli 'show' commands parsed with Genie, falling back to TextFSM"
    platforms = ("ios", "iosxr", "nxos", "eos")
