"""Read-only request-time research reports; no scanner or broker integration."""
from __future__ import annotations

from flask import jsonify, render_template, request

from .quantitative_edge_validation import DEFAULT_LIMIT, build_report, capability


def register_quantitative_edge_validation_routes(app):
    @app.get("/api/research/quantitative-edge-validation/capability")
    def quantitative_edge_validation_capability():
        return jsonify(capability())

    @app.get("/api/research/quantitative-edge-validation")
    def quantitative_edge_validation_report():
        try:
            limit = int(request.args.get("limit", DEFAULT_LIMIT))
            report = build_report(limit=limit)
        except (TypeError, ValueError) as exc:
            return jsonify({"ok": False, "status": "INVALID_REQUEST", "error": str(exc),
                            "execution_authority": False}), 400
        response = jsonify(report)
        response.headers["Cache-Control"] = "no-store"
        return response, 200 if report["ok"] else 503

    @app.get("/apex_os/quantitative-edge-validation")
    def quantitative_edge_validation_dashboard():
        report = build_report()
        return render_template("quantitative_edge_validation.html", report=report), 200 if report["ok"] else 503

