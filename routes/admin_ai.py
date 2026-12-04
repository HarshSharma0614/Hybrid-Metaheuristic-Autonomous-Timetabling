"""
routes/admin_ai.py - the AI Timetable Assistant page.

The assistant only ever answers from real data gathered by ai_assistant.gather_facts().
See ai_assistant.py for how the answer is produced (and how a real LLM API can be
plugged in later via the ANTHROPIC_API_KEY environment variable).
"""
from flask import jsonify, render_template, request
from flask_wtf.csrf import validate_csrf
from wtforms import ValidationError

from ai_assistant import SUGGESTED_QUESTIONS, answer, gather_facts
from routes.admin import admin_bp


@admin_bp.route("/ai-assistant")
def ai_assistant_home():
    return render_template("admin/ai_assistant.html", suggestions=SUGGESTED_QUESTIONS)


@admin_bp.route("/ai-assistant/ask", methods=["POST"])
def ai_assistant_ask():
    try:
        validate_csrf(request.form.get("csrf_token") or request.headers.get("X-CSRFToken"))
    except ValidationError:
        return jsonify({"error": "Your session expired. Refresh the page and try again."}), 400

    question = (request.form.get("question") or "").strip()
    if not question:
        return jsonify({"error": "Type a question first."}), 400
    if len(question) > 1000:
        return jsonify({"error": "That question is too long (max 1000 characters)."}), 400

    facts = gather_facts()
    result = answer(question, facts)
    return jsonify(result)
