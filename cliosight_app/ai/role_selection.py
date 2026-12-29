"""Resolve supported Cliosight roles from owner-approved captured evaluations."""

import importlib
from contextlib import closing

from cliosight_app.ai import role_capture, role_review_queue


def summary(connection, database, configured, columns, instructions):
    with closing(role_review_queue.connect(role_review_queue.path_for(database))) as queue:
        enabled = role_review_queue.routing_enabled(queue, "cliosight")
        if not enabled:
            return {"selection": {"provider": "ollama", "model": configured},
                    "selected": False, "reason": "Automatic routing is off"}
        owner = connection.execute(
            "SELECT id, username, password_hash FROM users ORDER BY id LIMIT 1").fetchone()
        if owner is None:
            raise ValueError("The Cliosight owner is unavailable")
        context = role_capture.summary_context(columns, instructions)
        profiles = role_review_queue.approved_captured_profiles(
            queue, owner["id"], role_review_queue.owner_binding(owner), "cliosight", [context])
        routing = importlib.import_module("integrations.genai-stress-testing.cliosight.role_routing")
        return routing.resolve_profiles(
            [context], "ollama", configured, profiles, True, lambda: role_capture._catalog("row_summary"),
            verify_approval=lambda profile: profile in profiles,
        )


def verifier(queue, owner, contexts, provider, model, excluded):
    routing = importlib.import_module("integrations.genai-stress-testing.cliosight.role_routing")
    enabled = role_review_queue.routing_enabled(queue, "genai")
    profiles = (role_review_queue.approved_captured_profiles(
        queue, owner["id"], role_review_queue.owner_binding(owner), "genai", contexts) if enabled else [])
    return routing.resolve_profiles(
        contexts, provider, model, profiles, enabled, lambda: role_capture._catalog("verifier"),
        excluded=excluded, verify_approval=lambda profile: profile in profiles,
    )
