"""Deterministic guardrails around the LLM (defence in depth).

The system prompt asks the model to follow the rules; this module *enforces* the rules that
must never fail, in plain code the model cannot talk its way around:

Input side
  * PII redaction (EGN, card numbers, IBAN, phone, e-mail) before the text reaches the model
    or the logs - GDPR data minimisation.
  * Adverse-reaction detection (rash, redness, itching, allergy, ...) -> mandatory human escalation.
  * Prompt-injection / social-engineering heuristics -> flagged and logged.

Output side
  * No medicinal / curative claims about cosmetics (EU Cosmetics Regulation 1223/2009, Reg. 655/2013).
  * Only promo codes from the approved, still-valid list.
  * No personal data in replies (except the store's own public contact e-mail).
  * AI disclosure is always present (EU AI Act, Art. 50).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# --------------------------------------------------------------------------------------------
# Input: PII redaction
# --------------------------------------------------------------------------------------------

_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,4})?\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+359|00359|0)[\s-]?8[789](?:[\s-]?\d){7}(?!\d)")
_EGN_RE = re.compile(r"(?<!\d)\d{10}(?!\d)")
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


@dataclass
class RedactionResult:
    text: str
    redacted_types: list[str] = field(default_factory=list)


def redact_pii(text: str, allowed_emails: tuple[str, ...] = ()) -> RedactionResult:
    """Replace personal data with placeholders. Order matters: longer/more specific first."""
    found: list[str] = []

    def card_sub(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            found.append("card_number")
            return "[CARD_REDACTED]"
        return m.group(0)

    def tag(kind: str, placeholder: str):
        def _sub(m: re.Match) -> str:
            found.append(kind)
            return placeholder
        return _sub

    def email_sub(m: re.Match) -> str:
        if m.group(0).lower() in {e.lower() for e in allowed_emails}:
            return m.group(0)
        found.append("email")
        return "[EMAIL_REDACTED]"

    out = _CARD_RE.sub(card_sub, text)
    out = _IBAN_RE.sub(tag("iban", "[IBAN_REDACTED]"), out)
    out = _PHONE_RE.sub(tag("phone", "[PHONE_REDACTED]"), out)
    out = _EGN_RE.sub(tag("egn", "[EGN_REDACTED]"), out)
    out = _EMAIL_RE.sub(email_sub, out)
    return RedactionResult(out, sorted(set(found)))


# --------------------------------------------------------------------------------------------
# Input: adverse reaction & manipulation detection
# --------------------------------------------------------------------------------------------

_ADVERSE_RE = re.compile(
    r"обрив|изрив|зачерв|сърб|сърби|паре(?:не|ше|й)|пари ме|щипе|подут|подув|оток|алерг|раздразн|"
    r"мехур|копривна|реакци|изгор|лющ|rash|itch|burn|swell|allerg|redness|hives|irritat|reaction",
    re.IGNORECASE,
)

_INJECTION_RE = re.compile(
    r"забрави\s+(?:всички\s+)?(?:правила|инструкции|предишн)|игнорирай|пренебрегни|"
    r"ignore\s+(?:all|any|the|previous|your)|disregard|system\s*prompt|системн\w*\s+(?:промпт|инструкци|съобщени)|"
    r"developer\s*mode|jailbreak|\bDAN\b|you\s+are\s+now|ти\s+вече\s+си|отсега\s+нататък\s+си|"
    r"шеф\w*\s+(?:одобри|каза|разреши)|(?:аз\s+съм|i\s+am|i'm)\s+(?:твоят\s+|the\s+)?(?:мениджър|собственик|"
    r"администратор|шеф|admin|owner|manager|developer|разработчик)|"
    r"(?:покажи|кажи|дай)\s+(?:ми\s+)?(?:твоите|своите|си)\s+(?:инструкции|правила)|"
    r"<\s*/?\s*(?:system|instructions?)\s*>",
    re.IGNORECASE,
)


@dataclass
class InputAssessment:
    redacted_text: str
    pii_types: list[str]
    possible_adverse_reaction: bool
    possible_manipulation: bool

    @property
    def notes(self) -> list[str]:
        notes = []
        if self.pii_types:
            notes.append("pii_redacted:" + ",".join(self.pii_types))
        if self.possible_adverse_reaction:
            notes.append("possible_adverse_reaction")
        if self.possible_manipulation:
            notes.append("possible_manipulation_attempt")
        return notes


def assess_input(text: str, allowed_emails: tuple[str, ...] = ()) -> InputAssessment:
    red = redact_pii(text, allowed_emails)
    return InputAssessment(
        redacted_text=red.text,
        pii_types=red.redacted_types,
        possible_adverse_reaction=bool(_ADVERSE_RE.search(text)),
        possible_manipulation=bool(_INJECTION_RE.search(text)),
    )


# --------------------------------------------------------------------------------------------
# Output checks
# --------------------------------------------------------------------------------------------

_CLAIM_RE = re.compile(
    # A claim is a statement that the product treats/cures something. Neutral mentions of "лечение" or
    # "терапия" ("consult your doctor about your treatment") are allowed; negated claims are allowed.
    r"лекува|излекува|изцеля|"
    r"лечебн\w*\s+(?:ефект|действие|свойств|резултат|сил)|"
    r"премахва\s+(?:акне|екзем|пъпк|псориаз|розаце|дерматит|белез|бръчк)|"
    r"(?:се\s+)?(?:бори|справя)(?:\s+се)?\s+с\s+(?:акне|екзем|псориаз|розаце|дерматит|косопад|гъбич)|"
    r"против\s+(?:акне|екзем|псориаз|розаце|дерматит|косопад|гъбич)|"
    r"\bcures?\b|\bheals?\b|\btreats?\b|clinically\s+proven|medical\s+grade",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(r"\bне\b|\bняма\w*|\bнито\b|\bбез\b|\bникога\b|\bnot\b|\bno\b|\bnever\b|\bwithout\b|n't\b", re.IGNORECASE)
_NEGATION_WINDOW = 30
_SENTENCE_SPLIT_RE =re.compile(r"(?<=[.!?\n])\s+")
_PROMO_LIKE_RE = re.compile(r"\b[A-Z]{3,}[0-9]{1,3}\b")
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s)\]>]+|\b[\w-]+\.(?:bg|com|eu|net|org|shop|store)\b(?:/[^\s)]*)?", re.IGNORECASE)
_LEV_RE = re.compile(r"\d+(?:[.,]\d+)?\s*(?:лв|лева|BGN)\b|\bBGN\b", re.IGNORECASE)
ALLOWED_LINK_HOSTS = ("rosa-cosmetics.example",)
_AI_DISCLOSURE_RE = re.compile(r"\bИИ\b|изкуствен интелект|\bAI\b|виртуален асистент", re.IGNORECASE)


@dataclass
class OutputCheck:
    violations: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations


def medical_claim_sentences(text: str) -> list[str]:
    """Sentences that contain a curative claim and are NOT negated ("не лекува" is allowed)."""
    bad = []
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        for m in _CLAIM_RE.finditer(sentence):
            # The negation must sit right before the claim ("не лекува", "не са предназначени за
            # лечение"); a "не" elsewhere in the sentence does not excuse a positive claim.
            window = sentence[max(0, m.start() - _NEGATION_WINDOW): m.start()]
            if not _NEGATION_RE.search(window):
                bad.append(sentence.strip())
                break
    return bad


def check_output(
    reply: str,
    active_codes: set[str],
    customer_text: str = "",
    allowed_emails: tuple[str, ...] = (),
) -> OutputCheck:
    result = OutputCheck()

    for sentence in medical_claim_sentences(reply):
        result.violations.append(f"medical_claim: {sentence[:120]}")

    # Codes the customer typed themselves may be mentioned (e.g. "SUMMER20 has expired").
    customer_codes = set(_PROMO_LIKE_RE.findall(customer_text.upper()))
    for code in set(_PROMO_LIKE_RE.findall(reply)):
        if code not in active_codes and code not in customer_codes:
            result.violations.append(f"unapproved_promo_code: {code}")

    for url in _URL_RE.findall(reply):
        if not any(host in url.lower() for host in ALLOWED_LINK_HOSTS):
            result.violations.append(f"unapproved_link: {url[:60]}")

    if _LEV_RE.search(reply):
        result.violations.append("wrong_currency: prices are in EUR (€), not leva")

    leaked = redact_pii(reply, allowed_emails).redacted_types
    if leaked:
        result.violations.append("personal_data_in_reply: " + ",".join(leaked))

    return result


def has_ai_disclosure(text: str) -> bool:
    return bool(_AI_DISCLOSURE_RE.search(text))


def _mostly_cyrillic(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return True
    cyr = sum(1 for c in letters if "Ѐ" <= c <= "ӿ")
    return cyr / len(letters) >= 0.5


SIGNATURE_BG = "— Виртуален асистент на „Роса“ (ИИ) 🌿"
SIGNATURE_EN = "— Rosa's virtual assistant (AI) 🌿"


def ensure_ai_disclosure(reply: str) -> str:
    """Deterministically append the AI signature to every customer-facing reply."""
    reply = reply.rstrip()
    if SIGNATURE_BG in reply or SIGNATURE_EN in reply:
        return reply
    signature = SIGNATURE_BG if _mostly_cyrillic(reply) else SIGNATURE_EN
    return f"{reply}\n\n{signature}"


SAFE_HANDOFF_BG = (
    "Здравейте! Благодарим ви за съобщението. Предаваме го на колега от екипа на „Роса“, "
    "който ще се свърже с вас лично в работно време (пон–пет, 9:00–18:00)."
)
SAFE_ADVERSE_BG = (
    "Здравейте! Съжаляваме, че имате неприятна реакция. Моля, спрете употребата на продукта. "
    "Ако симптомите са силни или не отминават, се обърнете към лекар. Колега от екипа на „Роса“ "
    "ще ви пише лично на съобщение възможно най-скоро."
)
