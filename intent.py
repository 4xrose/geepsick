"""Intent routing: does a message want ACTION (tools) or an ANSWER (plain text)?

Shared by the agent (nudge gating), the build harness (answer vs adjust/plan) and the
bridge (task-mode follow-up questions). Deterministic heuristics run first; the model
router is only asked about genuinely ambiguous messages.
"""
from __future__ import annotations

import re

ROUTER_PROMPT = """You classify ONE message sent to a coding agent that has tools (read/write files, run shell) inside a real project.

Reply with exactly one word, all caps, nothing else: ANSWER or BUILD.

ANSWER — the user wants information or conversation only. Nothing needs to be read, run or changed to reply.
  "how do i use it"
  "how do i run this"
  "what does this app do"
  "where is the css file"
  "what did you build"
  "why did you pick that color"
  "thanks, looks good"
  "explain the folder structure"
  "what should i test first"
  "is it responsive"

BUILD — the user wants the project changed, fixed, extended, run, verified, or specific files inspected.
  "make a basic app"
  "add a dark mode toggle"
  "the submit button does nothing, fix it"
  "change the title to something shorter"
  "make it responsive"
  "run it and check for errors"
  "show me the code for index.html"
  "read package.json and tell me the scripts"
  "rename the main file"

Tie-break: a how-to / usage / what / why question is ANSWER. A request to read, change, run or verify files is BUILD.

Project: {project}
User message: {text}

One word (ANSWER or BUILD):"""

# Leading filler / politeness that does not change intent.
_LEAD = re.compile(
    r"^(?:(?:hey|hi|hello|yo|ok|okay|k|so|and|also|now|please|pls|just|quick|quickly|btw|alright|well)\b[\s,]*)+",
    re.I,
)
# "can you ...", "i want you to ...", "let's ..." - strip so the real verb is at the front.
_COURTESY = re.compile(
    r"^(?:(?:can|could|would|will)\s+(?:you|u)"
    r"|i(?:'d| would)?\s+(?:like|want|need)\s+(?:you\s+)?to(?!\s+know\b)"
    r"|i\s+(?:want|need)\s+you\s+to"
    r"|let'?s|lets|go\s+ahead\s+and)\s+",
    re.I,
)
# Pure information-seeking openers (checked before imperatives like "show"/"run").
_QA_START = re.compile(
    r"^(?:how\b|what\b|what'?s\b|whats\b|where\b|when\b|who\b|which\b|why\b"
    r"|does\b|do\b|did\b|is\b|are\b|was\b|were\b|has\b|have\b"
    r"|can\s+i\b|should\s+i\b|could\s+i\b|am\s+i\b"
    r"|explain\b|describe\b|walk\s+me\b|tell\s+me\b"
    r"|show\s+me\s+(?:how|what|why|where)\b"
    r"|give\s+me\s+(?:an?\s+)?(?:overview|summary|explanation|idea|usage|hint|tips)\b"
    r"|any\s+(?:idea|tips|help|examples?|docs?)\b|help\s+me\s+understand\b|thoughts\s+on\b)",
    re.I,
)
_WANT_INFO = re.compile(
    r"^(?:i\s+(?:want|would\s+like|'?d\s+like|need)\s+to\s+know|i'?m\s+(?:wondering|curious)|curious)\b",
    re.I,
)
# An action verb after a comma/semicolon or "please" turns a question into a request:
# "what's wrong with the button, fix it" -> BUILD, "how do i fix this?" -> ANSWER.
_ACTION_CLAUSE = re.compile(
    r"(?:[,;]\s*|\bplease\s+)(?:also\s+|just\s+)?"
    r"(?:fix|change|update|add|remove|delete|rename|make|build|create|implement|refactor|replace|run|test|verify|rewrite|redo)\b",
    re.I,
)
_BUILD_START = re.compile(
    r"^(?:"
    r"add|build|make|create|implement|write|fix|change|update|remove|delete|rename|refactor|replace|style|redesign|design|"
    r"convert|migrate|install|set\s?up|setup|wire|integrate|improve|optimize|polish|finish|redo|patch|debug|turn|switch|"
    r"move|put|use|edit|adjust|tweak|append|insert|drop|enable|disable|hide|show|run|test|check|verify|continue|apply|"
    r"launch|open|generate|scaffold|port|bundle|minify|clean|clear|reset|save|download|fetch|deploy|publish|push|commit|"
    r"undo|simplify|rework|animate|highlight|connect|configure|validate|secure|lock|unlock|strip|extract|parse|bump|"
    r"read|list|inspect|view|find|search|grep|cat|count|print|locate"
    r")\b",
    re.I,
)
_SMALL_TALK_WORDS = {
    "hi", "hello", "hey", "yo", "thanks", "thank", "you", "thx", "ty", "nice", "cool", "awesome",
    "great", "ok", "okay", "k", "done", "good", "job", "well", "lgtm", "perfect", "looks", "look",
    "love", "it", "that", "this", "so", "much", "a", "lot", "works", "working", "neat", "sweet",
    "alright", "fine", "got", "cheers", "wow", "amazing", "fantastic", "excellent", "brilliant",
    "fire", "lit", "bet", "yep", "yes", "yeah", "sure", "np", "appreciate", "appreciated", "thanks!",
    "beautiful", "gorgeous", "solid", "clean", "very", "really", "too", "tho", "though",
}
_SMALL_TALK_PHRASES = re.compile(
    r"^(?:thanks?(?:\s+a\s+lot|\s+so\s+much)?|thank\s+you|thx|ty|nice\s+one|good\s+job|well\s+done|"
    r"looks?\s+good(?:\s+to\s+me)?|works?\s+(?:great|fine|perfectly)|that\s+works|it\s+works|"
    r"love\s+it|looks\s+great|sounds\s+good|got\s+it|all\s+good|no\s+problem|np|cheers)[\s!.,]*$",
    re.I,
)


def _norm(text: str) -> str:
    return " ".join((text or "").strip().split())


def _strip_lead(text: str) -> str:
    t = _norm(text)
    for _ in range(3):
        prev = t
        t = _LEAD.sub("", t).strip()
        t = _COURTESY.sub("", t).strip()
        t = _LEAD.sub("", t).strip()
        if t == prev:
            break
    return t


def _is_small_talk(t: str) -> bool:
    t = _norm(t)
    if not t:
        return True
    if _SMALL_TALK_PHRASES.match(t):
        return True
    words = [w for w in re.split(r"[^a-z']+", t.lower()) if w]
    if not words or not all(w in _SMALL_TALK_WORDS for w in words):
        return False
    return not any(w in ("it", "this", "that", "looks", "look", "works", "working") for w in words[:1])


def heuristic_intent(text: str) -> str | None:
    """Fast pass: 'build', 'answer', or None when the message is ambiguous."""
    raw = _norm(text)
    if not raw:
        return "answer"
    if _is_small_talk(raw):
        return "answer"
    t = _strip_lead(raw) or raw
    if _is_small_talk(t):
        return "answer"
    if _QA_START.match(t) or _WANT_INFO.match(t):
        return "build" if _ACTION_CLAUSE.search(t) else "answer"
    if _ACTION_CLAUSE.search(t):
        return "build"
    if _BUILD_START.match(t):
        return "build"
    if raw.endswith("?"):
        return "answer"
    return None


def parse_route_reply(out: str) -> str | None:
    """Extract ANSWER/BUILD from a model router reply. Returns 'answer', 'build' or None."""
    txt = (out or "").strip()
    if not txt:
        return None
    # clean markdown noise but keep line structure
    cleaned = re.sub(r"[`*_#>]+", " ", txt)
    # Explicit verdict: "Answer: BUILD", "route is ANSWER", "BUILD: ANSWER".
    m = re.search(
        r"(?:\banswer|\bverdict|\broute|\blabel|\bclassification|\bresult|\bintent|\boutput|\breply)\s*(?:is|:|=)\s*['\"]?(ANSWER|BUILD)\b",
        cleaned, re.I,
    )
    if m:
        return m.group(1).lower()
    m = re.search(r"\b(?:ANSWER|BUILD)\s*[:=]\s*['\"]?(ANSWER|BUILD)\b", cleaned, re.I)
    if m:
        return m.group(1).lower()
    first_line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
    m = re.match(r"^[^A-Za-z]*(ANSWER|BUILD)\s*[.!]*\s*$", first_line.upper())
    if m:
        return m.group(1).lower()
    # Drop the prompt's own phrasing ("ANSWER or BUILD") before counting keywords.
    body = re.sub(r"\b(?:answer\s+or\s+build|build\s+or\s+answer)\b", " ", cleaned, flags=re.I)
    found = re.findall(r"\b(ANSWER|BUILD)\b", body.upper())
    if len(set(found)) == 1:
        return found[0].lower()
    return None
