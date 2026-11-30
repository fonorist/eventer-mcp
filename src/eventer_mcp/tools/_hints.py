"""Tool annotation presets: hints that tell clients what a tool does (not security)."""

from mcp.types import ToolAnnotations

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
# Adds something new; calling twice creates/adds twice.
ADDITIVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
# Overwrites existing values; calling twice with the same input changes nothing more.
OVERWRITES = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)
# Changes only the caller's own, easily re-set details: not destructive, so clients don't
# ask for confirmation on every small change.
UPDATES_MINE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
# Takes back something of the caller's (e.g. a claim); a second call fails (nothing left).
UNDOES_MINE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
# Safe to repeat, adds/sets something (e.g. joining, marking done).
IDEMPOTENT_ADD = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
# Removes something for good; a second identical call fails (already gone).
REMOVES = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
)

# Shared help text for consumption labels (see labels.py).
LABELS_HELP = (
    "Consumption labels from: meat, fish, pork, alcohol, dairy. Used for fair cost splitting."
)
