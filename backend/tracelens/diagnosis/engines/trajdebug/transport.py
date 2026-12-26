"""Configure the upstream SDK client used by stages and offline evaluations."""

from tracelens.model_runtime.headers import apply_headers, merge_headers
from tracelens.model_runtime.http import model_http_client, verify_model_ssl
from tracelens.model_runtime.request_parameters import sdk_parameters
from tracelens.model_runtime.streaming import attach_streaming


def configure_model(model, *, stream, headers=None, request_parameters=None):
    # The pinned upstream model constructs its own verified HTTPX client. Replace
    # it before attaching streaming, usage and concurrency hooks to the transport.
    if not verify_model_ssl():
        current = model.http_client
        transport = model_http_client(timeout=current.timeout, trust_env=current.trust_env,
                                      follow_redirects=current.follow_redirects)
        try:
            model.client = model.client.with_options(http_client=transport)
        except Exception:
            transport.close()
            raise
        model.http_client = transport
        current.close()
    apply_headers(model, merge_headers({}, headers, stream=stream))
    if request_parameters:
        model.extra_params["extra_body"] = {**(model.extra_params.get("extra_body") or {}), **request_parameters}
    model.extra_params = sdk_parameters(model.extra_params, stream=stream)
    if stream:
        attach_streaming(model.http_client)
