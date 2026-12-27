"""One model reply for a helper (TD-5515).

A helper's reply comes over the streaming wire, so ``read_timeout`` is the
longest gap between two pieces and not a cap on the whole answer. The
provider retries a stream only until its first piece; one that breaks after
that is asked for again here, by the rule a turn's reply follows
(reply_retry.py). Without it one dropped connection would end the helper
and lose everything it had found.
"""

from __future__ import annotations

import asyncio

from ..config import ProviderRetryConfig
from ..logging import get_logger
from ..provider import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ProviderError,
    StreamingClient,
    complete_streamed,
)
from ..reply_retry import asked_again, resend_delay, stall_retries

log = get_logger("tstd.delegate_reply")


async def helper_reply(
    provider: StreamingClient,
    request: ChatCompletionRequest,
    retry: ProviderRetryConfig,
    *,
    session_id: str,
) -> ChatCompletionResponse | ProviderError:
    """The whole reply to *request*, or the error that ended the last try.

    The caller races this against Stop and cancels it: that closes the open
    stream, or ends the wait between two tries. A request with ``one_try`` is
    not asked again here either: the caller waits between its tries.
    """
    allowed = 0 if request.one_try else stall_retries(retry)
    retried = 0
    while True:
        # A finished reply is what it is for a turn: ``[DONE]`` alone will do.
        reply = await complete_streamed(provider, request, needs_finish=False)
        if not isinstance(reply, ProviderError) or not asked_again(
            reply.code,
            # The provider's mark for "nothing had come yet": it has already
            # spent ``provider_retry`` on such an error.
            began=not reply.retryable,
            resendable=reply.resendable,
            retried=retried,
            allowed=allowed,
        ):
            return reply
        retried += 1
        delay = resend_delay(retried, retry)
        log.warning(
            "a helper's reply broke partway, asking again",
            extra={
                "extra_fields": {
                    "session_id": session_id,
                    "code": reply.code,
                    "attempt": retried,
                    "delay": f"{delay:.2f}s",
                }
            },
        )
        await asyncio.sleep(delay)
