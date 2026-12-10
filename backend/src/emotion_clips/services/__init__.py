"""Use cases shared by the API, CLI and workers (e.g. start a scan, answer a moment).
They own transactions and call db/ and pipeline/; they never import api/."""
