"""An interactive model session, independent of the research and 实验评测 clients.

The host supplies a private directory for one approval. Reuse it after a restart.
Constructing a client does not issue a request or look up any credential.
"""

import providers
from research.client import BASE, MODEL, FULL_WIRE_BYTES, Session, Settings
from .language import session_model


def interaction_session(*, directory, approved_calls, key=None, transport=None):
    """Inject transport only for offline tests, and never combine one with a real key."""
    if type(approved_calls) is not int or approved_calls < 1:
        raise ValueError("请明确本轮授权的调用总上限。")
    if transport is None and not key:
        raise PermissionError("交互模型需要单独授权和凭据。")
    if transport is not None and key:
        raise ValueError("模拟传输不接收凭据。")
    profile = providers.current() if transport is None else None
    settings = Settings(
        profile.base_url if profile else BASE,
        profile.model if profile else MODEL,
        profile=profile,
        key=key or "",
        max_calls=approved_calls,
        per_filing=2,
        max_wire_bytes=FULL_WIRE_BYTES,
        timeout=300,
        planned=True,
    )
    options = {} if transport is None else {"transport": transport}
    session = Session(settings, directory, **options)
    session.throttle.total_cap = approved_calls
    return session


def interaction_model(**options):
    """Pass the callable as UserInteractionAgent(..., complete=...)."""
    return session_model(interaction_session(**options))
