"""Separate received bytes from the requested source collection's scope."""

SOURCE_COVERAGE_GUIDANCE = (
    "Saving a complete response does not prove the requested dataset is complete. "
    "For ranked, displayed or preview lists, verify requested scope, totals, cutoffs "
    "and continuation metadata. If full collection coverage is required, consult the "
    "documented API or export README/index; an operation named All is not proof. "
    "Do not expand a requested displayed/top-N/historical scope to a different "
    "collection. Local result pagination only reads saved bytes; it cannot recover "
    "entries not returned by the source."
)
