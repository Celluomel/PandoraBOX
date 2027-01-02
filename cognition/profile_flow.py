"""Scope and receipt helpers for learned behavioral user profiles."""

from __future__ import annotations

import hashlib
import math
import re
import threading
from typing import Any


_PROFILE_LEARNING_OPTOUT_PATTERNS = (
    re.compile(
        r"\b(?:do\s+not|don't|never)\s+.{0,100}\b"
        r"(?:add|put|include|save|store|record|learn)\b.{0,80}\b"
        r"(?:to|in|into|on)\s+(?:my|the\s+user)\s+profile\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bne\s+(?:l['’])?(?:ajoute|mets|inscris|enregistre|"
        r"stocke|apprends|consigne)\b.{0,80}\bpas\b.{0,80}\b"
        r"(?:dans|à|sur)\s+(?:mon|notre)\s+profil\b",
        re.IGNORECASE,
    ),
)

# Cross-lingual semantic examples for the scope of the current turn's durable
# memory writes. These are intent prototypes, not a phrase dictionary. They
# share the memory/profile router's Nomic query vector, so classification does
# not issue another embedding request.
_DURABLE_MEMORY_OPTOUT_EXAMPLES = (
    "Do not save or retain this exchange as long-term memory.",
    "Use this detail only in the current conversation; do not store it as a lasting memory or a personal profile fact.",
    "Keep this information only in the current conversation and do not remember it later.",
    "Please do not store this message in my durable memories.",
    "Treat this as temporary and do not make a lasting memory of it.",
    "Don't remember this beyond the current chat.",
    "Ne conserve cette information que pour la conversation en cours, sans la mémoriser durablement.",
    "Ne garde pas cet échange dans ta mémoire à long terme.",
    "Ne le mémorise pas durablement; garde-le seulement pour cette conversation.",
    "Ne le conserve pas durablement.",
    "Ne garde pas cet objet en mémoire après cette conversation.",
    "Ces détails doivent rester dans ce chat et ne pas être ajoutés à une mémoire à long terme.",
    "Utilise cette information seulement dans la conversation actuelle, sans la sauvegarder pour plus tard.",
    "Cette information est temporaire, ne l'enregistre pas dans une mémoire persistante.",
    "Don't retain this detail after this conversation ends.",
    "This should stay within this chat and must not be added to long-term memory.",
    "Keep this only for the current exchange, and do not save it for later conversations.",
    "No guardes este dato para futuras conversaciones; úsalo solo ahora.",
    "Não mantenha esses detalhes depois desta conversa nem os salve para o futuro.",
    "Mantén esta información solo para la conversación actual, sin guardarla en la memoria a largo plazo.",
    "No lo recuerdes después de esta conversación ni lo guardes como memoria duradera.",
    "Não guarde esta informação na memória duradoura; use-a apenas nesta conversa.",
    "Não se lembre disso depois desta conversa nem salve como memória permanente.",
    "Behalte diese Information nur im aktuellen Gespräch und speichere sie nicht dauerhaft.",
    "Merke dir das nicht für spätere Gespräche und bewahre es nicht dauerhaft auf.",
)
_DURABLE_MEMORY_DEFAULT_EXAMPLES = (
    "Remember this preference for future conversations.",
    "Please save this fact so you can recall it in a later conversation.",
    "Keep this as a lasting memory that I can ask you about later.",
    "Mémorise le nom pour les prochaines conversations.",
    "Garde ce nom en mémoire pour que tu puisses me le rappeler plus tard.",
    "Mémorise cette information durablement afin de pouvoir la retrouver dans une future conversation.",
    "Remember this for future conversations and keep it in long-term memory.",
    "Guarda este dato en la memoria para futuras conversaciones.",
    "Guarde esta informação para que você possa recuperá-la em conversas futuras.",
    "Use our conversation history to remember what we discussed.",
    "Tu peux conserver cette préférence pour nos prochains échanges.",
    "Garde cette information en mémoire pour que tu puisses la rappeler plus tard.",
    "Recuerda este dato para futuras conversaciones.",
    "Lembre-se desta preferência nas próximas conversas.",
    "Merke dir diese Information für spätere Gespräche.",
    "Speichere diese Information dauerhaft, damit du sie später abrufen kannst.",
)
_DURABLE_MEMORY_DISCUSSION_EXAMPLES = (
    "Explain what it means to ask an assistant not to store a conversation.",
    "How does an assistant's long-term memory and retention policy work?",
    "I am discussing privacy controls, not asking you to remember or forget this message.",
    "Explique ce que signifie demander à une IA de ne pas conserver une conversation.",
    "Comment fonctionne la mémoire à long terme d'un assistant ?",
    "Je parle des règles de confidentialité, je ne te demande pas d'oublier ce message.",
    "Explica qué significa pedir a un asistente que no guarde una conversación.",
    "Erkläre, was es bedeutet, einen Assistenten um das Nicht-Speichern eines Gesprächs zu bitten.",
)
_DURABLE_MEMORY_OPT_IN_MIN_SIMILARITY = 0.78
_DURABLE_MEMORY_OPT_IN_MIN_MARGIN = 0.06
_SEMANTIC_USER_SOURCE_MIN_SIMILARITY = 0.62


def resolve_durable_memory_scope(
    current_intent: dict[str, Any],
    prior_user_intents: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    prior_user_messages: list[str] | tuple[str, ...] = (),
    *,
    adjacent_dialogue_relation: dict[str, Any] | None = None,
    conversation_antecedent: dict[str, Any] | None = None,
    semantic_user_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve durable-write permission for this turn and relevant follow-ups.

    A temporary-memory instruction applies to a later semantic history recall
    of the same recent dialogue. It does not turn off persistence for unrelated
    topics. A clear semantic opt-in on the current turn can re-authorize durable
    learning. This uses the already computed cross-lingual route scores and
    never matches words or language-specific phrases.
    """
    if not isinstance(current_intent, dict):
        current_intent = {}
    if current_intent.get("durable_memory_opt_out") is True:
        return {
            "scope": "ephemeral_only",
            "reason_code": "explicit_current_turn_opt_out",
            "source_user_offset": 0,
        }
    if current_intent.get("durable_memory_opt_in") is True:
        return {
            "scope": "durable",
            "reason_code": "explicit_current_turn_opt_in",
            "source_user_offset": None,
        }

    history = [item if isinstance(item, dict) else {} for item in prior_user_intents]
    active_source_offset: int | None = None
    active_source_is_recent = False
    for offset, intent in enumerate(history[-12:], start=-min(12, len(history))):
        if intent.get("durable_memory_opt_out") is True:
            active_source_offset = offset
            active_source_is_recent = True
            continue
        if intent.get("durable_memory_opt_in") is True:
            active_source_offset = None
            active_source_is_recent = False
            continue
        if active_source_offset is None:
            continue
        kind = intent.get("semantic_turn_kind")
        kind = kind if isinstance(kind, dict) else {}
        try:
            prior_kind_similarity = float(
                kind.get("similarity") or kind.get("top_similarity") or 0.0
            )
        except (TypeError, ValueError, OverflowError):
            prior_kind_similarity = 0.0
        prior_kind_name = str(
            kind.get("kind") or kind.get("top_kind") or ""
        ).casefold()
        history_recall = (
            intent.get("intent") == "history_recall"
            or intent.get("last_user_question_recall") is True
            or (
                prior_kind_name
                in {"prior_answer_content_recall", "prior_answer_revision"}
                and prior_kind_similarity >= 0.68
            )
        )
        # Keep the protected scope only through semantically identified
        # history turns. An unrelated or uncertain intervening turn ends it.
        active_source_is_recent = bool(history_recall)
        if not active_source_is_recent:
            active_source_offset = None

    if active_source_offset is None or not active_source_is_recent:
        return {
            "scope": "durable",
            "reason_code": "no_relevant_recent_ephemeral_source",
            "source_user_offset": None,
        }

    semantic_kind = current_intent.get("semantic_turn_kind")
    semantic_kind = semantic_kind if isinstance(semantic_kind, dict) else {}
    kind_name = str(semantic_kind.get("kind") or semantic_kind.get("top_kind") or "").casefold()
    try:
        kind_similarity = float(
            semantic_kind.get("similarity")
            or semantic_kind.get("top_similarity")
            or 0.0
        )
        history_score = float(current_intent.get("history_similarity") or 0.0)
        profile_score = float(current_intent.get("profile_similarity") or 0.0)
        general_score = float(current_intent.get("general_similarity") or 0.0)
    except (TypeError, ValueError, OverflowError):
        kind_similarity = history_score = profile_score = general_score = 0.0
    adjacent_relation = (
        adjacent_dialogue_relation
        if isinstance(adjacent_dialogue_relation, dict) else {}
    )
    adjacent_source_ref = str(adjacent_relation.get("source_ref") or "")
    antecedent = (
        conversation_antecedent
        if isinstance(conversation_antecedent, dict) else {}
    )
    antecedent_source_ref = str(antecedent.get("source_ref") or "")
    antecedent_question_ref = str(antecedent.get("source_question_ref") or "")
    antecedent_kind = str(antecedent.get("source_kind") or "").casefold()
    antecedent_selected = (
        antecedent.get("status") == "selected"
        and bool(antecedent_source_ref)
        and bool(antecedent_question_ref)
        and antecedent_kind not in {"", "archive_summary"}
    )
    user_source = semantic_user_source if isinstance(semantic_user_source, dict) else {}
    user_source_ref = str(user_source.get("source_ref") or "")
    user_source_selected = (
        user_source.get("status") == "selected"
        and len(user_source_ref) >= 16
    )
    user_source_candidates = user_source.get("supporting_candidates")
    if not isinstance(user_source_candidates, (list, tuple)):
        user_source_candidates = ()
    source_user_input_sha256 = None
    antecedent_matches_ephemeral_source = False
    semantic_user_source_matches_ephemeral_source = False
    semantic_user_source_candidate_matches_ephemeral_source = False
    if prior_user_messages and active_source_offset is not None:
        source_index = len(prior_user_messages) + active_source_offset
        if 0 <= source_index < len(prior_user_messages):
            source_message = str(prior_user_messages[source_index] or "")
            source_user_input_sha256 = hashlib.sha256(
                source_message.encode("utf-8", errors="replace")
            ).hexdigest()
            normalized_source_ref = hashlib.sha256(
                " ".join(source_message.split()).encode("utf-8", errors="replace")
            ).hexdigest()[:20]
            semantic_user_source_matches_ephemeral_source = bool(
                user_source_selected
                and user_source_ref == normalized_source_ref[:len(user_source_ref)]
            )
            if not semantic_user_source_matches_ephemeral_source:
                for candidate in user_source_candidates:
                    if not isinstance(candidate, dict):
                        continue
                    candidate_ref = str(candidate.get("source_ref") or "")
                    try:
                        candidate_similarity = float(candidate.get("similarity") or 0.0)
                    except (TypeError, ValueError, OverflowError):
                        candidate_similarity = 0.0
                    if (
                        len(candidate_ref) >= 16
                        and candidate_ref == normalized_source_ref[:len(candidate_ref)]
                        and math.isfinite(candidate_similarity)
                        and candidate_similarity >= _SEMANTIC_USER_SOURCE_MIN_SIMILARITY
                    ):
                        semantic_user_source_candidate_matches_ephemeral_source = True
                        user_source_ref = candidate_ref
                        break
            antecedent_matches_ephemeral_source = bool(
                antecedent_selected
                and antecedent_question_ref
                == source_user_input_sha256[:len(antecedent_question_ref)]
            )
    latest_prior_message_ref = ""
    if prior_user_messages:
        latest_prior_message_ref = hashlib.sha256(
            str(prior_user_messages[-1] or "").encode("utf-8", errors="replace")
        ).hexdigest()[:20]
    try:
        from utils.shared_embedder import is_calibrated_quality_space
        adjacent_relation_space_is_calibrated = is_calibrated_quality_space(
            adjacent_relation.get("embedding_space")
        )
    except Exception:
        adjacent_relation_space_is_calibrated = False
    adjacent_relation_selected = (
        adjacent_relation.get("status") == "selected"
        and adjacent_relation.get("matched_role") == "assistant_reply"
        and bool(adjacent_source_ref)
        and adjacent_source_ref == latest_prior_message_ref
        and bool(adjacent_relation.get("answer_source_ref"))
        and adjacent_relation_space_is_calibrated
    )
    history_recall = (
        current_intent.get("intent") == "history_recall"
        or current_intent.get("last_user_question_recall") is True
        or adjacent_relation_selected
        or antecedent_matches_ephemeral_source
        or semantic_user_source_matches_ephemeral_source
        or semantic_user_source_candidate_matches_ephemeral_source
        or (
            kind_name in {"prior_answer_content_recall", "prior_answer_revision"}
            and kind_similarity >= 0.68
            and history_score >= 0.63
            and history_score - profile_score >= 0.04
            and history_score - general_score >= 0.03
        )
    )
    if history_recall:
        return {
            "scope": "ephemeral_only",
            "reason_code": "inherited_recent_ephemeral_history_recall",
            "source_user_offset": active_source_offset,
            "source_user_input_sha256": source_user_input_sha256,
            "conversation_antecedent_status": (
                "matched_ephemeral_source"
                if antecedent_matches_ephemeral_source
                else "not_matched"
            ),
            "conversation_antecedent_source_ref": (
                antecedent_source_ref[:64]
                if antecedent_matches_ephemeral_source else None
            ),
            "semantic_user_source_status": (
                "matched_ephemeral_source" if semantic_user_source_matches_ephemeral_source
                else "matched_ephemeral_candidate" if semantic_user_source_candidate_matches_ephemeral_source
                else "not_matched"
            ),
            "semantic_user_source_ref": (
                user_source_ref[:64]
                if (
                    semantic_user_source_matches_ephemeral_source
                    or semantic_user_source_candidate_matches_ephemeral_source
                ) else None
            ),
            "conversation_relation_status": (
                "selected" if adjacent_relation_selected else "not_selected"
            ),
            "conversation_relation_source_ref": (
                adjacent_source_ref[:64]
                if adjacent_relation_selected else None
            ),
        }
    return {
        "scope": "durable",
        "reason_code": "current_turn_not_linked_to_ephemeral_history",
        "source_user_offset": None,
    }


def _durable_memory_scope_segments(text: str) -> list[str]:
    """Return sentence-sized evidence for the scope router.

    A long turn can contain a temporary-memory instruction alongside several
    unrelated clauses. The full-turn embedding can dilute that instruction.
    Sentence boundaries are used only to present smaller semantic units to the
    same embedding model. No words, language, or intent are matched here.
    """
    normalized = " ".join(str(text or "").split())
    if not normalized:
        return []
    segments = re.split(r"(?<=[.!?…])\s+", normalized)
    return [segment.strip() for segment in segments if len(segment.strip()) >= 12][:16]

_PROFILE_COMMUNICATION_PREFERENCE_EXAMPLES = (
    "What communication style have I asked you to use?",
    "What response style have I asked you to use?",
    "Which language and style did I ask you to use for status reports?",
    "What communication preferences did I state for your replies?",
    "What preferences about your responses have I told you?",
    "Quelles préférences de communication t’ai-je demandé de respecter dans tes réponses ?",
    "¿Qué preferencias de comunicación te he pedido que sigas en tus respuestas?",
    "Quais preferências de comunicação pedi que você seguisse nas suas respostas?",
)

_EXACT_VALUE_RECALL_TARGET_EXAMPLES = (
    "What exact marker or token did I ask you to retain?",
    "Which exact identifier or serial number did I mention earlier?",
    "Retrieve the precise literal code or number that I stated in a previous message.",
    "What was the exact value I gave you before?",
    "Quel marqueur ou jeton exact t’ai-je demandé de retenir ?",
    "Quel numéro ou identifiant précis ai-je mentionné auparavant ?",
    "Retrouve le code littéral exact que j’ai donné dans un message précédent.",
    "Quelle valeur exacte t’ai-je fournie avant ?",
    "¿Qué marcador exacto te pedí que recordaras?",
    "¿Qué identificador o número exacto mencioné antes?",
    "Welchen genauen Marker sollte ich mir merken lassen?",
    "Welche exakte Kennung oder Nummer habe ich zuvor genannt?",
    # Natural named-entity recall is not always phrased as a marker or token.
    # These examples teach the same semantic shape for a name the user
    # supplied earlier, including fictional entities, without matching words.
    "What exact name did I give you for the fictional project earlier?",
    "Which name had I chosen for the imaginary observatory in a previous message?",
    "Retrieve the precise title I previously gave to a made-up place.",
    "What was the exact name I supplied earlier for that fictional lighthouse?",
    "Quel nom exact t’ai-je donné auparavant pour ce projet fictif ?",
    "Quel nom avais-je choisi dans un message précédent pour cet observatoire imaginaire ?",
    "Retrouve le nom précis que j’avais donné à ce lieu fictif dans nos échanges.",
    "Wie hieß das erfundene Projekt, dessen Namen ich dir zuvor genannt habe?",
    "¿Qué nombre exacto te había dado antes para el proyecto ficticio?",
)
_GENERAL_HISTORY_RECALL_TARGET_EXAMPLES = (
    "What concern did I express in an earlier conversation?",
    "Which topic did we discuss before?",
    "Summarize what I said about my profile.",
    "Quelle préoccupation ai-je exprimée dans un échange précédent ?",
    "Quel sujet avons-nous abordé auparavant ?",
    "¿Qué preocupación expresé anteriormente?",
    "Welches Thema haben wir zuvor besprochen?",
)
_EXACT_VALUE_RECALL_ROUTER_LOCK = threading.Lock()
_EXACT_VALUE_RECALL_CENTROIDS: dict[str, tuple[Any, Any]] = {}
_PROFILE_LOOKUP_EXAMPLES = (
    "What facts and preferences are explicitly stored in the named user profile?",
    "According to the saved user profile, which preferences or characteristics are recorded?",
    "Retrieve a provenance-backed fact from the person's persistent profile.",
    "Quelles préférences et caractéristiques sont explicitement enregistrées dans le profil utilisateur ?",
    "D'après les faits sauvegardés dans mon profil, quelles préférences sont enregistrées ?",
    "¿Qué hechos y preferencias están guardados explícitamente en el perfil de usuario?",
    "Welche Fakten und Präferenzen sind ausdrücklich im Benutzerprofil gespeichert?",
    "Welche Angaben über mich sind in meinem dauerhaften Nutzerprofil festgehalten?",
    "Nenne die Fakten, die ausdrücklich in meinem gespeicherten Benutzerprofil stehen.",
    "Which preference did I state about myself and save in my user profile?",
    "Tell me which personal facts about me are stored in my named user profile.",
    "Which fact did the user explicitly provide about themselves?",
    "Quelles préférences ai-je moi-même indiquées et enregistrées dans mon profil ?",
    "¿Qué dato personal expresé y quedó guardado en mi perfil de usuario?",
    "Welche persönliche Angabe habe ich über mich in meinem Profil festhalten lassen?",
    "Which detail did I name as my favorite and have recorded in my profile?",
    "Did I tell you which fictional planet is my favorite? Find the exact saved profile fact.",
    "Which language did I ask you to use for concise status reports in my saved profile?",
    *_PROFILE_COMMUNICATION_PREFERENCE_EXAMPLES,
)
_PROFILE_SUBJECT_USER_EXAMPLES = (
    "Which preference did I state about myself and save in my user profile?",
    "Tell me which personal facts about me are stored in my named user profile.",
    "Which fact did the user explicitly provide about themselves?",
    "Quelles préférences ai-je moi-même indiquées et enregistrées dans mon profil ?",
    "¿Qué dato personal expresé y quedó guardado en mi perfil de usuario?",
    "Welche persönliche Angabe habe ich über mich in meinem Profil festhalten lassen?",
    *_PROFILE_COMMUNICATION_PREFERENCE_EXAMPLES,
)
_PROFILE_SUBJECT_ASSISTANT_EXAMPLES = (
    "What do you like about your own personality and why?",
    "What are your own preferences, values, and personality traits?",
    "Tell me about your own personality and what you like about yourself.",
    "What does Lumina like about her personality?",
    "Qu’aimes-tu dans ta personnalité et pourquoi ?",
    "Was magst du an deiner eigenen Persönlichkeit und warum?",
)
_PROFILE_BROAD_QUERY_EXAMPLES = (
    "List all explicit facts recorded in my user profile.",
    "Summarize the preferences, interests, and characteristics stored in my profile.",
    "What information about me is present across my saved profile?",
    "Quelles préférences et quels centres d’intérêt sont enregistrés dans mon profil ?",
    "Enumera los hechos explícitos que constan en mi perfil de usuario.",
    "Welche Vorlieben und Interessen sind in meinem Benutzerprofil gespeichert?",
)
_PROFILE_SPECIFIC_QUERY_EXAMPLES = (
    "Which specific personal fact did I name and save in my profile?",
    "Which exact preference did I state about myself?",
    "Did I explicitly record a particular favorite in my profile?",
    "What single saved fact answers this personal question?",
    "Quelle préférence précise ai-je formulée et qui est enregistrée dans mon profil ?",
    "¿Qué dato concreto sobre mí quedó guardado en mi perfil?",
    "Welche einzelne persönliche Angabe steht ausdrücklich in meinem Profil?",
    *_PROFILE_COMMUNICATION_PREFERENCE_EXAMPLES,
)
_HISTORY_RECALL_EXAMPLES = (
    "Recall a concern or fact that the user stated in an earlier conversation or chat.",
    "What did the user previously say in our past conversations? Retrieve that historical statement.",
    "Find an earlier user-authored message and report what it said, using conversation memory.",
    "Qu'est-ce que l'utilisateur a dit dans nos conversations précédentes ? Retrouve cette déclaration historique.",
    "Rappelle-moi un fait ou une préoccupation exprimée auparavant dans nos échanges.",
    "What concern had I raised in an earlier conversation about memory recall and how the user profile learns from exchanges?",
    "What did I previously say about memory recall and building my profile?",
    "Recall my earlier statement about memory recall and how the user profile is built.",
    "Quelle préoccupation avais-je exprimée lors de conversations antérieures concernant la mémoire et la construction du profil utilisateur ?",
    "Rappelle-moi ce que j'avais dit précédemment sur le rappel de mémoire et la façon dont mon profil utilisateur est construit.",
    "¿Qué preocupación expresé en conversaciones anteriores sobre la recuperación de memoria?",
    "¿Qué dije anteriormente sobre cómo se recuerda nuestra conversación?",
    "Welche Sorge habe ich in früheren Gesprächen über den Speicherabruf geäußert?",
    "Was habe ich zuvor über das Erinnern an unsere Gespräche gesagt?",
    "Rufe meine Aussage aus einem früheren Gespräch über das Gedächtnis ab.",
    "Was habe ich in unseren früheren Unterhaltungen zur Erinnerung gesagt? Suche meine damalige Aussage.",
    "What did I ask you to avoid assuming?",
    "What instruction did I give you about assumptions to avoid?",
    "Remind me what I asked you not to assume.",
    "Qu'est-ce que je t'ai demandé de ne pas supposer ?",
    "¿Qué te pedí que no asumieras?",
    "Recuérdame qué te pedí que no asumieras.",
    "¿Qué supuesto te pedí que evitaras?",
    "Qual premissa pedi que você não assumisse?",
    "Welche Annahme sollte ich dich vermeiden lassen?",
    "What did I ask you to remember about the three color words?",
    "What exact name did I give you for the fictional project in an earlier message?",
    "Which name did I previously give to the imaginary lighthouse project?",
    "Retrieve the name the user supplied earlier for a fictional observatory.",
    "Quel nom exact t’ai-je donné auparavant pour le projet fictif ?",
    "Quel nom avais-je indiqué dans un message précédent pour cet observatoire imaginaire ?",
    "Wie lautete der Name des erfundenen Projekts, den ich dir früher genannt habe?",
    "¿Qué nombre le di antes al proyecto ficticio?",
    "Quels sont les trois mots de couleur que je t'ai demandé de retenir dans nos échanges ?",
    "Retrouve dans nos échanges les mots que je t'avais demandé de mémoriser.",
    "Quel est le numéro exact que j'avais donné pour cet objet dans une conversation précédente ?",
    "Remind me what I said earlier about the choice I made in this exercise.",
    "What was the detail I just mentioned? Tell me what I said, not what you think.",
    "What exact value did I state for the field in my previous message?",
    "Recall the value or detail I mentioned earlier in our conversation.",
    "Tell me whether I gave a value earlier, and what it was.",
    "From my previous user message, retrieve the detail I mentioned.",
    "Rappelle-moi la valeur ou le détail que j’ai mentionné plus tôt dans notre échange.",
    "Qu’ai-je indiqué dans le message juste avant celui-ci ?",
    "Quelle valeur exacte ai-je donnée dans mon message précédent ?",
    "¿Qué valor o detalle mencioné antes en nuestra conversación?",
    "Was habe ich in meiner vorherigen Nachricht über dieses Feld gesagt?",
    # Natural autobiographical facts are often retrieved as an object/location
    # question, without saying "memory", "previous conversation" or "remember".
    # Keep these as semantic examples so a stored user statement can be found
    # after it has left the bounded provider transcript.
    "Where did I put the item I told you about earlier?",
    "Where had I left the object I mentioned before?",
    "Which shelf did I say I put my blue mug on?",
    "Où avais-je posé l’objet dont je t’ai parlé ?",
    "Où ai-je rangé le carnet vert dont je t’avais parlé ?",
    "Sur quelle étagère avais-je dit avoir laissé la tasse bleue ?",
    "¿Dónde dejé el objeto que te comenté antes?",
    "Wo hatte ich den Gegenstand abgelegt, von dem ich zuvor gesprochen habe?",
)

# Contrast user-authored assertions with requests to retrieve an earlier fact.
# This bank is deliberately separate from the retrieval centroid: a declarative
# statement about an object's location must be admitted for learning rather
# than intercepted as a lookup merely because its subject resembles a memory
# query. The same examples also cover preferences and ordinary personal facts.
_MEMORY_USER_STATEMENT_EXAMPLES = (
    "I put my green notebook in the lower drawer of the hall table.",
    "I recently moved the blue mug onto the shelf above the desk.",
    "I placed my keys on the small table near the door.",
    "My appointment is Thursday at three in the afternoon.",
    "I prefer brief answers in French.",
    "J’ai rangé mon carnet vert dans le tiroir inférieur de la console de l’entrée.",
    "J’ai déplacé le mug bleu sur l’étagère au-dessus du bureau.",
    "J’ai posé mes clés sur la petite table près de la porte.",
    "Mon rendez-vous est jeudi à quinze heures.",
    "Je préfère des réponses courtes en français.",
    "Puse mi cuaderno verde en el cajón inferior de la mesa de la entrada.",
    "Coloqué mis llaves en la mesita junto a la puerta.",
    "Mein Termin ist am Donnerstag um drei Uhr nachmittags.",
    "Ich bevorzuge kurze Antworten auf Französisch.",
)
_MEMORY_USER_STATEMENT_MIN_SIMILARITY = 0.70
_MEMORY_USER_STATEMENT_MIN_RETRIEVAL_LEAD = 0.03

_LAST_USER_QUESTION_EXAMPLES = (
    "What was the last question I asked you? Quote it exactly from our conversation.",
    "Which question did I ask most recently in this chat?",
    "Repeat my most recent question verbatim, not your previous answer.",
    "What did I just ask you?",
    "What was the question I asked you immediately before this one?",
    "What was the last thing I asked you, right before this message?",
    "Which question did I ask immediately before this message?",
    "Quelle était la dernière question que je t'ai posée ? Cite-la exactement.",
    "Quelle était ma question juste avant celle-ci ?",
    "Quelle question venais-je de te poser avant ce message ?",
    "Quelle est la question que je viens de te poser ?",
    "Quelle question t’ai-je posée juste avant celle-ci ?",
    "¿Cuál fue la última pregunta que te hice? Cítala literalmente.",
    "¿Cuál fue la pregunta que te hice justo antes de esta?",
    "Was war die letzte Frage, die ich dir gestellt habe? Zitiere sie wörtlich.",
    "Was habe ich dich gerade eben gefragt?",
    "Was war meine Frage unmittelbar vor dieser Nachricht?",
    "Welche Frage habe ich dir gerade eben gestellt?",
    "Was war meine letzte Frage an dich?",
    "Qual foi a última pergunta que fiz? Repita exatamente as minhas palavras.",
    "Qual foi a última pergunta que fiz a você?",
    "Qual foi a pergunta que lhe fiz imediatamente antes desta?",
)
_OTHER_HISTORY_RECALL_EXAMPLES = (
    "What was my last message? Repeat the whole user message, whether it was a question or not.",
    "What did we discuss previously about the memory index? Summarize that topic.",
    "Rappelle-moi le sujet dont nous parlions avant, pas une question précise.",
    "¿Qué tema tratamos anteriormente? Resume la conversación.",
    "Was habe ich zuletzt gesagt? Wiederhole meine letzte Nachricht, auch wenn sie keine Frage war.",
    "What instruction did I give you about assumptions to avoid?",
    "What did I ask you not to assume?",
    "Which idea or distinction did I ask you to preserve?",
    "Qu'est-ce que je t'ai demandé de ne pas supposer ?",
    "¿Qué te pedí que no asumieras?",
    "Qual premissa pedi que você não assumisse?",
    "Welche Annahme sollte ich dich vermeiden lassen?",
)
_CURRENT_OBSERVATION_QUERY_EXAMPLES = (
    "What are the latest live sensor readings from the robot right now?",
    "What is the robot's current IMU state and measurements?",
    "Show the latest measurements currently reported by the Body sensors.",
    "Peux-tu me donner les données actuelles du Body ?",
    "Et plus précisément, quelles sont les données actuelles de l’IMU ?",
    "Quelles sont les dernières mesures réellement rapportées par l’IMU du Body ?",
    "Wie lauten die aktuellen Messwerte der Körpersensoren?",
    "¿Cuáles son las lecturas actuales de los sensores del robot?",
)
_HISTORY_VS_CURRENT_OBSERVATION_MIN_MARGIN = 0.015
_GENERAL_MEMORY_PROFILE_EXAMPLES = (
    "Explain conceptually how a user profile can be built from conversation exchanges.",
    "Describe the general process by which a system learns a user profile from dialogue.",
    "Comment un profil utilisateur peut-il se construire à partir des échanges, en général ?",
    "I have a concern about whether memory recall works and how my user profile is built from exchanges.",
    "I am concerned about whether memory retrieval and profile learning reflect what I say in conversation.",
    "Je m'inquiète du fonctionnement du rappel de mémoire et de la façon dont mon profil se construit à partir de nos échanges.",
    "Me preocupa si el sistema recuerda bien lo que digo y cómo construye mi perfil a partir de nuestras conversaciones.",
    "Ich mache mir Sorgen, ob das System meine Aussagen richtig erinnert und mein Profil aus unseren Gesprächen aufbaut.",
    "Erkläre allgemein, wie das Gesprächsgedächtnis funktioniert.",
)
_USER_SOURCE_STATEMENT_EXAMPLES = (
    "I doubt that the last memory retrieval found the right source; several explanations remain possible.",
    "I am concerned that my profile may not represent what I actually said in our conversations.",
    "My concern is that the conversation memory sometimes recalls a neighboring exchange instead of my statement.",
    "Je doute que le rappel ait retrouvé la bonne source ; plusieurs explications restent possibles.",
    "Je m’inquiète de la manière dont mon profil est construit à partir de nos échanges.",
    "Ma préoccupation est que le souvenir de nos échanges ne restitue pas toujours mes propos correctement.",
    "No estoy seguro de que el recuerdo haya encontrado la fuente correcta; hay varias explicaciones posibles.",
    "Me preocupa que el perfil no refleje correctamente lo que digo en nuestras conversaciones.",
    "Ich bezweifle, dass der Abruf die richtige Quelle gefunden hat; mehrere Erklärungen sind möglich.",
    "Ich mache mir Sorgen, dass mein Profil meine Aussagen aus den Gesprächen nicht korrekt wiedergibt.",
    # Source-role positives used to be almost entirely concerns. That made a
    # neutral user-authored fact about a recall exercise resemble the request
    # examples and caused the provenance filter to discard the actual source.
    # These are semantic statements across languages, not lexical routing rules.
    "For this recall test, the made-up audit marker I chose is [a value].",
    "The marker I selected for this memory exercise is [a value].",
    "My answer for this exercise is the identifier [a value].",
    "Je précise que le marqueur fictif choisi pour cet exercice est [une valeur].",
    "El marcador sintético que elegí para este ejercicio es [un valor].",
    "Der von mir für diese Übung gewählte Prüfmarker ist [ein Wert].",
)
_HISTORICAL_RECALL_REQUEST_EXAMPLES = (
    "What concern did I raise in an earlier conversation about memory retrieval?",
    "Find my earlier user-authored statement and tell me what it said.",
    "From our previous conversations, what did I say about my profile?",
    "Quelle préoccupation ai-je exprimée dans un échange précédent au sujet du rappel mémoire ?",
    "Retrouve mon ancienne déclaration et dis-moi ce qu’elle disait.",
    "Qu’ai-je dit auparavant sur la construction de mon profil ?",
    "¿Qué preocupación expresé anteriormente sobre la recuperación de memoria?",
    "Encuentra mi mensaje anterior y dime qué decía.",
    "Welche Sorge habe ich früher über den Speicherabruf geäußert?",
    "Finde meine frühere Aussage und gib wieder, was ich gesagt habe.",
    "In our earlier conversations, what concern did I raise about memory recall and how my user profile is built from exchanges? Answer only from my own prior statements.",
    "From our previous conversations, what concern did I raise about your memory recall and how my user profile is built?",
    "What concern did I raise in an earlier conversation about memory retrieval, and what did I say about the profile?",
    "Rappelle uniquement ce que je t’ai demandé concernant la manière de conduire l’audit du harnais cognitif.",
    "Dans nos échanges précédents, qu’ai-je demandé concernant les filtres lexicaux et la prise en charge de plusieurs langues ?",
    "Quelles explications ai-je laissées ouvertes dans mon message utilisateur où je doutais que le rappel mémoire de la dernière étape ait retrouvé la bonne source ?",
    "What did I previously ask you about the accuracy of memory recall? Give only the earlier user message.",
)
_USER_UNCERTAINTY_EXAMPLES = (
    "I am uncertain whether the previous memory retrieval found the right source; several explanations remain possible.",
    "I do not know which of these explanations is correct, and the evidence does not resolve it.",
    "My current evidence cannot distinguish these competing hypotheses.",
    "Je doute que le rappel ait retrouvé la bonne source ; plusieurs explications restent possibles.",
    "Je ne sais pas encore laquelle de ces explications est correcte, les éléments ne permettent pas de trancher.",
    "No estoy seguro de cuál explicación es correcta; varias posibilidades siguen abiertas.",
    "Ich bin unsicher, welche Erklärung zutrifft; mehrere Möglichkeiten bleiben offen.",
)
_NO_EXPLICIT_UNCERTAINTY_EXAMPLES = (
    "What did I ask in the previous conversation about memory retrieval?",
    "Explain how the memory index retrieves earlier conversation messages.",
    "Summarize the evidence available about the memory retrieval process.",
    "Quels éléments ai-je mentionnés dans notre conversation précédente ?",
    "Explique comment fonctionne l'index de mémoire.",
    "¿Qué dije en la conversación anterior sobre la memoria?",
    "Erkläre, wie der Gesprächsspeicher frühere Nachrichten abruft.",
)
_CONTINUING_COMMITMENT_EXAMPLES = (
    "I am committed to continuing this project across future conversations; keep this as an ongoing objective.",
    "Please keep pursuing this goal with me beyond this exchange; this is an ongoing commitment.",
    "Je veux poursuivre ce projet avec toi dans les prochains échanges; c'est un engagement durable.",
    "Je m'engage à continuer ce travail et à revenir sur cet objectif dans nos prochaines conversations.",
    "Quiero continuar este proyecto en futuras conversaciones; es un compromiso que deseo mantener.",
    "Ich möchte dieses Vorhaben in künftigen Gesprächen weiterverfolgen; das ist ein dauerhaftes Ziel.",
)
_NO_CONTINUING_COMMITMENT_EXAMPLES = (
    "What goals are currently active?",
    "Explain how the system stores a user's goals.",
    "What uncertainties are you tracking in the Global Workspace?",
    "For this one-time question, what is the answer?",
    "Quels objectifs sont actuellement actifs ?",
    "Quelles incertitudes suis-tu dans le Global Workspace ?",
    "Explique comment le système enregistre les objectifs d'un utilisateur.",
    "¿Qué objetivos están activos ahora?",
    "Welche Ziele sind gerade aktiv?",
)

# These are semantic routing thresholds for Nomic v1.5 cosine centroids, not
# probabilities. Keep the positive floor to reject general-topic questions;
# use a small positive margin because the LLM's exact-quote evidence is checked
# independently downstream and a wide margin caused clear commitments to be
# dropped as durable intent.
_COMMITMENT_MIN_SIMILARITY = 0.66
_COMMITMENT_MIN_MARGIN = 0.02
# Historical recall must beat both profile lookup and general conversation
# intent. Natural retrieval examples improved live French history scores, but
# one source-absent query still missed the general-intent margin by 0.0047.
# A separately classified retrieval speech act may resolve that boundary only
# when the history centroid has an independent positive lead of at least 0.02
# over both profile and general intent. A general profile-concept control
# remains outside recall (general 0.7409 > history 0.6936). Scores are
# uncalibrated similarities, not probabilities.
_HISTORY_RECALL_MIN_PROFILE_MARGIN = 0.04
_HISTORY_RECALL_MIN_GENERAL_MARGIN = 0.05
_HISTORY_RECALL_MIN_RETRIEVAL_MARGIN = 0.02
# Used only for an uncertain retrieval-act candidate that independently clears
# the history/general/current-observation margins. This narrowly admits the
# live .0377 profile/history lead without weakening the .04 standalone route.
_CORROBORATED_RETRIEVAL_MIN_PROFILE_MARGIN = 0.037
_COMMUNICATIVE_POSTURE_EXAMPLES = {
    "exploring": (
        "I am thinking aloud and exploring several possibilities without asking for a final answer yet.",
        "Je réfléchis à voix haute et j'explore plusieurs pistes sans chercher encore une réponse définitive.",
        "Estoy pensando en voz alta y explorando varias posibilidades, todavía sin pedir una respuesta final.",
        "Ich denke laut nach und erkunde mehrere Möglichkeiten, ohne schon eine endgültige Antwort zu erwarten.",
    ),
    "seeking_answer": (
        "Please give me a clear answer to this specific question.",
        "Tell me the current information available for this topic",
        "Tell me what the sensors are measuring right now",
        "Tell me the current sensor readings",
        "Show me the current values reported by the sensors",
        "I want to know what the sensors are measuring now",
        "I would like to know the current sensor readings",
        "What information and measurements are available about this",
        "Now a more profound question, do you believe in God.",
        "Now a more profound question, what do you believe caused this change.",
        "Now a more profound question, what do you believe is true.",
        "Now the key question, what do you think this result means.",
        "Tell me whether the available evidence supports this conclusion.",
        "I want to know what you think caused this change.",
        "Explain what the available evidence implies.",
        "Je cherche une réponse claire à cette question précise.",
        "Quelles informations et données sont actuellement disponibles",
        "Peux tu me donner les données actuelles du Body",
        "Indique-moi les mesures actuellement remontées par les capteurs",
        "Je demande les valeurs actuelles des capteurs",
        "Je voudrais connaître les dernières mesures des capteurs",
        "J'aimerais savoir quelles mesures les capteurs rapportent actuellement",
        "Maintenant une question plus profonde, que crois-tu qui a causé ce changement.",
        "Maintenant une question plus profonde, qu'est-ce qui te semble vrai.",
        "La question essentielle est de savoir ce que signifie ce résultat.",
        "Dis-moi si les éléments disponibles soutiennent cette conclusion.",
        "Je veux savoir ce qui, selon toi, a causé ce changement.",
        "Explique ce que les éléments disponibles impliquent.",
        "Necesito una respuesta clara a esta pregunta concreta.",
        "Qué información está disponible actualmente para este tema",
        "Dime qué datos actuales están disponibles sobre el cuerpo",
        "Indícame las mediciones actuales de los sensores",
        "Quiero saber qué medidas registran los sensores ahora",
        "Ahora una pregunta más profunda, dime qué crees que causó este cambio.",
        "Quiero saber qué crees que causó este cambio.",
        "Explica qué implican las pruebas disponibles.",
        "Ich möchte eine klare Antwort auf diese konkrete Frage.",
        "Welche Informationen und Daten sind derzeit verfügbar",
        "Nenne mir die aktuell verfügbaren Messwerte der Sensoren",
        "Welche Werte melden die Sensoren gerade",
        "Ich möchte wissen, welche Werte die Sensoren melden",
        "Nun eine tiefere Frage, was glaubst du, hat diese Veränderung verursacht.",
        "Nun eine tiefere Frage, was hältst du für wahr.",
        "Die entscheidende Frage ist, was dieses Ergebnis deiner Meinung nach bedeutet.",
        "Sag mir, ob die verfügbaren Belege diese Schlussfolgerung stützen.",
        "Ich möchte wissen, was deiner Meinung nach diese Veränderung verursacht hat.",
        "Erkläre, was die verfügbaren Belege bedeuten.",
    ),
    "validating": (
        "Does my reasoning make sense? Please assess the idea I have proposed.",
        "Est-ce que mon raisonnement tient la route ? Évalue l'idée que je propose.",
        "¿Tiene sentido mi razonamiento? Evalúa la idea que propongo.",
        "Ist meine Überlegung nachvollziehbar? Bitte bewerte meinen Vorschlag.",
    ),
    "challenging": (
        "I disagree with that conclusion. Recheck the evidence and explain your reasoning.",
        "Je ne suis pas d'accord avec cette conclusion. Réexamine les éléments et explique ton raisonnement.",
        "No estoy de acuerdo con esa conclusión. Revisa las pruebas y explica tu razonamiento.",
        "Ich widerspreche dieser Schlussfolgerung. Prüfe die Belege erneut und erkläre deine Begründung.",
    ),
    "support_seeking": (
        "I am sharing something difficult and would like you to listen before offering advice.",
        "Je partage quelque chose de difficile et j'aimerais que tu m'écoutes avant de me conseiller.",
        "Estoy contando algo difícil y quisiera que me escucharas antes de darme consejos.",
        "Ich erzähle von etwas Belastendem und möchte, dass du erst zuhörst, bevor du Ratschläge gibst.",
    ),
    "playful": (
        "I am joking around and want to keep this exchange light.",
        "Je plaisante et je souhaite garder cet échange léger.",
        "Estoy bromeando y quiero que la conversación siga siendo ligera.",
        "Ich mache einen Scherz und möchte das Gespräch locker halten.",
    ),
    "brief": (
        "Keep your response short; I only need a brief acknowledgment.",
        "Réponds brièvement ; j'ai seulement besoin d'un court accusé de réception.",
        "Responde brevemente; solo necesito una confirmación corta.",
        "Antworte kurz; ich brauche nur eine knappe Bestätigung.",
    ),
    "asserting": (
        "I am stating a conclusion, not asking you a question.",
        "This is my current view; I am not requesting an answer.",
        "J'énonce une conclusion, je ne pose pas de question.",
        "C'est mon point de vue actuel ; je ne demande pas de réponse.",
        "La curiosité aide à comprendre le monde.",
        "Die Aussage beschreibt einen Sachverhalt und stellt keine Frage.",
        "Esta es mi opinión actual; no estoy pidiendo una respuesta.",
        "La curiosidad ayuda a comprender el mundo.",
    ),
}
_COMMUNICATIVE_POSTURE_MIN_SIMILARITY = 0.62
_COMMUNICATIVE_POSTURE_MIN_MARGIN = 0.025
_SEMANTIC_TURN_KIND_EXAMPLES = {
    "topic": (
        "Explain why causal evidence matters in a cognitive audit.",
        "Explain what a dictionary filter is in text processing.",
        "How are word lists used to classify intent?",
        "Should dictionaries be used for language-independent intent routing?",
        "Quelles sont les causes de cette variation et que signifie le résultat ?",
        "Qu’est-ce qu’un filtre de dictionnaire dans le traitement du texte ?",
        "Comment les listes de mots servent-elles à classifier une intention ?",
        "Erkläre, warum kausale Belege für eine Analyse wichtig sind.",
        "¿Por qué es importante esta evidencia para entender el resultado?",
        "¿Qué es un filtro de diccionario en el procesamiento de texto?",
        "What does the cognitive harness mean?",
        "Define the main function of the semantic extractor.",
        "What is the relationship between memory and goals?",
        "Que signifie le harnais cognitif ?",
        "Was bedeutet der kognitive Lernrahmen?",
    ),
    # Closed-world calculations are a distinct act from conversational
    # retrieval. Without this centroid, simple arithmetic can sit just below
    # the retrieval threshold and trigger a second LLM call to decide whether
    # web search is useful. These multilingual examples form a semantic
    # prototype, not a token or phrase gate.
    "computation": (
        "Calculate 17 times 19.",
        "What is the result of multiplying 17 by 19?",
        "Compute 37 plus 25.",
        "Work out this arithmetic expression from the values I gave.",
        "Solve 125 x 72.",
        "Combien font 17 multiplié par 19 ?",
        "Calcule 37 plus 25.",
        "Quel est le résultat de 17 multiplié par 19 ?",
        "Effectue ce calcul : 125 fois 72.",
        "¿Cuánto es 17 multiplicado por 19?",
        "Calcula 125 multiplicado por 72.",
        "¿Cuánto es 37 más 25?",
        "Was ist 17 mal 19?",
        "Berechne 125 multipliziert mit 72.",
        "Wie viel ist siebzehn mal neunzehn?",
        "Was ergibt 17 mal 19?",
    ),
    # A distinct semantic act for turns whose answer must be supported by
    # external evidence. This route is language-independent and intentionally
    # separate from broad topic classification.
    "external_research_required": (
        "Find today's news in France using web research and cite only sources actually retrieved.",
        "Quelles sont les nouvelles en France aujourd’hui ? Utilise une recherche web et cite seulement les sources réellement consultées.",
        "Find the latest research on Angelman syndrome and cite the papers you actually consulted.",
        "Welche aktuellen Nachrichten gibt es in Frankreich? Nutze externe Quellen und nenne nur tatsächlich abgerufene Quellen.",
        "¿Cuáles son las noticias de hoy en Francia? Busca fuentes externas y cita solo las fuentes consultadas.",
        "Quais são as notícias de hoje na França? Pesquise fontes externas e cite somente as fontes realmente consultadas.",
    ),
    "follow_up": (
        "Why?",
        "Why is that?",
        "How so?",
        "What do you mean by that?",
        "Can you explain the answer you just gave?",
        "Could you clarify the point you just made?",
        "And then what happened?",
        "Tell me more about the idea you just explained.",
        "How does that connect to what you said before?",
        # Rationale questions about the immediately preceding assistant choice
        # are follow-ups. Without these examples, Nomic can rank "choose" as
        # a new delegated-choice request and let a current-focus report take
        # over even though the user is asking why Lumina selected the prior
        # option. These are multilingual semantic prototypes, not phrase gates.
        "Why did you choose that subject rather than the other one?",
        "What made you choose this topic?",
        "What was the reason behind your choice?",
        "Pour quelle raison as-tu choisi ce sujet plutôt que l’autre ?",
        "Qu’est-ce qui a motivé ton choix de ce sujet ?",
        "Warum hast du dieses Thema ausgewählt?",
        "¿Por qué elegiste ese tema?",
        "O que motivou sua escolha desse tema?",
        "Pourquoi ?",
        "Pourquoi cela ?",
        "Qu'est-ce que tu veux dire par là ?",
        "Peux-tu préciser le point que tu viens d'expliquer ?",
        "Et ensuite, que se passe-t-il ?",
        "Explique davantage cette idée que tu viens d'évoquer.",
        "Was meinst du damit?",
        "Kannst du den gerade erklärten Punkt genauer erläutern?",
        "Und was geschah danach?",
        "¿Por qué?",
        "¿Qué quieres decir con eso?",
        "¿Puedes aclarar el punto que acabas de explicar?",
        "¿Y qué ocurrió después?",
    ),
    # A content question about Lumina's immediately preceding answer is a
    # distinct dialogue act from asking for evidence behind an affect claim.
    # It lets the dialogue resolver use the adjacent answer as its source
    # without promoting a generic historical-affect renderer.
    "prior_answer_content_recall": (
        "What did you just reformulate?",
        "Which part of your answer did you just rephrase?",
        "What point did you just restate in your previous reply?",
        "What did you mean to reformulate in the answer you just gave?",
        "Qu’est-ce que tu viens de reformuler ?",
        "Quel passage de ta réponse viens-tu de reformuler ?",
        "Quel point as-tu reformulé dans ton dernier message ?",
        "Was hast du gerade in deiner letzten Antwort umformuliert?",
        "Welchen Teil deiner vorherigen Antwort hast du gerade neu formuliert?",
        "¿Qué acabas de reformular en tu respuesta anterior?",
        "¿Qué parte de tu respuesta acabas de expresar de otra manera?",
        "O que acabaste de reformular na tua resposta anterior?",
    ),
    # A request to change the prior answer is a different discourse act from
    # asking what that answer contained. Keep a multilingual semantic class so
    # the dialogue layer can give the generator a revision task instead of a
    # recall task. These are examples for the embedding centroid, not a phrase
    # matcher.
    "prior_answer_revision": (
        "Please reformulate your last sentence in simpler words.",
        "Rewrite your previous answer in one concise sentence without changing its meaning.",
        "Rephrase your last reply to make it clearer.",
        "Restate the previous answer in simpler language.",
        "Could you make your last reply easier to understand?",
        "Reformule ta dernière phrase avec des mots plus simples.",
        "Réécris ta réponse précédente en une phrase concise sans en changer le sens.",
        "Reformule ta dernière réponse pour la rendre plus claire.",
        "Redis ta réponse précédente avec des mots plus simples.",
        "Dis la même chose plus simplement, sans rien ajouter.",
        "Rends ta dernière réponse plus facile à comprendre.",
        "Formuliere deinen letzten Satz einfacher, ohne die Bedeutung zu verändern.",
        "Schreibe deine vorherige Antwort kurz und verständlicher um.",
        "Reformula tu última frase con palabras más sencillas.",
        "Reformula tu respuesta anterior para que quede más clara.",
        "Di lo mismo de forma más simple, sin añadir nada.",
        "Reescreve a tua última frase com palavras mais simples.",
        "Diz o mesmo de forma mais simples, sem acrescentar nada.",
    ),
    "selection": (
        "Choose one of the options you just offered.",
        "Pick the option you think is best.",
        "I choose the second option you listed.",
        "Which one would you choose? Go ahead and pick it.",
        "Choisis une des options que tu viens de proposer.",
        "Prends celle qui te semble la meilleure.",
        "Je choisis la deuxième option que tu as donnée.",
        "Laquelle choisirais-tu ? Choisis-en une.",
        "Wähle eine der Optionen, die du gerade genannt hast.",
        "Nimm die Option, die du für die beste hältst.",
        "Elige una de las opciones que acabas de proponer.",
        "Escoge la opción que consideres mejor.",
    ),
    "delegated_choice": (
        "Choose a concrete subject for us to discuss; I have no topic in mind.",
        "Pick a topic that you think would make an interesting conversation and start discussing it.",
        "I cannot think of a subject. Decide what we should talk about together.",
        "Choose one subject for our conversation without asking me to choose again.",
        "Choisis un sujet concret dont nous pouvons parler ensemble, je n’ai pas d’idée précise.",
        "Décide du thème de notre conversation et commence à en parler.",
        "Je n’ai pas de sujet en tête ; choisis-en un pour notre échange.",
        "Wähle ein konkretes Gesprächsthema für uns aus und beginne damit.",
        "Ich habe kein Thema im Kopf; entscheide, worüber wir sprechen können.",
        "Elige un tema concreto para conversar y empieza a desarrollarlo.",
        "No tengo ningún tema en mente; decide de qué podemos hablar.",
    ),
    "independent_topic": (
        "Let's start a new, independent topic; do not continue the earlier discussion.",
        "This is a separate question unrelated to what we were discussing before.",
        "Change the subject and answer this as a fresh request.",
        "Nouvelle question sans rapport avec le sujet précédent; réponds à celle-ci seule.",
        "Changeons de sujet : cette demande est indépendante de notre échange précédent.",
        "Passons à un autre sujet, sans reprendre la conversation d'avant.",
        "Das ist eine neue, unabhängige Frage und kein Anschluss an unser vorheriges Thema.",
        "Wechseln wir das Thema; beantworte diese Anfrage unabhängig vom vorherigen Gespräch.",
        "Esta es una pregunta nueva e independiente, no una continuación de lo anterior.",
        "Cambiemos de tema; responde a esta petición como una conversación nueva.",
    ),
    "instruction": (
        "Please repeat exactly these three tokens.",
        "For this test, acknowledge that you understand the issue in one sentence without describing your internal state.",
        "Please confirm you understand what I just said; do not recall a previous question.",
        "Respond briefly to my current request and do not quote earlier messages.",
        "Pour ce test, confirme en une phrase que tu as compris le problème, sans parler de ton état interne.",
        "Confirme que tu as compris mon message actuel, sans rappeler une question précédente.",
        "Réponds brièvement à ma demande actuelle, sans citer les messages précédents.",
        "Bestätige kurz, dass du das aktuelle Problem verstanden hast, ohne eine frühere Frage zu zitieren.",
        "Confirma brevemente que entendiste el problema actual, sin citar mensajes anteriores.",
        "Redémarre Lumina avec le script contrôlé.",
        "Schließe jetzt das Programm und speichere die Datei.",
        "Move the robot toward the TV now.",
        "Could you move the hexapod to the television?",
        "Déplace le robot vers la télévision.",
    ),
    "social": (
        "Hello, how are you doing today?",
        "Bonjour Lumina, comment vas-tu aujourd’hui ?",
        "Guten Morgen, wie geht es dir heute?",
        "Good evening, nice to see you.",
    ),
    "retrieval": (
        "What did I ask you in our previous conversation?",
        "What was my last question?",
        "What question did I ask last?",
        "Quote the question I asked immediately before this message.",
        "What was the immediately preceding question in our conversation?",
        "Repeat my previous question verbatim.",
        "Cite la question que j’ai posée juste avant ce message.",
        "Quelle question ai-je posée immédiatement avant celle-ci ?",
        "Répète mot pour mot ma question précédente.",
        "What did I tell you earlier about using dictionaries in Lumina?",
        "What was my instruction in previous conversations regarding dictionary filters?",
        "Recall my previous objection to using fixed word lists.",
        "What did I previously ask you to change about the way you answer questions like this?",
        "Which requirement did I give you in earlier messages for this project?",
        "Que t’ai-je demandé tout à l’heure ?",
        "Quelle était ma dernière question ?",
        "Quelle consigne t’ai-je déjà donnée sur l’utilisation de dictionnaires ?",
        "Qu’est-ce que je t’ai demandé à plusieurs reprises au sujet des listes de mots ?",
        "Rappelle ce que je t’avais demandé auparavant concernant ta manière de répondre.",
        "Was habe ich dich zuvor gefragt?",
        "Was habe ich dir früher über Wörterbuchfilter gesagt?",
        "What did you say about causal evidence earlier?",
        "¿Qué te pedí antes sobre usar filtros de diccionario?",
        "¿Qué instrucción te di anteriormente sobre cómo responder?",
        "What did I ask you to remember about the three color words?",
        "Quels sont les trois mots de couleur que je t'ai demandé de retenir ?",
        "Quel est le numéro exact que j'avais donné pour cet objet dans une conversation précédente ?",
        "Retrouve dans nos échanges l'information précise que je t'avais demandé de mémoriser.",
        "Remind me what I said earlier about the choice I made in this exercise.",
        "What exact value did I state for the field in my previous message?",
        "What exact name did I give you for the fictional project earlier?",
        "Which name did I previously give to the imaginary observatory?",
        "Retrieve the precise name I supplied in an earlier message.",
        # A question can retrieve a fact from dialogue without explicitly
        # saying "earlier" or "remember". Keep these as semantic centroid
        # examples so a request for a previously supplied name is separated
        # from a request to invent or recommend a new name.
        "What name did I give my plant?",
        "Quel nom ai-je donné à ma plante ?",
        "Quel nom exact t’ai-je donné auparavant pour le projet fictif ?",
        "Quel nom avais-je indiqué dans un message précédent pour cet observatoire imaginaire ?",
        "Wie lautete der genaue Name, den ich dir zuvor für das erfundene Projekt genannt habe?",
        "¿Qué nombre exacto te di antes para el proyecto ficticio?",
        "Tell me whether I gave a value earlier, and what it was.",
        "From my previous user message, retrieve the detail I mentioned.",
        "Rappelle-moi ce que je viens de dire au sujet du choix que j’ai fait.",
        "Qu’ai-je indiqué auparavant au sujet de la valeur laissée vide ?",
        "Quelle valeur exacte ai-je donnée dans mon message précédent ?",
        "¿Qué valor indiqué en mi mensaje anterior?",
        "Was habe ich in meiner vorherigen Nachricht über dieses Feld gesagt?",
    ),
    "autobiographical_retrieval": (
        "Do you recall a specific event from last week? Retrieve a dated record of your own past internal activity.",
        "Which self-correction did you make in a previous interaction, and what event record supports it?",
        "Find a particular event from your own earlier processing and identify its recorded source.",
        "What happened in your internal process at a specific earlier time? Use an event record, not your current focus.",
        "Te souviens-tu d’un événement précis de la semaine dernière ? Retrouve une trace datée de ton activité passée.",
        "Quelle auto-correction as-tu réellement effectuée lors d’un échange antérieur, et quelle trace l’atteste ?",
        "Retrouve un événement précis de ton propre fonctionnement passé et indique sa source enregistrée.",
        "Kannst du ein bestimmtes Ereignis aus der letzten Woche anhand eines datierten Eintrags abrufen?",
        "Welche Selbstkorrektur hast du in einem früheren Austausch vorgenommen, und welcher Eintrag belegt sie?",
        "Recupera un acontecimiento concreto de tu actividad interna anterior y señala el registro que lo acredita.",
        "¿Recuerdas un hecho específico de la semana pasada? Busca el registro fechado de tu propia actividad.",
        "Você consegue recuperar um acontecimento específico da sua atividade anterior e indicar o registro que o comprova?",
    ),
    "feedback": (
        "That answer is wrong; check the evidence again.",
        "Je ne suis pas convaincu par ta réponse, vérifie-la.",
        "Diese Antwort ist falsch; überprüfe die Belege erneut.",
        "I disagree with that conclusion.",
    ),
    "decision": (
        "Which of these two options should I choose?",
        "Dois-je prendre la voiture ou marcher ?",
        "Welche der beiden Möglichkeiten soll ich wählen?",
        "Should I drive or walk to the car wash?",
    ),
    "self_report": (
        "How are you feeling right now?",
        "Quelles émotions sont actives en toi maintenant ?",
        "Wie fühlst du dich gerade?",
        "What are you thinking about?",
        "What is your current focus right now?",
        "Describe what is active in your mind at this moment, without recalling a past event.",
        "What are you attending to in the present conversation?",
        "Quel est ton focus actuel ? Décris ce qui est actif maintenant, sans rappeler un événement passé.",
        "Was ist gerade dein aktueller gedanklicher Fokus, ohne ein vergangenes Ereignis abzurufen?",
        "¿En qué estás concentrada ahora mismo, sin recuperar un acontecimiento pasado?",
        "What does this recurring pattern in your own internal state suggest about what you are experiencing?",
        "Que révèle ce motif récurrent de ton état interne sur ce que tu traverses ?",
        "Was sagt dieses wiederkehrende Muster deines inneren Zustands über dein aktuelles Erleben aus?",
        "¿Qué sugiere este patrón recurrente de tu estado interno sobre lo que estás experimentando?",
        "What do your own repeated affect measurements suggest about how you experience this pattern?",
        "Que suggèrent tes propres mesures affectives répétées sur ton vécu de ce motif ?",
        "Was sagen deine wiederholten affektiven Messungen darüber aus, wie du dieses Muster erlebst?",
        "¿Qué sugieren tus propias mediciones afectivas repetidas sobre cómo experimentas este patrón?",
        "Décris ce que ce motif récurrent dit de ton état intérieur, en distinguant les mesures de ton interprétation.",
        "How do you experience this recurring pattern in yourself?",
        "Comment vis-tu ce motif récurrent en toi ?",
    ),
}
_SEMANTIC_TURN_KIND_MIN_SIMILARITY = 0.62
_SEMANTIC_TURN_KIND_MIN_MARGIN = 0.03
# Topic-vs-follow-up is a common near-tie for complete, self-contained
# questions. Keep the semantic top class when it has a modest but positive
# lead; otherwise a generic act ambiguity can incorrectly authorize retrieval
# of a thematically similar old answer.
_SEMANTIC_TOPIC_KIND_MIN_MARGIN = 0.02
# Retrieval is corroborated by the independent history/general centroids below;
# a slightly narrower speech-act margin preserves the broad reminder query
# without weakening instruction, decision, social, or topic thresholds.
_SEMANTIC_RETRIEVAL_KIND_MIN_MARGIN = 0.02
_SEMANTIC_RETRIEVAL_CANDIDATE_MIN_SIMILARITY = 0.60
# A near-tied retrieval speech-act candidate may proceed only when the
# independent history centroid also leads general/profile/current-observation
# evidence by its own margins in _semantic_retrieval_supports_history_route.
# This narrower candidate margin admits measured object/location recalls
# (0.0106–0.0155) without letting retrieval alone capture a turn.
_SEMANTIC_RETRIEVAL_CANDIDATE_MIN_MARGIN = 0.01


def _semantic_turn_kind_route(scores: dict[str, float], embedding_space: str = "") -> dict[str, Any]:
    """Return a conservative, inspectable act route from semantic centroid scores."""
    ranked = sorted(
        ((str(kind), float(score)) for kind, score in scores.items()),
        key=lambda item: item[1], reverse=True,
    )
    if len(ranked) < 2:
        return {"status": "unavailable", "kind": "uncertain"}
    top_kind, top_score = ranked[0]
    retrieval_family = {"retrieval", "autobiographical_retrieval"}
    runner_up_kind = ranked[1][0]
    margin = top_score - ranked[1][1]
    if top_kind in retrieval_family:
        # Both centroids express a retrieval act. Their competition is a
        # subtype distinction, not evidence against retrieval. Compare the
        # stronger retrieval subtype with the strongest non-retrieval act.
        runner_up = next(
            ((kind, score) for kind, score in ranked if kind not in retrieval_family),
            None,
        )
        if runner_up is not None:
            runner_up_kind, runner_up_score = runner_up
            margin = top_score - runner_up_score
    min_margin = (
        _SEMANTIC_RETRIEVAL_KIND_MIN_MARGIN
        if top_kind in {
            "retrieval", "autobiographical_retrieval", "selection",
            "delegated_choice", "prior_answer_content_recall",
            "prior_answer_revision",
        }
        else _SEMANTIC_TOPIC_KIND_MIN_MARGIN
        if top_kind == "topic"
        else _SEMANTIC_TURN_KIND_MIN_MARGIN
    )
    classified = bool(
        top_kind in _SEMANTIC_TURN_KIND_EXAMPLES
        and top_score >= _SEMANTIC_TURN_KIND_MIN_SIMILARITY
        and margin >= min_margin
    )
    return {
        "status": "classified" if classified else "uncertain",
        "kind": top_kind if classified else "uncertain",
        "top_kind": top_kind,
        "runner_up_kind": runner_up_kind,
        "top_similarity": round(top_score, 4),
        "margin": round(margin, 4),
        "minimum_margin": round(min_margin, 4),
        "margin_basis": "retrieval_family" if top_kind in retrieval_family else "top_centroid",
        "scores": {kind: round(score, 4) for kind, score in ranked},
        "source": "cross_lingual_semantic_centroid",
        "embedding_space": str(embedding_space or "")[:160],
        "score_semantics": "uncalibrated Nomic v1.5 cosine similarity; not a probability",
    }


def _last_question_recall_act_agrees(
    candidate: bool, semantic_turn_kind: dict[str, Any],
) -> bool:
    """Require both a last-question target and retrieval as the leading speech act.

    The target centroid alone can match a message that discusses short questions
    while asking for acknowledgment. Keep the candidate observable, but do not
    let it take control unless the independent semantic act model also ranks the
    turn as retrieval.
    """
    return bool(
        candidate
        and isinstance(semantic_turn_kind, dict)
        and semantic_turn_kind.get("status") == "classified"
        and semantic_turn_kind.get("kind") == "retrieval"
    )


def _semantic_retrieval_supports_history_route(
    intent: str, turn_kind: dict[str, Any],
    history_score: float, general_score: float,
    current_observation_score: float = 0.0,
    profile_score: float | None = None,
    user_statement_score: float = 0.0,
) -> bool:
    """Resolve history intent only when retrieval beats competing meanings.

    A classified retrieval act can still be a conversational follow-up about
    the assistant's immediately preceding answer. An uncertain retrieval
    candidate may support the route only when retrieval leads with the
    classifier's required margin. A near tie is not enough to replace the
    current request with a memory-only response.
    """
    if not isinstance(turn_kind, dict) or intent not in {"uncertain", "history_recall"}:
        return False
    retrieval_scores = turn_kind.get("scores")
    if not isinstance(retrieval_scores, dict):
        retrieval_scores = {}
    retrieval_similarity = float(turn_kind.get(
        "top_similarity", retrieval_scores.get("retrieval", 0.0),
    ))
    # A declarative fact can be semantically close to a question that asks to
    # retrieve that same fact. When the separate user-statement evidence is a
    # clear winner, do not treat the statement as a lookup request.
    if (
        float(user_statement_score) >= _MEMORY_USER_STATEMENT_MIN_SIMILARITY
        and float(user_statement_score) - retrieval_similarity
        >= _MEMORY_USER_STATEMENT_MIN_RETRIEVAL_LEAD
    ):
        return False
    classified_retrieval = bool(
        turn_kind.get("status") == "classified"
        and turn_kind.get("kind") in {"retrieval", "autobiographical_retrieval"}
    )
    leading_retrieval_candidate = bool(
        turn_kind.get("status") == "uncertain"
        and turn_kind.get("top_kind") == "retrieval"
        and float(turn_kind.get("top_similarity", 0.0))
        >= _SEMANTIC_RETRIEVAL_CANDIDATE_MIN_SIMILARITY
        and float(turn_kind.get("margin", 0.0))
        >= _SEMANTIC_RETRIEVAL_CANDIDATE_MIN_MARGIN
    )
    # A narrowly leading retrieval act is intentionally admitted only when
    # independent history/general/current-observation evidence also agrees.
    # Its profile-vs-history margin can therefore be slightly smaller than
    # the threshold used for a standalone profile classification. Requiring
    # the full profile threshold here made an otherwise corroborated retrieval
    # miss by a few thousandths (observed live: .0377 vs .04) and fall through
    # to ordinary memory injection. Keep the stricter threshold for a merely
    # classified history intent without the retrieval-candidate evidence.
    profile_margin_floor = (
        _CORROBORATED_RETRIEVAL_MIN_PROFILE_MARGIN
        if leading_retrieval_candidate
        else _HISTORY_RECALL_MIN_PROFILE_MARGIN
    )
    return bool(
        (classified_retrieval or leading_retrieval_candidate)
        and float(history_score) >= 0.60
        and float(history_score) - float(general_score) >= _HISTORY_RECALL_MIN_RETRIEVAL_MARGIN
        and float(history_score) - float(current_observation_score)
        >= _HISTORY_VS_CURRENT_OBSERVATION_MIN_MARGIN
        and (
            profile_score is None
            or float(history_score) - float(profile_score) >= profile_margin_floor
        )
    )


_RESPONSE_FORMAT_REVISION_EXAMPLES = (
    "Restate the answer you just gave in a shorter form.",
    "Give me a concise version of your previous answer.",
    "That answer was long; give the same answer in one sentence.",
    "Rephrase your last response more concisely.",
    "Shorten that answer while preserving its meaning.",
    "Résume ta réponse précédente sans changer son sens.",
)
_RESPONSE_ACKNOWLEDGMENT_EXAMPLES = (
    "Please acknowledge receipt briefly.",
    "I only need a brief acknowledgment.",
    "Just say that you understand; do not answer the prior question.",
    "Confirm that you saw this, in a few words.",
    "Give me a short acknowledgment, not a substantive answer.",
)
_FUTURE_RESPONSE_STYLE_EXAMPLES = (
    "Keep future answers concise.",
    "I prefer short answers as a general style preference.",
    "Please be concise in future conversations.",
    "From now on, keep your responses brief.",
    "Je préfère que tu répondes de manière concise en général.",
)
_RESPONSE_FORMAT_REVISION_MIN_SIMILARITY = 0.75
_RESPONSE_FORMAT_REVISION_MIN_MARGIN = 0.04
_SEMANTIC_DIALOGUE_REVISION_MIN_SIMILARITY = 0.70
_SEMANTIC_DIALOGUE_REVISION_MIN_MARGIN = 0.02
_SEMANTIC_DIALOGUE_REVISION_CENTROID_MIN_SIMILARITY = 0.60
_INSTRUCTION_RESPONSE_REVISION_MIN_SIMILARITY = 0.60
_UNCERTAIN_FOLLOW_UP_REVISION_MIN_SIMILARITY = 0.65
_UNCERTAIN_FOLLOW_UP_REVISION_MIN_MARGIN = 0.025


def _is_semantic_response_revision_candidate(
    similarity: float, margin: float, semantic_turn_kind: Any,
) -> bool:
    """Resolve a rewrite request from converging semantic evidence.

    The response-revision centroid is conservative on its own. Permit its
    lower but still separated score only when the independent turn-act model
    classifies the message as an instruction. This keeps general commands,
    acknowledgements, and social turns out of the revision route.
    """
    try:
        score = float(similarity)
        gap = float(margin)
    except (TypeError, ValueError, OverflowError):
        return False
    if not math.isfinite(score) or not math.isfinite(gap):
        return False
    semantic_score = semantic_margin = 0.0
    semantic_kind_status = semantic_kind_name = ""
    if isinstance(semantic_turn_kind, dict):
        try:
            semantic_score = float(semantic_turn_kind.get("top_similarity", 0.0) or 0.0)
            semantic_margin = float(semantic_turn_kind.get("margin", 0.0) or 0.0)
        except (TypeError, ValueError, OverflowError):
            semantic_score = semantic_margin = 0.0
        semantic_kind_status = str(semantic_turn_kind.get("status") or "").casefold()
        semantic_kind_name = str(
            semantic_turn_kind.get("kind") or ""
        ).casefold()
    # The stronger act classifier must keep an explicit question about prior
    # content out of the rewrite route, even when the broad rewrite centroid
    # happens to be similar to words such as "rephrase" or "reformulate".
    if (
        semantic_kind_status == "classified"
        and semantic_kind_name == "prior_answer_content_recall"
    ):
        return False
    original_route = bool(
        score >= _RESPONSE_FORMAT_REVISION_MIN_SIMILARITY
        and gap >= _RESPONSE_FORMAT_REVISION_MIN_MARGIN
    )
    semantic_instruction_route = bool(
        isinstance(semantic_turn_kind, dict)
        and str(semantic_turn_kind.get("status") or "").casefold() == "classified"
        and str(semantic_turn_kind.get("kind") or "").casefold() == "instruction"
        and score >= _INSTRUCTION_RESPONSE_REVISION_MIN_SIMILARITY
        and gap >= _RESPONSE_FORMAT_REVISION_MIN_MARGIN
    )
    semantic_dialogue_revision_route = bool(
        semantic_kind_status == "classified"
        and semantic_kind_name == "prior_answer_revision"
        and math.isfinite(semantic_score)
        and math.isfinite(semantic_margin)
        and semantic_score >= _SEMANTIC_DIALOGUE_REVISION_MIN_SIMILARITY
        and semantic_margin >= _SEMANTIC_DIALOGUE_REVISION_MIN_MARGIN
        and score >= _SEMANTIC_DIALOGUE_REVISION_CENTROID_MIN_SIMILARITY
    )
    semantic_follow_up_route = bool(
        isinstance(semantic_turn_kind, dict)
        and str(semantic_turn_kind.get("status") or "").casefold() == "uncertain"
        and str(semantic_turn_kind.get("top_kind") or "").casefold() == "follow_up"
        and math.isfinite(semantic_score)
        and math.isfinite(semantic_margin)
        and semantic_score >= _UNCERTAIN_FOLLOW_UP_REVISION_MIN_SIMILARITY
        and semantic_margin >= _UNCERTAIN_FOLLOW_UP_REVISION_MIN_MARGIN
        and score >= _UNCERTAIN_FOLLOW_UP_REVISION_MIN_SIMILARITY
        and gap >= _UNCERTAIN_FOLLOW_UP_REVISION_MIN_MARGIN
    )
    return (
        original_route or semantic_instruction_route
        or semantic_dialogue_revision_route or semantic_follow_up_route
    )
_PROFILE_FACT_SCOPE_EXAMPLES = {
    "preference": (
        "Which preferences are explicitly recorded in the user's profile?",
        "What does the user prefer according to the saved profile?",
        "Quelles préférences sont explicitement enregistrées dans le profil ?",
        "¿Qué preferencias están registradas explícitamente en el perfil?",
        "Welche Vorlieben sind ausdrücklich im Profil gespeichert?",
        *_PROFILE_COMMUNICATION_PREFERENCE_EXAMPLES,
    ),
    "dislike": (
        "Which dislikes or aversions are explicitly recorded in the user's profile?",
        "What does the user dislike according to the saved profile?",
        "Quelles aversions sont explicitement enregistrées dans le profil ?",
        "¿Qué cosas le disgustan al usuario según su perfil?",
        "Welche Abneigungen sind ausdrücklich im Profil gespeichert?",
    ),
    "interest": (
        "Which interests are explicitly recorded in the user's profile?",
        "What topics is the user interested in according to the saved profile?",
        "Quels centres d'intérêt sont explicitement enregistrés dans le profil ?",
        "¿Qué intereses están registrados explícitamente en el perfil?",
        "Welche Interessen sind ausdrücklich im Profil gespeichert?",
    ),
    "characteristic": (
        "Which user characteristics are explicitly recorded in the profile?",
        "What personal characteristics are recorded in the saved profile?",
        "Quelles caractéristiques de l'utilisateur sont explicitement enregistrées dans le profil ?",
        "¿Qué características personales están registradas en el perfil?",
        "Welche Eigenschaften der Person sind ausdrücklich im Profil gespeichert?",
    ),
}
_MEMORY_PROFILE_ROUTER_LOCK = threading.Lock()
_MEMORY_PROFILE_ROUTER_CENTROIDS: dict[str, tuple[Any, ...]] = {}
_DURABLE_MEMORY_OPTOUT_COUNT = len(_DURABLE_MEMORY_OPTOUT_EXAMPLES)
_DURABLE_MEMORY_DEFAULT_COUNT = len(_DURABLE_MEMORY_DEFAULT_EXAMPLES)
_DURABLE_MEMORY_DISCUSSION_COUNT = len(_DURABLE_MEMORY_DISCUSSION_EXAMPLES)
_MEMORY_SOURCE_ROLE_LOCK = threading.Lock()
_MEMORY_SOURCE_ROLE_CENTROIDS: dict[str, tuple[Any, Any]] = {}
_MEMORY_SOURCE_ROLE_MIN_SIMILARITY = 0.66
_MEMORY_SOURCE_ROLE_MIN_MARGIN = 0.015
_LAST_USER_QUESTION_MIN_SIMILARITY = 0.70
_LAST_USER_QUESTION_MIN_MARGIN = 0.015

# Distinguish references whose evidence is expected in the active exchange
# from requests for broader conversation history. This is a semantic scope
# classifier, so the recall boundary is independent of the language used.
_CURRENT_EXCHANGE_RECALL_SCOPE_EXAMPLES = (
    "What was the first request I made in this exchange? Quote it exactly.",
    "Which thing did I ask first in the conversation we are having now?",
    "Dans cet échange en cours, quelle a été ma première demande ? Cite-la exactement.",
    "Au début de notre échange de tout à l'heure, qu'est-ce que je t'avais demandé ?",
    "¿Cuál fue mi primera petición en este intercambio actual? Cítala exactamente.",
    "Was war meine erste Bitte in diesem laufenden Gespräch? Zitiere sie genau.",
)
_BROADER_HISTORY_RECALL_SCOPE_EXAMPLES = (
    "What did I ask in our conversation last week? Retrieve that earlier message.",
    "Find a message I wrote in an earlier conversation, from the history of our past chats.",
    "What concern did I raise in a previous conversation about memory?",
    "Qu'est-ce que je t'ai demandé lors d'une conversation précédente la semaine dernière ?",
    "Rappelle-moi une préoccupation évoquée dans nos échanges précédents.",
    "¿Qué te pregunté en una conversación anterior la semana pasada?",
    "Was habe ich dich in einem früheren Gespräch letzte Woche gefragt?",
)
_DIALOGUE_RECALL_SCOPE_LOCK = threading.Lock()
_DIALOGUE_RECALL_SCOPE_CENTROIDS: dict[str, tuple[Any, Any]] = {}
_DIALOGUE_RECALL_SCOPE_MIN_SIMILARITY = 0.66
_DIALOGUE_RECALL_SCOPE_MIN_MARGIN = 0.03
# The migrated interface supplies its visible conversation transcript, bounded
# to the same 20-message window as LLMManager. A four-message source window
# silently dropped the first turns of an otherwise short multi-turn exchange.
_CURRENT_EXCHANGE_RECALL_MAX_MESSAGES = 20
_BROAD_HISTORY_RECALL_MAX_MESSAGES = 48


def classify_dialogue_recall_scope(user_text: str, *, embedder=None) -> dict[str, Any]:
    """Classify whether a recall request points to the active exchange.

    A current-exchange result narrows only the source-search window. A broad,
    uncertain, or unavailable result retains the existing multi-turn history
    window. Similarity scores are uncalibrated Nomic cosine values, not
    probabilities.
    """
    text = " ".join(str(user_text or "").split())
    if not text:
        return {"status": "empty_input", "scope": "uncertain", "reason_code": "empty_input"}
    try:
        if embedder is None:
            from utils.shared_embedder import get_quality_embedder
            embedder = get_quality_embedder()
        encoder = getattr(embedder, "encode_interactive_with_metadata", None)
        if not callable(encoder):
            raise RuntimeError("interactive quality embedding unavailable")
        cache_key = str(
            getattr(embedder, "embedding_space_id", "")
            or getattr(embedder, "model_name", "")
        )
        if not cache_key:
            raise RuntimeError("embedding space identity unavailable")
        with _DIALOGUE_RECALL_SCOPE_LOCK:
            centroids = _DIALOGUE_RECALL_SCOPE_CENTROIDS.get(cache_key)
        query = None
        space_id = ""
        if centroids is None:
            examples = [
                *_CURRENT_EXCHANGE_RECALL_SCOPE_EXAMPLES,
                *_BROADER_HISTORY_RECALL_SCOPE_EXAMPLES,
            ]
            vectors, space_id = encoder([*examples, text])
            import numpy as np
            matrix = np.asarray(vectors, dtype="float64")
            if matrix.ndim != 2 or matrix.shape[0] != len(examples) + 1 or not np.isfinite(matrix).all():
                raise ValueError("dialogue recall scope received invalid examples")
            if not str(space_id).endswith(":text-embedding-nomic-embed-text-v1.5"):
                raise RuntimeError("dialogue recall scope requires Nomic v1.5")
            matrix /= np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
            split = len(_CURRENT_EXCHANGE_RECALL_SCOPE_EXAMPLES)
            local = matrix[:split].mean(axis=0)
            broad = matrix[split:].mean(axis=0)
            local /= max(float(np.linalg.norm(local)), 1e-12)
            broad /= max(float(np.linalg.norm(broad)), 1e-12)
            centroids = (local, broad)
            query = matrix[-1]
            with _DIALOGUE_RECALL_SCOPE_LOCK:
                _DIALOGUE_RECALL_SCOPE_CENTROIDS[cache_key] = centroids
        if query is None:
            vectors, space_id = encoder([text])
            import numpy as np
            query_matrix = np.asarray(vectors, dtype="float64")
            if query_matrix.ndim != 2 or query_matrix.shape[0] != 1 or not np.isfinite(query_matrix).all():
                raise ValueError("dialogue recall scope received an invalid query")
            if not str(space_id).endswith(":text-embedding-nomic-embed-text-v1.5"):
                raise RuntimeError("dialogue recall scope requires Nomic v1.5")
            query = query_matrix[0]
        query = query / max(float(np.linalg.norm(query)), 1e-12)
        local_score = float(query @ centroids[0])
        broad_score = float(query @ centroids[1])
        margin = local_score - broad_score
        classified = bool(
            max(local_score, broad_score) >= _DIALOGUE_RECALL_SCOPE_MIN_SIMILARITY
            and abs(margin) >= _DIALOGUE_RECALL_SCOPE_MIN_MARGIN
        )
        scope = (
            "current_exchange" if classified and margin > 0
            else "broader_history" if classified
            else "uncertain"
        )
        return {
            "status": "classified" if classified else "uncertain",
            "scope": scope,
            "current_exchange_similarity": round(local_score, 4),
            "broader_history_similarity": round(broad_score, 4),
            "margin": round(margin, 4),
            "embedding_space": str(space_id),
            "reason_code": "cross_lingual_semantic_centroid_margin" if classified else "below_scope_margin",
        }
    except Exception as exc:
        return {
            "status": "router_unavailable",
            "scope": "uncertain",
            "reason_code": type(exc).__name__,
        }


def dialogue_recall_scope_history_limit(scope_result: Any) -> int:
    """Use a short evidence window only for a confidently local recall request."""
    if (
        isinstance(scope_result, dict)
        and scope_result.get("status") == "classified"
        and scope_result.get("scope") == "current_exchange"
    ):
        return _CURRENT_EXCHANGE_RECALL_MAX_MESSAGES
    return _BROAD_HISTORY_RECALL_MAX_MESSAGES


def resolve_dialogue_recall_intent(
    profile_intent: Any,
    scope_result: Any,
) -> dict[str, Any]:
    """Resolve an uncertain retrieval route when semantic scope is decisive.

    This combines two independent Nomic outputs: the profile router must say
    the turn is a retrieval, and the dialogue-scope router must classify its
    target as current or historical. It does not promote uncertain or
    non-retrieval turns based on scope alone.
    """
    if not isinstance(profile_intent, dict):
        return {"status": "router_unavailable", "intent": "uncertain"}
    semantic_turn_kind = profile_intent.get("semantic_turn_kind")
    semantic_turn_kind_name = (
        str(semantic_turn_kind.get("kind") or "").casefold()
        if isinstance(semantic_turn_kind, dict)
        else str(semantic_turn_kind or "").casefold()
    )
    if (
        profile_intent.get("intent") != "uncertain"
        or semantic_turn_kind_name != "retrieval"
        or not isinstance(scope_result, dict)
        or scope_result.get("status") != "classified"
        or scope_result.get("scope") not in {"current_exchange", "broader_history"}
    ):
        return dict(profile_intent)
    return {
        **profile_intent,
        "intent": "history_recall",
        "intent_candidate": "history_recall",
        "intent_resolution_reason": "semantic_retrieval_and_dialogue_scope",
        "dialogue_recall_intent_promotion": {
            "status": "resolved",
            "prior_intent": "uncertain",
            "semantic_turn_kind": semantic_turn_kind_name,
            "scope": scope_result["scope"],
            "reason_code": "two_semantic_routes_agree",
        },
    }


def _is_last_user_question_recall_candidate(
    similarity: float, margin: float,
) -> bool:
    """Check the semantic target score before retrieval-act corroboration."""
    try:
        score = float(similarity)
        score_margin = float(margin)
    except (TypeError, ValueError, OverflowError):
        return False
    return bool(
        math.isfinite(score)
        and math.isfinite(score_margin)
        and score >= _LAST_USER_QUESTION_MIN_SIMILARITY
        and score_margin >= _LAST_USER_QUESTION_MIN_MARGIN
    )
_PROFILE_SUBJECT_MIN_SIMILARITY = 0.62
_PROFILE_SUBJECT_MIN_MARGIN = 0.03
_PROFILE_QUERY_SHAPE_MIN_SIMILARITY = 0.62
_PROFILE_QUERY_SHAPE_MIN_MARGIN = 0.03
_PROFILE_FACT_MATCH_MIN_SIMILARITY = 0.68
_PROFILE_FACT_MATCH_MIN_MARGIN = 0.04
_PROFILE_FACT_MATCH_TEXT_TEMPLATES = {
    "preference": (
        "Communication style requested by the user: {value}.",
        "Response style requested by the user: {value}.",
        "User-stated response preference: {value}.",
    ),
    "dislike": (
        "Something the user dislikes: {value}.",
        "User-stated dislike: {value}.",
        "Saved user dislike: {value}.",
    ),
    "interest": (
        "A topic the user is interested in: {value}.",
        "User-stated interest: {value}.",
        "Saved user interest: {value}.",
    ),
    "characteristic": (
        "A characteristic the user stated about themself: {value}.",
        "User-stated personal characteristic: {value}.",
        "Saved user characteristic: {value}.",
    ),
}


def _resolve_memory_profile_centroid_route(
    profile_score: float,
    history_score: float,
    general_score: float,
    *,
    last_user_question_recall: bool = False,
    current_observation_score: float | None = None,
    last_question_score: float | None = None,
) -> tuple[str, str, str]:
    """Resolve profile/history/general intent from measured Nomic centroids."""
    if last_user_question_recall:
        # The specialized last-question target may resolve an otherwise weak
        # history-centroid match, but it must not override a competing current
        # observation route. This keeps live-data questions from becoming
        # verbatim history lookups when Nomic places them near both targets.
        if (
            current_observation_score is not None
            and last_question_score is not None
            and float(current_observation_score)
            >= float(last_question_score) - _HISTORY_VS_CURRENT_OBSERVATION_MIN_MARGIN
        ):
            return (
                "intent_uncertain", "uncertain",
                "last_question_recall_competes_with_current_observation",
            )
        return "history_recall", "history_recall", "semantic_last_user_question_target"
    profile_history_margin = float(profile_score) - float(history_score)
    history_general_margin = float(history_score) - float(general_score)
    if (
        profile_score >= 0.63
        and profile_history_margin >= 0.04
        and profile_score - general_score >= 0.04
    ):
        return "profile_lookup", "profile_lookup", "memory_profile_centroid_thresholds"
    if (
        history_score >= 0.63
        and profile_history_margin <= -_HISTORY_RECALL_MIN_PROFILE_MARGIN
        and history_general_margin >= _HISTORY_RECALL_MIN_GENERAL_MARGIN
    ):
        if (
            current_observation_score is not None
            and history_score - float(current_observation_score)
            < _HISTORY_VS_CURRENT_OBSERVATION_MIN_MARGIN
        ):
            return (
                "intent_uncertain", "uncertain",
                "history_recall_competes_with_current_observation",
            )
        return "history_recall", "history_recall", "memory_profile_centroid_thresholds"
    return "intent_uncertain", "uncertain", "memory_profile_centroid_thresholds"


def classify_memory_profile_intents(user_texts, *, embedder=None) -> list[dict[str, Any]]:
    """Batch-classify dialogue recall, profile lookup, and general questions."""
    texts = [" ".join(str(value or "").split()) for value in user_texts]
    if not texts:
        return []
    results: list[dict[str, Any] | None] = [
        ({"status": "empty_input", "intent": "uncertain", "reason_code": "empty_input"}
         if not text else None)
        for text in texts
    ]
    active_indices = [index for index, text in enumerate(texts) if text]
    if not active_indices:
        return [item for item in results if item is not None]
    scope_segments_by_index = {
        index: _durable_memory_scope_segments(texts[index])
        for index in active_indices
    }
    scope_segment_pairs = [
        (index, segment)
        for index in active_indices
        for segment in scope_segments_by_index[index]
    ]
    embedding_work = {
        "cache_hit_inputs": 0,
        "cache_miss_inputs": 0,
        "endpoint_requests": 0,
        "endpoint_inputs": 0,
    }
    try:
        if embedder is None:
            from utils.shared_embedder import get_quality_embedder
            embedder = get_quality_embedder()
        from utils.shared_embedder import observe_interactive_embedding_work
        encoder = getattr(embedder, "encode_interactive_with_metadata", None)
        if not callable(encoder):
            raise RuntimeError("interactive quality embedding unavailable")

        cache_hint = str(
            getattr(embedder, "embedding_space_id", "")
            or getattr(embedder, "model_name", "")
        )
        with _MEMORY_PROFILE_ROUTER_LOCK:
            cached = _MEMORY_PROFILE_ROUTER_CENTROIDS.get(cache_hint)
        if cached is None:
            with observe_interactive_embedding_work() as work:
                vectors, space_id = encoder([
                    *_PROFILE_LOOKUP_EXAMPLES, *_HISTORY_RECALL_EXAMPLES,
                    *_GENERAL_MEMORY_PROFILE_EXAMPLES,
                    *_LAST_USER_QUESTION_EXAMPLES, *_OTHER_HISTORY_RECALL_EXAMPLES,
                    *(
                        example
                        for category_examples in _PROFILE_FACT_SCOPE_EXAMPLES.values()
                        for example in category_examples
                    ),
                    *_USER_UNCERTAINTY_EXAMPLES,
                    *_NO_EXPLICIT_UNCERTAINTY_EXAMPLES,
                    *_CONTINUING_COMMITMENT_EXAMPLES,
                    *_NO_CONTINUING_COMMITMENT_EXAMPLES,
                    *(
                        example
                        for examples in _COMMUNICATIVE_POSTURE_EXAMPLES.values()
                        for example in examples
                    ),
                    *_RESPONSE_FORMAT_REVISION_EXAMPLES,
                    *_RESPONSE_ACKNOWLEDGMENT_EXAMPLES,
                    *_FUTURE_RESPONSE_STYLE_EXAMPLES,
                    *(
                        example
                        for examples in _SEMANTIC_TURN_KIND_EXAMPLES.values()
                        for example in examples
                    ),
                    *_PROFILE_SUBJECT_USER_EXAMPLES,
                    *_PROFILE_SUBJECT_ASSISTANT_EXAMPLES,
                    *_PROFILE_BROAD_QUERY_EXAMPLES,
                    *_PROFILE_SPECIFIC_QUERY_EXAMPLES,
                    *_CURRENT_OBSERVATION_QUERY_EXAMPLES,
                    *_MEMORY_USER_STATEMENT_EXAMPLES,
                    *_DURABLE_MEMORY_OPTOUT_EXAMPLES,
                    *_DURABLE_MEMORY_DEFAULT_EXAMPLES,
                    *_DURABLE_MEMORY_DISCUSSION_EXAMPLES,
                    *(texts[index] for index in active_indices),
                    *(segment for _, segment in scope_segment_pairs),
                ])
                embedding_work = dict(work)
            import numpy as np
            matrix = np.asarray(vectors, dtype="float64")
            prototype_count = (
                len(_PROFILE_LOOKUP_EXAMPLES) + len(_HISTORY_RECALL_EXAMPLES)
                + len(_GENERAL_MEMORY_PROFILE_EXAMPLES)
                + len(_LAST_USER_QUESTION_EXAMPLES)
                + len(_OTHER_HISTORY_RECALL_EXAMPLES)
            )
            category_example_count = sum(
                len(category_examples)
                for category_examples in _PROFILE_FACT_SCOPE_EXAMPLES.values()
            )
            uncertainty_positive_count = len(_USER_UNCERTAINTY_EXAMPLES)
            uncertainty_negative_count = len(_NO_EXPLICIT_UNCERTAINTY_EXAMPLES)
            commitment_positive_count = len(_CONTINUING_COMMITMENT_EXAMPLES)
            commitment_negative_count = len(_NO_CONTINUING_COMMITMENT_EXAMPLES)
            posture_example_count = sum(
                len(examples) for examples in _COMMUNICATIVE_POSTURE_EXAMPLES.values()
            )
            response_format_revision_count = len(_RESPONSE_FORMAT_REVISION_EXAMPLES)
            response_acknowledgment_count = len(_RESPONSE_ACKNOWLEDGMENT_EXAMPLES)
            future_response_style_count = len(_FUTURE_RESPONSE_STYLE_EXAMPLES)
            semantic_turn_kind_count = sum(
                len(examples) for examples in _SEMANTIC_TURN_KIND_EXAMPLES.values()
            )
            profile_subject_user_count = len(_PROFILE_SUBJECT_USER_EXAMPLES)
            profile_subject_assistant_count = len(_PROFILE_SUBJECT_ASSISTANT_EXAMPLES)
            profile_broad_query_count = len(_PROFILE_BROAD_QUERY_EXAMPLES)
            profile_specific_query_count = len(_PROFILE_SPECIFIC_QUERY_EXAMPLES)
            current_observation_query_count = len(_CURRENT_OBSERVATION_QUERY_EXAMPLES)
            memory_user_statement_count = len(_MEMORY_USER_STATEMENT_EXAMPLES)
            expected_rows = (
                prototype_count + category_example_count + uncertainty_positive_count
                + uncertainty_negative_count + commitment_positive_count
                + commitment_negative_count + posture_example_count
                + response_format_revision_count + response_acknowledgment_count
                + future_response_style_count + semantic_turn_kind_count
                + profile_subject_user_count + profile_subject_assistant_count
                + profile_broad_query_count + profile_specific_query_count
                + current_observation_query_count + memory_user_statement_count
                + _DURABLE_MEMORY_OPTOUT_COUNT + _DURABLE_MEMORY_DEFAULT_COUNT
                + _DURABLE_MEMORY_DISCUSSION_COUNT
                + len(active_indices)
                + len(scope_segment_pairs)
            )
            if matrix.ndim != 2 or matrix.shape[0] != expected_rows or not np.isfinite(matrix).all():
                raise ValueError("memory/profile router received invalid embeddings")
            normalized = matrix / np.maximum(
                np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12
            )
            profile_end = len(_PROFILE_LOOKUP_EXAMPLES)
            history_end = profile_end + len(_HISTORY_RECALL_EXAMPLES)
            general_end = history_end + len(_GENERAL_MEMORY_PROFILE_EXAMPLES)
            profile = normalized[:profile_end].mean(axis=0)
            history = normalized[profile_end:history_end].mean(axis=0)
            general = normalized[history_end:general_end].mean(axis=0)
            profile /= max(float(np.linalg.norm(profile)), 1e-12)
            history /= max(float(np.linalg.norm(history)), 1e-12)
            general /= max(float(np.linalg.norm(general)), 1e-12)
            last_question_end = general_end + len(_LAST_USER_QUESTION_EXAMPLES)
            last_user_question = normalized[general_end:last_question_end].mean(axis=0)
            last_user_question /= max(float(np.linalg.norm(last_user_question)), 1e-12)
            other_history_target = normalized[last_question_end:prototype_count].mean(axis=0)
            other_history_target /= max(float(np.linalg.norm(other_history_target)), 1e-12)
            category_centroids = {}
            category_offset = prototype_count
            for category, category_examples in _PROFILE_FACT_SCOPE_EXAMPLES.items():
                category_end = category_offset + len(category_examples)
                center = normalized[category_offset:category_end].mean(axis=0)
                center /= max(float(np.linalg.norm(center)), 1e-12)
                category_centroids[category] = center
                category_offset = category_end
            uncertainty_positive_end = category_offset + uncertainty_positive_count
            uncertainty_positive = normalized[category_offset:uncertainty_positive_end].mean(axis=0)
            uncertainty_positive /= max(float(np.linalg.norm(uncertainty_positive)), 1e-12)
            uncertainty_negative = normalized[
                uncertainty_positive_end:uncertainty_positive_end + uncertainty_negative_count
            ].mean(axis=0)
            uncertainty_negative /= max(float(np.linalg.norm(uncertainty_negative)), 1e-12)
            commitment_positive_start = uncertainty_positive_end + uncertainty_negative_count
            commitment_positive_end = commitment_positive_start + commitment_positive_count
            commitment_positive = normalized[
                commitment_positive_start:commitment_positive_end
            ].mean(axis=0)
            commitment_positive /= max(float(np.linalg.norm(commitment_positive)), 1e-12)
            commitment_negative = normalized[
                commitment_positive_end:commitment_positive_end + commitment_negative_count
            ].mean(axis=0)
            commitment_negative /= max(float(np.linalg.norm(commitment_negative)), 1e-12)
            posture_offset = commitment_positive_end + commitment_negative_count
            posture_centroids = {}
            for posture, examples in _COMMUNICATIVE_POSTURE_EXAMPLES.items():
                posture_end = posture_offset + len(examples)
                center = normalized[posture_offset:posture_end].mean(axis=0)
                center /= max(float(np.linalg.norm(center)), 1e-12)
                posture_centroids[posture] = center
                posture_offset = posture_end
            response_revision_end = posture_offset + response_format_revision_count
            response_format_revision = normalized[
                posture_offset:response_revision_end
            ].mean(axis=0)
            response_format_revision /= max(
                float(np.linalg.norm(response_format_revision)), 1e-12
            )
            response_ack_end = response_revision_end + response_acknowledgment_count
            response_acknowledgment = normalized[
                response_revision_end:response_ack_end
            ].mean(axis=0)
            response_acknowledgment /= max(
                float(np.linalg.norm(response_acknowledgment)), 1e-12
            )
            future_style_end = response_ack_end + future_response_style_count
            future_response_style = normalized[
                response_ack_end:future_style_end
            ].mean(axis=0)
            future_response_style /= max(
                float(np.linalg.norm(future_response_style)), 1e-12
            )
            semantic_turn_kind_offset = future_style_end
            semantic_turn_kind_centroids = {}
            for kind, examples in _SEMANTIC_TURN_KIND_EXAMPLES.items():
                kind_end = semantic_turn_kind_offset + len(examples)
                center = normalized[semantic_turn_kind_offset:kind_end].mean(axis=0)
                center /= max(float(np.linalg.norm(center)), 1e-12)
                semantic_turn_kind_centroids[kind] = center
                semantic_turn_kind_offset = kind_end
            profile_subject_user_end = semantic_turn_kind_offset + profile_subject_user_count
            profile_subject_user = normalized[
                semantic_turn_kind_offset:profile_subject_user_end
            ].mean(axis=0)
            profile_subject_user /= max(float(np.linalg.norm(profile_subject_user)), 1e-12)
            profile_subject_assistant_end = profile_subject_user_end + profile_subject_assistant_count
            profile_subject_assistant = normalized[
                profile_subject_user_end:profile_subject_assistant_end
            ].mean(axis=0)
            profile_subject_assistant /= max(float(np.linalg.norm(profile_subject_assistant)), 1e-12)
            profile_broad_end = profile_subject_assistant_end + profile_broad_query_count
            profile_broad_query = normalized[
                profile_subject_assistant_end:profile_broad_end
            ].mean(axis=0)
            profile_broad_query /= max(float(np.linalg.norm(profile_broad_query)), 1e-12)
            profile_specific_query = normalized[
                profile_broad_end:profile_broad_end + profile_specific_query_count
            ].mean(axis=0)
            profile_specific_query /= max(float(np.linalg.norm(profile_specific_query)), 1e-12)
            current_observation_start = profile_broad_end + profile_specific_query_count
            current_observation_end = current_observation_start + current_observation_query_count
            current_observation_query = normalized[
                current_observation_start:current_observation_end
            ].mean(axis=0)
            current_observation_query /= max(
                float(np.linalg.norm(current_observation_query)), 1e-12
            )
            memory_user_statement_end = (
                current_observation_end + memory_user_statement_count
            )
            memory_user_statement = normalized[
                current_observation_end:memory_user_statement_end
            ].mean(axis=0)
            memory_user_statement /= max(
                float(np.linalg.norm(memory_user_statement)), 1e-12
            )
            durable_memory_optout_start = memory_user_statement_end
            durable_memory_optout_end = (
                durable_memory_optout_start + _DURABLE_MEMORY_OPTOUT_COUNT
            )
            durable_memory_optout = normalized[
                durable_memory_optout_start:durable_memory_optout_end
            ]
            durable_memory_default = normalized[
                durable_memory_optout_end:
                durable_memory_optout_end + _DURABLE_MEMORY_DEFAULT_COUNT
            ]
            durable_memory_discussion = normalized[
                durable_memory_optout_end + _DURABLE_MEMORY_DEFAULT_COUNT:
                durable_memory_optout_end + _DURABLE_MEMORY_DEFAULT_COUNT
                + _DURABLE_MEMORY_DISCUSSION_COUNT
            ]
            actual_space = str(space_id)
            if not actual_space.endswith(":text-embedding-nomic-embed-text-v1.5"):
                raise RuntimeError("memory/profile thresholds require Nomic v1.5")
            with _MEMORY_PROFILE_ROUTER_LOCK:
                _MEMORY_PROFILE_ROUTER_CENTROIDS[actual_space] = (
                    profile, history, general, last_user_question, other_history_target,
                    category_centroids,
                    uncertainty_positive, uncertainty_negative,
                    commitment_positive, commitment_negative, posture_centroids,
                    response_format_revision, response_acknowledgment,
                    future_response_style, semantic_turn_kind_centroids,
                    profile_subject_user, profile_subject_assistant,
                    profile_broad_query, profile_specific_query,
                    current_observation_query,
                    memory_user_statement,
                    durable_memory_optout, durable_memory_default,
                    durable_memory_discussion,
                )
            query_start = (
                prototype_count + category_example_count
                + uncertainty_positive_count + uncertainty_negative_count
                + commitment_positive_count + commitment_negative_count
                + posture_example_count + response_format_revision_count
                + response_acknowledgment_count + future_response_style_count
                + semantic_turn_kind_count + profile_subject_user_count
                + profile_subject_assistant_count + profile_broad_query_count
                + profile_specific_query_count + current_observation_query_count
                + memory_user_statement_count
                + _DURABLE_MEMORY_OPTOUT_COUNT + _DURABLE_MEMORY_DEFAULT_COUNT
                + _DURABLE_MEMORY_DISCUSSION_COUNT
            )
            queries = normalized[query_start:query_start + len(active_indices)]
            segment_query_vectors = normalized[
                query_start + len(active_indices):
                query_start + len(active_indices) + len(scope_segment_pairs)
            ]
            scope_segment_vectors_by_index: dict[int, list[Any]] = {}
            for (segment_index, _), segment_vector in zip(
                scope_segment_pairs, segment_query_vectors
            ):
                scope_segment_vectors_by_index.setdefault(segment_index, []).append(
                    segment_vector
                )
        else:
            (profile, history, general, last_user_question, other_history_target,
             category_centroids, uncertainty_positive,
             uncertainty_negative, commitment_positive, commitment_negative,
             posture_centroids, response_format_revision,
             response_acknowledgment, future_response_style,
             semantic_turn_kind_centroids, profile_subject_user,
             profile_subject_assistant, profile_broad_query,
              profile_specific_query, current_observation_query,
              memory_user_statement,
              durable_memory_optout, durable_memory_default,
              durable_memory_discussion) = cached
            with observe_interactive_embedding_work() as work:
                vectors, actual_space = encoder(
                    [texts[index] for index in active_indices]
                    + [segment for _, segment in scope_segment_pairs]
                )
                embedding_work = dict(work)
            import numpy as np
            queries = np.asarray(vectors, dtype="float64")
            expected_query_rows = len(active_indices) + len(scope_segment_pairs)
            if queries.ndim != 2 or queries.shape != (expected_query_rows, profile.size) or not np.isfinite(queries).all():
                raise ValueError("memory/profile query vector is incompatible")
            queries /= np.maximum(np.linalg.norm(queries, axis=1, keepdims=True), 1e-12)
            segment_query_vectors = queries[len(active_indices):]
            queries = queries[:len(active_indices)]
            scope_segment_vectors_by_index = {}
            for (segment_index, _), segment_vector in zip(
                scope_segment_pairs, segment_query_vectors
            ):
                scope_segment_vectors_by_index.setdefault(segment_index, []).append(
                    segment_vector
                )

        for index, query in zip(active_indices, queries):
            profile_score = float(query @ profile)
            history_score = float(query @ history)
            general_score = float(query @ general)
            current_observation_score = float(query @ current_observation_query)
            memory_user_statement_score = float(query @ memory_user_statement)
            last_question_score = float(query @ last_user_question)
            other_history_target_score = float(query @ other_history_target)
            last_question_margin = last_question_score - other_history_target_score
            uncertainty_positive_score = float(query @ uncertainty_positive)
            uncertainty_negative_score = float(query @ uncertainty_negative)
            uncertainty_margin = uncertainty_positive_score - uncertainty_negative_score
            uncertainty_candidate = bool(
                uncertainty_positive_score >= 0.66 and uncertainty_margin >= 0.035
            )
            commitment_positive_score = float(query @ commitment_positive)
            commitment_negative_score = float(query @ commitment_negative)
            commitment_margin = commitment_positive_score - commitment_negative_score
            commitment_candidate = bool(
                commitment_positive_score >= _COMMITMENT_MIN_SIMILARITY
                and commitment_margin >= _COMMITMENT_MIN_MARGIN
            )
            scope_query_candidates = [("full_turn", query)] + [
                ("sentence_segment", segment_query)
                for segment_query in scope_segment_vectors_by_index.get(index, [])
            ]
            scope_scores = []
            scope_opt_in_scores = []
            for evidence_source, scope_query in scope_query_candidates:
                positive_score = float((durable_memory_optout @ scope_query).max())
                opt_in_score = float((durable_memory_default @ scope_query).max())
                discussion_score = float((durable_memory_discussion @ scope_query).max())
                negative_score = float(max(
                    opt_in_score, discussion_score,
                ))
                scope_scores.append((
                    positive_score - negative_score,
                    positive_score,
                    opt_in_score,
                    evidence_source,
                ))
                scope_opt_in_scores.append((
                    opt_in_score - max(positive_score, discussion_score),
                    opt_in_score,
                    evidence_source,
                ))
            best_scope_margin, durable_memory_optout_score, durable_memory_default_score, durable_memory_scope_evidence = max(
                scope_scores, key=lambda item: item[0]
            )
            durable_memory_opt_in_margin, durable_memory_opt_in_score, durable_memory_opt_in_evidence = max(
                scope_opt_in_scores, key=lambda item: item[0]
            )
            durable_memory_optout_margin = best_scope_margin
            durable_memory_optout_candidate = bool(
                durable_memory_optout_score >= 0.72
                and durable_memory_optout_margin >= 0.035
            )
            durable_memory_opt_in_candidate = bool(
                durable_memory_opt_in_score >= _DURABLE_MEMORY_OPT_IN_MIN_SIMILARITY
                and durable_memory_opt_in_margin >= _DURABLE_MEMORY_OPT_IN_MIN_MARGIN
            )
            margin = profile_score - history_score
            semantic_turn_kind_scores = {
                kind: float(query @ center)
                for kind, center in semantic_turn_kind_centroids.items()
            }
            semantic_turn_kind = _semantic_turn_kind_route(
                semantic_turn_kind_scores, embedding_space=actual_space,
            )
            last_user_question_recall_candidate = (
                _is_last_user_question_recall_candidate(
                    last_question_score, last_question_margin,
                )
            )
            # A target match is only a candidate: messages that discuss short
            # questions can resemble the last-question prototype. Require the
            # independent semantic speech-act router to rank retrieval first.
            last_user_question_recall = _last_question_recall_act_agrees(
                last_user_question_recall_candidate, semantic_turn_kind,
            )
            status, intent, route_reason = _resolve_memory_profile_centroid_route(
                profile_score, history_score, general_score,
                last_user_question_recall=last_user_question_recall,
                current_observation_score=current_observation_score,
                last_question_score=last_question_score,
            )
            if last_user_question_recall_candidate and not last_user_question_recall:
                if current_observation_score >= (
                    last_question_score - _HISTORY_VS_CURRENT_OBSERVATION_MIN_MARGIN
                ):
                    route_reason = "last_question_recall_competes_with_current_observation"
                elif (
                    semantic_turn_kind.get("status") == "classified"
                    and semantic_turn_kind.get("kind") != "retrieval"
                ):
                    route_reason = "rejected_conflicting_semantic_turn_kind"
                else:
                    route_reason = "history_recall_requires_classified_retrieval_act"
            if route_reason == "last_question_recall_competes_with_current_observation":
                # Preserve the raw subtype candidate for the receipt, but only
                # mark it as a resolved recall route when it wins arbitration.
                last_user_question_recall = False
            category_scores = {
                category: float(query @ center)
                for category, center in category_centroids.items()
            }
            ranked_categories = sorted(
                category_scores.items(), key=lambda item: item[1], reverse=True,
            )
            category_margin = ranked_categories[0][1] - ranked_categories[1][1]
            category_scope = (
                ranked_categories[0][0]
                if ranked_categories[0][1] >= 0.64 and category_margin >= 0.025
                else "all"
            )
            posture_scores = {
                posture: float(query @ center)
                for posture, center in posture_centroids.items()
            }
            ranked_postures = sorted(
                posture_scores.items(), key=lambda item: item[1], reverse=True,
            )
            posture_margin = ranked_postures[0][1] - ranked_postures[1][1]
            posture_classified = bool(
                ranked_postures[0][1] >= _COMMUNICATIVE_POSTURE_MIN_SIMILARITY
                and posture_margin >= _COMMUNICATIVE_POSTURE_MIN_MARGIN
            )
            communicative_posture = {
                "status": "classified" if posture_classified else "uncertain",
                "stance": ranked_postures[0][0] if posture_classified else "uncertain",
                "top_similarity": round(ranked_postures[0][1], 4),
                "margin": round(posture_margin, 4),
                "scores": {key: round(value, 4) for key, value in posture_scores.items()},
                "source": "cross_lingual_semantic_centroid",
                "embedding_space": actual_space,
                "score_semantics": "uncalibrated Nomic v1.5 cosine similarity; not a probability",
            }
            intent_candidate = intent
            intent_resolution_reason = route_reason
            if _semantic_retrieval_supports_history_route(
                intent, semantic_turn_kind,
                history_score, general_score,
                current_observation_score,
                profile_score=profile_score,
                user_statement_score=memory_user_statement_score,
            ):
                status, intent = "history_recall", "history_recall"
                if semantic_turn_kind.get("status") == "classified":
                    intent_resolution_reason = "semantic_retrieval_act_and_history_centroid"
                elif semantic_turn_kind.get("top_kind") in {
                    "retrieval", "autobiographical_retrieval",
                }:
                    intent_resolution_reason = "semantic_retrieval_candidate_and_history_centroid"
            if (
                intent == "history_recall"
                and memory_user_statement_score >= _MEMORY_USER_STATEMENT_MIN_SIMILARITY
                and memory_user_statement_score - float(semantic_turn_kind.get(
                    "top_similarity", 0.0,
                )) >= _MEMORY_USER_STATEMENT_MIN_RETRIEVAL_LEAD
            ):
                status, intent = "intent_uncertain", "uncertain"
                intent_resolution_reason = "user_statement_semantics_outweigh_retrieval"
            # Memory/profile similarity is not a complete speech-act decision.
            # A current observation question can sit close to the historical
            # recall centroid. Historical retrieval therefore requires an
            # independently classified retrieval act, except for the distinct
            # semantic target that identifies a request for the immediately
            # preceding user question. That target still yields when the
            # current-observation centroid is competitive; an uncertain act
            # must not authorize a verbatim history answer.
            if (
                intent == "history_recall"
                and not last_user_question_recall
                and intent_resolution_reason not in {
                    "semantic_retrieval_candidate_and_history_centroid",
                }
            ):
                if (
                    semantic_turn_kind.get("status") == "classified"
                    and semantic_turn_kind.get("kind") not in {
                        "retrieval", "autobiographical_retrieval",
                    }
                ):
                    status, intent = "intent_uncertain", "uncertain"
                    intent_resolution_reason = "rejected_conflicting_semantic_turn_kind"
                elif semantic_turn_kind.get("kind") not in {
                    "retrieval", "autobiographical_retrieval",
                }:
                    status, intent = "intent_uncertain", "uncertain"
                    intent_resolution_reason = "history_recall_requires_classified_retrieval_act"
            if (
                intent == "profile_lookup"
                and semantic_turn_kind.get("status") == "classified"
                and semantic_turn_kind.get("kind") != "retrieval"
            ):
                status, intent = "intent_uncertain", "uncertain"
                last_user_question_recall = False
                intent_resolution_reason = "rejected_conflicting_semantic_turn_kind"
            profile_subject_user_score = float(query @ profile_subject_user)
            profile_subject_assistant_score = float(query @ profile_subject_assistant)
            profile_subject_margin = profile_subject_user_score - profile_subject_assistant_score
            if (
                max(profile_subject_user_score, profile_subject_assistant_score)
                >= _PROFILE_SUBJECT_MIN_SIMILARITY
                and abs(profile_subject_margin) >= _PROFILE_SUBJECT_MIN_MARGIN
            ):
                profile_subject = {
                    "subject": "user" if profile_subject_margin > 0 else "assistant",
                    "status": "classified",
                }
            else:
                profile_subject = {"subject": "uncertain", "status": "uncertain"}
            # A semantic match to the assistant as the subject must not be
            # allowed to remain a lookup in the named *user* profile. Keep the
            # candidate scores and subject receipt for audit, but route the
            # request back to ordinary self-description/generation. This is a
            # subject/authority boundary, not a wording rule.
            if (
                intent == "profile_lookup"
                and profile_subject.get("status") == "classified"
                and profile_subject.get("subject") == "assistant"
            ):
                status, intent = "intent_uncertain", "uncertain"
                intent_resolution_reason = "assistant_subject_is_not_named_user_profile"
            profile_broad_score = float(query @ profile_broad_query)
            profile_specific_score = float(query @ profile_specific_query)
            profile_shape_margin = profile_specific_score - profile_broad_score
            if (
                max(profile_broad_score, profile_specific_score)
                >= _PROFILE_QUERY_SHAPE_MIN_SIMILARITY
                and abs(profile_shape_margin) >= _PROFILE_QUERY_SHAPE_MIN_MARGIN
            ):
                profile_query_shape = {
                    "shape": "specific_fact" if profile_shape_margin > 0 else "broad_summary",
                    "status": "classified",
                }
            else:
                profile_query_shape = {"shape": "uncertain", "status": "uncertain"}
            response_revision_score = float(query @ response_format_revision)
            response_ack_score = float(query @ response_acknowledgment)
            future_style_score = float(query @ future_response_style)
            response_revision_competitor = max(response_ack_score, future_style_score)
            response_revision_margin = response_revision_score - response_revision_competitor
            response_format_revision_candidate = _is_semantic_response_revision_candidate(
                response_revision_score,
                response_revision_margin,
                semantic_turn_kind,
            )
            results[index] = {
                "status": status,
                "intent": intent,
                "intent_candidate": intent_candidate,
                "intent_resolution_reason": intent_resolution_reason,
                "profile_similarity": round(profile_score, 4),
                "history_similarity": round(history_score, 4),
                "general_similarity": round(general_score, 4),
                "current_observation_similarity": round(current_observation_score, 4),
                "user_statement_similarity": round(memory_user_statement_score, 4),
                "history_vs_current_observation_margin": round(
                    history_score - current_observation_score, 4
                ),
                "last_user_question_recall": last_user_question_recall,
                "last_user_question_recall_candidate": last_user_question_recall_candidate,
                "last_user_question_similarity": round(last_question_score, 4),
                "other_history_target_similarity": round(other_history_target_score, 4),
                "last_user_question_margin": round(last_question_margin, 4),
                "margin": round(margin, 4),
                "uncertainty_signal_candidate": uncertainty_candidate,
                "uncertainty_positive_similarity": round(uncertainty_positive_score, 4),
                "uncertainty_negative_similarity": round(uncertainty_negative_score, 4),
                "uncertainty_margin": round(uncertainty_margin, 4),
                "uncertainty_score_semantics": "uncalibrated Nomic v1.5 semantic centroid scores; not probabilities",
                "uncertainty_router_reason": (
                    "cross_lingual_semantic_centroid_margin"
                    if uncertainty_candidate else "below_uncertainty_signal_threshold"
                ),
                "continuing_commitment_candidate": commitment_candidate,
                "commitment_positive_similarity": round(commitment_positive_score, 4),
                "commitment_negative_similarity": round(commitment_negative_score, 4),
                "commitment_margin": round(commitment_margin, 4),
                "commitment_score_semantics": "uncalibrated Nomic v1.5 semantic centroid scores; not probabilities",
                "commitment_router_reason": (
                    "cross_lingual_semantic_centroid_margin"
                    if commitment_candidate else "below_commitment_signal_threshold"
                ),
                "durable_memory_opt_out": durable_memory_optout_candidate,
                "durable_memory_opt_in": durable_memory_opt_in_candidate,
                "durable_memory_opt_in_similarity": round(
                    durable_memory_opt_in_score, 4
                ),
                "durable_memory_opt_in_margin": round(
                    durable_memory_opt_in_margin, 4
                ),
                "durable_memory_opt_in_evidence": durable_memory_opt_in_evidence,
                "durable_memory_opt_out_similarity": round(
                    durable_memory_optout_score, 4
                ),
                "durable_memory_default_similarity": round(
                    durable_memory_default_score, 4
                ),
                "durable_memory_opt_out_margin": round(
                    durable_memory_optout_margin, 4
                ),
                "durable_memory_scope_status": (
                    "classified_ephemeral_only" if durable_memory_optout_candidate
                    else "durable_allowed_or_uncertain"
                ),
                "durable_memory_scope_evidence": (
                    durable_memory_scope_evidence if durable_memory_optout_candidate
                    else "best_available_semantic_unit"
                ),
                "score_semantics": "uncalibrated Nomic v1.5 cosine routing score; not a probability",
                "embedding_space": actual_space,
                "communicative_posture": communicative_posture,
                "semantic_turn_kind": semantic_turn_kind,
                "profile_subject": {
                    **profile_subject,
                    "user_similarity": round(profile_subject_user_score, 4),
                    "assistant_similarity": round(profile_subject_assistant_score, 4),
                    "margin": round(profile_subject_margin, 4),
                    "source": "cross_lingual_semantic_centroid",
                    "score_semantics": "uncalibrated Nomic v1.5 cosine similarity; not a probability",
                },
                "profile_query_shape": {
                    **profile_query_shape,
                    "broad_similarity": round(profile_broad_score, 4),
                    "specific_similarity": round(profile_specific_score, 4),
                    "margin": round(profile_shape_margin, 4),
                    "source": "cross_lingual_semantic_centroid",
                    "score_semantics": "uncalibrated Nomic v1.5 cosine similarity; not a probability",
                },
                "response_format_revision": response_format_revision_candidate,
                "response_format_revision_similarity": round(response_revision_score, 4),
                "response_format_revision_competitor_similarity": round(
                    response_revision_competitor, 4
                ),
                "response_format_revision_margin": round(response_revision_margin, 4),
                "response_format_revision_reason": (
                    "semantic_previous_answer_revision"
                    if response_format_revision_candidate
                    else "below_semantic_revision_margin"
                ),
                "reason_code": (
                    "semantic_last_user_question_target"
                    if last_user_question_recall
                    else "cross_lingual_semantic_centroid_margin"
                ),
                "profile_fact_scope": {
                    "scope": category_scope,
                    "status": "classified" if category_scope != "all" else "uncertain_includes_all",
                    "top_similarity": round(ranked_categories[0][1], 4),
                    "margin": round(category_margin, 4),
                    "scores": {
                        key: round(value, 4)
                        for key, value in category_scores.items()
                    },
                    "embedding_space": actual_space,
                    "score_semantics": "uncalibrated Nomic v1.5 cosine similarity; not a probability",
                },
                "embedding_work": dict(embedding_work),
            }
    except Exception as exc:
        for index in active_indices:
            results[index] = {
                "status": "router_unavailable",
                "intent": "uncertain",
                "reason_code": type(exc).__name__,
                "score_semantics": "unavailable; do not intercept the user's response",
                "uncertainty_signal_candidate": False,
                "uncertainty_router_reason": "router_unavailable",
                "continuing_commitment_candidate": False,
                "commitment_router_reason": "router_unavailable",
                "durable_memory_opt_out": False,
                "durable_memory_opt_in": False,
                "durable_memory_opt_out_similarity": None,
                "durable_memory_opt_in_similarity": None,
                "durable_memory_opt_in_margin": None,
                "durable_memory_default_similarity": None,
                "durable_memory_opt_out_margin": None,
                "durable_memory_scope_status": "router_unavailable",
                "communicative_posture": {
                    "status": "unavailable", "stance": "uncertain",
                    "source": "router_unavailable",
                    "score_semantics": "unavailable; no posture inferred",
                },
                "embedding_work": dict(embedding_work),
            }
    return [item for item in results if item is not None]


def classify_memory_profile_intent(user_text: str, *, embedder=None) -> dict[str, Any]:
    """Classify one input through the batched, cross-lingual semantic router."""
    return classify_memory_profile_intents([user_text], embedder=embedder)[0]


def warm_memory_profile_router(*, embedder=None) -> dict[str, Any]:
    """Build the semantic router's prototype centroids before chat is ready.

    The synthetic probe is classified and discarded; it is never supplied to
    memory learning, conversation history, or user-profile persistence.
    """
    if embedder is None:
        from utils.shared_embedder import get_quality_embedder
        embedder = get_quality_embedder()
    cache_hint = str(
        getattr(embedder, "embedding_space_id", "")
        or getattr(embedder, "model_name", "")
    )
    with _MEMORY_PROFILE_ROUTER_LOCK:
        already_ready = cache_hint in _MEMORY_PROFILE_ROUTER_CENTROIDS
    if already_ready:
        return {"status": "already_warm", "embedding_space": cache_hint}

    result = classify_memory_profile_intent(
        "Semantic router initialization probe; no user or history content.",
        embedder=embedder,
    )
    with _MEMORY_PROFILE_ROUTER_LOCK:
        ready = cache_hint in _MEMORY_PROFILE_ROUTER_CENTROIDS
    return {
        "status": "warmed" if ready else "unavailable",
        "embedding_space": cache_hint,
        "embedding_work": result.get("embedding_work", {}),
        "reason_code": None if ready else str(result.get("reason_code") or "centroids_not_built"),
    }


def classify_memory_source_roles(user_texts, *, embedder=None) -> list[dict[str, Any]]:
    """Separate historical user statements from requests to retrieve history.

    This answers a different question from ``classify_memory_profile_intents``:
    topic intent (history/profile/general) must not decide whether a persisted
    user-authored utterance is a source. Source role is estimated semantically
    with Nomic v1.5; ambiguous or unavailable results remain explicit instead
    of being silently treated as either role. Scores are similarities, not
    probabilities.
    """
    texts = [" ".join(str(value or "").split()) for value in user_texts]
    if not texts:
        return []
    results: list[dict[str, Any] | None] = [
        ({"status": "empty_input", "role": "uncertain", "reason_code": "empty_input"}
         if not text else None)
        for text in texts
    ]
    active_indices = [index for index, text in enumerate(texts) if text]
    if not active_indices:
        return [item for item in results if item is not None]
    try:
        if embedder is None:
            from utils.shared_embedder import get_quality_embedder
            embedder = get_quality_embedder()
        encoder = getattr(embedder, "encode_interactive_with_metadata", None)
        if not callable(encoder):
            raise RuntimeError("interactive quality embedding unavailable")
        cache_hint = str(
            getattr(embedder, "embedding_space_id", "")
            or getattr(embedder, "model_name", "")
        )
        with _MEMORY_SOURCE_ROLE_LOCK:
            cached = _MEMORY_SOURCE_ROLE_CENTROIDS.get(cache_hint)
        if cached is None:
            vectors, space_id = encoder([
                *_USER_SOURCE_STATEMENT_EXAMPLES,
                *_HISTORICAL_RECALL_REQUEST_EXAMPLES,
                *(texts[index] for index in active_indices),
            ])
            import numpy as np
            matrix = np.asarray(vectors, dtype="float64")
            source_count = len(_USER_SOURCE_STATEMENT_EXAMPLES)
            request_count = len(_HISTORICAL_RECALL_REQUEST_EXAMPLES)
            expected_rows = source_count + request_count + len(active_indices)
            if matrix.ndim != 2 or matrix.shape[0] != expected_rows or not np.isfinite(matrix).all():
                raise ValueError("memory source-role router received invalid embeddings")
            if not str(space_id).endswith(":text-embedding-nomic-embed-text-v1.5"):
                raise RuntimeError("memory source-role thresholds require Nomic v1.5")
            normalized = matrix / np.maximum(
                np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12
            )

            def centroid(rows):
                value = rows.mean(axis=0)
                return value / max(float(np.linalg.norm(value)), 1e-12)

            source_center = centroid(normalized[:source_count])
            request_center = centroid(normalized[source_count:source_count + request_count])
            with _MEMORY_SOURCE_ROLE_LOCK:
                _MEMORY_SOURCE_ROLE_CENTROIDS[str(space_id)] = (
                    source_center, request_center,
                )
            queries = normalized[source_count + request_count:]
            actual_space = str(space_id)
        else:
            source_center, request_center = cached
            vectors, actual_space = encoder([texts[index] for index in active_indices])
            import numpy as np
            queries = np.asarray(vectors, dtype="float64")
            if (
                queries.ndim != 2
                or queries.shape != (len(active_indices), source_center.size)
                or not np.isfinite(queries).all()
            ):
                raise ValueError("memory source-role query vector is incompatible")
            queries /= np.maximum(
                np.linalg.norm(queries, axis=1, keepdims=True), 1e-12
            )

        for index, query in zip(active_indices, queries):
            source_score = float(query @ source_center)
            request_score = float(query @ request_center)
            margin = source_score - request_score
            if (
                source_score >= _MEMORY_SOURCE_ROLE_MIN_SIMILARITY
                and margin >= _MEMORY_SOURCE_ROLE_MIN_MARGIN
            ):
                role = "user_source_statement"
            elif (
                request_score >= _MEMORY_SOURCE_ROLE_MIN_SIMILARITY
                and margin <= -_MEMORY_SOURCE_ROLE_MIN_MARGIN
            ):
                role = "historical_retrieval_request"
            else:
                role = "uncertain"
            results[index] = {
                "status": "classified" if role != "uncertain" else "uncertain",
                "role": role,
                "source_similarity": round(source_score, 4),
                "request_similarity": round(request_score, 4),
                "margin": round(margin, 4),
                "embedding_space": actual_space,
                "score_semantics": "uncalibrated Nomic v1.5 cosine similarity; not a probability",
            }
    except Exception as exc:
        for index in active_indices:
            results[index] = {
                "status": "router_unavailable",
                "role": "uncertain",
                "reason_code": type(exc).__name__,
                "score_semantics": "unavailable; no source-role claim",
            }
    return [item for item in results if item is not None]


def classify_exact_value_recall_targets(user_texts, *, embedder=None) -> list[dict[str, Any]]:
    """Classify exact-value vs general historical recall using Nomic semantics.

    This distinguishes a request for a literal identifier/value from a request
    for a broader historical statement. It is used to require a value-bearing
    source for the former; it does not decide which source is true.
    """
    texts = [" ".join(str(value or "").split()) for value in user_texts]
    if not texts:
        return []
    results: list[dict[str, Any] | None] = [
        ({"status": "empty_input", "kind": "uncertain"} if not text else None)
        for text in texts
    ]
    active_indices = [index for index, text in enumerate(texts) if text]
    if not active_indices:
        return [item for item in results if item is not None]
    try:
        if embedder is None:
            from utils.shared_embedder import get_quality_embedder
            embedder = get_quality_embedder()
        encoder = getattr(embedder, "encode_interactive_with_metadata", None)
        if not callable(encoder):
            raise RuntimeError("interactive quality embedding unavailable")
        space_hint = str(
            getattr(embedder, "embedding_space_id", "")
            or getattr(embedder, "model_name", "")
        )
        with _EXACT_VALUE_RECALL_ROUTER_LOCK:
            cached = _EXACT_VALUE_RECALL_CENTROIDS.get(space_hint)
        if cached is None:
            vectors, space_id = encoder([
                *_EXACT_VALUE_RECALL_TARGET_EXAMPLES,
                *_GENERAL_HISTORY_RECALL_TARGET_EXAMPLES,
                *(texts[index] for index in active_indices),
            ])
            import numpy as np
            matrix = np.asarray(vectors, dtype="float64")
            positive_count = len(_EXACT_VALUE_RECALL_TARGET_EXAMPLES)
            negative_count = len(_GENERAL_HISTORY_RECALL_TARGET_EXAMPLES)
            expected = positive_count + negative_count + len(active_indices)
            if matrix.ndim != 2 or matrix.shape[0] != expected or not np.isfinite(matrix).all():
                raise ValueError("exact-value recall router received invalid embeddings")
            if not str(space_id).endswith(":text-embedding-nomic-embed-text-v1.5"):
                raise RuntimeError("exact-value recall thresholds require Nomic v1.5")
            normalized = matrix / np.maximum(
                np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12,
            )
            positive = normalized[:positive_count].mean(axis=0)
            positive /= max(float(np.linalg.norm(positive)), 1e-12)
            negative = normalized[positive_count:positive_count + negative_count].mean(axis=0)
            negative /= max(float(np.linalg.norm(negative)), 1e-12)
            cache_key = str(space_id)
            with _EXACT_VALUE_RECALL_ROUTER_LOCK:
                _EXACT_VALUE_RECALL_CENTROIDS[cache_key] = (positive, negative)
            queries = normalized[positive_count + negative_count:]
            actual_space = cache_key
        else:
            positive, negative = cached
            vectors, actual_space = encoder([texts[index] for index in active_indices])
            import numpy as np
            queries = np.asarray(vectors, dtype="float64")
            if queries.ndim != 2 or queries.shape != (len(active_indices), positive.size) or not np.isfinite(queries).all():
                raise ValueError("exact-value recall query vector is incompatible")
            queries /= np.maximum(np.linalg.norm(queries, axis=1, keepdims=True), 1e-12)
        for index, query in zip(active_indices, queries):
            exact_score = float(query @ positive)
            general_score = float(query @ negative)
            margin = exact_score - general_score
            if exact_score >= 0.66 and margin >= 0.035:
                kind, status = "exact_value", "classified"
            elif general_score >= 0.66 and margin <= -0.035:
                kind, status = "general_history", "classified"
            else:
                kind, status = "uncertain", "uncertain"
            results[index] = {
                "status": status,
                "kind": kind,
                "exact_value_similarity": round(exact_score, 4),
                "general_history_similarity": round(general_score, 4),
                "margin": round(margin, 4),
                "embedding_space": str(actual_space),
                "score_semantics": "uncalibrated Nomic v1.5 cosine similarity; not a probability",
            }
    except Exception as exc:
        for index in active_indices:
            results[index] = {
                "status": "router_unavailable",
                "kind": "uncertain",
                "reason_code": type(exc).__name__,
                "score_semantics": "unavailable; no exact-value intent inferred",
            }
    return [item for item in results if item is not None]


def recall_target_supports_extractive_source(target: object) -> bool:
    """Whether the requested answer has a shape that permits exact extraction.

    General-history requests need interpretation of one or more retrieved
    passages. Retrieval similarity alone cannot prove that a whole passage
    answers the question, so those requests are routed to primary generation
    with source-bounded evidence instead.
    """
    return bool(
        isinstance(target, dict)
        and target.get("status") == "classified"
        and target.get("kind") == "exact_value"
    )


def recall_target_allows_verbatim_message_fallback(target: object) -> bool:
    """No target class may replace answer validation with a whole-message fallback.

    Exact-value extraction has its own literal and provenance checks. Other
    requests need interpretation of source-bounded evidence by generation.
    """
    return False


def is_explicit_named_profile_query(
    user_text: str, *, intent_result: dict[str, Any] | None = None, embedder=None,
) -> bool:
    """Return true only for a confident semantic named-profile lookup."""
    result = intent_result or classify_memory_profile_intent(user_text, embedder=embedder)
    subject = result.get("profile_subject")
    return (
        result.get("intent") == "profile_lookup"
        and isinstance(subject, dict)
        and subject.get("subject") == "user"
        and subject.get("status") == "classified"
    )


def is_assistant_self_profile_query(intent_result: object) -> bool:
    """Whether semantic routing identifies Lumina as a profile's subject.

    This is used to keep the human's stored profile out of self-description
    turns, even when the broad profile-intent centroid also scores highly.
    """
    if not isinstance(intent_result, dict):
        return False
    subject = intent_result.get("profile_subject")
    return bool(
        isinstance(subject, dict)
        and subject.get("subject") == "assistant"
        and subject.get("status") == "classified"
    )


def classify_profile_fact_scope(user_text: str, *, embedder=None) -> dict[str, Any]:
    """Semantically select a requested profile category; uncertainty includes all.

    The scope affects which provenance-backed facts are displayed, never which
    facts are considered true. An uncertain or unavailable classifier returns
    ``all`` so it cannot silently hide relevant categories.
    """
    result = classify_memory_profile_intent(user_text, embedder=embedder)
    scope = result.get("profile_fact_scope")
    if isinstance(scope, dict):
        return scope
    return {
        "scope": "all",
        "status": "router_unavailable_includes_all",
        "reason_code": str(result.get("reason_code") or result.get("status") or "unavailable"),
        "score_semantics": "unavailable; include all provenance-backed categories",
    }


def render_explicit_profile_facts(
    facts: list[dict], user_text: str, *, requested_categories=None,
    query_shape: str = "broad_summary", embedder=None, response_language: str = "auto",
) -> dict[str, object]:
    """Render a direct answer from provenance-backed profile values only."""
    text = str(user_text or "").casefold()
    language = str(response_language or "auto").casefold().replace("_", "-").strip()
    french = language.startswith("fr") or (
        language in {"", "auto"}
        and bool(
            re.search(r"\b(?:mon|ma|notre|votre|quelle|quelles|selon|enregistr[eé])\b", text)
            or re.search(r"[àâçéèêëîïôùûüÿœ]", text)
        )
    )
    selected_categories = (
        {str(value) for value in requested_categories}
        if requested_categories is not None else None
    )
    eligible = [
        item for item in facts
        if isinstance(item, dict)
        and isinstance(item.get("value"), str)
        and item.get("category") in {"preference", "dislike", "interest", "characteristic"}
        and (selected_categories is None or item.get("category") in selected_categories)
    ]
    match_status = "not_applicable"
    top_similarity = None
    match_margin = None
    ambiguous = False
    # An uncertain query shape must not expand a targeted question into a full
    # profile dump. Only a confidently broad request may render every fact.
    if query_shape != "broad_summary":
        if eligible:
            try:
                if embedder is None:
                    from utils.shared_embedder import get_quality_embedder
                    embedder = get_quality_embedder()
                encoder = getattr(embedder, "encode_interactive_with_metadata", None)
                if not callable(encoder):
                    raise RuntimeError("interactive quality embedding unavailable")
                fact_texts = [
                    template.format(value=item["value"])
                    for item in eligible
                    for template in _PROFILE_FACT_MATCH_TEXT_TEMPLATES[item["category"]]
                ]
                vectors, embedding_space = encoder([str(user_text), *fact_texts])
                import numpy as np
                matrix = np.asarray(vectors, dtype="float64")
                templates_per_fact = len(next(iter(_PROFILE_FACT_MATCH_TEXT_TEMPLATES.values())))
                expected_fact_rows = len(eligible) * templates_per_fact
                if (
                    matrix.ndim != 2
                    or matrix.shape[0] != expected_fact_rows + 1
                    or not np.isfinite(matrix).all()
                    or not str(embedding_space).endswith(
                        ":text-embedding-nomic-embed-text-v1.5"
                    )
                ):
                    raise ValueError("profile fact retrieval received incompatible embeddings")
                matrix /= np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
                representation_scores = matrix[1:] @ matrix[0]
                # A single storage label such as "preference: ..." can be
                # semantically weaker than the user's natural question. Score
                # several neutral renderings of the same sourced fact, then
                # rank facts by their best rendering. This changes no stored
                # value and still requires the same score and separation gates.
                scores = representation_scores.reshape(
                    len(eligible), templates_per_fact
                ).max(axis=1)
                ranked = np.argsort(scores)[::-1]
                best_index = int(ranked[0])
                top_similarity = float(scores[best_index])
                match_margin = (
                    top_similarity - float(scores[int(ranked[1])])
                    if len(ranked) > 1 else 1.0
                )
                if (
                    top_similarity >= _PROFILE_FACT_MATCH_MIN_SIMILARITY
                    and match_margin >= _PROFILE_FACT_MATCH_MIN_MARGIN
                ):
                    eligible = [eligible[best_index]]
                    match_status = "matched_provenanced_fact"
                else:
                    # An uncertain semantic rank is not evidence that the
                    # profile has no matching facts. Preserve the sourced
                    # candidates and report the ambiguity instead of handing
                    # them to unconstrained generation.
                    ambiguous = True
                    match_status = "ambiguous_provenanced_candidates"
            except Exception as exc:
                # If the semantic service is unavailable, keep the scoped
                # source records visible and state that no unique match can
                # be established. Never turn an embedding outage into either
                # a false "no fact" claim or an unrestricted LLM inference.
                ambiguous = True
                match_status = f"fact_match_unavailable:{type(exc).__name__}"
        else:
            match_status = "no_facts_in_requested_scope"
    if not eligible:
        answer = (
            "Le profil utilisateur nommé ne contient aucun fait explicite, sourcé par l’utilisateur, qui corresponde à cette demande."
            if french else
            "The named user profile contains no explicit user-sourced fact that matches this request."
        )
        return {
            "answer": answer, "fact_count": 0, "categories": [],
            "status": "empty", "match_status": match_status,
            "top_similarity": round(top_similarity, 4) if top_similarity is not None else None,
            "match_margin": round(match_margin, 4) if match_margin is not None else None,
            "selected_refs": [],
        }

    # Provenance alone does not establish relevance. If semantic matching is
    # uncertain (or the embedder is unavailable), do not turn every fact in
    # the requested category into an answer to a targeted question. Keep the
    # source records intact and ask for a narrower query instead.
    if ambiguous:
        answer = (
            "Je ne peux pas isoler de façon fiable les faits du profil qui répondent à cette question. Peux-tu préciser ce que tu veux retrouver ?"
            if french else
            "I can’t reliably isolate which profile facts answer this question. Could you narrow down what you want me to retrieve?"
        )
        return {
            "answer": answer,
            "fact_count": 0,
            "candidate_count": len(eligible),
            "categories": [],
            "status": "clarification_required",
            "match_status": match_status,
            "top_similarity": round(top_similarity, 4) if top_similarity is not None else None,
            "match_margin": round(match_margin, 4) if match_margin is not None else None,
            "selected_refs": [],
        }

    labels = {
        "preference": "préférence" if french else "preference",
        "dislike": "aversion" if french else "dislike",
        "interest": "centre d’intérêt" if french else "interest",
        "characteristic": "caractéristique" if french else "characteristic",
    }
    grouped: dict[str, list[str]] = {}
    for item in eligible:
        grouped.setdefault(str(item["category"]), []).append(str(item["value"]))
    details = [
        f"{labels[category]}: " + "; ".join(values)
        for category, values in grouped.items()
    ]
    answer = (
        "Dans le profil utilisateur nommé, les faits explicitement enregistrés sont : "
        + ". ".join(details) + "."
        if french else
        "The explicitly recorded facts in the named user profile are: "
        + ". ".join(details) + "."
    )
    return {
        "answer": answer,
        "fact_count": len(eligible),
        "categories": sorted(grouped),
        "status": "rendered_from_provenance_backed_profile",
        "match_status": match_status,
        "top_similarity": round(top_similarity, 4) if top_similarity is not None else None,
        "match_margin": round(match_margin, 4) if match_margin is not None else None,
        "selected_refs": sorted({
            str(item.get("source_sha256")) for item in eligible
            if item.get("source_sha256")
        }),
    }


def has_explicit_profile_learning_opt_out(user_text: str) -> bool:
    """Recognize an explicit request not to add this turn to a user profile."""
    text = " ".join(str(user_text or "").split())
    return any(pattern.search(text) for pattern in _PROFILE_LEARNING_OPTOUT_PATTERNS)


def update_behavioral_user_profile(
    world_model: Any,
    *,
    user_id: str,
    user_text: str,
    response: str,
    emotion: str,
    human_interaction: bool,
    learn_semantic_profile: bool = False,
    durable_memory_allowed: bool = True,
) -> dict:
    """Update a human profile and return a safe receipt; never learn from peer turns."""
    if not human_interaction:
        return {"status": "skipped_by_scope", "changed": False}
    if not durable_memory_allowed:
        return {
            "status": "skipped_by_scope",
            "changed": False,
            "persisted": False,
            "learning_scope": "ephemeral_only",
            "extracted_count": 0,
            "categories_updated": [],
        }
    if has_explicit_profile_learning_opt_out(user_text):
        return {
            "status": "skipped_explicit_opt_out",
            "changed": False,
            "persisted": False,
            "learning_scope": "none",
            "extracted_count": 0,
            "categories_updated": [],
        }
    if world_model is None or not callable(getattr(world_model, "update_from_interaction", None)):
        return {"status": "unavailable", "changed": False}
    try:
        update_with_receipt = getattr(
            world_model, "update_from_interaction_with_receipt", None,
        )
        if callable(update_with_receipt):
            profile, update_receipt = update_with_receipt(
                user_id=user_id,
                user_text=user_text,
                response=response,
                emotion=emotion,
                learn_semantic_profile=learn_semantic_profile,
            )
            update_receipt = update_receipt if isinstance(update_receipt, dict) else {}
            if profile is None:
                return {
                    **update_receipt,
                    "status": "persistence_failed",
                    "changed": True,
                    "persisted": False,
                }
            return {
                **update_receipt,
                "status": "updated",
                "changed": True,
                "persisted": True,
                "learning_scope": update_receipt.get("learning_scope"),
                "interaction_count": getattr(profile, "interaction_count", None),
            }

        profile = world_model.update_from_interaction(
            user_id=user_id, user_text=user_text,
            response=response, emotion=emotion,
        )
        if profile is None:
            return {
                "status": "persistence_failed",
                "changed": True,
                "persisted": False,
            }
        return {
            "status": "updated" if profile is not None else "no_profile_returned",
            "changed": profile is not None,
            "persisted": True,
            "interaction_count": getattr(profile, "interaction_count", None),
        }
    except Exception as exc:
        return {"status": "failed", "changed": False, "error_type": type(exc).__name__}
