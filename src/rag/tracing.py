"""One Langfuse trace per /ask request: IDs, counts, tokens, cost and outcomes only.

Never pass question, passage or answer text here (ADR 004). Without both keys in the
environment there is no tracing and the app behaves the same.
"""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from langfuse import Langfuse
from langfuse.span_filter import is_langfuse_span
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter


class _Off:
    """Stands in for the client and for a span when tracing is off."""

    def start_observation(self, **_: Any) -> "_Off":
        return self

    def update(self, **_: Any) -> None:
        pass

    def end(self) -> None:
        pass


OFF = _Off()


def make_client(exporter: SpanExporter | None = None) -> Langfuse | None:
    public = os.environ.get("LANGFUSE_PUBLIC_KEY", "").strip()
    secret = os.environ.get("LANGFUSE_SECRET_KEY", "").strip()
    if not public or not secret:
        print("tracing is off: the Langfuse keys are not set", file=sys.stderr)
        return None
    # A private provider and a filter: only spans made here can leave, never another library's.
    return Langfuse(
        public_key=public,
        secret_key=secret,
        tracer_provider=TracerProvider(),
        should_export_span=is_langfuse_span,
        span_exporter=exporter,
    )


@contextmanager
def observe(parent: Any, name: str, **fields: Any) -> Iterator[Any]:
    """A child of `parent` (the client, a span or OFF).

    Not start_as_current_observation: that records exception messages and stack traces,
    which can hold request text. Here an error leaves only its type name.
    """
    span = parent.start_observation(name=name, **fields)
    try:
        yield span
    except BaseException as error:
        span.update(level="ERROR", status_message=type(error).__name__)
        raise
    finally:
        span.end()
