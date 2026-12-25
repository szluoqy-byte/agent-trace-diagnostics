"""Reference markers shared by archive readers and checks for unavailable evidence."""

BODY = "_trajectory_blob_ref"
BLOCK = "_trajectory_block_ref"
FIELDS = {"toolset_ref": "toolset", "model_config_ref": "model_config"}
UNAVAILABLE = "_gdeclaw_unavailable"


def blob_count(value):
    if isinstance(value, dict):
        return len(value.keys() & {BODY, BLOCK, UNAVAILABLE, *FIELDS}) + sum(blob_count(item) for item in value.values())
    if isinstance(value, list):
        return sum(blob_count(item) for item in value)
    return 0
