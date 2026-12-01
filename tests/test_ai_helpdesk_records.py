"""The HR helpdesk answers from the asker's own company's records in HRZEST --
published policies, attendance and pay rules, leave balances -- never from
built-in policy text (utils/ai_helpdesk.py). It used to tell every company's
employees the same invented policy: 18 leave days, $50,000 health cover,
salary on the 28th."""
import pytest

import utils.ai_helpdesk as helpdesk
import utils.config as cfg
from utils.ai_helpdesk import process_helpdesk_query

# Phrases from the old built-in "policy".
_INVENTED = ("$50,000", "18 annual paid leave", "18 paid leave", "28th of every month", "1.5x", "$1,500")


def _model_down(*_args, **_kwargs):
    raise RuntimeError("ANTHROPIC_API_KEY not set")


@pytest.fixture
def model_answers(monkeypatch):
    """Stands in for the model; returns the prompts it was given."""
    prompts = []

    def _answer(prompt, **_kwargs):
        prompts.append(prompt)
        return "Answer from the company records."
    monkeypatch.setattr(helpdesk, "call_claude", _answer)
    return prompts


@pytest.fixture
def leave_type(db_engine):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO leave_types (name, annual_quota, is_active) VALUES (%s, %s, 1) RETURNING id",
                ("Helpdesk Test Leave", 7))
    lt_id = cur.fetchone()[0]
    yield {"name": "Helpdesk Test Leave", "quota": 7}
    cur.execute("DELETE FROM leave_balances WHERE leave_type_id=%s", (lt_id,))
    cur.execute("DELETE FROM leave_types WHERE id=%s", (lt_id,))
    cur.close()


@pytest.fixture
def policies(db_engine):
    """One policy the company wrote, one still holding HRZEST's starter text."""
    from migrations.column_migrations import _POLICY_SEED_CONTENT
    starter_category, _title, starter_body = _POLICY_SEED_CONTENT[0]
    cur = db_engine.cursor()
    rows = [
        ("rules", "Remote Work Helpdesk Test",
         "Remote work needs written approval from your team lead, up to 3 days a month."),
        (starter_category, "Starter Helpdesk Test", starter_body),
    ]
    for category, title, body in rows:
        cur.execute("INSERT INTO company_policies (category, title, body, is_published) VALUES (%s,%s,%s,1)",
                    (category, title, body))
    yield
    cur.execute("DELETE FROM company_policies WHERE title IN (%s, %s)", (rows[0][1], rows[1][1]))
    cur.close()


class TestTheModelIsGivenTheCompanysRecords:
    def test_employee_records_policies_and_rules(self, seed_employee, leave_type, policies, model_answers):
        res = process_helpdesk_query(seed_employee["employee_id"], "Can I work from home?")
        assert res["answer"] == "Answer from the company records."
        prompt = model_answers[0]
        assert "Helpdesk Test Leave: 7 of 7 days remaining" in prompt
        assert "Remote work needs written approval from your team lead" in prompt
        assert "Attendance and pay rules (this company's settings):" in prompt
        assert f"more than {cfg.shift_rules().grace_minutes} minutes after shift start" in prompt
        assert "Never fill a gap with typical HR practice" in prompt
        for phrase in _INVENTED:
            assert phrase not in prompt

    def test_untouched_starter_policy_text_is_left_out(self, seed_employee, policies, model_answers):
        process_helpdesk_query(seed_employee["employee_id"], "What are the terms?")
        assert "Starter Helpdesk Test" not in model_answers[0]

    def test_an_admin_gets_the_company_wide_records(self, seed_admin, leave_type, model_answers):
        process_helpdesk_query(seed_admin["username"], "Which leave types do we have?")
        prompt = model_answers[0]
        assert "Leave types (days per year):" in prompt
        assert "Helpdesk Test Leave: 7" in prompt

    def test_no_published_policies_is_said_plainly(self):
        assert helpdesk._policy_block([]) == "The company has not published any policies in HRZEST."


class TestWithoutTheModel:
    def test_a_leave_question_gets_the_employees_real_balance(self, seed_employee, leave_type, monkeypatch):
        monkeypatch.setattr(helpdesk, "call_claude", _model_down)
        answer = process_helpdesk_query(seed_employee["employee_id"], "How many paid leave days do I get?")["answer"]
        assert "Helpdesk Test Leave: 7 of 7 days remaining" in answer
        for phrase in _INVENTED:
            assert phrase not in answer

    def test_a_policy_question_quotes_the_companys_policy(self, seed_employee, policies, monkeypatch):
        monkeypatch.setattr(helpdesk, "call_claude", _model_down)
        answer = process_helpdesk_query(seed_employee["employee_id"], "What is the remote work policy?")["answer"]
        assert "Remote Work Helpdesk Test" in answer
        assert "written approval from your team lead" in answer

    def test_a_late_question_gets_the_companys_grace_minutes(self, seed_employee, monkeypatch):
        monkeypatch.setattr(helpdesk, "call_claude", _model_down)
        answer = process_helpdesk_query(seed_employee["employee_id"], "When am I marked late?")["answer"]
        assert f"more than {cfg.shift_rules().grace_minutes} minutes after shift start" in answer

    def test_an_unrecorded_topic_is_not_guessed(self, seed_employee, monkeypatch):
        monkeypatch.setattr(helpdesk, "call_claude", _model_down)
        answer = process_helpdesk_query(seed_employee["employee_id"], "What does dental insurance cover?")["answer"]
        assert "won't guess" in answer
        for phrase in _INVENTED:
            assert phrase not in answer

    def test_escalation_files_a_real_ticket(self, seed_employee, db_engine, monkeypatch):
        monkeypatch.setattr(helpdesk, "call_claude", _model_down)
        res = process_helpdesk_query(seed_employee["employee_id"], "I want to talk to HR about a salary error")
        assert res["escalated"] is True and res["ticket_id"]
        cur = db_engine.cursor()
        cur.execute("SELECT employee_id FROM tickets WHERE id=%s", (res["ticket_id"],))
        assert cur.fetchone()[0] == seed_employee["employee_id"]
        cur.execute("DELETE FROM tickets WHERE id=%s", (res["ticket_id"],))
        cur.close()


def test_the_starter_policy_text_is_known():
    # If this import ever broke, starter text would slip back into answers.
    assert len(helpdesk._starter_policy_bodies()) >= 6


def test_the_web_assistant_context_states_the_companys_rules(db_engine, seed_employee):
    from utils.ai_assistant import build_employee_context
    cur = db_engine.cursor()
    context = build_employee_context(cur, seed_employee["employee_id"])
    cur.close()
    assert "Attendance and pay rules (this company's settings):" in context
    assert "Assigned shift:" in context
