import json
from functools import wraps

from django.http import JsonResponse, Http404
from django.shortcuts import get_object_or_404
from .models import InterviewSession


def owned_session(request, value):
    try:
        key = int(str(value))
    except (ValueError, TypeError):
        raise Http404
    if not 0 < key < 2**63 or not request.user.is_authenticated:
        raise Http404
    return get_object_or_404(InterviewSession, pk=key, user=request.user)


def session_post(view):
    @wraps(view)
    def checked(request, *args, **kwargs):
        try:
            data = json.loads(request.body)
        except (ValueError, UnicodeError):
            data = None
        if not isinstance(data, dict):
            return JsonResponse({"error": "Expected JSON object"}, status=400)
        if not isinstance(data.get("text", ""), str):
            return JsonResponse({"error": "Invalid text"}, status=400)
        interview = owned_session(request, data.get("session_id"))
        if interview.pk != request.session.get("interview_session_id"):
            raise Http404
        request.interview = interview
        request.payload = data
        return view(request, *args, **kwargs)
    return checked
