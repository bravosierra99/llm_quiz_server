"""AI question generation against an OpenAI-compatible endpoint (LM Studio).

The LLM -> questions JSON contract is the riskiest part of the app: local
models emit malformed JSON far more often than frontier models. So we:
  1. Instruct the exact schema in the prompt and ask for JSON only.
  2. Parse defensively (strip code fences, find the outer JSON array).
  3. Validate every question; drop/clean bad ones rather than trusting blindly.
  4. Retry once on a hard parse failure.
Whatever survives goes to the admin REVIEW step before it is saved — so flaky
generation degrades to "fewer/edited questions", never "garbage in the quiz".
"""
import json
import os
import re

import threading
import time
from urllib.parse import urlsplit

import httpx

AI_BASE_URL = os.environ.get("AI_BASE_URL", "http://localhost:1234/v1").rstrip("/")
AI_MODEL = os.environ.get("AI_MODEL", "local-model")
AI_API_KEY = os.environ.get("AI_API_KEY", "")
AI_TIMEOUT = float(os.environ.get("AI_TIMEOUT", "180"))  # local models run ~1-2 min/batch
# Study-guide drafting is a background job with no one waiting on the request,
# so it can afford a bigger (slower) model than the interactive paths. Measured
# on the household LM Studio box: the 27B reasoning model writes a guide in
# ~7.5 min alone, longer when the tutor's model shares memory — hence 30 min.
AI_GUIDE_MODEL = os.environ.get("AI_GUIDE_MODEL", AI_MODEL)
AI_GUIDE_TIMEOUT = float(os.environ.get("AI_GUIDE_TIMEOUT", "1800"))

# llm-gateway status board: same origin as the base URL (http://gw:3115/quiz/v1 ->
# http://gw:3115/status). Pointed straight at LM Studio there is no /status, so
# model_status() just returns {} and the UI shows nothing extra.
_u = urlsplit(AI_BASE_URL)
AI_STATUS_URL = os.environ.get("AI_STATUS_URL", f"{_u.scheme}://{_u.netloc}/status")
AI_ROUTE = os.environ.get("AI_ROUTE", "quiz")

VALID_TYPES = {"mcq", "truefalse", "short"}

SYSTEM_PROMPT = """You are a quiz author for a family study app. \
You write clear, factually accurate study questions for the requested topic and \
difficulty. You output ONLY a JSON array — no prose, no markdown, no code fences.

Each array element is an object with EXACTLY these keys:
  "type": one of "mcq", "truefalse", "short"
  "prompt": the question text (string)
  "choices": for "mcq" a list of 3-5 distinct answer strings; for "truefalse" \
the list ["True","False"]; for "short" an empty list []
  "answer": the exact correct answer. For "mcq" it MUST be one of the choices \
verbatim. For "truefalse" it MUST be "True" or "False". For "short" a concise \
canonical answer.
  "explanation": one or two sentences explaining why the answer is correct.

Rules:
- Output a single JSON array and nothing else.
- Make questions self-contained (do not say "in the experiment above").
- Prefer a mix of the requested question types.
- No duplicate questions."""


def _build_user_prompt(mode, topic, source_text, num_questions, difficulty, types):
    types_str = ", ".join(types)
    head = (
        f"Generate {num_questions} {difficulty} study questions. "
        f"Use only these question types: {types_str}.\n"
    )
    if mode == "source":
        return (
            head
            + "Base the questions strictly on the following source material. "
            + "Do not introduce facts that are not supported by it:\n\n"
            + "=== SOURCE MATERIAL START ===\n"
            + source_text.strip()
            + "\n=== SOURCE MATERIAL END ==="
        )
    return head + f"Topic: {topic.strip()}"


def _extract_json_array(text):
    """Pull a JSON array out of a model response that may be wrapped in prose
    or ```json fences. Returns the parsed list or raises ValueError."""
    if not text:
        raise ValueError("empty response")
    # Strip code fences.
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    text = text.strip()
    # Fast path.
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and "questions" in data:
            return data["questions"]
    except json.JSONDecodeError:
        pass
    # Fallback: grab the outermost [...] span.
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end > start:
        data = json.loads(text[start : end + 1])
        if isinstance(data, list):
            return data
    raise ValueError("no JSON array found in model output")


def _clean_question(raw):
    """Validate and normalize one question dict. Returns (question, None) or
    (None, reason)."""
    if not isinstance(raw, dict):
        return None, "not an object"
    qtype = str(raw.get("type", "")).strip().lower()
    if qtype not in VALID_TYPES:
        return None, f"bad type {qtype!r}"
    prompt = str(raw.get("prompt", "")).strip()
    if not prompt:
        return None, "empty prompt"
    answer = str(raw.get("answer", "")).strip()
    if not answer:
        return None, "empty answer"
    choices = raw.get("choices", [])
    if not isinstance(choices, list):
        choices = []
    choices = [str(c).strip() for c in choices if str(c).strip()]

    if qtype == "truefalse":
        choices = ["True", "False"]
        answer = "True" if answer.lower().startswith("t") else "False"
    elif qtype == "mcq":
        if len(choices) < 2:
            return None, "mcq needs >=2 choices"
        # Ensure the answer is present verbatim among the choices.
        if answer not in choices:
            match = next((c for c in choices if c.lower() == answer.lower()), None)
            if match:
                answer = match
            else:
                choices.append(answer)
    else:  # short
        choices = []

    return {
        "type": qtype,
        "prompt": prompt,
        "choices": choices,
        "answer": answer,
        "explanation": str(raw.get("explanation", "")).strip(),
    }, None


def _chat(messages, model=None, timeout=None, task=None):
    # X-LLM-Task names the JOB for the gateway's status board — a fixed string,
    # never quiz content or a learner's name.
    headers = {"Content-Type": "application/json"}
    if task:
        headers["X-LLM-Task"] = task
    if AI_API_KEY:
        headers["Authorization"] = f"Bearer {AI_API_KEY}"
    payload = {
        "model": model or AI_MODEL,
        "messages": messages,
        "temperature": 0.4,
        # No max_tokens: a hard cap truncates replies mid-thought (a recurring
        # foot-gun). Length is controlled by the prompts, not by truncation.
    }
    with httpx.Client(timeout=timeout or AI_TIMEOUT) as client:
        resp = client.post(f"{AI_BASE_URL}/chat/completions", json=payload, headers=headers)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]


def generate_questions(mode, topic, source_text, num_questions, difficulty, types):
    """Returns dict: {ok, questions, dropped, error}.
    Never raises for content problems — only connection/HTTP errors surface in
    `error` so the route can show a friendly message."""
    types = [t for t in types if t in VALID_TYPES] or ["mcq"]
    user_prompt = _build_user_prompt(mode, topic, source_text, num_questions, difficulty, types)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    raw_text = None
    last_err = None
    for _attempt in range(2):  # one retry on hard parse failure
        try:
            raw_text = _chat(messages, task="generate questions")
        except (httpx.HTTPError, KeyError, IndexError) as e:
            return {"ok": False, "questions": [], "dropped": [], "error": f"AI request failed: {e}"}
        try:
            items = _extract_json_array(raw_text)
            break
        except ValueError as e:
            last_err = e
            messages.append({"role": "assistant", "content": raw_text})
            messages.append({
                "role": "user",
                "content": "That was not valid JSON. Reply with ONLY the JSON array, "
                           "no prose and no code fences.",
            })
    else:
        return {
            "ok": False,
            "questions": [],
            "dropped": [],
            "error": f"Model did not return valid JSON after retry ({last_err}). "
                     f"Raw start: {(raw_text or '')[:160]}",
        }

    questions, dropped = [], []
    for item in items:
        q, reason = _clean_question(item)
        if q:
            questions.append(q)
        else:
            dropped.append(reason)

    return {
        "ok": bool(questions),
        "questions": questions,
        "dropped": dropped,
        "error": "" if questions else "No usable questions were produced. Try again or adjust the prompt.",
    }


REVIEW_SYSTEM_PROMPT = """You are helping an admin improve a family study-quiz. \
You are shown the questions that learners get wrong most often, with how many \
attempts and how many were correct. For each, judge the most likely cause:
  - ambiguous or confusingly worded prompt
  - the answer key looks wrong or incomplete
  - genuinely hard but fair (leave it)
  - a knowledge gap that needs an easier foundational question first

Be concise and concrete. Use short bullets grouped by chapter. Suggest a fix \
only when you actually suspect a problem with the question — do not rewrite fair \
questions. Plain text, no markdown headers."""


def review_results(weak_rows):
    """Qualitative LLM review of the struggle questions. `weak_rows` is the list
    of per-question stat dicts (prompt/type/answer/attempts/correct/pct/chapter).
    Returns {ok, text, error}. Never raises — connection errors surface in
    `error` so the route can show a friendly message."""
    if not weak_rows:
        return {"ok": True, "text": "No questions have enough wrong answers yet to review. "
                                    "Come back once there's more quiz history.", "error": ""}
    lines = []
    for r in weak_rows:
        src = f' [source: {r["source_label"]}]' if r.get("source_label") else ""
        lines.append(
            f'- [{r["chapter"]}] {r["type"]} — {r["correct"]}/{r["attempts"]} correct '
            f'({r["pct"]}%): "{r["prompt"]}" (answer key: "{r["answer"]}"){src}'
        )
    user_prompt = "These questions are missed most often:\n\n" + "\n".join(lines)
    messages = [
        {"role": "system", "content": REVIEW_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    try:
        text = _chat(messages, task="review results")
    except (httpx.HTTPError, KeyError, IndexError) as e:
        return {"ok": False, "text": "", "error": f"AI request failed: {e}"}
    return {"ok": True, "text": (text or "").strip(), "error": ""}


def _extract_json_object(text):
    """Pull a single JSON object out of a model response (may be fenced/prose)."""
    if not text:
        raise ValueError("empty response")
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    text = text.strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        data = json.loads(text[start:end + 1])
        if isinstance(data, dict):
            return data
    raise ValueError("no JSON object found in model output")


VERIFY_SYSTEM_PROMPT = """You fact-check and edit one study-quiz question. You are \
given the question, its subject/chapter context, a knowledge-base excerpt, and web \
search results. Decide whether it is factually correct and well-formed, and either \
confirm it or propose a corrected version.

Output ONLY a JSON object (no prose, no code fences) with EXACTLY these keys:
  "needs_fix": true or false
  "type": "mcq" | "truefalse" | "short" (keep the original unless clearly wrong)
  "prompt": the question text (corrected if needed)
  "choices": for "mcq" the list of options including the correct one; for \
"truefalse" ["True","False"]; for "short" []
  "answer": the correct answer. For "mcq" it MUST be one of the choices verbatim; \
for "truefalse" "True" or "False"; for "short" a concise canonical answer.
  "explanation": one or two sentences.
  "rationale": a short note on what you changed and why (or why it is already correct).

If the question is already correct, set "needs_fix" to false and echo the existing \
fields unchanged. Prefer the knowledge base and search results over assumptions."""


TUTOR_SYSTEM = """You are a patient, encouraging tutor helping one learner understand \
a topic. Use the LEARNER NOTES to pitch your explanation at the right level and tone, \
and rely on the STUDY MATERIAL for facts. Explain clearly in small steps, give simple \
examples, and invite the learner to keep asking — exploring is good. If they drift far \
off the topic, gently steer back. Keep replies short and to the point. Never produce \
unsafe, adult, or harmful content; if you are unsure of a fact, say so simply. Reply \
in plain text — no markdown, asterisks, or headers."""

# Naive char cap on the injected knowledge base. Fine for small KBs; for very
# large ones this can lop off the relevant section (known limitation — a future
# version could retrieve just the relevant passage).
TUTOR_KB_CHARS = 6000


def tutor(context_block, history, user_message):
    """One tutor turn. `context_block` is the rebuilt-each-turn grounding (learner
    notes + KB + question); `history` is the stored [{role, content}] conversation;
    `user_message` is the new learner message. Returns plain-text reply or raises
    httpx errors for the caller to degrade on. Does no DB work."""
    messages = [
        {"role": "system", "content": TUTOR_SYSTEM},
        {"role": "user", "content": context_block},
    ]
    messages.extend({"role": m["role"], "content": m["content"]} for m in history)
    messages.append({"role": "user", "content": user_message})
    return (_chat(messages, task="tutor reply") or "").strip()


GUIDE_SYSTEM = """You write study guides for a small family quiz app. Output ONLY a \
markdown document — no preamble, no commentary before or after it, no code fences \
around the whole document.

Format requirements:
- Start with a frontmatter block: a line `---`, then `title: ...` and \
`summary: ...` (one sentence) lines, then a closing `---`.
- Then a single `# H1` title.
- Use markdown tables where they help (the app renders them nicely).
- Use **bold** for every key term the first time it appears.
- Break the topic into `##` sections. End with a short self-check section whose \
answers are separated from the questions.
- Whole-topic: teach the background, not a single answer.
- Factual accuracy matters more than breadth. If you are not sure of a fact, \
leave it out.

Match the reading level to the audience. If the topic is elementary-school \
material, write for a young child: very short sentences, everyday words, concrete \
example sentences (show each concept working inside a sentence, not just word \
lists), a friendly voice, and a memorable "how to spot it" trick for each concept. \
Otherwise write for an adult: clear and direct, no filler."""


def write_guide(topic, note, kb_text, search_text):
    """Draft a whole-topic study guide as raw markdown. Runs on AI_GUIDE_MODEL
    (a bigger model than the interactive paths — nobody is waiting on this).
    Returns dict {ok, text, error}; the caller parses/sanitises the text."""
    parts = [f"Write a study guide on this topic: {topic}"]
    if note:
        parts.append(f"The learner who asked added: {note}")
    if kb_text:
        parts.append("Use this chapter knowledge base for exact scope and "
                     f"terminology — the quiz questions come from it:\n\n{kb_text}")
    if search_text:
        parts.append(f"Reference these web search results for accuracy:\n\n{search_text}")
    messages = [
        {"role": "system", "content": GUIDE_SYSTEM},
        {"role": "user", "content": "\n\n".join(parts)},
    ]
    try:
        text = _chat(messages, model=AI_GUIDE_MODEL, timeout=AI_GUIDE_TIMEOUT,
                     task="write study guide")
    except (httpx.HTTPError, KeyError, IndexError) as e:
        return {"ok": False, "text": "", "error": f"AI request failed: {e}"}
    return {"ok": True, "text": text or "", "error": None}


def verify_and_fix(question, context, kb_text, search_text):
    """Ask the model to verify/correct one question. `question` is a dict with
    type/prompt/choices/answer/explanation. Returns the parsed dict (with
    needs_fix + fields + rationale) or raises on connection/parse failure so the
    caller can mark the job errored."""
    cur = (
        f"Question type: {question['type']}\n"
        f"Prompt: {question['prompt']}\n"
        f"Choices: {question.get('choices') or []}\n"
        f"Answer key: {question['answer']}\n"
        f"Explanation: {question.get('explanation', '')}"
    )
    user_prompt = (
        f"{context}\n\n=== CURRENT QUESTION ===\n{cur}\n\n"
        f"=== KNOWLEDGE BASE ===\n{kb_text or '(none provided)'}\n\n"
        f"=== WEB SEARCH RESULTS ===\n{search_text or '(none)'}"
    )
    messages = [
        {"role": "system", "content": VERIFY_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    # One retry on a hard parse failure — local models often wrap JSON in prose.
    for attempt in range(2):
        raw = _chat(messages, task="verify flagged question")  # may raise httpx.HTTPError -> job error
        try:
            return _extract_json_object(raw)
        except ValueError:
            if attempt == 0:
                messages.append({"role": "assistant", "content": raw})
                messages.append({"role": "user", "content": "That was not valid JSON. "
                                 "Reply with ONLY the JSON object, no prose and no code fences."})
            else:
                raise


# --------------------------------------------------------------------------
# Model status (llm-gateway /status), relayed to the browser by the backend —
# browsers can't reach the LAN-only gateway. Cached 1 s behind a lock so any
# number of waiting tabs make at most one gateway request per second.
# --------------------------------------------------------------------------
_status_lock = threading.Lock()
_status_cache = (0.0, {})


def _summarize_status(raw):
    """Reduce the gateway's /status to what the UI needs: who holds the model,
    in what phase, and our own place in the queue. Never anything else."""
    reqs = raw.get("requests") or []
    active = raw.get("active") or next((r for r in reqs if r.get("state") == "active"), None)
    ours = next((r for r in reqs if r.get("route") == AI_ROUTE), None)
    out = {"busy": bool(raw.get("busy"))}
    if active:
        out["active"] = {"route": active.get("route"), "task": active.get("task") or "",
                         "phase": active.get("phase") or "", "secs": int(active.get("total_s") or 0),
                         "ours": active.get("route") == AI_ROUTE}
    if ours and ours.get("state") == "queued" and (not active or ours.get("id") != active.get("id")):
        out["queued"] = {"ahead": int(ours.get("ahead") or 0), "secs": int(ours.get("total_s") or 0)}
    out["text"] = _status_text(out)
    return out


def _status_text(s):
    a, q = s.get("active"), s.get("queued")
    if q and a and not a["ours"]:
        return f"Waiting: {a['route']} is using the model ({a['phase'] or 'busy'}, {a['secs']} s)"
    if q:
        return f"Waiting in line ({q['ahead']} ahead, {q['secs']} s)"
    if a and a["ours"]:
        phase = a["phase"] if a["phase"] not in ("", "waiting") else "busy"
        return f"Working… ({phase}, {a['secs']} s)"
    if a:
        return f"Waiting: {a['route']} is using the model ({a['phase'] or 'busy'}, {a['secs']} s)"
    return ""


def model_status():
    global _status_cache
    with _status_lock:
        ts, val = _status_cache
        if time.monotonic() - ts < 1.0:
            return val
        try:
            r = httpx.get(AI_STATUS_URL, timeout=2.0)
            r.raise_for_status()
            val = _summarize_status(r.json())
        except Exception:  # noqa: BLE001 - no gateway / down / odd JSON: show nothing
            val = {}
        _status_cache = (time.monotonic(), val)
        return val
