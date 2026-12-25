"""Display metrics from GDEClaw capture envelopes."""

from math import isfinite

MEASUREMENTS = ("duration_ms", "queue_ms", "ttft_ms", "generation_ms", "attempt_duration_ms", "tps")
ATTEMPT_COUNTS = ("attempt_count", "retry_count")
PERFORMANCE_FIELDS = {*MEASUREMENTS, *ATTEMPT_COUNTS, "usage", "attempts"}
TOKEN_FIELDS = {
    "input_tokens": ("total_input_tokens", "input_tokens", "prompt_tokens"),
    "output_tokens": ("output_tokens", "completion_tokens"),
    "cached_input_tokens": ("cached_input_tokens", "cache_read_input_tokens"),
    "cache_creation_input_tokens": ("cache_creation_input_tokens",),
    "total_tokens": ("total_tokens",),
}


def mapping(value):
    return value if isinstance(value, dict) else {}


def capture_performance(data):
    response = mapping(data.get("response"))
    attempts = mapping(data.get("attempts"))
    usage = mapping(data.get("usage"))
    response_usage = mapping(response.get("usage"))
    metadata = mapping(response.get("metadata")) if response.get("type") == "tool_result" else {}
    sources = (data, attempts, mapping(data.get("execution")), metadata, mapping(metadata.get("shell_execution")))
    metrics = {}

    def add(key, sources, aliases):
        for source in sources:
            for alias in aliases:
                value = source.get(alias)
                if type(value) in (int, float) and 0 <= value < 2**53 and isfinite(value):
                    metrics[key] = value
                    return

    for key in MEASUREMENTS:
        add(key, sources, (key,))
    for key in ATTEMPT_COUNTS:
        add(key, (attempts, data), (key,))
    for key, aliases in TOKEN_FIELDS.items():
        add(key, (usage, response_usage), aliases)
    return metrics


def without_performance(envelope):
    if not isinstance(envelope, dict):
        return envelope
    return {key: value for key, value in envelope.items() if key not in PERFORMANCE_FIELDS}
