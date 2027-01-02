"""Deterministic lexical retrieval used when vector embeddings are unavailable."""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import Counter
from typing import List, Sequence, Tuple

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
SUPPORTED_USER_RECALL_STATUSES = frozenset({
    "supported", "supported_verbatim_source", "supported_recent_dialogue_source",
    "supported_compressed_archive_source", "supported_exact_value",
})
_VISUAL_INTENT_TERMS = frozenset((
    "photo", "picture", "image", "see", "saw", "seeing", "room", "face",
    "camera", "vision", "visual", "see", "voir", "vois", "voit", "vu",
    "regarde", "regarder", "visage", "image", "photo", "caméra",
))
_STOPWORDS = frozenset(("""
a about after again all also am an and any are as at be been before but by can could did do does doing down during each
few for from further had has have having he her here hers herself him himself his how i if in into is it its itself
just me more most my myself no nor not of off on once only or other our ours ourselves out over own same she should so
some such than that the their theirs them themselves then there these they this those through to too under until up
very was we were what when where which while who whom why will with would you your yours yourself yourselves
a au aux avec ce ces dans de des du elle elles en et eux il ils je la le les leur lui ma mais me meme mes moi mon
ne nos notre nous on ou par pas pour qu que quel quelle qui sa sans se ses son sur ta te tes toi ton tu un une vos
votre vous y etre avoir faire suis sont doit dois
""").split())

# Bare basenames need a recognizable extension. Arbitrary extensions remain
# valid when the user-authored source includes an explicit path; this prevents
# prose such as "answer.my" from being promoted to a recalled filename.
_EXACT_VALUE_RECALL_PATTERN = re.compile(
    r"\b(?:marker|code|identifier|token|value|number|checksum|hash|reference)\b",
    re.IGNORECASE,
)

_COMMON_FILENAME_EXTENSIONS = frozenset(("""
7z aac ai apk avi bat bin bmp bz2 c cc cfg cjs class cmd conf cpp cs css csv cxx dat db diff dll doc docx dwg
email epub exe flac gif go gz h hpp htm html ico ini ino ipynb jar java jpeg jpg js json jsonl jsx kt log lua m4a
markdown md mdx mjs mkv mov mp3 mp4 mpeg mpg msi msp npy npz odp ods odt onnx otf patch pdf pem pfx php pkl png ppt
pptx ps1 py pyc pyd pyw r rar rb rs sass scss sh so sqlite sql svg swf tar tex tif tiff toml ts tsx ttf txt wav webp
whl woff woff2 xls xlsx xml yaml yml zip zipx zst
""").split())


_HISTORICAL_REQUEST_PATTERNS = (
    # Resolve the general relative-clause form "remind me [subject] we
    # discussed" / "rappelle-moi [sujet] dont nous avons parlé". This is a
    # grammatical history reference, not a fixed vocabulary of memory topics.
    re.compile(
        r"\bremind\s+me\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"(?:that\s+)?(?:we|i)\s+(?:discussed|talked\s+about|decided\s+on)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\brappelle(?:-moi)?\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"(?:dont|duquel|de\s+laquelle|sur\s+lequel|sur\s+laquelle)\s+"
        r"(?:nous|on)\s+(?:avons|a)\s+"
        r"(?:parl[ée]|discut[ée]|décid[ée]|évoqu[ée])\b",
        re.IGNORECASE,
    ),
    # Historical instructions are often framed as "what did I give you?"
    # rather than "what did I ask you?". Route that grammatical form through
    # source-backed recall so the current prompt cannot be quoted as history.
    re.compile(
        r"\bwhat\s+(?:(?:exact(?:ly)?|specific)\s+)?"
        r"(?:instructions?|directions?|guidance|requests?|wording|message|details?)\s+"
        r"(?:did|have|had)\s+i\s+(?:give|send|provide|tell|state|write)\s+"
        r"(?:you\s+)?(?P<topic>[^?!.]{1,100})",
        re.IGNORECASE,
    ),
    # Historical sensor readings and other facts are commonly asked as
    # "what value did I give you?" rather than as an instruction/request.
    # Route these to source-backed recall too; otherwise ordinary semantic
    # retrieval may find nearby records but the exact-recall gate is skipped.
    re.compile(
        r"\b(?:what|which)\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"(?:did|have|had)\s+i\s+"
        r"(?:(?:repeatedly|previously|earlier|specifically)\s+)?"
        r"(?:give|gave|given|tell|told|provide|provided|share|shared|mention|mentioned|"
        r"state|stated|send|sent|write|wrote|report|reported)\s+"
        r"(?:you\s+)?",
        re.IGNORECASE,
    ),
    # Also recognize copular questions such as "what was the test marker I
    # gave you?". Without this form, it fell through to ordinary FAISS recall
    # and a nearby but unrelated user message could be presented as fact.
    re.compile(
        r"\bwhat\s+was\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"(?:that\s+)?i\s+(?:gave|give|told|tell|provided|provide|shared|share|"
        r"mentioned|mention|reported|report|sent|send|wrote|write)\s+(?:you\b)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:do|did|can|could)\s+you\s+(?:remember|recall)\s+"
        r"(?P<topic>[^?!.]{1,100}?)\s+"
        r"(?:i\s+(?:gave|give|told|tell|provided|provide|shared|share|"
        r"mentioned|mention|reported|report)\s+you)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bquel(?:le)?s?\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"(?:ai|avais|aurais)-je\s+"
        r"(?:donn[ée](?:e|s|es)?|fourni(?:e|s|es)?|indiqu[ée](?:e|s|es)?|"
        r"transmis(?:e|es)?|communiqu[ée](?:e|s|es)?|partag[ée](?:e|s|es)?|"
        r"mentionn[ée](?:e|s|es)?|rapport[ée](?:e|s|es)?|dit(?:e|es)?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bquel(?:le)?s?\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"je\s+t['’]ai\s+"
        r"(?:donn[ée](?:e|s|es)?|fourni(?:e|s|es)?|indiqu[ée](?:e|s|es)?|"
        r"transmis(?:e|es)?|communiqu[ée](?:e|s|es)?|partag[ée](?:e|s|es)?|"
        r"mentionn[ée](?:e|s|es)?|rapport[ée](?:e|s|es)?|dit(?:e|es)?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bquel(?:le)?s?\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"t['’]ai-je\s+"
        r"(?:donn[ée](?:e|s|es)?|fourni(?:e|s|es)?|indiqu[ée](?:e|s|es)?|"
        r"transmis(?:e|es)?|communiqu[ée](?:e|s|es)?|partag[ée](?:e|s|es)?|"
        r"mentionn[ée](?:e|s|es)?|rapport[ée](?:e|s|es)?|dit(?:e|es)?)\b",
        re.IGNORECASE,
    ),
    # Questions whose grammatical subject is "I" followed by an object of
    # ask/request. Unlike the older "what outcome did I ask for" form, the
    # object follows the verb here: "what did I ask you to fix about X?".
    # Recognize the whole source topic so it is routed through explicit recall
    # and cannot fall back to a generic semantic-memory answer.
    re.compile(
        r"\bwhat\s+(?:exactly\s+)?(?:did|have|had)\s+i\s+"
        r"(?:ask(?:ed)?|request(?:ed)?)\s+(?:you\s+)?(?:to\s+)?"
        r"(?P<topic>[^?!.]{1,100})",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bqu['’]est-ce\s+que\s+je\s+t['’]ai\s+"
        r"(?:demand[ée]|dit|formul[ée])\s+(?:de\s+)?"
        r"(?P<topic>[^?!.]{1,100})",
        re.IGNORECASE,
    ),
    # Imperative recall phrasing is common in French chat. Capture only the
    # historical subject after its framing so retrieval does not search for,
    # or later quote, a previous "remind me" request as if it were the answer.
    re.compile(
        r"\b(?:rappelle(?:-moi)?|rappeler)\s+"
        r"(?:(?:uniquement|seulement)\s+)?ce\s+que\s+"
        r"je\s+t['’]ai\s+(?:demand[ée](?:e|s|es)?|dit(?:e|es)?|"
        r"formul[ée](?:e|es)?)\s+"
        r"(?:concernant|sur|au\s+sujet\s+de|à\s+propos\s+de)\s+"
        r"(?P<topic>[^?!.]{1,100})",
        re.IGNORECASE,
    ),
    # When the user supplies a short description after a colon, use that
    # description as the retrieval focus while still excluding this current
    # recall prompt from the candidate pool.
    re.compile(
        r"\b(?:rappelle(?:-moi)?|rappeler)\s+"
        r"(?:(?:uniquement|seulement)\s+)?(?:la|le|les)\s+"
        r"(?:r[eè]gle|consigne|demande|instruction|formulation)\b"
        r".{0,100}?\b(?:donn[ée]e?|formul[ée]e?|demand[ée]e?)\s*"
        r"(?:[:;—-]\s*|(?:concernant|sur|au\s+sujet\s+de)\s+)"
        r"(?P<topic>[^?!.]{1,100})",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bquel(?:le)?s?\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"(?:ai|avais|aurais)-je\s+"
        r"(?:explicitement\s+)?(?:demand[ée](?:e|s|es)?|dit(?:e|es)?|"
        r"formul[ée](?:e|s|es)?|pos[ée](?:e|s|es)?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bquel(?:le)?s?\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"est-ce\s+que\s+j['’](?:ai|avais|aurais)\s+"
        r"(?:demand[ée](?:e|s|es)?|dit(?:e|es)?|"
        r"formul[ée](?:e|s|es)?|pos[ée](?:e|s|es)?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:what|which)\s+(?P<topic>[^?!.]{1,100}?)\s+"
        r"(?:did|have|had)\s+i\s+"
        r"(?:ask(?:ed)?|request(?:ed)?|say|said|tell\s+you|told\s+you)\b",
        re.IGNORECASE,
    ),
)

_MEMORY_STORE_INSTRUCTION_PATTERNS = (
    re.compile(
        r"\bremember\s+(?:that|this|the|a|an|my|our)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:keep|store)\s+(?:this|that|the|a|an|my|our)\b.{0,40}\b(?:memory|mind|remember)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:mémorise|memorize|enregistre)\b", re.IGNORECASE),
    re.compile(r"\bgarde\s+(?:cela|ça|ceci)\s+en\s+mémoire\b", re.IGNORECASE),
    re.compile(r"\bsouviens-toi\s+que\b", re.IGNORECASE),
)

_SOURCE_ONLY_RECALL_PATTERN = re.compile(
    r"\b(?:rappelle(?:-moi)?|rappeler)\s+"
    r"(?:uniquement|seulement)\s+(?:"
    r"ce\s+que\s+je\s+t['’]ai\s+(?:demand[ée](?:e|s|es)?|dit(?:e|es)?|formul[ée](?:e|es)?)\b|"
    r"(?:la|le|les)\s+(?:r[eè]gle|consigne|demande|instruction|formulation)\b"
    r".{0,100}?\b(?:donn[ée]e?|formul[ée]e?|demand[ée]e?)\s*"
    r"(?:[:;—-]|concernant|sur|au\s+sujet\s+de))",
    re.IGNORECASE,
)

_PRIOR_QUESTION_RECALL_PATTERNS = (
    re.compile(
        r"\b(?:rappelle(?:-moi)?|rappeler)\s+(?:uniquement\s+)?"
        r"(?:la\s+)?question\b.{0,120}\b(?:que\s+je\s+(?:viens\s+de\s+)?poser|"
        r"que\s+j['’]ai\s+pos[ée]e|pr[eé]c[eé]dente|derni[eè]re)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bquelle(?:\s+(?:[eé]tait|est))?\s+(?:ma\s+)?"
        r"(?:derni[eè]re|pr[eé]c[eé]dente)\s+question\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bquelle(?:\s+(?:[eé]tait|est))?\s+(?:ma\s+)?question\s+"
        r"(?:pr[eé]c[eé]dente|derni[eè]re)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:what\s+was|remind\s+me(?:\s+what)?|repeat)\s+"
        r"(?:(?:my|the)\s+)?(?:previous|last|preceding|most\s+recent)\s+question\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwhat\s+(?:was\s+)?(?:(?:the|my)\s+)?"
        r"(?:[\wÀ-ÖØ-öø-ÿ'-]+\s+){0,2}question\s+(?:that\s+)?"
        r"(?:(?:did|do|have)\s+)?(?:i\s+)?(?:just\s+)?ask(?:ed)?\b",
        re.IGNORECASE,
    ),
)

_DIRECT_RECALL_PATTERNS = (
    re.compile(r"\b(?:do|did|can|could|will|would)\s+you\s+(?:remember|recall)\b", re.IGNORECASE),
    re.compile(r"\bwhat\s+(?:do|did|have|has|can)\s+you\s+(?:remember|recall)\b", re.IGNORECASE),
    re.compile(r"\b(?:tu\s+te\s+rappelles|tu\s+te\s+souviens)\b", re.IGNORECASE),
    # Imperative requests to recall an earlier user instruction are themselves
    # recall prompts, not evidence for the historical instruction being asked
    # about. Exclude them from source retrieval to prevent prompt self-matches.
    re.compile(
        r"\b(?:rappelle(?:-moi)?|rappeler)\s+"
        r"(?:(?:uniquement|seulement)\s+)?(?:la|le|les|ce|cette|ces)\s+"
        r"(?:r[eè]gle|consigne|demande|instruction|formulation)\b.{0,120}\b"
        r"(?:donn[ée]e?|formul[ée]e?|demand[ée]e?|pos[ée]e?)\b",
        re.IGNORECASE,
    ),
    # A determiner-led noun phrase is a general grammatical form of direct
    # recall (e.g. "Rappelle-moi l'objectif principal de notre audit"). Keep
    # this structural so each domain does not need an expanding topic list.
    re.compile(
        r"\b(?:rappelle(?:-moi)?|rappeler)\s+"
        r"(?:(?:uniquement|seulement)\s+)?"
        r"(?:l['’](?=[\wÀ-ÖØ-öø-ÿ])|(?:la|le|les|mon|ma|mes|notre|nos|ton|ta|tes|votre|vos)\s+)"
        r"[\wÀ-ÖØ-öø-ÿ'-]+(?:\s+[\wÀ-ÖØ-öø-ÿ'-]+){0,11}",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:do\s+you\s+remember|can\s+you\s+recall)\b", re.IGNORECASE),
    # Exact filenames are historical identifiers in chat: route a direct
    # "what is the filename/name of the file" question through source-backed
    # recall so generation cannot substitute a plausible-looking name.
    re.compile(
        r"\bwhat\s+is\s+the\s+(?:exact\s+)?(?:(?:markdown|text)\s+)?(?:filename|file\s*name|"
        r"name\s+of\s+(?:the\s+)?(?:markdown\s+)?file)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bquel(?:le)?\s+est\s+le\s+nom\s+du\s+(?:fichier|document)\b",
        re.IGNORECASE,
    ),
)


def _historical_request_match(text: str):
    value = str(text or "")
    for pattern in _HISTORICAL_REQUEST_PATTERNS:
        match = pattern.search(value)
        if match:
            return match
    return None


def _is_prior_question_recall_query(text: str) -> bool:
    """Identify requests to retrieve an earlier user question as a source."""
    value = str(text or "")
    return any(pattern.search(value) for pattern in _PRIOR_QUESTION_RECALL_PATTERNS)


def faiss_l2_relevance(distance: float) -> float:
    """Map squared-L2 distance between unit vectors to non-negative cosine relevance.

    SentenceTransformer's configured all-MiniLM-L6-v2 pipeline includes a
    Normalize module, so FAISS IndexFlatL2 returns d² = 2 - 2*cosine.
    The old 1/(1+d²) transform was monotonic but not a similarity measure and
    gave unrelated candidates misleadingly positive scores.
    """
    try:
        squared_distance = float(distance)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(squared_distance):
        return 0.0
    return max(0.0, min(1.0, 1.0 - max(0.0, squared_distance) / 2.0))


def extract_explicit_recall_topic(text: str) -> str:
    """Remove the request framing from a memory question before retrieval.

    Keep the topic clause so the retriever searches for what the user wants
    remembered, rather than the current instruction about remembering it.
    """
    value = str(text or "").strip()
    if _is_prior_question_recall_query(value):
        # A prior-question request is anchored by turn order and interrogative
        # form. If it names a subject, keep only that subject for retrieval;
        # otherwise use a recency-based source lookup instead of embedding
        # framing words such as "the question I just asked".
        topic_match = re.search(
            r"\b(?:au\s+sujet\s+de|[àa]\s+propos\s+de|concernant|"
            r"about|regarding|on)\s+(?P<topic>[^?!.]{1,120})",
            value,
            flags=re.IGNORECASE,
        )
        if topic_match:
            topic = topic_match.group("topic")
            topic = re.split(
                r"\b(?:r[eé]ponds?|r[eé]pondre|answer|respond|reply|"
                r"sans\s+inventer|without\s+guessing)\b",
                topic, maxsplit=1, flags=re.IGNORECASE,
            )[0]
            return topic.strip(" \t\r\n,;:?.!«»\"'")[:180]
        return ""
    # Historical-request questions are recall requests even without the
    # literal verbs "remember" or "recall". Keep only their subject clause.
    asked_match = _historical_request_match(value)
    if asked_match:
        leading_context = value[:asked_match.start()]
        # Keep a short explicit scope ("For the audit, ...") but discard
        # narrative framing such as "from my historical exchanges" or
        # "dans l’échange historique". The latter is not the memory topic and
        # must not make any nearby record containing only "audit" eligible.
        scope = re.search(
            r"\b(?:for|pour)\s+([^,;:]{1,60})\s*[,;:]\s*$",
            leading_context,
            flags=re.IGNORECASE,
        )
        leading_context = scope.group(1).strip() if scope else ""
        leading_context = re.sub(
            r"\b(?:what|which|quel(?:le)?s?)\s*$", "", leading_context,
            flags=re.IGNORECASE,
        )
        topic = asked_match.group("topic").strip(" \t\r\n,;:«»\"'")
        topic = re.split(
            r"\b(?:answer|respond|reply|quote|cite|repeat|recite|"
            r"r[eé]ponds?|r[eé]pondre|cite|r[eé]p[eè]te|recite)\b",
            topic, maxsplit=1, flags=re.IGNORECASE,
        )[0].strip(" \t\r\n,;:«»\"'")
        # Keep short identifying context after the historical clause too.
        # E.g. "What phrase did I ask you to remember for this audit?" must
        # retrieve by both "phrase" and "audit"; dropping the suffix made
        # generic topics collide with unrelated memories.
        trailing_context = value[asked_match.end():]
        trailing_context = re.split(
            r"\b(?:answer|respond|reply|quote|cite|repeat|recite|"
            r"réponds?|répondre|cite|répète|recite)\b",
            trailing_context, maxsplit=1, flags=re.IGNORECASE,
        )[0]
        trailing_context = re.sub(
            r"^\s*(?:(?:you|me)\s+)?(?:to\s+)?(?:remember|recall|provide|give|tell|rappeler|fournir|dire)\b",
            "", trailing_context, flags=re.IGNORECASE,
        )
        extracted = " ".join(
            part.strip(" \t\r\n,;:?.!«»\"'")
            for part in (leading_context, topic, trailing_context)
            if part.strip(" \t\r\n,;:?.!«»\"'")
        )
        return extracted[:180].strip() or value
    prefixes = (
        r"^what\s+do\s+you\s+remember\s+about\s+",
        r"^what\s+have\s+we\s+discussed\s+about\s+",
        r"^(?:do\s+you\s+remember|can\s+you\s+recall)\s+",
        r"^tu\s+te\s+rappelles(?:\s+de)?\s+",
        r"^tu\s+te\s+souviens(?:-tu)?(?:\s+de)?\s+",
        r"^(?:rappelle(?:-moi)?|souviens-toi|te\s+souviens-tu)\s+",
        r"^(?:remember|recall)\s+",
    )
    for pattern in prefixes:
        match = re.match(pattern, value, flags=re.IGNORECASE)
        if match:
            value = value[match.end():]
            break
    value = re.sub(r"^(?:(?:uniquement|seulement|just|only)\s+)*", "", value, flags=re.IGNORECASE)
    value = re.sub(
        r"^(?:what\s+(?:we\s+)?(?:discussed|talked\s+about|said)|"
        r"ce\s+qu['’]?(?:on|nous)\s+(?:a|avons)\s+"
        r"(?:discuté|parlé|dit))\s+",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"^(?:(?:on|nous)\s+(?:a|avons)\s+(?:discuté|parlé|dit)|"
        r"we\s+(?:have\s+)?(?:discussed|talked\s+about|said))\s+",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"^(?:de|du|des|d['’]|about)\s+", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^(?:ce\s+que|what\s+(?:i|we)\s+(?:asked|said|told\s+you))\s+", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^(?:je\s+t['’]ai\s+(?:demandé|dit)|i\s+(?:asked|told\s+you))\s+", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^(?:à\s+propos\s+(?:de|du|des|d['’])|au\s+sujet\s+(?:de|du|des|d['’])|concernant|sur|about|regarding)\s+", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^(?:uniquement|seulement)\s+", "", value, flags=re.IGNORECASE)
    return value.strip(" \t\r\n?.,:;\"'«»") or str(text or "").strip()


def _explicit_recall_focus(text: str) -> str:
    """Return the historical subject plus short context identifying its source."""
    # Include the short leading subject (e.g. "for the harness audit") as
    # well as the interrogative topic. Retrieval uses this context too, so
    # filtering only on the final phrase could discard the source statement.
    return extract_explicit_recall_topic(str(text or "").strip())


def explicit_recall_search_term_groups(text: str, limit: int = 12) -> List[Tuple[str, ...]]:
    """Return bounded SQLite search terms, retaining accented spellings.

    Each group represents one lexical term and may contain its original and
    accent-folded forms. Keeping variants in one group lets SQL rank a source
    once per term while still matching older records with either spelling.
    """
    focus = _explicit_recall_focus(text)
    groups: List[Tuple[str, ...]] = []
    seen = set()
    for raw in re.findall(r"[\w'-]+", focus.casefold(), flags=re.UNICODE):
        normalized = "".join(
            ch for ch in unicodedata.normalize("NFKD", raw)
            if not unicodedata.combining(ch)
        )
        if len(normalized) <= 1 or normalized in _STOPWORDS or normalized in seen:
            continue
        seen.add(normalized)
        variants = tuple(dict.fromkeys((raw, normalized)))
        groups.append(variants)
        if len(groups) >= max(1, int(limit)):
            break
    return groups


def extract_user_authored_text(memory: dict) -> str:
    """Extract user-authored text from an episodic record when available."""
    text = str(memory.get("text", ""))
    if str(memory.get("memory_type", "")).casefold() == "user_message":
        return re.sub(r"^User message:\s*", "", text, flags=re.IGNORECASE).strip()
    match = re.search(
        r"\buser\s*:\s*(.*?)(?=\s*[|\n]\s*(?:lumina|assistant)\s*:|$)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    value = match.group(1).strip() if match else text
    return re.sub(r"\s*\(felt\s+[^)]*\)\s*$", "", value, flags=re.IGNORECASE).strip()


def is_explicit_memory_recall_query(text: str) -> bool:
    """Recognize explicit requests to retrieve earlier conversational facts."""
    value = " ".join(str(text or "").casefold().split())
    if _is_prior_question_recall_query(value) or _historical_request_match(value) or any(
        pattern.search(value) for pattern in _DIRECT_RECALL_PATTERNS
    ):
        return True
    # Memory-writing instructions often contain "remember"/"souviens" too.
    # Treating them as recall questions sends the source utterance through the
    # self-match filter, making the very fact the user asked us to retain
    # impossible to retrieve later.
    if any(pattern.search(value) for pattern in _MEMORY_STORE_INSTRUCTION_PATTERNS):
        return False
    return _is_immediate_dialogue_reference_query(value) or any(term in value for term in (
        "talked about", "on a parlé", "we discussed", "on a dit",
        "tu sais ce que", "t'en souviens",
    ))


def _is_immediate_dialogue_reference_query(text: str) -> bool:
    """Recognize a request to retrieve a specifically deictic prior user turn."""
    value = " ".join(str(text or "").casefold().split())
    asks_for_retrieval = bool(re.search(
        r"\b(?:remind|repeat|recall|remember|summari[sz]e|what\s+(?:was|did\s+i)|"
        r"rappelle(?:-moi)?|rappeler|r[eé]sume(?:-moi)?|redis|"
        r"quelle(?:s)?\s+(?:[eé]tait|est)?|qu['’]est-ce\s+que\s+j['’]ai)\b",
        value,
    ))
    refers_to_prior_turn = bool(re.search(
        r"\b(?:previous|preceding|last|earlier|immediately\s+(?:previous|preceding|before)|"
        r"just\s+before|pr[eé]c[eé]dent(?:e|s|es)?|dernier(?:e|s|es)?|"
        r"imm[eé]diatement\s+avant|juste\s+avant)\b"
        r".{0,80}\b(?:message|turn|request|question|utterance|demande|"
        r"[eé]change|tour)\b|"
        r"\b(?:message|turn|request|question|utterance|demande|[eé]change|tour)\b"
        r".{0,80}\b(?:previous|preceding|last|earlier|immediately\s+(?:previous|preceding|before)|"
        r"just\s+before|pr[eé]c[eé]dent(?:e|s|es)?|dernier(?:e|s|es)?|"
        r"imm[eé]diatement\s+avant|juste\s+avant)\b",
        value,
    ))
    return asks_for_retrieval and refers_to_prior_turn


def filter_recall_query_records(
    memories: Sequence[dict], query: str | None = None,
) -> List[dict]:
    """Remove recall self-matches and sources unrelated to the requested focus.

    Historical recall questions are not evidence for the answer to a later
    recall question. Episodic records are evaluated using their user-authored
    segment, never the assistant's often fluent but potentially incorrect
    reply. When a query is supplied, unrelated source utterances are excluded
    before prompt injection; an empty result is preferable to a plausible
    answer assembled from a neighboring conversation topic.
    """
    prior_question_recall = _is_prior_question_recall_query(query)
    focus = set(tokenize(_explicit_recall_focus(query))) if query else set()
    filename_lookup = bool(re.search(
        r"\b(?:filename|file\s*name|nom\s+du\s+fichier|nom\s+du\s+document)\b",
        str(query or ""),
        flags=re.IGNORECASE,
    ))
    exact_value_lookup = bool(_EXACT_VALUE_RECALL_PATTERN.search(str(query or "")))
    filtered = []
    scored_user_sources = []
    for memory in memories:
        kind = str(memory.get("memory_type", "")).casefold()
        source_text = extract_user_authored_text(memory)
        # Historical recall is specifically about what the user previously
        # said. Internal summaries, assistant replies, and unrelated memory
        # tiers may be useful for ordinary generation, but cannot serve as
        # evidence for a remembered user statement.
        if kind not in {"user_message", "episodic"} and memory.get("source") != "legacy_episodic_user_source":
            continue
        if kind in {"user_message", "episodic"} and is_explicit_memory_recall_query(source_text):
            continue
        # A neighboring status question can share the broad subject words
        # (e.g. "audit" and "harness") without stating the historical result
        # being requested. For explicit historical recall, interrogative user
        # turns are prompts, not source evidence; prefer declarative requests
        # or statements that can actually substantiate the answer.
        if kind in {"user_message", "episodic"} and re.search(r"[?？]", source_text) and not prior_question_recall:
            continue
        if prior_question_recall and not re.search(r"[?？]", source_text):
            continue
        overlap_count = 0
        if focus and kind in {"user_message", "episodic"}:
            source_terms = set(tokenize(source_text))
            overlap = focus & source_terms
            overlap_count = len(overlap)
            # A single broad shared word (for example "audit") is not enough
            # to treat a neighboring conversation as evidence for a specific
            # historical request. Require both multiple matching terms and a
            # minimum fraction of the identifying topic for longer queries.
            minimum_overlap = (
                # Exact-value requests may include discourse qualifiers such
                # as "earlier" that are absent from the source utterance.
                # This is only candidate recall: explicit_recall_source_result
                # still requires a distinct literal and a semantic query/source
                # match before any value can be returned. Requiring 80% of all
                # focus tokens here discarded valid source statements before
                # that stronger evidence check could run.
                1 if prior_question_recall or filename_lookup or exact_value_lookup else
                min(len(focus), max(2, math.ceil(len(focus) * 0.5)))
            )
            minimum_ratio = (
                0.0 if filename_lookup or exact_value_lookup else 0.5
            )
            if len(overlap) < minimum_overlap or len(overlap) / max(1, len(focus)) < minimum_ratio:
                continue
        if focus and kind in {"user_message", "episodic"}:
            scored_user_sources.append((overlap_count, memory))
        elif not focus:
            filtered.append(memory)

    # For an explicit historical question, several neighboring user turns can
    # share broad context words while only one actually identifies the asked
    # fact. Keep sources whose content match is close to the best match; this
    # prevents a weak neighbor from entering the prompt as competing evidence.
    if scored_user_sources:
        best_overlap = max(score for score, _ in scored_user_sources)
        minimum_relevant_overlap = (
            1 if filename_lookup else max(2, math.ceil(best_overlap * 0.7))
        )
        filtered.extend(
            memory for score, memory in scored_user_sources
            if score >= minimum_relevant_overlap
        )
    if prior_question_recall and filtered:
        # Episodic and dedicated user-message rows can duplicate the same
        # utterance. Choose the newest matching question by persistent memory
        # order, with the dedicated source winning a same-turn tie.
        def recency_key(memory: dict) -> tuple[int, str, int]:
            try:
                memory_id = int(memory.get("id") or memory.get("faiss_id") or 0)
            except (TypeError, ValueError, OverflowError):
                memory_id = 0
            return (
                memory_id,
                str(memory.get("timestamp") or ""),
                1 if memory.get("memory_type") == "user_message" else 0,
            )

        return [max(filtered, key=recency_key)]
    return filtered


def semantic_user_recall_candidates(
    memories: Sequence[dict], query: str, *, source_role_classifier=None,
    profile_intent_classifier=None,
) -> List[dict]:
    """Preserve ranked user-authored sources after semantic recall routing.

    A topic-intent classifier cannot establish whether a stored utterance is a
    source statement: a concern about memory can be misclassified as a request
    to recall memory. Use a distinct semantic speech-act/source-role classifier
    and keep confidently classified user statements. Nomic's source-role
    centroid can be uncertain for a short declarative fact that mentions a
    recall exercise, so independently route the user-only segment through the
    existing memory-intent model as well. A confident history-recall intent is
    a veto; an ambiguous source-role may remain a candidate only when the
    independent intent router is itself uncertain. The final source
    adjudicator still applies its evidence and relevance checks before a
    quotation is returned.
    """
    normalized_query = " ".join(str(query or "").casefold().split())
    candidates = []
    for memory in memories:
        if not isinstance(memory, dict):
            continue
        kind = str(memory.get("memory_type", "")).casefold()
        if kind not in {"user_message", "episodic"}:
            continue
        source_text = " ".join(extract_user_authored_text(memory).split()).strip()
        normalized_source = " ".join(source_text.casefold().split())
        if not source_text or normalized_source == normalized_query:
            continue
        candidates.append(memory)
    if not candidates:
        return []
    try:
        if source_role_classifier is None:
            from cognition.profile_flow import classify_memory_source_roles
            source_role_classifier = classify_memory_source_roles
        source_texts = [
            extract_user_authored_text(item) for item in candidates
        ]
        classifications = source_role_classifier(source_texts)
        if profile_intent_classifier is None:
            from cognition.profile_flow import classify_memory_profile_intents
            profile_intent_classifier = classify_memory_profile_intents
        intents = profile_intent_classifier(source_texts)
        if len(classifications) != len(candidates) or len(intents) != len(candidates):
            return []
        eligible = []
        for item, role_result, intent_result in zip(candidates, classifications, intents):
            if not isinstance(role_result, dict) or not isinstance(intent_result, dict):
                continue
            role = str(role_result.get("role") or "uncertain")
            role_status = str(role_result.get("status") or "")
            intent = str(intent_result.get("intent") or "uncertain")
            intent_status = str(intent_result.get("status") or "")
            # A profile-intent result describes the *kind of question* the
            # user message represents. It does not by itself establish that a
            # stored user message is only a request and cannot be evidence for
            # a later turn. Require the independent source-role classifier to
            # agree before this candidate-stage veto. Otherwise retain the
            # disagreement as unverified evidence for the stricter
            # query/source adjudicator below.
            if intent == "history_recall" and intent_status != "router_unavailable" and (
                role == "historical_retrieval_request"
                or role_status == "router_unavailable"
            ):
                continue
            if role == "user_source_statement" and role_status != "router_unavailable":
                candidate = dict(item)
                if intent == "history_recall" and intent_status != "router_unavailable":
                    candidate["_semantic_recall_admission"] = {
                        "status": "unverified_semantic_disagreement",
                        "source_role_status": role_status or "missing",
                        "source_role": role,
                        "profile_intent_status": intent_status or "missing",
                        "profile_intent": intent,
                    }
                eligible.append(candidate)
            elif (
                role == "uncertain"
                and role_status == "uncertain"
                and (
                    (intent == "uncertain" and intent_status == "intent_uncertain")
                    or (intent == "history_recall" and intent_status == "history_recall")
                )
            ):
                # Preserve disagreement/ambiguity for the strict downstream
                # source adjudicator; do not promote it to a source fact or
                # expose it as general prompt memory.
                candidate = dict(item)
                if intent == "history_recall":
                    candidate["_semantic_recall_admission"] = {
                        "status": "unverified_semantic_disagreement",
                        "source_role_status": role_status or "missing",
                        "source_role": role,
                        "profile_intent_status": intent_status or "missing",
                        "profile_intent": intent,
                    }
                eligible.append(candidate)
            elif (
                role_status == "router_unavailable"
                or intent_status == "router_unavailable"
                or role == "historical_retrieval_request"
            ):
                # Semantic classifiers refine evidence selection, but an
                # unavailable endpoint or a source-role-only negative cannot
                # erase durable, owner-scoped user-authored records from the
                # candidate pool. Keep the uncertainty/disagreement attached
                # so downstream generation receives it only as unverified
                # evidence. A confident history-intent result above still
                # rejects the candidate.
                candidate = dict(item)
                candidate["_semantic_recall_admission"] = {
                    "status": (
                        "unverified_router_unavailable"
                        if role_status == "router_unavailable"
                        or intent_status == "router_unavailable"
                        else "unverified_semantic_disagreement"
                    ),
                    "source_role_status": role_status or "missing",
                    "source_role": role,
                    "profile_intent_status": intent_status or "missing",
                    "profile_intent": intent,
                }
                eligible.append(candidate)
        # A dedicated user_message and its episodic exchange can hold the
        # same user-authored sentence but receive different semantic
        # classifications because the surrounding representation differs.
        # Deduplicating before this point let a rejected user_message shadow
        # an admissible episodic copy. First retain admitted sources, then
        # prefer the dedicated row only among duplicates that both survived.
        deduplicated: dict[str, dict] = {}
        for item in eligible:
            source_key = " ".join(
                extract_user_authored_text(item).casefold().split()
            )
            current = deduplicated.get(source_key)
            if current is None:
                deduplicated[source_key] = item
                continue
            item_is_dedicated = (
                str(item.get("memory_type") or "").casefold() == "user_message"
            )
            current_is_dedicated = (
                str(current.get("memory_type") or "").casefold() == "user_message"
            )
            if item_is_dedicated and not current_is_dedicated:
                deduplicated[source_key] = item
        candidates = list(deduplicated.values())
    except Exception:
        return []
    def relevance(item: dict) -> float:
        try:
            value = float(item.get("relevance", 0.0) or 0.0)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return value if math.isfinite(value) else 0.0
    candidates.sort(key=relevance, reverse=True)
    return candidates


def semantic_user_recall_context(
    memories: Sequence[dict], *, max_candidates: int = 8,
) -> List[dict]:
    """Prepare user-authored memory as evidence for primary generation.

    Retrieval relevance establishes which passages are worth showing, not that
    any one passage answers the current question. This representation keeps
    provenance and ranking metadata while deliberately making no support claim.
    """
    result: list[dict] = []
    seen: set[str] = set()
    ordered = sorted(
        (item for item in memories if isinstance(item, dict)),
        key=lambda item: _finite_relevance(item.get("relevance")),
        reverse=True,
    )
    limit = max(1, min(12, int(max_candidates)))
    for memory in ordered:
        kind = str(memory.get("memory_type") or "").casefold()
        if kind not in {"user_message", "episodic"}:
            continue
        content = " ".join(extract_user_authored_text(memory).split()).strip()
        if not content or content in seen:
            continue
        seen.add(content)
        stable_key = str(memory.get("id") or memory.get("faiss_id") or content)
        result.append({
            "source_ref": hashlib.sha256(
                f"durable-user-memory:{stable_key}".encode("utf-8", errors="replace")
            ).hexdigest()[:20],
            "source_type": "durable_user_memory_candidate",
            "admission_status": str(
                (memory.get("_semantic_recall_admission") or {}).get("status")
                or "semantic_source_candidate"
            ),
            "semantic_similarity": round(_finite_relevance(memory.get("relevance")), 4),
            "score_semantics": "retrieval relevance; not a probability or support judgment",
            "content": content[:800],
        })
        if len(result) >= limit:
            break
    return result


def _finite_relevance(value: object) -> float:
    try:
        score = float(value or 0.0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return score if math.isfinite(score) else 0.0


def filter_recall_lane_for_route(
    memories: Sequence[dict], query: str, *, semantic_recall: bool = False,
) -> List[dict]:
    """Apply lexical source matching only when the recall route is lexical.

    A confident semantic recall route has already identified the act and topic
    through embeddings. Reapplying token-overlap filtering at an earlier lane
    boundary can remove a cross-language or paraphrased source before the
    source-role and relevance adjudicators see it.
    """
    if semantic_recall:
        return list(memories)
    return filter_recall_query_records(memories, query=query)


def exact_filename_recall_result(
    query: str, memories: Sequence[dict],
) -> dict | None:
    """Answer an explicit filename-recall request only from user-authored evidence.

    This is a structural extraction, not a filename or answer dictionary: the
    value must occur in a retrieved user message (or the user segment of an
    older episodic record). Earlier assistant replies are never evidence.
    Returning an explicit abstention prevents the LLM from completing a missing
    exact identifier with a plausible-looking guess.
    """
    value = str(query or "")
    if not is_explicit_memory_recall_query(value):
        return None
    asks_filename = re.search(
        r"\b(?:file\s*name|filename|name\s+of\s+(?:the\s+)?file|"
        r"nom\s+(?:du\s+|de\s+(?:ce\s+)?)fichier|nom\s+du\s+document)\b",
        value,
        re.IGNORECASE,
    )
    if not asks_filename:
        return None

    evidence = filter_recall_query_records(memories, query=value)
    file_pattern = re.compile(
        r"(?<![\w.-])(?P<path>(?:[A-Za-z0-9_.:-]+[/\\])+)?"
        r"(?P<filename>[A-Za-z0-9][A-Za-z0-9_.-]*\."
        r"(?P<extension>[A-Za-z0-9]{1,12}))\b"
    )
    for memory in evidence:
        kind = str(memory.get("memory_type", "")).casefold()
        if kind not in {"user_message", "episodic"} and memory.get("source") != "legacy_episodic_user_source":
            continue
        source_text = extract_user_authored_text(memory)
        match = file_pattern.search(source_text)
        if not match:
            continue
        extension = match.group("extension").casefold()
        if not match.group("path") and extension not in _COMMON_FILENAME_EXTENSIONS:
            continue
        filename = match.group("filename").replace("\\", "/").rsplit("/", 1)[-1]
        try:
            relevance = max(0.0, min(1.0, float(memory.get("relevance", 0.0))))
        except (TypeError, ValueError, OverflowError):
            relevance = 0.0
        stable_key = str(memory.get("id") or memory.get("faiss_id") or source_text)
        return {
            "answer": f"`{filename}`",
            "status": "supported",
            "source_ref": hashlib.sha256(stable_key.encode("utf-8", errors="replace")).hexdigest()[:20],
            "source_type": kind or "legacy_episodic_user_source",
            "relevance": round(relevance, 4),
        }

    is_french = bool(re.search(r"\b(?:quel|quelle|rappelle|souviens|fichier|document)\b", value, re.IGNORECASE))
    return {
        "answer": "Je n’ai pas retrouvé de source utilisateur confirmant le nom du fichier." if is_french
        else "I couldn't retrieve a user-authored source confirming the filename.",
        "status": "abstained_no_source",
        "source_ref": None,
        "source_type": None,
        "relevance": None,
    }


def explicit_recall_source_result(
    query: str, memories: Sequence[dict], *, explicit_intent: bool = False,
    embedder=None, semantic_recall_target: dict | None = None,
) -> dict | None:
    """Return retrieved user text verbatim for exact-quote recall questions.

    This is intentionally extractive: the model must not paraphrase a phrase,
    quote, wording, or other exact textual value and accidentally alter it.
    It returns only a relevant user-authored source, never an assistant claim.
    """
    value = str(query or "")
    if explicit_intent:
        # The semantic turn router has already established historical intent.
        # Requiring the legacy lexical detector again here would silently drop
        # the route at the source-selection boundary. Use the retriever's
        # relevance scores to select a single user-authored source, with a
        # separation margin so adjacent-topic memories cannot be quoted.
        semantic_exact_value_query = bool(
            isinstance(semantic_recall_target, dict)
            and semantic_recall_target.get("status") == "classified"
            and semantic_recall_target.get("kind") == "exact_value"
        )
        exact_value_query = bool(
            semantic_exact_value_query or is_exact_value_recall_query(value)
        )
        ranked_sources = []
        normalized_query = " ".join(value.casefold().split())
        for memory in memories:
            if not isinstance(memory, dict):
                continue
            kind = str(memory.get("memory_type", "")).casefold()
            if kind not in {"user_message", "episodic"}:
                continue
            source_text = " ".join(extract_user_authored_text(memory).split()).strip()
            if not source_text or " ".join(source_text.casefold().split()) == normalized_query:
                continue
            if exact_value_query and not _DISTINCT_VALUE_LITERAL_RE.search(source_text):
                continue
            try:
                relevance = max(0.0, min(1.0, float(memory.get("relevance", 0.0))))
            except (TypeError, ValueError, OverflowError):
                continue
            ranked_sources.append((relevance, memory, source_text, None))
        if exact_value_query:
            source_scores = _semantic_query_source_scores(
                value, [item[2] for item in ranked_sources], embedder=embedder,
            )
            if source_scores is None or len(source_scores) != len(ranked_sources):
                return None
            ranked_sources = [
                (relevance, memory, source_text, score)
                for (relevance, memory, source_text, _), score
                in zip(ranked_sources, source_scores)
                if score >= (
                    _SEMANTIC_EXACT_VALUE_SOURCE_SIMILARITY_MIN
                    if semantic_exact_value_query
                    else _EXACT_VALUE_SOURCE_SIMILARITY_MIN
                )
            ]
            ranked_sources.sort(key=lambda item: (item[3], item[0]), reverse=True)
            # FAISS relevance is a retrieval-order signal, not a second
            # calibrated truth threshold. The candidate has already survived
            # user-source provenance, value-shape, and Nomic query/source
            # checks above; a fixed 0.60 floor discarded a valid live source
            # at 0.571 despite a 0.85 Nomic cosine match.
            if not ranked_sources:
                return None
            if (
                len(ranked_sources) > 1
                and ranked_sources[0][3] - ranked_sources[1][3]
                < _EXACT_VALUE_SOURCE_SEMANTIC_TIE_MARGIN
            ):
                # Similarity alone can leave two user statements tied when
                # they concern the same exercise but differ in a specific
                # phrase supplied by the user. Resolve only a close semantic
                # tie when the query has a uniquely longer contiguous phrase
                # match in one source; otherwise preserve abstention.
                span_ranked = sorted(
                    ranked_sources,
                    key=lambda item: (
                        _longest_shared_token_span(value, item[2]),
                        item[3],
                        item[0],
                    ),
                    reverse=True,
                )
                span_winner, span_runner_up = span_ranked[:2]
                if (
                    _longest_shared_token_span(value, span_winner[2]) < 3
                    or _longest_shared_token_span(value, span_winner[2])
                    == _longest_shared_token_span(value, span_runner_up[2])
                    or ranked_sources[0][3] - span_winner[3]
                    >= _EXACT_VALUE_SOURCE_SEMANTIC_TIE_MARGIN
                ):
                    return None
                ranked_sources = [span_winner]
        else:
            source_scores = _semantic_query_source_scores(
                value, [item[2] for item in ranked_sources], embedder=embedder,
            )
            if source_scores is None or len(source_scores) != len(ranked_sources):
                return None
            ranked_sources = [
                (relevance, memory, source_text, score)
                for (relevance, memory, source_text, _), score
                in zip(ranked_sources, source_scores)
                if score >= _SEMANTIC_RECALL_SOURCE_SIMILARITY_MIN
            ]
            ranked_sources.sort(key=lambda item: (item[3], item[0]), reverse=True)
            if not ranked_sources:
                return None
            if (
                len(ranked_sources) > 1
                and ranked_sources[0][3] - ranked_sources[1][3]
                < _SEMANTIC_RECALL_SOURCE_MARGIN
            ):
                return None
        relevance, memory, source_text, semantic_score = ranked_sources[0]
        excerpt = re.sub(r"\s+", " ", source_text).strip()[:800]
        exact_value = (
            _unique_distinct_value_literal(source_text)
            if exact_value_query else None
        )
        stable_key = str(memory.get("id") or memory.get("faiss_id") or source_text)
        is_french = bool(re.search(r"[àâçéèêëîïôùûüÿœ]|\b(?:quel|quelle|quelles|avais-je|échange)\b", value, re.IGNORECASE))
        return {
            "answer": exact_value or (
                f'Source utilisateur retrouvée (extrait exact) : « {excerpt} »'
                if is_french else
                f'Retrieved user-authored source (verbatim): “{excerpt}”'
            ),
            "status": "supported_exact_value" if exact_value else "supported_verbatim_source",
            "source_ref": hashlib.sha256(stable_key.encode("utf-8", errors="replace")).hexdigest()[:20],
            "source_type": str(memory.get("memory_type") or "user_message"),
            "relevance": round(relevance, 4),
            "semantic_similarity": round(float(semantic_score), 4)
            if semantic_score is not None else None,
            "selection_method": "nomic_query_source_similarity"
            if explicit_intent else "legacy_extractive_match",
        }
    if not is_explicit_memory_recall_query(value):
        return None
    # Formatting instructions such as "answer in one phrase/sentence" do not
    # request a verbatim quote. Only inspect the historical-question clause,
    # before response-format instructions, for exact-text intent.
    recall_clause = re.split(
        r"\b(?:answer|respond|reply|r[eé]ponds?|r[eé]pondre)\b",
        value, maxsplit=1, flags=re.IGNORECASE,
    )[0]
    asks_exact_text = bool(re.search(
        r"\b(?:exact(?:ly)?\s+)?(?:phrase|wording|quote|quotation|text|word|marker|code|"
        r"identifier|token|value|number|checksum|hash|reference|instructions?|"
        r"directions?|phrase exacte|formulation exacte|citation|consignes?|texte exact|mot exact)\b",
        recall_clause, re.IGNORECASE,
    )) and bool(re.search(
        r"\b(?:exact|exactly|phrase|wording|quote|quotation|text|word|marker|code|identifier|"
        r"token|value|number|checksum|hash|reference|instruction|direction|exacte|citation|consigne|texte|mot)\b",
        recall_clause, re.IGNORECASE,
    ))
    # "Remind me only what I asked you" requests source-bounded recall even
    # when the user did not literally ask for an exact quote. Return the
    # retrieved user statement verbatim instead of letting generation invent
    # a polished paraphrase of a historical instruction.
    asks_prior_question = _is_prior_question_recall_query(recall_clause)
    asks_source_only_recall = bool(
        _SOURCE_ONLY_RECALL_PATTERN.search(recall_clause) or asks_prior_question
    )
    if not asks_exact_text and not asks_source_only_recall:
        return None

    evidence = filter_recall_query_records(memories, query=value)
    focus = set(tokenize(_explicit_recall_focus(value)))
    requested_value_types = set(tokenize(" ".join(_EXACT_VALUE_TYPE_RE.findall(value))))
    candidates = []
    for memory in evidence:
        kind = str(memory.get("memory_type", "")).casefold()
        if kind not in {"user_message", "episodic"} and memory.get("source") != "legacy_episodic_user_source":
            continue
        source_text = extract_user_authored_text(memory)
        source_terms = set(tokenize(source_text))
        if asks_exact_text and requested_value_types and not (requested_value_types & source_terms):
            continue
        overlap = len(focus & source_terms)
        if asks_prior_question:
            # When the request identifies a topic, require a lexical anchor;
            # when it asks only for the previous question, recency and the
            # question-shaped user source are the evidence.
            if focus and overlap < 1:
                continue
            if not focus and not re.search(r"[?？]", source_text):
                continue
        elif overlap < 2:
            continue
        if asks_source_only_recall:
            # Source-only recall needs stronger topic coverage than ordinary
            # semantic retrieval. A same-topic message that merely mentions
            # "audit / harness / cognitive" is not proof of the requested
            # instruction's content.
            required_overlap = min(
                len(focus), max(4, math.ceil(len(focus) * 0.5)),
            )
            if overlap < required_overlap:
                continue
        try:
            relevance = max(0.0, min(1.0, float(memory.get("relevance", 0.0))))
        except (TypeError, ValueError, OverflowError):
            relevance = 0.0
        candidates.append((overlap, relevance, memory, source_text))
    if not candidates:
        return None

    _, relevance, memory, source_text = max(candidates, key=lambda item: (item[0], item[1]))
    excerpt = re.sub(r"\s+", " ", source_text).strip()[:800]
    stable_key = str(memory.get("id") or memory.get("faiss_id") or source_text)
    is_french = bool(re.search(
        r"\b(?:quel(?:le)?s?|formulation|citation|texte|mot|demand[ée]s?|rappelle|"
        r"qu['’]est-ce|ai-je|dans\s+l['’]échange)\b",
        value, re.IGNORECASE,
    ))
    return {
        "answer": (
            f'Source utilisateur retrouvée (extrait exact) : « {excerpt} »'
            if is_french else
            f'Retrieved user-authored source (verbatim): “{excerpt}”'
        ),
        "status": "supported_verbatim_source",
        "source_ref": hashlib.sha256(stable_key.encode("utf-8", errors="replace")).hexdigest()[:20],
        "source_type": str(memory.get("memory_type") or "legacy_episodic_user_source"),
        "relevance": round(relevance, 4),
    }


_ARCHIVED_USER_SOURCE_RE = re.compile(
    r"Retrieved user-authored source\s*\(verbatim\):\s*"
    r"[\u201c\u00ab\"](?P<excerpt>[^\u201d\u00bb\"\r\n]{1,800})[\u201d\u00bb\"]",
    re.IGNORECASE,
)
_EXACT_VALUE_TYPE_RE = re.compile(
    r"\b(?:marker|code|identifier|token|value|number|checksum|hash|reference)\b",
    re.IGNORECASE,
)
_DISTINCT_VALUE_LITERAL_RE = re.compile(
    r"(?<!\w)(?=[A-Za-z0-9][A-Za-z0-9._-]{3,}(?!\w))"
    r"(?=[A-Za-z0-9._-]*\d)[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*(?!\w)",
    re.IGNORECASE,
)
_EXACT_VALUE_SOURCE_SIMILARITY_MIN = 0.58
_SEMANTIC_EXACT_VALUE_SOURCE_SIMILARITY_MIN = 0.74
_EXACT_VALUE_SOURCE_SEMANTIC_TIE_MARGIN = 0.04
_SEMANTIC_RECALL_SOURCE_SIMILARITY_MIN = 0.66
_SEMANTIC_RECALL_SOURCE_MARGIN = 0.01


def _unique_distinct_value_literal(source_text: str) -> str | None:
    """Project one identifier-like literal from a selected user source.

    Source selection and relevance remain semantic. If the user-authored
    source contains zero or multiple such literals, retain its full excerpt
    instead of guessing which value the user meant.
    """
    values = list(dict.fromkeys(
        _DISTINCT_VALUE_LITERAL_RE.findall(str(source_text or ""))
    ))
    return values[0] if len(values) == 1 else None


def _longest_shared_token_span(left: str, right: str) -> int:
    """Count the longest contiguous token sequence shared by query and source.

    This is a language-agnostic tie-break for near-equal semantic matches. It
    uses words actually present in the request and candidate; it does not
    classify topics or depend on a language-specific vocabulary list.
    """
    left_tokens = _TOKEN_RE.findall(
        unicodedata.normalize("NFKC", str(left or "").casefold())
    )
    right_tokens = _TOKEN_RE.findall(
        unicodedata.normalize("NFKC", str(right or "").casefold())
    )
    longest = 0
    for left_index, left_token in enumerate(left_tokens):
        for right_index, right_token in enumerate(right_tokens):
            if left_token != right_token:
                continue
            span = 0
            while (
                left_index + span < len(left_tokens)
                and right_index + span < len(right_tokens)
                and left_tokens[left_index + span] == right_tokens[right_index + span]
            ):
                span += 1
            longest = max(longest, span)
    return longest


def _semantic_query_source_scores(
    query: str, source_texts: Sequence[str], *, embedder=None,
) -> list[float] | None:
    """Return Nomic cosine scores for query/source pairs, or None if unavailable."""
    if not source_texts:
        return []
    try:
        if embedder is None:
            from utils.shared_embedder import get_quality_embedder
            embedder = get_quality_embedder()
        encoder = getattr(embedder, "encode_interactive_with_metadata", None)
        if not callable(encoder):
            return None
        vectors, space_id = encoder([str(query or ""), *map(str, source_texts)])
        import numpy as np
        matrix = np.asarray(vectors, dtype="float64")
        if (
            matrix.ndim != 2
            or matrix.shape[0] != len(source_texts) + 1
            or not np.isfinite(matrix).all()
            or not str(space_id).endswith(":text-embedding-nomic-embed-text-v1.5")
        ):
            return None
        matrix /= np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
        query_vector = matrix[0]
        return [float(query_vector @ row) for row in matrix[1:]]
    except Exception:
        return None


def _prior_history_without_current_user_turn(
    history: Sequence[dict], current_input: str, *, max_messages: int,
) -> list[dict]:
    """Exclude the active user turn even when an empty assistant slot trails it.

    Streaming lifecycle code can append a provisional assistant record before
    memory-source resolution. The latest user turn is therefore not
    necessarily the final list item. Inspect only the latest user-authored
    item; remove it only when its normalized text matches this turn's input.
    """
    recent = list(history)[-max(0, int(max_messages)):]
    normalized_current = " ".join(str(current_input or "").casefold().split())
    if not normalized_current:
        return recent
    for index in range(len(recent) - 1, -1, -1):
        item = recent[index]
        if not isinstance(item, dict):
            continue
        if str(item.get("role") or "").casefold().strip() != "user":
            continue
        normalized_latest_user = " ".join(
            str(item.get("content") or "").casefold().split()
        )
        if normalized_latest_user == normalized_current:
            del recent[index]
        break
    return recent


def recent_dialogue_recall_source_result(
    query: str, history: Sequence[dict], *, max_messages: int = 6, embedder=None,
) -> dict | None:
    """Resolve an exact-value recall from nearby user-authored chat turns.

    Immediate dialogue is a separate evidence lane from FAISS and archived
    memory: turn order bounds the candidate set, role provenance excludes
    assistant claims, and the requested value type plus shared content terms
    must identify a unique source. It does not turn a neighboring topic into
    evidence or relax the historical-memory matching thresholds.
    """
    query_text = str(query or "").strip()
    if not is_exact_value_recall_query(query_text) or not isinstance(history, (list, tuple)):
        return None

    requested_types = set(tokenize(" ".join(_EXACT_VALUE_TYPE_RE.findall(query_text))))
    focus = set(tokenize(_explicit_recall_focus(query_text)))
    if not requested_types or not focus:
        return None

    recent = _prior_history_without_current_user_turn(
        history, query_text, max_messages=max_messages,
    )

    candidates: list[tuple[int, int, str]] = []
    for recency, item in enumerate(reversed(recent)):
        if not isinstance(item, dict) or str(item.get("role") or "").casefold().strip() != "user":
            continue
        source_text = " ".join(str(item.get("content") or "").split()).strip()
        if not source_text:
            continue
        # A recent historical question may repeat the requested value type
        # and topic without containing the answer. Do not let that question
        # shadow an earlier user message that actually supplied the exact
        # value. This is a language-independent surface-shape check for a
        # restorable literal, not a vocabulary list or a question detector.
        if not _DISTINCT_VALUE_LITERAL_RE.search(source_text):
            continue
        source_terms = set(tokenize(source_text))
        if not (requested_types & source_terms):
            continue
        overlap = len(focus & source_terms)
        if overlap < 2:
            continue
        candidates.append((overlap, recency, source_text))

    if not candidates:
        return None
    source_scores = _semantic_query_source_scores(
        query_text, [item[2] for item in candidates], embedder=embedder,
    )
    if source_scores is None or len(source_scores) != len(candidates):
        return None
    candidates = [
        (overlap, recency, source_text, score)
        for (overlap, recency, source_text), score
        in zip(candidates, source_scores)
        if score >= _EXACT_VALUE_SOURCE_SIMILARITY_MIN
    ]
    if not candidates:
        return None
    best_similarity = max(item[3] for item in candidates)
    best = [item for item in candidates if best_similarity - item[3] < 0.015]
    if len(best) > 1:
        # A deictic reference scopes the request to the nearby exchange, so
        # the closest matching user utterance is the relevant source. Without
        # that scope, equal historical candidates remain ambiguous.
        immediate_scope = bool(re.search(
            r"\b(?:this\s+(?:question|turn|message)|my\s+next\s+question|"
            r"the\s+next\s+question|just\s+now|the\s+last\s+message|"
            r"cette\s+(?:question|conversation|échange)|ce\s+tour|"
            r"ma\s+prochaine\s+question|la\s+question\s+suivante|"
            r"le\s+dernier\s+message|à\s+l['’]instant)\b",
            query_text, re.IGNORECASE,
        ))
        if not immediate_scope:
            return None
        best = [min(best, key=lambda item: item[1])]

    _, recency, source_text, _semantic_similarity = best[0]
    excerpt = source_text[:800]
    exact_value = _unique_distinct_value_literal(source_text)
    source_key = hashlib.sha256(source_text.encode("utf-8", errors="replace")).hexdigest()
    is_french = bool(re.search(
        r"\b(?:quel(?:le)?s?|formulation|citation|texte|mot|demand[ée]s?|rappelle|"
        r"qu['’]est-ce|ai-je|dans\s+l['’]échange)\b",
        query_text, re.IGNORECASE,
    ))
    return {
        "answer": exact_value or (
            f'Source utilisateur du dialogue récent (extrait exact) : « {excerpt} »'
            if is_french else
            f'Recent user-authored dialogue source (verbatim): “{excerpt}”'
        ),
        "status": "supported_exact_value" if exact_value else "supported_recent_dialogue_source",
        "source_ref": hashlib.sha256(
            f"recent-user-dialogue:{recency}:{source_key}".encode("utf-8")
        ).hexdigest()[:20],
        "source_type": "recent_user_dialogue",
        "relevance": None,
    }


def recent_dialogue_semantic_recall_source_result(
    query: str, history: Sequence[dict], *, max_messages: int = 8, embedder=None,
    profile_intent_classifier=None, exact_value_recall: bool = False,
) -> dict | None:
    """Select a recent user source by semantic match and provenance.

    The caller must already have routed the turn as historical recall. This
    resolver compares the query with bounded role-tagged user turns; it does
    not assume the nearest turn is relevant and abstains below the Nomic floor
    or when the strongest sources are tied.
    """
    if not isinstance(history, (list, tuple)):
        return None
    query_text = str(query or "").strip()
    if not query_text:
        return None
    recent = _prior_history_without_current_user_turn(
        history, query_text, max_messages=max_messages,
    )
    sources = []
    for recency, item in enumerate(reversed(recent)):
        if not isinstance(item, dict):
            continue
        if str(item.get("role") or "").casefold().strip() != "user":
            continue
        content = " ".join(str(item.get("content") or "").split()).strip()
        if content and (
            not exact_value_recall or _DISTINCT_VALUE_LITERAL_RE.search(content)
        ):
            sources.append((recency, content))
    if not sources:
        return None
    # A previous user question can be semantically closer to a new recall
    # request than the answer-bearing message. Classify source acts separately
    # from similarity and remove turns that are themselves retrieval requests.
    # Exact-value requests also require a value-bearing source; a nearby
    # acknowledgement or another historical question cannot become evidence.
    if profile_intent_classifier is not None:
        try:
            intents = profile_intent_classifier([content for _, content in sources])
        except Exception:
            return None
        if not isinstance(intents, (list, tuple)) or len(intents) != len(sources):
            return None
        eligible = []
        for source, intent in zip(sources, intents):
            if not isinstance(intent, dict):
                continue
            if intent.get("status") == "router_unavailable":
                continue
            semantic_kind = intent.get("semantic_turn_kind")
            semantic_kind_name = (
                str(semantic_kind.get("kind") or "").casefold()
                if isinstance(semantic_kind, dict)
                else str(semantic_kind or "").casefold()
            )
            if (
                intent.get("intent") == "history_recall"
                or semantic_kind_name in {
                    "retrieval", "autobiographical_retrieval",
                    "prior_answer_content_recall",
                }
            ):
                continue
            eligible.append(source)
        sources = eligible
        if not sources:
            return None
    scores = _semantic_query_source_scores(
        query_text, [content for _, content in sources], embedder=embedder,
    )
    if scores is None or len(scores) != len(sources):
        return None
    ranked = sorted(
        ((float(score), recency, content)
         for (recency, content), score in zip(sources, scores)),
        key=lambda item: (item[0], -item[1]), reverse=True,
    )
    if not ranked or ranked[0][0] < _SEMANTIC_RECALL_SOURCE_SIMILARITY_MIN:
        return None
    if (
        len(ranked) > 1
        and ranked[0][0] - ranked[1][0] < _SEMANTIC_RECALL_SOURCE_MARGIN
    ):
        return None
    score, recency, source_text = ranked[0]
    source_key = hashlib.sha256(source_text.encode("utf-8", errors="replace")).hexdigest()
    exact_value = (
        _unique_distinct_value_literal(source_text)
        if exact_value_recall else None
    )
    if exact_value_recall and exact_value is None:
        # A value-shaped source is not enough when it contains multiple
        # distinct literals. Keep the evidence available for generation, but
        # do not silently turn an exact-value request into a whole-message
        # answer or guess which literal was intended.
        return None
    return {
        "answer": exact_value or f'User-authored conversation source (verbatim): “{source_text[:800]}”',
        "status": "supported_exact_value" if exact_value_recall else "supported_recent_dialogue_source",
        "source_ref": hashlib.sha256(
            f"recent-user-dialogue:{recency}:{source_key}".encode("utf-8")
        ).hexdigest()[:20],
        "source_type": "recent_user_dialogue",
        "relevance": None,
        "semantic_similarity": round(score, 4),
        "candidate_count": len(ranked),
        "selection_method": "nomic_query_source_similarity",
        "target_shape": "exact_value" if exact_value_recall else "general_history",
    }


def recent_dialogue_semantic_recall_candidates(
    query: str, history: Sequence[dict], *, max_messages: int = 48,
    max_candidates: int = 4, embedder=None,
) -> list[dict]:
    """Surface a small ranked set of prior user turns when one source is ambiguous.

    These are evidence candidates for contextual generation, not an answer or
    truth claims. Assistant turns are excluded so their wording cannot outrank
    the user's original statement. Candidate order is chronological provenance
    while relevance is reported separately as an uncalibrated Nomic score.
    """
    query_text = str(query or "").strip()
    if not query_text or not isinstance(history, (list, tuple)):
        return []
    recent = _prior_history_without_current_user_turn(
        history, query_text, max_messages=max_messages,
    )
    sources: list[tuple[int, int, str]] = []
    for history_position, item in enumerate(recent):
        if not isinstance(item, dict):
            continue
        if str(item.get("role") or "").casefold().strip() != "user":
            continue
        content = " ".join(str(item.get("content") or "").split()).strip()
        if content:
            sources.append((history_position, len(sources), content[:800]))
    if not sources:
        return []
    scores = _semantic_query_source_scores(
        query_text, [content for _, _, content in sources], embedder=embedder,
    )
    if scores is None or len(scores) != len(sources):
        return []
    ranked = sorted(
        ((float(score), history_position, user_position, content)
         for (history_position, user_position, content), score in zip(sources, scores)
         if math.isfinite(float(score))),
        key=lambda item: (-item[0], item[1]),
    )[:max(1, min(8, int(max_candidates)))]
    # Select by semantic relevance, then serialize the selected evidence in
    # conversation order. This keeps the original user statement ahead of
    # later questions that discuss the same detail, while retaining each
    # candidate's independent relevance score.
    ranked.sort(key=lambda item: item[1])
    result = []
    for score, history_position, user_position, content in ranked:
        source_hash = hashlib.sha256(
            content.encode("utf-8", errors="replace")
        ).hexdigest()
        result.append({
            "source_ref": hashlib.sha256(
                f"recent-user-dialogue:{history_position}:{source_hash}".encode("utf-8")
            ).hexdigest()[:20],
            "source_type": "recent_user_dialogue_candidate",
            "conversation_order": user_position,
            "semantic_similarity": round(score, 4),
            "score_semantics": "uncalibrated Nomic cosine similarity; not a probability",
            "content": content,
        })
    return result


def recent_dialogue_message_source_result(
    query: str, history: Sequence[dict], *, max_messages: int = 12,
) -> dict | None:
    """Return the nearest prior user message for an explicit deictic recall.

    Unlike semantic memory search, this is resolved from conversation order and
    speaker role. The message is quoted verbatim so no subject summary or
    assistant-authored claim is presented as historical evidence.
    """
    if (
        not _is_immediate_dialogue_reference_query(query)
        or not isinstance(history, (list, tuple))
    ):
        return None
    recent = _prior_history_without_current_user_turn(
        history, query, max_messages=max_messages,
    )
    for recency, item in enumerate(reversed(recent)):
        if not isinstance(item, dict) or str(item.get("role") or "").casefold().strip() != "user":
            continue
        source_text = " ".join(str(item.get("content") or "").split()).strip()
        if not source_text:
            continue
        source_key = hashlib.sha256(
            source_text.encode("utf-8", errors="replace")
        ).hexdigest()
        is_french = bool(re.search(
            r"\b(?:rappelle|r[eé]sume|demande|[eé]change|pr[eé]c[eé]dent|"
            r"derni[eè]re|quelle|quelles)\b",
            str(query or ""), re.IGNORECASE,
        ))
        excerpt = source_text[:800]
        return {
            "answer": (
                f'Source utilisateur du dialogue récent (extrait exact) : « {excerpt} »'
                if is_french else
                f'Recent user-authored dialogue source (verbatim): “{excerpt}”'
            ),
            "status": "supported_recent_dialogue_source",
            "source_ref": hashlib.sha256(
                f"recent-user-dialogue:{recency}:{source_key}".encode("utf-8")
            ).hexdigest()[:20],
            "source_type": "recent_user_dialogue",
            "relevance": None,
        }
    return None


def prior_user_dialogue_messages(
    history: Sequence[dict], current_input: str = "", *, max_messages: int = 24,
) -> list[dict[str, str]]:
    """Return bounded prior user-authored messages from role-tagged dialogue.

    This is a provenance-preserving fallback source for a semantically routed
    history-recall turn when the durable index has no eligible record. It does
    not decide which message answers the query; generation must resolve that
    from the supplied dialogue and abstain if the source is insufficient.
    """
    if not isinstance(history, (list, tuple)):
        return []
    limit = max(0, int(max_messages))
    if limit == 0:
        return []
    recent = _prior_history_without_current_user_turn(
        history, current_input, max_messages=limit,
    )
    return [
        {"role": "user", "content": str(item.get("content") or "").strip()[:800]}
        for item in recent
        if isinstance(item, dict)
        and str(item.get("role") or "").casefold().strip() == "user"
        and str(item.get("content") or "").strip()
    ][-limit:]


def recent_dialogue_last_question_source_result(
    history: Sequence[dict], current_input: str = "", *, max_messages: int = 24,
    semantically_question_candidates: set[str] | None = None,
) -> dict | None:
    """Return the latest prior user-authored question from ordered chat history.

    The caller must establish the semantic recall target first. Selection uses
    speaker provenance, chronology, question punctuation, and optional
    cross-lingual semantic speech-act results. It never guesses from Lumina's
    generated replies or topic similarity. If no prior user question is
    supported by either source, it abstains.
    """
    if not isinstance(history, (list, tuple)):
        return None
    recent = _prior_history_without_current_user_turn(
        history, current_input, max_messages=max_messages,
    )

    question_marks = {"?", "？", "؟", "⸮"}
    semantic_questions = {
        " ".join(str(value or "").casefold().split())
        for value in (semantically_question_candidates or set())
    }
    for recency, item in enumerate(reversed(recent)):
        if not isinstance(item, dict) or str(item.get("role") or "").casefold().strip() != "user":
            continue
        source_text = " ".join(str(item.get("content") or "").split()).strip()
        normalized_source = " ".join(source_text.casefold().split())
        if not source_text or not (
            any(mark in source_text for mark in question_marks)
            or normalized_source in semantic_questions
        ):
            continue
        source_key = hashlib.sha256(source_text.encode("utf-8", errors="replace")).hexdigest()
        return {
            "answer": f'“{source_text[:800]}”',
            "status": "supported_recent_dialogue_source",
            "source_ref": hashlib.sha256(
                f"recent-user-question:{recency}:{source_key}".encode("utf-8")
            ).hexdigest()[:20],
            "source_type": "recent_user_question",
            "relevance": None,
        }
    return None


def is_supported_user_recall_result(result: object) -> bool:
    """Whether a recall result carries an accepted user-authored source receipt."""
    return bool(
        isinstance(result, dict)
        and result.get("status") in SUPPORTED_USER_RECALL_STATUSES
        and str(result.get("source_ref") or "").strip()
    )


def explicit_recall_archive_source_result(
    query: str, archived_context: str, *, embedder=None,
) -> dict | None:
    """Extract an exact-recall answer only from provenance-labelled archive excerpts.

    The compressed summary is not a raw transcript. The returned wording keeps
    that limitation explicit and attributes the excerpt to the archive's own
    provenance label rather than claiming independent transcript verification.
    """
    if not is_explicit_memory_recall_query(query) or not str(archived_context or "").strip():
        return None
    query_text = str(query or "")
    if not is_exact_value_recall_query(query_text):
        return None
    requested_types = set(tokenize(" ".join(_EXACT_VALUE_TYPE_RE.findall(query_text))))
    if not requested_types:
        return None

    candidates = []
    for match in _ARCHIVED_USER_SOURCE_RE.finditer(str(archived_context)):
        excerpt = re.sub(r"\s+", " ", match.group("excerpt")).strip()
        if not excerpt:
            continue
        excerpt_tokens = set(tokenize(excerpt))
        if not (requested_types & excerpt_tokens):
            continue
        source_key = hashlib.sha256(excerpt.encode("utf-8", errors="replace")).hexdigest()
        recalled = {
            "answer": f'Compressed session archive records this excerpt as user-authored verbatim: “{excerpt}”',
            "status": "supported_compressed_archive_source",
            "source_ref": hashlib.sha256(
                f"compressed-session-archive:{source_key}".encode("utf-8")
            ).hexdigest()[:20],
            "source_type": "compressed_session_archive_user_excerpt",
            "relevance": None,
        }
        candidates.append((excerpt, recalled))

    if not candidates:
        return None
    source_scores = _semantic_query_source_scores(
        query_text, [item[0] for item in candidates], embedder=embedder,
    )
    if source_scores is None or len(source_scores) != len(candidates):
        return None
    ranked = [
        (score, excerpt, recalled)
        for (excerpt, recalled), score in zip(candidates, source_scores)
        if score >= _SEMANTIC_EXACT_VALUE_SOURCE_SIMILARITY_MIN
    ]
    ranked.sort(key=lambda item: item[0], reverse=True)
    if not ranked:
        return None
    if (
        len(ranked) > 1
        and ranked[0][0] - ranked[1][0] < _EXACT_VALUE_SOURCE_SEMANTIC_TIE_MARGIN
    ):
        # A near-tie is only resolved when the query contains a uniquely
        # identifying phrase from one source. Otherwise the archive cannot
        # establish which same-type value the user meant.
        span_ranked = sorted(
            ranked,
            key=lambda item: _longest_shared_token_span(query_text, item[1]),
            reverse=True,
        )
        winner, runner_up = span_ranked[:2]
        winner_span = _longest_shared_token_span(query_text, winner[1])
        if (
            winner_span < 3
            or winner_span == _longest_shared_token_span(query_text, runner_up[1])
            or ranked[0][0] - winner[0] >= _EXACT_VALUE_SOURCE_SEMANTIC_TIE_MARGIN
        ):
            return None
        ranked = [winner]
    score, _excerpt, recalled = ranked[0]
    recalled["relevance"] = round(score, 4)
    return recalled


def explicit_recall_abstention_result(
    query: str, memories: Sequence[dict], *, explicit_intent: bool = False,
) -> dict | None:
    """Fail closed when an explicit historical query has no source record.

    The LLM can interpret retrieved records, but must not invent a past user
    request from the error/topic named in the current question. This guard is
    based on source eligibility, not a dictionary of remembered answers.
    """
    if explicit_intent:
        if explicit_recall_source_result(query, memories, explicit_intent=True) is not None:
            return None
        is_french = bool(re.search(
            r"[àâçéèêëîïôùûüÿœ]|\b(?:quel|quelle|quelles|avais-je|échange)\b",
            str(query or ""), re.IGNORECASE,
        ))
        return {
            "answer": (
                "Je n’ai pas retrouvé de source utilisateur suffisamment pertinente pour vérifier ce souvenir."
                if is_french else
                "I couldn't find a sufficiently relevant user-authored source to verify that memory."
            ),
            "status": "abstained_no_relevant_source",
            "source_ref": None,
            "source_type": None,
            "relevance": None,
        }
    if not is_explicit_memory_recall_query(query):
        return None
    if (
        _SOURCE_ONLY_RECALL_PATTERN.search(str(query or ""))
        or _EXACT_VALUE_RECALL_PATTERN.search(str(query or ""))
    ):
        if explicit_recall_source_result(query, memories) is None:
            is_french = bool(re.search(
                r"\b(?:quel(?:le)?s?|formulation|citation|texte|mot|checksum|"
                r"demand[ée]s?|rappelle|qu['’]est-ce|ai-je|historique)\b",
                str(query or ""), re.IGNORECASE,
            )) and bool(re.search(
                r"[àâçéèêëîïôùûüÿœ]|\b(?:quel(?:le)?s?|formulation|citation|"
                r"demand[ée]s?|rappelle|ai-je)\b",
                str(query or ""), re.IGNORECASE,
            ))
            return {
                "answer": (
                    "Je n’ai pas retrouvé de source utilisateur suffisamment précise pour restituer cette valeur sans l’inventer."
                    if is_french else
                    "I couldn't find a sufficiently specific user-authored source to retrieve that value without guessing."
                ),
                "status": "abstained_insufficient_source_match",
                "source_ref": None,
                "source_type": None,
                "relevance": None,
            }
    eligible = [
        item for item in memories
        if str(item.get("memory_type", "")).casefold() in {"user_message", "episodic"}
    ]
    if eligible:
        return None
    is_french = bool(re.search(
        r"\b(?:quel(?:le)?s?|qu['’]est-ce|ai-je|avais-je|demand[ée]s?|"
        r"rappelle|souviens|échange|historique)\b",
        str(query or ""), re.IGNORECASE,
    ))
    return {
        "answer": (
            "Je n’ai pas retrouvé de source utilisateur pertinente pour vérifier ce détail historique."
            if is_french else
            "I couldn't retrieve a relevant user-authored source to verify that historical detail."
        ),
        "status": "abstained_no_source",
        "source_ref": None,
        "source_type": None,
        "relevance": None,
    }


def should_defer_explicit_recall_to_archive(
    recall_result: dict | None,
    archived_context: str,
) -> bool:
    """Prefer an available compressed archive over a fail-closed empty-source answer."""
    if not str(archived_context or "").strip() or not isinstance(recall_result, dict):
        return False
    return str(recall_result.get("status") or "").startswith("abstained_")


def delegate_abstained_recall_when_durable_context_was_delivered(
    recall_result: dict | None,
    durable_context_stage: dict | None,
    prompt_context_stage: dict | None,
) -> dict | None:
    """Let primary generation assess durable sources that are proven in its prompt.

    A source-search abstention is final only when the corresponding candidate
    context was not assembled into the prompt. If the context stage is selected
    and prompt assembly consumes that exact stage fingerprint, the LLM must
    evaluate the bounded evidence contract before any abstention is enforced.
    """
    if not isinstance(recall_result, dict):
        return recall_result
    if not str(recall_result.get("status") or "").startswith("abstained_"):
        return recall_result
    if not isinstance(durable_context_stage, dict) or not isinstance(prompt_context_stage, dict):
        return recall_result
    if durable_context_stage.get("status") != "selected":
        return recall_result
    context_fingerprint = str(durable_context_stage.get("output_fingerprint") or "")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", context_fingerprint):
        return recall_result
    dependencies = prompt_context_stage.get("consumes")
    delivered = isinstance(dependencies, (list, tuple)) and any(
        isinstance(item, dict)
        and item.get("stage") == "durable_memory_recall_context"
        and item.get("fingerprint") == context_fingerprint
        for item in dependencies
    )
    if not delivered:
        return recall_result
    return {
        "answer": "",
        "status": "delegated_to_primary_generation",
        "source_ref": f"durable-context:{context_fingerprint[:20]}",
        "source_type": "durable_user_memory_candidates",
        "relevance": None,
        "selection_method": "delivered_context_pending_primary_support",
    }


def is_exact_value_recall_query(query: str) -> bool:
    """Whether explicit historical recall asks for an exact value or token."""
    return bool(
        is_explicit_memory_recall_query(query)
        and _EXACT_VALUE_RECALL_PATTERN.search(str(query or ""))
    )


def tokenize(text: str) -> List[str]:
    """Normalize accents and remove common English/French function words."""
    folded = unicodedata.normalize("NFKD", str(text or "").casefold())
    plain = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return [term for term in _TOKEN_RE.findall(plain) if len(term) > 1 and term not in _STOPWORDS]


def rank_documents(query: str, documents: Sequence[str], limit: int = 5) -> List[Tuple[int, float]]:
    """Return (document index, normalized BM25 relevance), best first."""
    query_terms = Counter(tokenize(query))
    if not query_terms or not documents or limit <= 0:
        return []

    tokenized = [tokenize(document) for document in documents]
    document_frequency: Counter[str] = Counter()
    for terms in tokenized:
        document_frequency.update(set(terms))
    average_length = sum(map(len, tokenized)) / max(1, len(tokenized))
    if average_length <= 0:
        return []

    k1, b = 1.5, 0.75
    scored = []
    for index, terms in enumerate(tokenized):
        frequencies = Counter(terms)
        length = len(terms)
        score = 0.0
        for term, query_frequency in query_terms.items():
            frequency = frequencies.get(term, 0)
            if not frequency:
                continue
            df = document_frequency[term]
            inverse_frequency = math.log(1.0 + (len(tokenized) - df + 0.5) / (df + 0.5))
            saturation = frequency * (k1 + 1.0) / (
                frequency + k1 * (1.0 - b + b * length / average_length)
            )
            score += inverse_frequency * saturation * min(2, query_frequency)
        if score > 0:
            scored.append((index, score / (score + 1.0)))
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored[:limit]


def merge_user_authored_memories(
    primary: Sequence[dict], user_authored: Sequence[dict], limit: int
) -> List[dict]:
    """Keep one relevant source utterance in a bounded cross-source recall set.

    The primary retriever ranks all memory types together. Preserve the best
    separately retrieved user-authored record ahead of that pool so historical
    assistant wording cannot crowd out the source statement it may have
    answered incorrectly.
    """
    if limit <= 0:
        return []
    merged: List[dict] = []
    seen = set()
    seen_user_texts = set()

    def add(memory: dict) -> None:
        key = memory.get("id") or memory.get("faiss_id") or memory.get("text")
        if key in seen:
            return
        memory_type = str(memory.get("memory_type", "")).casefold()
        if memory_type in {"user_message", "episodic"} or memory.get("source") == "legacy_episodic_user_source":
            user_text = " ".join(extract_user_authored_text(memory).casefold().split())
            if user_text and user_text in seen_user_texts:
                return
            if user_text:
                seen_user_texts.add(user_text)
        seen.add(key)
        merged.append(memory)

    for memory in user_authored:
        if (
            memory.get("memory_type") == "user_message"
            or memory.get("source") == "legacy_episodic_user_source"
        ):
            add(memory)
            break
    for memory in primary:
        add(memory)
        if len(merged) >= limit:
            return merged
    for memory in user_authored:
        add(memory)
        if len(merged) >= limit:
            break
    return merged[:limit]


def filter_memories_by_modality(
    memories: Sequence[dict], *, include_visual: bool
) -> List[dict]:
    """Exclude visual records from text-only recall unless the query asks for vision."""
    if include_visual:
        return list(memories)
    return [
        memory for memory in memories
        if str(memory.get("memory_tier", "")).casefold() != "visual"
        and str(memory.get("memory_type", "")).casefold() != "visual_perception"
    ]


def is_visual_memory_query(query: str) -> bool:
    """Return whether the current utterance explicitly requests visual context.

    Learned vocabulary may help rank memories, but must not override the
    current utterance's modality and inject visual records into unrelated text
    recall. This is deliberately a routing signal, not a semantic classifier.
    """
    tokens = {token.casefold() for token in _TOKEN_RE.findall(str(query or ""))}
    return bool(tokens & _VISUAL_INTENT_TERMS)
