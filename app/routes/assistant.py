from flask import Blueprint, jsonify, redirect, request, url_for
from flask_login import current_user, login_required

from app.assistant_service import (
    clear_conversation_messages,
    create_conversation,
    get_ai_provider_status,
    get_or_create_conversation,
    get_user_assistant_language,
    list_user_conversations,
    process_assistant_message,
    serialize_conversation_messages,
    set_user_assistant_language,
)
from app.i18n import LANGUAGE_OPTIONS, SUGGESTED_QUESTIONS_BY_LANG, WIDGET_UI_COPY
from app.tenancy import get_current_org_id, get_current_org_role, require_permission

assistant_bp = Blueprint("assistant", __name__, url_prefix="/assistant")


@assistant_bp.route("/")
@login_required
@require_permission("assistant.use")
def index():
    """Redirect legacy standalone assistant URL to the main dashboard with the global floating popup."""
    return redirect(url_for("dashboard.index"))


@assistant_bp.route("/api/widget/bootstrap", methods=["GET"])
@login_required
@require_permission("assistant.use")
def api_widget_bootstrap():
    """Return active conversation, recent messages, language preference, and localized suggestions for the floating widget."""
    org_id = get_current_org_id()
    lang = get_user_assistant_language(current_user.id)
    conv = get_or_create_conversation(org_id, current_user.id)
    thread = serialize_conversation_messages(org_id, current_user.id, conv.id, limit=100)
    return jsonify(
        {
            "success": True,
            "language": lang,
            "language_options": LANGUAGE_OPTIONS,
            "suggested_questions": SUGGESTED_QUESTIONS_BY_LANG,
            "widget_copy": WIDGET_UI_COPY,
            "provider_status": get_ai_provider_status(lang),
            **thread,
        }
    )


@assistant_bp.route("/api/preferences", methods=["GET", "POST"])
@login_required
@require_permission("assistant.use")
def api_preferences():
    """Get or update the authenticated user's persistent assistant language ('en' or 'hi')."""
    if request.method == "GET":
        lang = get_user_assistant_language(current_user.id)
        return jsonify(
            {
                "success": True,
                "language": lang,
                "provider_status": get_ai_provider_status(lang),
            }
        )

    payload = request.get_json(silent=True) if request.is_json else request.form
    if payload is None:
        payload = {}
    raw_lang = payload.get("language")
    try:
        saved_lang = set_user_assistant_language(current_user.id, str(raw_lang or ""))
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except PermissionError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403

    return jsonify(
        {
            "success": True,
            "language": saved_lang,
            "provider_status": get_ai_provider_status(saved_lang),
        }
    )


@assistant_bp.route("/api/conversations", methods=["GET"])
@login_required
@require_permission("assistant.use")
def api_list_conversations():
    org_id = get_current_org_id()
    lang = get_user_assistant_language(current_user.id)
    return jsonify(
        {
            "success": True,
            "language": lang,
            "provider_status": get_ai_provider_status(lang),
            "conversations": list_user_conversations(org_id, current_user.id),
        }
    )


@assistant_bp.route("/api/conversations", methods=["POST"])
@login_required
@require_permission("assistant.use")
def api_create_conversation():
    org_id = get_current_org_id()
    payload = request.get_json(silent=True) or {}
    title = (payload.get("title") or request.form.get("title") or "New Business Chat").strip()
    conv = create_conversation(org_id, current_user.id, title=title)
    return jsonify(
        {
            "success": True,
            "conversation": {
                "id": conv.id,
                "title": conv.title,
                "updated_at": conv.updated_at.isoformat() if conv.updated_at else "",
                "message_count": 0,
            },
        }
    ), 201


@assistant_bp.route("/api/conversations/<int:conversation_id>", methods=["GET"])
@login_required
@require_permission("assistant.use")
def api_get_conversation(conversation_id: int):
    org_id = get_current_org_id()
    lang = get_user_assistant_language(current_user.id)
    limit = request.args.get("limit", default=100, type=int)
    try:
        data = serialize_conversation_messages(
            org_id, current_user.id, conversation_id=conversation_id, limit=limit
        )
    except PermissionError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    return jsonify({"success": True, "language": lang, "provider_status": get_ai_provider_status(lang), **data})


@assistant_bp.route("/api/conversations/<int:conversation_id>/clear", methods=["POST"])
@login_required
@require_permission("assistant.use")
def api_clear_conversation(conversation_id: int):
    org_id = get_current_org_id()
    try:
        conv = clear_conversation_messages(org_id, current_user.id, conversation_id=conversation_id)
    except PermissionError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    return jsonify(
        {
            "success": True,
            "conversation": {"id": conv.id, "title": conv.title, "total_messages": 0},
            "messages": [],
        }
    )


@assistant_bp.route("/api/chat", methods=["POST"])
@login_required
@require_permission("assistant.use")
def api_chat():
    org_id = get_current_org_id()
    role = get_current_org_role()
    payload = request.get_json(silent=True) if request.is_json else request.form
    if payload is None:
        payload = {}

    message_text = payload.get("message") or ""
    raw_conv_id = payload.get("conversation_id")
    raw_lang = payload.get("language")
    conv_id = None
    if raw_conv_id not in (None, ""):
        try:
            conv_id = int(raw_conv_id)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Invalid conversation_id."}), 400

    try:
        result = process_assistant_message(
            org_id=org_id,
            user_id=current_user.id,
            role=role,
            prompt=message_text,
            conversation_id=conv_id,
            language=raw_lang,
        )
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except PermissionError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403

    return jsonify(result), 200
