"""The core product flow over real HTTP: start a quiz, answer, see feedback,
finish, and confirm grading side-effects — the class of thing template greps
and unit tests can't prove."""
import re

from app import db
from tests.conftest import user_id_for


def _start_quiz(client, headers, chapter_id, n=3, **extra):
    r = client.post("/quiz/start", headers=headers,
                    data={"chapter_ids": [chapter_id], "num_questions": n,
                          "order": "adaptive", **extra})
    assert r.status_code == 303
    m = re.match(r"/quiz/(\d+)/q/0$", r.headers["location"])
    assert m, r.headers["location"]
    return int(m.group(1))


def _question_at(session_id, idx):
    with db.get_conn() as conn:
        qid = conn.execute(
            "SELECT question_id FROM session_questions WHERE session_id = ? "
            "ORDER BY position LIMIT 1 OFFSET ?", (session_id, idx)).fetchone()[0]
        return dict(conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone())


def _correct_answer_form(q):
    """The form payload that grades as correct for any question type. Short
    questions are self-graded flashcards: the form reveals the answer and posts
    self_correct=yes."""
    if q["type"] == "short":
        return {"answer": q["answer"], "self_correct": "yes"}
    return {"answer": q["answer"]}


def test_full_quiz_correct_path(client, kid, bank):
    sid = _start_quiz(client, kid, bank["chapters"]["Chapter One"], n=2)
    assert client.get(f"/quiz/{sid}/q/0", headers=kid).status_code == 200

    q0 = _question_at(sid, 0)
    r = client.post(f"/quiz/{sid}/q/0", headers=kid, data=_correct_answer_form(q0))
    assert r.status_code == 303
    assert r.headers["location"] == f"/quiz/{sid}/q/1"

    q1 = _question_at(sid, 1)
    r = client.post(f"/quiz/{sid}/q/1", headers=kid, data=_correct_answer_form(q1))
    assert r.headers["location"] == f"/quiz/{sid}/results"
    assert client.get(f"/quiz/{sid}/results", headers=kid).status_code == 200

    uid = user_id_for("kid@test.local")
    with db.get_conn() as conn:
        n_correct = conn.execute(
            "SELECT COUNT(*) FROM answers WHERE session_id = ? AND is_correct = 1",
            (sid,)).fetchone()[0]
        reps = conn.execute(
            "SELECT reps FROM review_state WHERE user_id = ? AND question_id = ?",
            (uid, q0["id"])).fetchone()["reps"]
    assert n_correct == 2
    assert reps == 1


def test_wrong_answer_goes_to_feedback(client, kid, bank):
    sid = _start_quiz(client, kid, bank["chapters"]["Chapter One"], n=2)
    r = client.post(f"/quiz/{sid}/q/0", headers=kid,
                    data={"answer": "definitely not the answer"})
    assert r.headers["location"] == f"/quiz/{sid}/f/0"
    fb = client.get(f"/quiz/{sid}/f/0", headers=kid)
    assert fb.status_code == 200
    q0 = _question_at(sid, 0)
    assert q0["answer"] in fb.text  # feedback shows the correct answer


def test_dont_know_grades_as_miss(client, kid, bank):
    sid = _start_quiz(client, kid, bank["chapters"]["Chapter One"], n=1)
    r = client.post(f"/quiz/{sid}/q/0", headers=kid, data={"dont_know": "1"})
    assert r.headers["location"] == f"/quiz/{sid}/f/0"
    q0 = _question_at(sid, 0)
    uid = user_id_for("kid@test.local")
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT reps, lapses FROM review_state WHERE user_id = ? AND question_id = ?",
            (uid, q0["id"])).fetchone()
    assert row["reps"] == 0 and row["lapses"] == 1


def test_resubmit_does_not_double_grade(client, kid, bank):
    sid = _start_quiz(client, kid, bank["chapters"]["Chapter One"], n=2)
    q0 = _question_at(sid, 0)
    client.post(f"/quiz/{sid}/q/0", headers=kid, data=_correct_answer_form(q0))
    client.post(f"/quiz/{sid}/q/0", headers=kid, data=_correct_answer_form(q0))  # browser back
    uid = user_id_for("kid@test.local")
    with db.get_conn() as conn:
        reps = conn.execute(
            "SELECT reps FROM review_state WHERE user_id = ? AND question_id = ?",
            (uid, q0["id"])).fetchone()["reps"]
        n_rows = conn.execute(
            "SELECT COUNT(*) FROM answers WHERE session_id = ? AND question_id = ?",
            (sid, q0["id"])).fetchone()[0]
    assert reps == 1  # not 2
    assert n_rows == 1


def test_endless_appends_next_question(client, kid, bank):
    sid = _start_quiz(client, kid, bank["chapters"]["Chapter One"], n=1, endless="on")
    with db.get_conn() as conn:
        seeded = conn.execute(
            "SELECT COUNT(*) FROM session_questions WHERE session_id = ?",
            (sid,)).fetchone()[0]
    assert seeded == 1  # endless seeds one question, grows per answer
    q0 = _question_at(sid, 0)
    r = client.post(f"/quiz/{sid}/q/0", headers=kid, data=_correct_answer_form(q0))
    assert r.headers["location"] == f"/quiz/{sid}/q/1"  # a next question was appended
    with db.get_conn() as conn:
        queued = conn.execute(
            "SELECT COUNT(*) FROM session_questions WHERE session_id = ?",
            (sid,)).fetchone()[0]
    assert queued == 2


def test_htmx_answer_renders_next_screen_inline(client, kid, bank):
    sid = _start_quiz(client, kid, bank["chapters"]["Chapter One"], n=2)
    q0 = _question_at(sid, 0)
    r = client.post(f"/quiz/{sid}/q/0", headers={**kid, "HX-Request": "true"},
                    data=_correct_answer_form(q0))
    assert r.status_code == 200  # rendered inline, not a 303 bounce
    assert r.headers["HX-Push-Url"] == f"/quiz/{sid}/q/1"


# --- Exact-graded (typed drill) questions + answer timing ---------------------

DRILL_BANK = {
    "topic": {"name": "Drill Topic"},
    "children": [{"name": "Sevens", "questions": [
        {"type": "short", "grade": "exact", "prompt": "7 × 8 = ?", "answer": "56"},
        {"type": "short", "grade": "exact", "prompt": "Capital of France?",
         "answer": "Paris", "choices": ["paris, france"]},
    ]}],
}


def _drill_session(client, headers):
    from app import importer
    importer.import_bank_data(DRILL_BANK)
    with db.get_conn() as conn:
        ch = conn.execute("SELECT id FROM chapters WHERE name = 'Sevens'").fetchone()["id"]
    return _start_quiz(client, headers, ch, n=2)


def _qidx(sid, prompt):
    for i in range(2):
        if _question_at(sid, i)["prompt"] == prompt:
            return i
    raise AssertionError(prompt)


def test_importer_keeps_exact_grade_mode(bank):
    from app import importer
    importer.import_bank_data(DRILL_BANK)
    with db.get_conn() as conn:
        rows = {r["prompt"]: dict(r) for r in conn.execute(
            "SELECT prompt, grade_mode, choices FROM questions")}
    assert rows["7 × 8 = ?"]["grade_mode"] == "exact"
    assert "paris, france" in rows["Capital of France?"]["choices"]
    # Ordinary short questions stay self-graded.
    assert all(r["grade_mode"] == "self" for p, r in rows.items()
               if p not in ("7 × 8 = ?", "Capital of France?"))


def test_exact_question_renders_drill_input(client, kid):
    sid = _drill_session(client, kid)
    i = _qidx(sid, "7 × 8 = ?")
    html = client.get(f"/quiz/{sid}/q/{i}", headers=kid).text
    assert 'class="exact-answer"' in html
    assert 'inputmode="numeric"' in html
    assert "data-stopwatch" in html
    assert "Reveal answer" not in html


def test_exact_correct_with_normalization_and_time(client, kid):
    sid = _drill_session(client, kid)
    i = _qidx(sid, "7 × 8 = ?")
    r = client.post(f"/quiz/{sid}/q/{i}", headers=kid,
                    data={"answer": "  56. ", "elapsed_ms": "2345"})
    assert r.status_code == 303 and "/f/" not in r.headers["location"]
    with db.get_conn() as conn:
        a = conn.execute("SELECT * FROM answers WHERE session_id = ?", (sid,)).fetchone()
    assert a["is_correct"] == 1 and a["elapsed_ms"] == 2345
    # Browser-back resubmit must not overwrite the first attempt's time.
    client.post(f"/quiz/{sid}/q/{i}", headers=kid,
                data={"answer": "56", "elapsed_ms": "99999"})
    with db.get_conn() as conn:
        a = conn.execute("SELECT * FROM answers WHERE session_id = ?", (sid,)).fetchone()
    assert a["elapsed_ms"] == 2345


def test_exact_wrong_answer_goes_to_feedback(client, kid):
    sid = _drill_session(client, kid)
    i = _qidx(sid, "7 × 8 = ?")
    r = client.post(f"/quiz/{sid}/q/{i}", headers=kid,
                    data={"answer": "54", "elapsed_ms": "4100"})
    assert r.headers["location"] == f"/quiz/{sid}/f/{i}"
    html = client.get(f"/quiz/{sid}/f/{i}", headers=kid).text
    assert "4.1s" in html
    with db.get_conn() as conn:
        a = conn.execute("SELECT * FROM answers WHERE session_id = ?", (sid,)).fetchone()
    assert a["is_correct"] == 0


def test_exact_text_case_and_alternates(client, kid):
    sid = _drill_session(client, kid)
    i = _qidx(sid, "Capital of France?")
    client.post(f"/quiz/{sid}/q/{i}", headers=kid, data={"answer": "Paris,  France"})
    with db.get_conn() as conn:
        a = conn.execute("SELECT * FROM answers WHERE session_id = ?", (sid,)).fetchone()
    assert a["is_correct"] == 1
    assert a["elapsed_ms"] is None  # no JS timing reported → NULL, not 0


def test_results_show_times_and_average(client, kid):
    sid = _drill_session(client, kid)
    client.post(f"/quiz/{sid}/q/0", headers=kid, data={"answer": "x", "elapsed_ms": "1000"})
    client.post(f"/quiz/{sid}/q/1", headers=kid, data={"answer": "x", "elapsed_ms": "3000"})
    html = client.get(f"/quiz/{sid}/results", headers=kid).text
    assert "2.0s avg" in html and "1.0s" in html and "3.0s" in html


def test_bad_elapsed_values_are_dropped(client, kid):
    sid = _drill_session(client, kid)
    client.post(f"/quiz/{sid}/q/0", headers=kid, data={"answer": "x", "elapsed_ms": "nope"})
    client.post(f"/quiz/{sid}/q/1", headers=kid, data={"answer": "x", "elapsed_ms": "999999999"})
    with db.get_conn() as conn:
        vals = [r[0] for r in conn.execute(
            "SELECT elapsed_ms FROM answers WHERE session_id = ?", (sid,))]
    assert vals == [None, None]
