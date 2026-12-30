# SPDX-License-Identifier: Apache-2.0
"""The Mistikguard check for replies that claim an unsupported memory."""
import logging

from flask import current_app
from mistikguard.audit_judge import SUPPORTED, UNSUPPORTED, judge_claim_detailed
from mistikguard.memory_audit import audit_reply

from echo_app import config, provider

# Mistikguard logs claims at debug level and raw provider errors as warnings. Both can contain chat text.
logging.getLogger("mistikguard").disabled = True


def combine_older_messages(messages):
    """Fit every message into the entries the judge reads, by joining the oldest into one."""
    extra = len(messages) - config.JUDGE_MESSAGE_LIMIT
    if extra <= 0:
        return messages
    return ["\n- ".join(messages[:extra + 1])] + messages[extra + 1:]


def find_unsupported_claims(api_key, reply, user_messages, epoch):
    """Return sentences in the reply that claim a memory the judge found no support for.
    The check is advisory: any failure yields no claims, and errors are logged by type only.
    """
    unsupported = []
    try:
        facts = [f"{row['label']} = {row['value']}" for row in config.echo_memory.entries()]
        flagged = audit_reply(reply, facts, user_messages)[:config.MAX_CLAIM_CHECKS]
        if not flagged:
            return []
        client = provider.groq_client(api_key, timeout=config.CLAIM_CHECK_TIMEOUT_SECONDS, max_retries=0)
        for claim in flagged:
            current, relevant = config.echo_memory.snapshot(claim["sentence"], limit=config.JUDGE_FACT_LIMIT)
            if current != epoch:
                break  # The caller discards this reply, so do not send anything more.
            result = judge_claim_detailed(client, config.GROQ_MODEL, claim["sentence"],
                                          [f"{fact['key']} = {fact['value']}" for fact in relevant],
                                          combine_older_messages(user_messages))
            if result.status == UNSUPPORTED:
                unsupported.append(claim["sentence"])
            elif result.status != SUPPORTED:
                current_app.logger.warning("Memory claim check gave no verdict")
    except Exception as exc:
        current_app.logger.warning("Memory claim check failed (%s)", type(exc).__name__)
    return unsupported
