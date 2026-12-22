"""Read-only HTTP surface for APEX 69.10.48 confirmation closure."""
from __future__ import annotations

from typing import Callable, Dict, Optional
from flask import jsonify

from .quantdata_confirmation_risk_policy import evaluate


def register_quantdata_confirmation_risk_routes(
    app, *, context_provider: Optional[Callable[[], Dict]] = None
) -> None:
    @app.get("/api/quantdata/confirmation-risk-closure")
    def _quantdata_confirmation_risk_closure():
        try:
            context = context_provider() if context_provider else {}
            return jsonify({"ok": True, "closure": evaluate(context or {})})
        except Exception as exc:
            # Fail closed and preserve the route's read-only/no-500 contract.
            return jsonify({"ok": True, "closure": evaluate({}),
                            "degraded": True, "error": type(exc).__name__})
