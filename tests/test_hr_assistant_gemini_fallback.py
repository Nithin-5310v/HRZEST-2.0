"""HR Assistant: "Sorry, I couldn't reach the AI assistant right now" (Dec 2026).

gemini-3.6-flash, the only model the chat asked, answered this deployment's
key with HTTP 503 "experiencing high demand" or not at all within the
timeout, so every question failed. Now Gemini tries Flash-Lite models in
turn; if no AI service answers, a how-to question still gets the portal's
help text; and the chat's own errors read "Type: reason".
"""
import io
import json
import re
import time

import pytest

import utils.ai_assistant as ai


class _Resp:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


def _answer(text, finish="STOP"):
    return _Resp({"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}]})


def _busy(url):
    body = json.dumps({"error": {"message": "This model is currently experiencing high demand."}}).encode()
    return ai.urllib.error.HTTPError(url, 503, "Service Unavailable", {}, io.BytesIO(body))


@pytest.fixture
def gemini_only(monkeypatch):
    monkeypatch.setattr(ai, "_n8n_webhook_url", lambda: "")
    monkeypatch.setattr(ai, "_api_key", lambda: None)
    monkeypatch.setattr(ai, "_gemini_api_key", lambda: "g-test")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)


def _route(monkeypatch, answers):
    """Fake urlopen: answers[model] is a reply text, or None for a 503."""
    asked = []

    def fake_urlopen(req, timeout=None):
        model = req.full_url.rsplit("/", 1)[1].split(":", 1)[0]
        asked.append(model)
        if answers.get(model) is None:
            raise _busy(req.full_url)
        return _answer(answers[model])
    monkeypatch.setattr(ai.urllib.request, "urlopen", fake_urlopen)
    return asked


class TestGeminiModels:
    def test_lite_models_by_default_not_the_overloaded_flash(self):
        assert ai._GEMINI_MODELS[0] == "gemini-3.5-flash-lite"
        assert "gemini-3.6-flash" not in ai._GEMINI_MODELS

    def test_a_busy_model_falls_through_to_the_next(self, gemini_only, monkeypatch):
        asked = _route(monkeypatch, {"gemini-3.1-flash-lite": "Open Support Tickets."})
        assert ai.ask_assistant("ctx", "How do I raise a support ticket?") == (True, "Open Support Tickets.")
        assert asked == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]

    def test_the_first_model_that_answers_is_used(self, gemini_only, monkeypatch):
        asked = _route(monkeypatch, {"gemini-3.5-flash-lite": "answer", "gemini-3.1-flash-lite": "other"})
        assert ai.ask_assistant("ctx", "hi") == (True, "answer")
        assert asked == ["gemini-3.5-flash-lite"]

    def test_gemini_model_setting_goes_first(self, gemini_only, monkeypatch):
        monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
        assert ai._gemini_models() == ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
        monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")          # no duplicate
        assert ai._gemini_models() == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]

    @pytest.mark.parametrize("bad", ["../../evil", "gemini?key=x", "x" * 80, "Gemini Flash"])
    def test_a_malformed_gemini_model_setting_is_ignored(self, gemini_only, monkeypatch, bad):
        monkeypatch.setenv("GEMINI_MODEL", bad)
        assert ai._gemini_models() == list(ai._GEMINI_MODELS)

    def test_an_empty_answer_counts_as_a_failure(self, gemini_only, monkeypatch):
        replies = iter([_answer("", finish="MAX_TOKENS"), _answer("real answer")])
        monkeypatch.setattr(ai.urllib.request, "urlopen", lambda req, timeout=None: next(replies))
        assert ai.ask_assistant("ctx", "hi") == (True, "real answer")

    def test_every_model_busy_reports_each_one(self, gemini_only, monkeypatch):
        _route(monkeypatch, {})
        text, err = ai._call_gemini("sys", [{"role": "user", "content": "hi"}])
        assert text is None
        assert "gemini-3.5-flash-lite: HTTP 503" in err and "gemini-3.1-flash-lite: HTTP 503" in err

    def test_no_second_model_once_the_question_is_out_of_time(self, gemini_only, monkeypatch):
        asked = []

        def slow(req, timeout=None):
            asked.append(req.full_url)
            ai._deadline.at = time.monotonic() - 1                          # used up the budget
            raise _busy(req.full_url)
        monkeypatch.setattr(ai.urllib.request, "urlopen", slow)
        ok, _ = ai.ask_assistant("ctx", "hi")
        assert ok is False and len(asked) == 1


class TestWhenNoServiceAnswers:
    def test_a_how_to_question_gets_the_help_text(self, gemini_only, monkeypatch):
        _route(monkeypatch, {})
        ok, reply = ai.ask_assistant("ctx", "How do I raise a support ticket?")
        assert ok is True
        assert "Support Tickets tab" in reply and "busy" in reply

    @pytest.mark.parametrize("question, section", [
        ("how to apply leave?", "Apply Leave"),
        ("Where is my payslip", "Earnings"),
        ("how do I check in", "Mark Attendance"),
        ("request comp off for sunday leave", "Comp-off / OT"),   # narrower topic wins over "leave"
        ("next holiday?", "Holidays"),
    ])
    def test_help_topics(self, question, section):
        assert section in ai._help_answer(question)

    def test_any_other_question_gets_a_type_reason_error(self, gemini_only, monkeypatch):
        _route(monkeypatch, {})
        ok, reply = ai.ask_assistant("ctx", "hello")
        assert ok is False
        assert reply.startswith("AI assistant busy: ")


class TestReplies:
    def test_markdown_bold_is_removed(self, gemini_only, monkeypatch):
        _route(monkeypatch, {"gemini-3.5-flash-lite": "Open the **Support Tickets** tab."})
        assert ai.ask_assistant("ctx", "hi") == (True, "Open the Support Tickets tab.")

    def test_the_prompt_asks_for_plain_text(self):
        assert "no Markdown" in ai._SYSTEM_PROMPT

    def test_chat_errors_read_type_reason(self, monkeypatch):
        type_reason = re.compile(r"^[A-Z][^:]{2,40}: \S")
        assert type_reason.match(ai.ask_assistant("ctx", "   ")[1])
        assert type_reason.match(ai.ask_assistant("ctx", "x" * (ai.MAX_MESSAGE_LEN + 1))[1])
        monkeypatch.setattr(ai, "_n8n_webhook_url", lambda: "")
        monkeypatch.setattr(ai, "_api_key", lambda: None)
        monkeypatch.setattr(ai, "_gemini_api_key", lambda: None)
        assert type_reason.match(ai.ask_assistant("ctx", "hi")[1])
