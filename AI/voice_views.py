import json
import os

from django.http import JsonResponse
from django.conf import settings
from .access import session_post
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required

from openai import OpenAI

from .models import InterviewSession, InterviewMessage
from .services import get_ai_response, generate_feedback, generate_hint
from .telemetry import log_api_call
from .services import summarize_answer
from .interview_utils import INTRO_QUESTIONS, generate_tts

@login_required
@require_POST
@session_post
def voice_next_question(request):
    data = request.payload
    session_id = data.get("session_id")
    user_text = data.get("text")
    if not user_text or len(user_text)>20000:
        return JsonResponse({"error":"Invalid answer"},status=400)

    session = request.interview

    intro_text = "Hi, welcome to NIT Jamshedpur interview. Please introduce yourself briefly."
    question_count = int(request.session.get("question_count", 10))
    warmup_enabled = bool(request.session.get("warmup", False))
    warmup_count = 2 if warmup_enabled else 0
    total_questions = question_count + warmup_count

    # ================= INTRO =================
    if user_text == "__START__":
        InterviewMessage.objects.create(
            session=session,
            sender="ai",
            message=intro_text
        )

        audio_url = generate_tts(session.id, intro_text)

        return JsonResponse({
            "text": intro_text,
            "audio_url": audio_url,
            "phase": "intro",
            "question_index": 0,
            "total_questions": total_questions
        })

    # ================= SAVE USER ANSWER =================
    InterviewMessage.objects.create(
        session=session,
        sender="user",
        message=user_text
    )

    # Record STT source if provided for telemetry
    stt_source = data.get("stt_source") if isinstance(data, dict) else None
    try:
        log_api_call("stt_event", model=None, prompt_text=None, response=None, extra={"session_id": session_id, "stt_source": stt_source})
    except Exception:
        pass

    # ================= MAIN INTERVIEW =================
    conversation = list(
        session.messages.order_by("id").values("sender", "message")
    )

    ai_messages = session.messages.filter(sender="ai").exclude(message=intro_text).count()
    if ai_messages >= total_questions:
        closing_text = "Thanks for completing the interview. I will now generate your feedback."
        InterviewMessage.objects.create(
            session=session,
            sender="ai",
            message=closing_text
        )
        return JsonResponse({
            "text": closing_text,
            "audio_url": generate_tts(session.id, closing_text),
            "phase": "complete",
            "question_index": ai_messages,
            "total_questions": total_questions
        })

    last_answer = session.messages.filter(sender="user").order_by("id").last()
    last_answer_text = last_answer.message if last_answer else ""
    last_word_count = len(last_answer_text.split())
    if last_word_count >= 60:
        answer_quality = "strong"
    elif last_word_count >= 30:
        answer_quality = "medium"
    else:
        answer_quality = "weak"

    config = {
        "role": request.session.get("interview_role"),
        "branch": request.session.get("interview_branch"),
        "difficulty": request.session.get("interview_difficulty"),
        "stack": request.session.get("interview_stack", []),
        "duration_minutes": request.session.get("duration_minutes"),
        "question_index": ai_messages + 1,
        "total_questions": total_questions,
        "interviewer_style": request.session.get("interviewer_style"),
        "warmup_active": warmup_enabled and (ai_messages < warmup_count),
        "answer_quality": answer_quality,
        "focus_dsa": int(request.session.get("focus_dsa", 40)),
        "focus_system_design": int(request.session.get("focus_system_design", 35)),
        "focus_behavioral": int(request.session.get("focus_behavioral", 25)),
    }

    try:
        ai_question = get_ai_response(
            session.interview_type,
            conversation,
            config
        )
    except Exception:
        # Fallback keeps interview flow alive even if AI provider is slow/unavailable.
        fallback_questions = [
            "Can you explain a recent project you worked on and the challenges you solved?",
            "How would you design a scalable API endpoint for high traffic?",
            "What trade-offs do you consider when choosing data structures in production code?",
            "Describe a bug you faced recently and how you debugged it step by step.",
        ]
        ai_question = fallback_questions[ai_messages % len(fallback_questions)]

    # Mark one question as a programming/code-editor question (ensure at least one)
    use_code_editor = False
    q_index = ai_messages + 1
    # choose the 3rd question as programming question (simple heuristic)
    if q_index == 3:
        use_code_editor = True

    InterviewMessage.objects.create(
        session=session,
        sender="ai",
        message=ai_question
    )

    return JsonResponse({
        "text": ai_question,
        "audio_url": generate_tts(session.id, ai_question),
        "phase": "main",
        "question_index": ai_messages + 1,
        "total_questions": total_questions,
        "use_code_editor": use_code_editor
    })


@login_required
@require_POST
@session_post
def voice_hint(request):
    data = request.payload
    session_id = data.get("session_id")
    text = data.get("text")

    # Fetch the session object
    session = request.interview

    # If no text provided, use last AI message
    if not text:
        last_ai = session.messages.filter(sender="ai").order_by("id").last()
        text = last_ai.message if last_ai else ""

    context = {
        "role": request.session.get("interview_role"),
        "stack": request.session.get("interview_stack", [])
    }
    hint = generate_hint(text or "", context)

    # Extend reply time by 30 seconds for this session (pseudo-logic, adjust as needed)
    # Example: set a session variable or model field to track extra time
    request.session['extra_time_for_hint'] = 30

    return JsonResponse({
        "text": hint,
        "phase": "hint",
        "extra_time": 30  # Inform frontend to allow 30s more
    })

@login_required
@require_POST
@session_post
def submit_code(request):
    code = request.payload.get("code")
    if not isinstance(code, str) or not code.strip() or len(code) > 20000:
        return JsonResponse({"error": "Provide 1 to 20000 characters"}, status=400)
    # Record as text only. Never execute candidate code.
    InterviewMessage.objects.create(session=request.interview, sender="user", message=code)
    return JsonResponse({"message": "Code saved to interview."})


@login_required
@require_POST
@session_post
def voice_skip_question(request):
    data = request.payload
    session_id = data.get("session_id")

    session = request.interview

    intro_text = "Hi, welcome to NIT Jamshedpur interview. Please introduce yourself briefly."
    question_count = int(request.session.get("question_count", 10))
    warmup_enabled = bool(request.session.get("warmup", False))
    warmup_count = 2 if warmup_enabled else 0
    total_questions = question_count + warmup_count

    ai_messages = session.messages.filter(sender="ai").exclude(message=intro_text).count()
    if ai_messages >= total_questions:
        closing_text = "Thanks for completing the interview. I will now generate your feedback."
        InterviewMessage.objects.create(
            session=session,
            sender="ai",
            message=closing_text
        )
        return JsonResponse({
            "text": closing_text,
            "audio_url": generate_tts(session.id, closing_text),
            "phase": "complete",
            "question_index": ai_messages,
            "total_questions": total_questions
        })

    InterviewMessage.objects.create(
        session=session,
        sender="user",
        message="SKIPPED"
    )

    conversation = list(
        session.messages.order_by("id").values("sender", "message")
    )

    config = {
        "role": request.session.get("interview_role"),
        "branch": request.session.get("interview_branch"),
        "difficulty": request.session.get("interview_difficulty"),
        "stack": request.session.get("interview_stack", []),
        "duration_minutes": request.session.get("duration_minutes"),
        "question_index": ai_messages + 1,
        "total_questions": total_questions,
        "interviewer_style": request.session.get("interviewer_style"),
        "warmup_active": warmup_enabled and (ai_messages < warmup_count),
        "answer_quality": "weak",
        "focus_dsa": int(request.session.get("focus_dsa", 40)),
        "focus_system_design": int(request.session.get("focus_system_design", 35)),
        "focus_behavioral": int(request.session.get("focus_behavioral", 25)),
    }

    ai_question = get_ai_response(
        session.interview_type,
        conversation,
        config
    )

    InterviewMessage.objects.create(
        session=session,
        sender="ai",
        message=ai_question
    )

    return JsonResponse({
        "text": ai_question,
        "audio_url": generate_tts(session.id, ai_question),
        "phase": "main",
        "question_index": ai_messages + 1,
        "total_questions": total_questions
    })
