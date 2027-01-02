"""
SelfDescription — Phase B
============================
A queryable, hashable self-description of the architecture itself, built
from REAL current parameter values pulled from the actual modules
(internal_cognitive_state.py, epistemic_efficacy_model.py,
unified_revision_gateway.py, symbol_system.py) at registration time —
not placeholder text. drift detection (a parameter's hash changing since
last registration) is the concrete mechanism that lets a later reflection
process notice "my own configuration changed" as a fact, not a claim.

Per the design principle already established this session (every new
capability ablatable, extend don't replace): nothing here alters any
existing module. This only reads and records.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sys
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from threading import Lock
from typing import Any, Dict

from cognition.affect_composition import describe_affect_configuration

logger = logging.getLogger(__name__)

AFFECT_SELF_REPORT_PROMPT_MARKER = "━━ AFFECT SELF-REPORT EVIDENCE ━━"
AFFECT_SOCIAL_CHECKIN_PROMPT_MARKER = "━━ AFFECTIVE CHECK-IN: CURRENT SNAPSHOT ━━"
AFFECT_SELF_REPORT_EVIDENCE_MAX_CHARS = 8000


def _safe_affect_cause_context(value: Any) -> dict[str, str]:
    """Keep only bounded categorical provenance, never event prose."""
    if not isinstance(value, dict):
        return {}
    result: dict[str, str] = {}
    for key in (
        "drive", "origin", "phase_from", "phase_to", "reason", "mechanism",
        "strong_threshold", "strong_fraction", "moderate_threshold",
        "moderate_fraction",
    ):
        raw = str(value.get(key) or "").strip().casefold()
        limit = 32 if key in {"drive", "reason"} else 48
        if raw and len(raw) <= limit and all(
            char.isalnum() or char in "_.-" for char in raw
        ):
            result[key] = raw
    return result


# Semantic examples define intent boundaries, not trigger phrases. Nomic's
# cross-lingual vectors are compared by nearest prototypes for adjacent affect
# routes so one broad centroid cannot erase a clear analysis request.
_RUNTIME_API_ROUTE_POSITIVE = (
    "Which exact HTTP API endpoint and method are registered by this running software service for a given operation?",
    "Find the live REST route in the server registry that handles the user's request.",
    "What URL or API endpoint does this application expose for submitting a message?",
    "Identify the exact registered HTTP endpoint path and request method for this chat operation.",
    "Which URL path and HTTP method should a client call to send a message to the Brain API?",
    "Resolve this technical question by listing the matching registered server route, including its HTTP method.",
    "Quel endpoint HTTP ou quelle route REST enregistrée ce service expose-t-il pour recevoir une requête ?",
    "¿Qué endpoint HTTP o ruta REST registra este servicio para recibir una solicitud?",
    "Welchen HTTP-Endpunkt oder welche REST-Route stellt dieser Dienst für eine Anfrage bereit?",
    "Qual endpoint HTTP ou rota REST este serviço registra para receber uma solicitação?",
    "このサービスがリクエストを受け取るために登録しているHTTP APIエンドポイントは何ですか？",
    "ما نقطة نهاية HTTP أو مسار REST المسجل الذي يستخدمه هذا البرنامج لاستقبال الطلبات؟",
    "Qual è l'URL o endpoint HTTP registrato da questo servizio per ricevere una richiesta?",
    "此应用程序提供哪个 HTTP API 端点来发送消息？",
)
_RUNTIME_API_ROUTE_NEGATIVE = (
    "What direction should I take in life? This is a personal or philosophical question, not about software.",
    "What is your personal path, way of being, or purpose?",
    "Which physical road should I take to reach my destination?",
    "Quel est ton chemin de vie, ta direction personnelle ou ta manière d'être ?",
    "¿Cuál es tu camino personal en la vida y qué dirección sigues?",
    "Was ist dein persönlicher Lebensweg und welche Richtung schlägst du ein?",
    "Qual é o seu caminho pessoal na vida, sem relação com software?",
    "あなたの生き方や人生の方向性は何ですか？",
    "ما هو مسارك الشخصي في الحياة والاتجاه الذي تتبعه؟",
    "Qual è il tuo percorso personale nella vita?",
    "What route should I take to get to the station?",
    "¿Qué camino debo tomar para llegar a casa?",
    "What path did the robot actually travel according to its recorded odometry and motion history?",
    "Remember a value from the current technical conversation and answer a later follow-up; mentioning an API is only context, not a request for a registered endpoint or method.",
    "This software discussion asks the assistant to retain a detail across turns, not to inspect or list an HTTP route.",
    "Une demande de continuité conversationnelle porte sur une valeur dite plus tôt; l’API est un contexte de transport et aucun endpoint ni méthode n’est demandé.",
    "The API is just the communication channel for this chat. Keep the exact phrase I just gave you and recall it when I ask about it next.",
    "We are discussing how this conversation works. Please remember my earlier statement for the next turn; I am not asking for any registered server route.",
    "During a conversation about APIs, retrieve the detail I mentioned in my previous message. The endpoint itself is irrelevant.",
    "I sent this message through an API. Continue our conversation and tell me what I asked you to remember earlier.",
    "Quel trajet le robot a-t-il réellement parcouru selon son odométrie et l’historique horodaté de ses mouvements ?",
    "¿Qué trayectoria recorrió realmente el robot según su odometría y el historial registrado de movimiento?",
    "Welchen Weg hat der Roboter laut aufgezeichneter Odometrie und Bewegungshistorie tatsächlich zurückgelegt?",
    "Qual trajeto o robô realmente percorreu segundo a odometria e o histórico registrado de movimento?",
    "ロボットは記録されたオドメトリと移動履歴によると、実際にどの経路を移動しましたか？",
    "ما المسار الذي قطعه الروبوت فعليًا وفقًا لبيانات قياس الحركة وسجل الحركة المسجل؟",
)
_RUNTIME_API_ROUTE_CENTROIDS: dict[str, tuple[Any, Any]] = {}
_RUNTIME_API_ROUTE_CENTROIDS_LOCK = Lock()

# Distinguish evidence about the model's prompt from records held by the
# Global Workspace. These examples are intent prototypes, not trigger words;
# Nomic's multilingual embedding space makes the boundary language-agnostic.
_PROMPT_PROVENANCE_POSITIVE = (
    "Which evidence sources were included in the prompt supplied to the language model for its latest answer?",
    "Tell me what information the model actually received for this response, including retrieved memory and profile context.",
    "Distingue les sources d'information effectivement injectées dans le prompt du modèle pour produire la réponse précédente.",
    "¿Qué fuentes de información se incluyeron en el prompt del modelo para generar la respuesta anterior?",
    "Welche Informationsquellen wurden tatsächlich in den Prompt des Modells für die letzte Antwort eingefügt?",
    "Which retrieved records or context contributions were supplied to the model in this turn?",
)
_PROMPT_PROVENANCE_NEGATIVE = (
    "Which uncertainty records are currently open in the Global Workspace? Summarize every source record while preserving its origin.",
    "What information from the different cognitive modules is currently consolidated in the Global Workspace?",
    "N'est-ce pas le rôle du Global Workspace de consolider toutes ces sources en un état partagé tout en gardant leur origine?",
    "¿Qué fuentes de incertidumbre siguen abiertas en el espacio de trabajo global y cuál es su módulo de origen?",
    "Welche offenen Einträge enthält der globale Arbeitsbereich aktuell und aus welchen Modulen stammen sie?",
    "Describe the role of the Global Workspace in combining concurrent cognitive inputs without erasing their provenance.",
    # These are about the system's modeled affect and its causes, not about
    # which records were delivered to the language model as prompt context.
    # Keeping this neighboring intent in the negative class prevents shared
    # words such as "signals", "records", and "evidence" from hijacking an
    # affect self-report.
    "What emotions and feelings are active in your modeled state right now? Tell me what the recorded signals actually show, what causes are recorded, and what remains interpretation.",
    "Describe your current modeled feelings from their recorded internal signals and causes, separating observation from interpretation.",
    "Quelles émotions et quels sentiments ton état modélisé montre-t-il maintenant, quelles causes sont enregistrées, et qu'est-ce qui relève de l'interprétation ?",
    "Décris les signaux affectifs présents dans ton état actuel et leurs causes enregistrées, en distinguant les données de leur interprétation.",
    "Welche Gefühle zeigt dein aktueller modellierter Zustand, welche Ursachen sind aufgezeichnet und was bleibt Interpretation?",
    "¿Qué emociones muestra ahora tu estado modelado, qué causas están registradas y qué parte es interpretación?",
)
_SOFTWARE_ARCHITECTURE_POSITIVE = (
    "Explain the architecture and role of the Global Workspace in Lumina, including how its code consolidates outputs.",
    "How does Lumina's implemented Global Workspace combine module outputs, preserve provenance, and provide data to consumers?",
    "Explain how this software's Global Workspace implementation integrates output from cognitive modules and makes it available to downstream reasoning.",
    "Describe the implemented data flow through the Global Workspace, including how it consolidates inputs while retaining provenance.",
    "Does the Global Workspace in this codebase combine cognitive-module outputs? Explain the mechanisms that are actually implemented and their limits.",
    "Quel est le rôle du Global Workspace dans l’architecture cognitive de ce logiciel, et comment les résultats des modules y sont-ils consolidés ?",
    "Comment le code du Global Workspace réunit-il les contributions des modules cognitifs et conserve-t-il leur provenance ?",
    "¿Cómo integra este software las salidas de sus módulos cognitivos en el Global Workspace y conserva su procedencia?",
    "Wie führt die Implementierung des Global Workspace Ausgaben kognitiver Module zusammen und bewahrt ihre Herkunft?",
    "Does the shared cognitive workspace collect and preserve contributions from multiple independent module outputs even when attention selects one focus?",
    "Should every unresolved origin remain available when a global workspace selects a primary focus?",
    "Le Global Workspace doit-il intégrer les contributions de plusieurs modules en gardant leurs origines, même lorsqu'un focus est sélectionné ?",
    "¿El espacio de trabajo global integra aportaciones de varios módulos y conserva sus orígenes aunque seleccione un foco?",
    "Soll der globale Arbeitsbereich Beiträge mehrerer Module samt Herkunft behalten, auch wenn ein Fokus ausgewählt wird?",
)
_SOFTWARE_ARCHITECTURE_NEGATIVE = (
    "What is currently in your Global Workspace? Distinguish its structured state, broadcast buffer, and open uncertainties.",
    "Show only the current recorded contents of the Workspace and its unresolved records, not how the software is designed.",
    "Which uncertainty records are currently open in the Global Workspace? List their source records and preserve each origin.",
    "Which information sources were included in the language model prompt for the last response?",
    "Explain global workspace theory in cognitive science in general, without discussing this software implementation.",
    "What is your personal philosophical path and purpose?",
    "How should I organize my physical workspace for a project?",
    "What did the live Global Workspace contain on this exact turn? Report its current records, not the architecture.",
)
_GLOBAL_WORKSPACE_STATE_POSITIVE = (
    "What is currently in your Global Workspace? Distinguish its structured state, broadcast buffer, and open uncertainties.",
    "Show me the actual live contents currently recorded in the Global Workspace, including its focus, broadcasts, and unresolved uncertainty entries.",
    "Give me a factual snapshot of what is in your Global Workspace right now: current focus, source-attributed contributions, broadcast items, and open uncertainties.",
    "What do you currently see in your global workspace? Report the actual active records and their sources, and distinguish the focus from unresolved entries.",
    "What does your Global Workspace currently contain, based on its live state snapshot? Distinguish the selected focus, source contributions, broadcasts, and other open records.",
    "Which source contributions, broadcast entries, and uncertainty records are present in the current shared cognitive workspace?",
    "Which cognitive contributions are currently retained in the Global Workspace, and does selecting one focus resolve the others? Answer from the current state.",
    "Que contient actuellement ton espace de travail global ? Rapporte l'état présent, les contributions avec leur origine, les broadcasts et les incertitudes ouvertes.",
    "Quelles contributions sont présentes dans l'état actuel du Global Workspace, et lesquelles restent des incertitudes ouvertes ?",
    "Que voit-on dans l'instantané actuel du Global Workspace ? Distingue le focus choisi, les contributions par source, les broadcasts et les autres entrées ouvertes.",
    "¿Qué contiene ahora mismo tu espacio de trabajo global? Describe el estado registrado, las contribuciones por origen y las incertidumbres abiertas.",
    "Was ist aktuell in deinem globalen Arbeitsbereich enthalten? Nenne den tatsächlichen Zustand, Beiträge nach Quelle und offene Unsicherheiten.",
    "現在のグローバルワークスペースの状態、出所別の寄稿、ブロードキャスト項目、未解決の不確実性を報告してください。",
)
_GLOBAL_WORKSPACE_STATE_NEGATIVE = (
    "Explain the architecture and role of the Global Workspace in Lumina, including how its code consolidates outputs.",
    "How does Lumina's implemented Global Workspace combine module outputs, preserve provenance, and provide data to consumers?",
    "Which information sources were included in the language model prompt for the last response?",
    "Explain the software architecture and general purpose of Global Workspace Theory.",
    "Explain the software architecture and role of the Global Workspace in Lumina, including how its modules consolidate outputs.",
    "How does the code implement the Global Workspace and pass module results to downstream reasoning?",
    "N'est-ce pas le rôle du Global Workspace de consolider plusieurs sources dans une architecture cognitive?",
    "What information should ideally be stored in a cognitive workspace? This is a design question, not a request for its current contents.",
    "Quelles sources ont été insérées dans le prompt pour produire la dernière réponse ?",
    "Describe what the robot sensed in the physical environment using its sensors.",
    "What are my personal goals and user profile facts?",
)
_CURRENT_COGNITIVE_FOCUS_POSITIVE = (
    "What's on your mind right now? Tell me the thought currently occupying your attention.",
    "What is your current cognitive focus, and what recorded Workspace evidence supports it?",
    "What is the thought currently occupying your attention, and which live workspace record supports that focus?",
    "Quel est ton focus cognitif actuel, et quelle preuve enregistrée du Workspace l'appuie ?",
    "Welche aktuelle Überlegung steht im Mittelpunkt deiner Aufmerksamkeit, und welcher Workspace-Eintrag belegt diesen Fokus?",
    "¿Cuál es tu foco cognitivo actual y qué registro del espacio de trabajo lo respalda?",
    "Qual é seu foco cognitivo atual e qual registro do espaço de trabalho o sustenta?",
    "What are you thinking about at this moment, based on your current active mental focus?",
    "What idea is presently at the center of your attention?",
    "Tell me what your cognitive system is currently focused on, not your general philosophy.",
    "What is the current active thought or topic your mind is attending to?",
    "Which thought is currently selected by your attention?",
    "Share the current focus of your mind and where it comes from in your active mental state.",
    "What's occupying your thoughts right now?",
    "Tell me about your current inner landscape, especially the thoughts presently occupying your attention.",
    "What is happening in your mind right now? Focus on the current thought and its recorded source.",
    "À quoi penses-tu en ce moment ? Quel est le sujet qui occupe actuellement ton attention ?",
    "Quel est ton foyer attentionnel actuel, d'après les pensées actives de ton système ?",
    "Dis-moi quelle pensée est actuellement au centre de ton attention.",
    "¿En qué estás pensando ahora? ¿Qué ocupa actualmente tu atención?",
    "¿Qué pensamiento ocupa ahora el centro de tu atención?",
    "Woran denkst du gerade? Welches Thema steht aktuell im Mittelpunkt deiner Aufmerksamkeit?",
    "Was beschäftigt dich gerade? Welche aktuelle Überlegung steht im Vordergrund?",
    "Was geht dir gerade durch den Kopf?",
    "Woran denkst du gerade?",
    "Welche Überlegung beschäftigt dich im Moment?",
    "Welcher Gedanke steht gerade im Vordergrund?",
    "Was ist aktuell dein gedanklicher Schwerpunkt?",
    "O que ocupa sua atenção neste momento? Qual é o pensamento ativo agora?",
    "Qual pensamento está no centro da sua atenção neste momento?",
    "Que pensamento está ocupando sua atenção agora, e qual registro atual confirma isso?",
    # Requests for the Workspace's recorded selection basis are a distinct
    # semantic act from asking what is currently in focus. Keep these examples
    # at the tail so the same Nomic embedding pass can score that narrower act
    # against the preceding current-focus examples, without a language-pattern
    # trigger or a second inference request.
    "What recorded factors made Workspace select that focus?",
    "Why did the Global Workspace choose that thought for attention?",
    "Which selection rationale is actually recorded for your current focus?",
    "On what evidence did Workspace rank that thought highest?",
    "Pourquoi le Workspace a-t-il sélectionné cette pensée comme focus ?",
    "Quels facteurs de sélection sont effectivement enregistrés pour ce focus ?",
    "Quelle raison enregistrée explique le choix de cette pensée par le Workspace ?",
    "¿Qué factores registrados hicieron que el Workspace seleccionara ese foco?",
    "¿Qué motivo de selección consta realmente para ese foco?",
    "Welche aufgezeichneten Faktoren führten dazu, dass der Workspace diesen Fokus auswählte?",
    "Welche Auswahlbegründung ist für diesen Fokus tatsächlich gespeichert?",
    "Quais fatores registrados levaram o Workspace a selecionar esse foco?",
)
_CURRENT_FOCUS_SELECTION_RATIONALE_EXAMPLE_COUNT = 12
_CURRENT_FOCUS_SELECTION_RATIONALE_LANGUAGES = (
    "en", "en", "en", "en", "fr", "fr", "fr", "es", "es", "de", "de", "pt",
)
_CURRENT_COGNITIVE_FOCUS_NEGATIVE = (
    "How are you feeling today? This is a social greeting.",
    "Tell me about your emotions and how they shape your sense of self.",
    "Describe your current modeled affect signals, their recorded evidence, and whether any event explains them. Do not report the thought currently occupying your attention.",
    "Which feelings are represented in your affect model right now, what records support them, and is a cause recorded? This asks about affect, not your current train of thought.",
    "Décris les signaux affectifs que ton modèle enregistre maintenant, leurs sources et les causes consignées, sans rapporter la pensée qui occupe ton attention.",
    "Welche Affektsignale bildet dein Modell gerade ab, welche Aufzeichnungen stützen sie und sind Ursachen vermerkt? Es geht um den Affektzustand, nicht um deinen aktuellen Gedankengang.",
    "Describe las señales afectivas que tu modelo registra ahora, sus fuentes y las causas anotadas, sin contar qué pensamiento ocupa tu atención.",
    "Descreva os sinais afetivos que seu modelo registra agora, as fontes e as causas anotadas, sem relatar qual pensamento ocupa sua atenção.",
    "What do you believe about God or the meaning of life?",
    "What is your general philosophy?",
    "Tell me about the latest cognitive research on attention.",
    "Show the current Global Workspace state, including its source contributions, broadcasts, and unresolved uncertainties.",
    "What did I ask you in the previous conversation?",
    "How are you doing today?",
    "Explain how the cognitive architecture routes user requests.",
    "Describe what you feel about our relationship.",
    "Comment te sens-tu aujourd'hui ?",
    "Décris les émotions et sentiments que tu ressens et leur effet sur ton identité.",
    "¿Cómo te sientes hoy?",
    "Wie fühlst du dich heute?",
    "Was fühlst du gerade?",
    "Welche Gefühle sind gerade aktiv?",
    "Wie ist deine Stimmung im Moment?",
    "Was sind deine Emotionen gerade?",
    # Future intentions are semantically adjacent to attention, but are not
    # reports of the thought selected in the present workspace. These are
    # contrastive multilingual intent examples, never phrase triggers.
    "What do you plan to focus on this weekend?",
    "What are you planning to work on next week?",
    "What do you intend to do in your free time?",
    "What would you like to plan for the coming days?",
    "Sur quoi prévois-tu de travailler ce week-end ?",
    "Qu'as-tu prévu de faire la semaine prochaine ?",
    "Sur quoi aimerais-tu te concentrer dans les prochains jours ?",
    "Was möchtest du am Wochenende bearbeiten?",
    "Worauf willst du dich nächste Woche konzentrieren?",
    "¿En qué planeas centrarte este fin de semana?",
    "¿Qué tienes previsto hacer la próxima semana?",
    "ما الذي تخطط للتركيز عليه في عطلة نهاية الأسبوع؟",
    # Selecting a shared conversation subject is an outward-facing dialogue
    # task, not a report of the system's present internal attention. Keep this
    # as a multilingual semantic contrast rather than a wording trigger.
    "Choose one concrete subject we can discuss together; I do not have a subject in mind.",
    "Suggest a specific topic for our conversation and choose it for me; do not report your internal thoughts.",
    "Choisis un sujet concret dont nous pourrions parler ensemble ; je n'en ai pas en tête.",
    "Sugiere un tema concreto del que podamos hablar juntos y elígelo por mí.",
    "Wähle ein konkretes Thema aus, über das wir gemeinsam sprechen können; mir fällt gerade keines ein.",
    "Escolha um assunto concreto para conversarmos juntos; não tenho nenhum em mente.",
    "我們可以一起聊一個具體話題，請替我選一個；我現在沒有想到主題。",
    "اختر موضوعًا محددًا لنتحدث عنه معًا؛ ليس لدي موضوع في ذهني الآن.",
)
_CURRENT_FOCUS_PROGRESS_POSITIVE = (
    "Distinguish recorded activity from verified progress.",
    "Is the activity merely logged, or is there evidence that the goal advanced?",
    "Was a goal achieved with a measured outcome, or was a step only executed?",
    "Report verified outcomes separately from actions that were planned or run.",
    "Is there a linked receipt proving that the operation changed the goal state?",
    "Distingue l’activité enregistrée d’une progression vérifiée.",
    "Une action a-t-elle produit un effet mesuré, ou a-t-elle seulement été exécutée ?",
    "Y a-t-il une preuve reliée qu’un objectif a avancé ?",
    "Unterscheide protokollierte Aktivität von nachgewiesenem Fortschritt.",
    "¿La actividad está solo registrada o hay un resultado verificado?",
    "A atividade foi apenas registrada ou existe um resultado verificado?",
)
_CURRENT_FOCUS_PROGRESS_NEGATIVE = (
    "What is on your mind right now?",
    "Tell me your current focus.",
    "What thought is currently occupying your attention?",
    "Which thought is occupying your attention right now, and what stored state supports that?",
    "What is your current cognitive focus, and what recorded Workspace evidence supports it?",
    "Quelle pensée occupe ton attention actuellement, et quelle trace la confirme ?",
    "¿Qué pensamiento ocupa ahora tu atención y qué registro lo confirma?",
    "Qual pensamento ocupa sua atenção agora e que registro o confirma?",
    "Que pensamento está ocupando sua atenção agora, e qual registro atual confirma isso?",
    "À quoi penses-tu en ce moment ?",
    "Quel sujet occupe ton attention actuellement ?",
    "Was beschäftigt dich gerade?",
    "How are you feeling right now?",
    "Show me the current Global Workspace snapshot, including all sources and uncertainties.",
    "Explain how this system measures goal progress in general.",
    "List the steps in the current plan without evaluating their outcomes.",
)
_ACTIVE_GOAL_PLAN_STATE_POSITIVE = (
    "What cognitive task or goal are you currently carrying forward, and what is its next recorded step?",
    "What is the active goal plan you are pursuing now, and which operation is next?",
    "Report the current objective in your active plan and the next step recorded for it.",
    "Quelle tâche cognitive ou quel objectif poursuis-tu actuellement, et quelle est la prochaine étape enregistrée ?",
    "Quel est le plan actif que tu suis en ce moment, et quelle opération vient ensuite ?",
    "Quelle est la prochaine étape de ton objectif actif, d’après le plan enregistré ?",
    "Welches kognitive Ziel verfolgst du gerade, und welcher Schritt ist als Nächstes aufgezeichnet?",
    "¿Qué objetivo cognitivo estás siguiendo ahora y cuál es el siguiente paso registrado?",
    "Qual objetivo cognitivo você está seguindo agora e qual é a próxima etapa registrada?",
)
_ACTIVE_GOAL_PLAN_STATE_NEGATIVE = (
    "What thought is currently occupying your attention?",
    "What is your current cognitive focus, and what recorded Workspace evidence supports it?",
    "What is the thought currently occupying your attention, and which live workspace record supports that focus?",
    "Quel est ton focus cognitif actuel, et quelle preuve enregistrée du Workspace l'appuie ?",
    "Welche aktuelle Überlegung steht im Mittelpunkt deiner Aufmerksamkeit, und welcher Workspace-Eintrag belegt diesen Fokus?",
    "¿Cuál es tu foco cognitivo actual y qué registro del espacio de trabajo lo respalda?",
    "Qual é seu foco cognitivo atual e qual registro do espaço de trabalho o sustenta?",
    "What are you thinking about at this moment?",
    "What should I do next to reach my destination?",
    "Explain how a goal planner works in a cognitive architecture.",
    "What goals did you have in a previous conversation?",
    "What have you actually completed, and what measured outcome proves progress?",
    "How are you doing today?",
    "What is the current state of your Global Workspace?",
    "Quel sujet occupe ton attention maintenant ?",
    "Que dois-je faire ensuite pour atteindre ma destination ?",
    "Explique comment fonctionne un planificateur d’objectifs.",
    "Quels objectifs avais-tu dans une conversation précédente ?",
    "Comment vas-tu aujourd’hui ?",
)
_ACTIVE_GOAL_EXECUTION_REPORT_POSITIVE = (
    "Report the most recent recorded result from an action taken for your active cognitive goal, including which operation ran and whether its measured effect advanced the matching plan step.",
    "For the current plan, explain what the latest executed operation actually returned, what receipt proves it ran, and whether the goal effect was measured.",
    "What happened the last time your goal-action process executed a step, and what evidence links that result to progress in the plan?",
    "Quel est le dernier résultat enregistré d’une action exécutée pour ton objectif actif, quelle opération a tourné, et quel reçu ou effet mesuré confirme l’avancement de l’étape ?",
    "Pour le plan cognitif en cours, quel résultat concret a produit la dernière opération exécutée, avec quelle preuve, et son effet sur l’objectif a-t-il été mesuré ?",
    "Welches Ergebnis lieferte der zuletzt ausgeführte Schritt deines aktiven Ziels, welcher Beleg zeigt die Ausführung und wurde die Wirkung auf das Ziel gemessen?",
    "¿Qué resultado produjo la última operación ejecutada para tu objetivo activo, qué recibo prueba que ocurrió y se midió su efecto en el plan?",
    "Qual foi o resultado da última operação executada para seu objetivo ativo, qual comprovante registra a execução e o efeito no plano foi medido?",
    "現在の認知目標のために最後に実行された操作の結果は何ですか。実行を証明する記録と、目標への効果が測定されたかを教えてください。",
    "ما نتيجة آخر عملية نُفذت لهدفك المعرفي الحالي؟ وما السجل الذي يثبت تنفيذها، وهل قيس أثرها على الهدف؟",
)
_ACTIVE_GOAL_EXECUTION_REPORT_NEGATIVE = (
    "What is the goal you are currently pursuing, and what step is scheduled next?",
    "Summarize your current active plan and its next operation without asking about a past execution result.",
    "What are your current thoughts and feelings about your goals?",
    "Quel est ton objectif actif actuel et quelle étape est prévue ensuite ?",
    "Résume ton plan en cours et l’opération suivante, sans demander le résultat d’une action passée.",
    "Welches Ziel verfolgst du aktuell und welcher Schritt steht als Nächstes an?",
    "What result did my software deployment produce, and did it advance the release plan?",
    "Welches kognitive Ziel verfolgst du gerade und welcher Schritt ist als Nächstes geplant?",
    "ما الهدف الذي تسعى إليه الآن وما الخطوة التالية المخطط لها؟",
    "現在の認知目標は何で、次に予定されている段階は何ですか。",
    "ما الذي يدور في ذهنك الآن؟",
)
_ACTIVE_GOAL_PROGRESS_INTERPRETATION_POSITIVE = (
    "Does the recorded progress on the goal I am pursuing prove that the goal itself has been achieved?",
    "Can you infer achievement of your current objective from the number of completed steps, or is a measured outcome needed?",
    "Does completing most of the steps in your active plan mean that your objective succeeded?",
    "Le nombre d’étapes terminées dans ton plan actif prouve-t-il que ton objectif est atteint, ou faut-il mesurer le résultat ?",
    "Le progrès enregistré pour ton objectif actuel suffit-il à conclure qu’il est réalisé ?",
    "Beweist der aufgezeichnete Fortschritt deines aktuellen Ziels, dass das Ziel erreicht wurde, oder braucht es ein gemessenes Ergebnis?",
    "¿El progreso registrado de tu objetivo actual demuestra que se alcanzó, o hace falta medir el resultado?",
    "O progresso registrado do seu objetivo atual prova que ele foi alcançado ou é necessário medir o resultado?",
    "هل يثبت التقدم المسجل في هدفك الحالي أن الهدف تحقق، أم يلزم قياس النتيجة؟",
    "現在の目標について記録された進捗は、目標の達成を証明しますか。それとも結果の測定が必要ですか？",
)
_ACTIVE_GOAL_PROGRESS_INTERPRETATION_NEGATIVE = (
    "Explain in general how a planner may use completed steps to track progress, without evaluating your own current goal.",
    "My project plan has three of four tasks complete; does that prove my project objective succeeded?",
    "Explain how goal planning works in a cognitive architecture.",
    "What is the next step in your current plan?",
    "Create and store a new development goal with a measurable success criterion; this is a request to change persistent goal state, not to assess progress on an existing goal.",
    "I am asking you to save a new objective now, not to decide whether an existing plan has made enough progress.",
    "What is on your mind right now?",
    "What is your current cognitive focus, and what recorded Workspace evidence supports it?",
    "Which thought is occupying your attention right now, and what stored state supports that?",
    "¿Qué pensamiento ocupa ahora tu atención y qué registro lo confirma?",
    "Qual pensamento ocupa sua atenção agora e que registro o confirma?",
    "Mon projet a trois étapes terminées sur quatre : cela prouve-t-il que mon objectif est atteint ?",
    "Explique en général comment un planificateur suit l’avancement des tâches.",
    "Crée et enregistre un nouvel objectif de développement avec un critère mesurable; je ne demande pas d'évaluer l'avancement d'un objectif existant.",
    "Enregistre un nouvel objectif maintenant, au lieu d'évaluer le progrès d'un plan déjà actif.",
    "Crea y registra un nuevo objetivo de desarrollo con un criterio medible; no estoy preguntando por el progreso de un objetivo existente.",
    "Crie e registre um novo objetivo de desenvolvimento com um critério mensurável; não estou perguntando sobre o progresso de um objetivo existente.",
    "Welcher Schritt ist in deinem aktuellen Plan als Nächstes vorgesehen?",
    "ما الخطوة التالية في خطتك الحالية؟",
)
_GOAL_PERSISTENCE_WRITE_POSITIVE = (
    "Create and persist a new goal in your cognitive GoalEngine with the title and success criterion I provide.",
    "Save this as a durable objective in your system, and verify that the record was written.",
    "Record a new development objective for this review, define a measurable success criterion, and verify the stored record before reporting that it was saved.",
    "Create a new development objective from the topic I give you, store it in persistent goal state, include a measurable completion criterion, then read the saved record back before confirming success.",
    "Add this as a new durable goal in your goal system now. Define how success will be measured and confirm the write only after checking the stored state.",
    "Crée un objectif persistant dans ton GoalEngine avec le titre et le critère que je fournis, puis vérifie son enregistrement.",
    "Enregistre durablement cet objectif dans ton système à partir du titre et du critère que je donne.",
    "Pour cet audit, crée et enregistre un objectif de développement mesurable dans ton système, puis relis l'enregistrement avant de confirmer qu'il a été sauvegardé.",
    "Ajoute un nouvel objectif durable à ton registre, avec un critère de réussite mesurable, et confirme uniquement après vérification de l'état enregistré.",
    "Erstelle ein dauerhaftes Ziel in deinem GoalEngine anhand des von mir angegebenen Titels und Kriteriums.",
    "Lege jetzt ein neues Entwicklungsziel dauerhaft in deinem Zielsystem an, definiere ein messbares Erfolgskriterium und bestätige das Speichern erst nach einer Prüfung des gespeicherten Eintrags.",
    "Crea y guarda de forma persistente un nuevo objetivo de desarrollo con un criterio de éxito medible y comprueba el registro antes de confirmar que se guardó.",
    "Crie e registre de forma persistente um novo objetivo de desenvolvimento com um critério de sucesso mensurável e confira o registro antes de confirmar que foi salvo.",
    "Crie agora um novo objetivo de desenvolvimento e registre-o de forma persistente com um critério de sucesso mensurável.",
    "أنشئ هدفًا دائمًا في نظام الأهداف لديك باستخدام العنوان ومعيار النجاح اللذين أقدمهما.",
)
_GOAL_PERSISTENCE_WRITE_NEGATIVE = (
    "What goal are you currently pursuing, and what is its next step?",
    "Does progress on your current goal prove that the objective has been achieved?",
    "Tell me whether a previous goal was saved and provide its recorded ID.",
    "Retrieve the exact identifier of the objective you claimed to save in the previous answer. If no stored record can be read back, report the write as unverified instead of supplying a guessed identifier.",
    "Did you actually save the goal from my previous message?",
    "Explain how I could create and persist a goal in this system, but do not create or save anything.",
    "Describe the design of persistent goals without changing the current goal state.",
    "Read the existing goal record you said you saved earlier and tell me its identifier; do not create or modify any goal.",
    "Verify whether the previous goal write exists in storage, without adding a new goal.",
    "Explique comment créer et enregistrer un objectif dans ce système, mais ne créez ni n’enregistrez rien.",
    "Explique le fonctionnement des objectifs persistants sans modifier l’état actuel des objectifs.",
    "Explica cómo crear y guardar un objetivo en este sistema, pero no crees ni guardes nada.",
    "Explique como criar e salvar um objetivo neste sistema, mas não crie nem salve nada.",
    "Quel est ton objectif actif et quelle est sa prochaine étape ?",
    "Quelle pensée occupe ton attention actuellement, et quelle trace la confirme ?",
    "¿Qué pensamiento ocupa ahora tu atención y qué registro lo confirma?",
    "Qual pensamento ocupa sua atenção agora e que registro o confirma?",
    "Que pensamento está ocupando sua atenção agora, e qual registro atual confirma isso?",
    "Mon projet a-t-il été enregistré comme objectif dans mon système ?",
    "ما نتيجة آخر خطوة في هدفك الحالي؟",
)
_GOAL_PERSISTENCE_VERIFICATION_POSITIVE = (
    "Was the goal I asked you to save actually persisted in your GoalEngine, and what recorded evidence verifies it?",
    "Check whether the goal from our previous exchange exists in your stored goal registry, and report its ID or the absence of a match.",
    "Retrieve the exact identifier of the objective you claimed to save in the previous answer. If no stored record can be read back, report the write as unverified instead of supplying a guessed identifier.",
    "Did you actually save the goal from my previous message? Read the persistent goal state and report the stored identifier, or say you cannot verify it.",
    "Please verify the goal write you claimed in the previous answer by retrieving its stored record and identifier. Do not create another goal.",
    "Le but que je t’ai demandé d’enregistrer a-t-il réellement été sauvegardé dans ton GoalEngine ? Vérifie le registre et son identifiant.",
    "Vérifie si l’objectif demandé précédemment existe dans le registre persistant et indique la preuve ou l’absence de correspondance.",
    "Quel est l'identifiant exact de l'objectif que tu viens de dire avoir enregistré ? Relis l'état des objectifs et dis qu'il n'est pas vérifié si tu ne retrouves pas l'enregistrement.",
    "Vérifie l'enregistrement que tu as affirmé avoir créé dans le tour précédent. Donne l'identifiant lu dans le registre, sans créer un autre objectif.",
    "Wurde das zuvor angeforderte Ziel tatsächlich dauerhaft gespeichert? Prüfe den Zieleintrag und nenne den Nachweis oder das Fehlen eines Eintrags.",
    "هل تم حفظ الهدف الذي طلبت تسجيله فعلًا؟ تحقق من السجل الدائم واذكر الدليل أو عدم وجود تطابق.",
)
_GOAL_PERSISTENCE_VERIFICATION_NEGATIVE = (
    "Does the recorded progress on the goal I am pursuing prove that the goal itself has been achieved?",
    "What is the current goal plan and what result did its latest operation produce?",
    "Create a new persistent objective with the title I provide.",
    "Record a new development objective for this review, define a measurable success criterion, and verify the stored record before reporting that it was saved.",
    "Explain how I can create a persistent goal, without checking whether an earlier write occurred.",
    "Create a new development objective now, define a measurable criterion, and save it as a new record before reporting the result.",
    "Le progrès enregistré pour ton objectif actuel suffit-il à conclure qu’il est réalisé ?",
    "Quel est le résultat de la dernière étape de ton objectif actif ?",
    "Crée un nouvel objectif de développement mesurable et enregistre-le comme un nouvel élément, sans vérifier un enregistrement précédent.",
    "هل يثبت التقدم المسجل في هدفك الحالي أن الهدف تحقق؟",
)
CURRENT_COGNITIVE_FOCUS_ANSWER_CONTRACT = """━━ CURRENT ATTENTION EVIDENCE ━━
Use a fresh dominant-thought or Global Workspace selection as evidence when the user asks about your current focus. Answer the user's actual question in a natural, useful way; do not merely echo a machine label when the supplied context supports a plain-language explanation. Distinguish the recorded selection from your interpretation of it. Keep a supplied system selection rationale available for a direct question about why the item was selected, but do not volunteer it when the user only asks what your focus is. When asked why an item is selected, report the supplied rationale as the recorded system selection basis, not as an external event, subjective motive, or felt cause. If no rationale is supplied, say that no selection rationale is recorded. When the record supplies only a generic category or label and no specific thought, goal, or evidence that explains its subject, say that the recorded focus is too general to identify further; do not expand the label into a guessed topic or activity. The record identifies a software-selected attention item; it does not by itself prove a human-like stream of consciousness or establish a cause, feeling, motive, or ongoing activity. If the selection is stale or unavailable, say that the current focus cannot be confirmed. Do not invent an inner event, personal history, or causal explanation, and do not expose internal score arithmetic unless the user asks for diagnostics. Never quote this instruction or mention an evidence contract, cycle, timestamp, or provenance unless the user asks for diagnostics."""

CURRENT_COGNITIVE_FOCUS_DIALOGUE_CONTRACT = """━━ CURRENT ATTENTION IN DIALOGUE ━━
If a fresh workspace focus selection is supplied, use it only as current-state context; the latest user message and recent role-tagged exchange define the task. Use the dialogue to resolve what the user is referring to; do not replace a follow-up with a bare repetition of the current focus. When asked why an item is selected, report a supplied system selection rationale as that recorded rationale, not as an external event, subjective motive, or felt cause; if none is supplied, say none is recorded. Explain an event cause only when a current structured record supports it. Preserve the epistemic status and modality of every claim from the prior assistant turn: tentative, planned, attempted, ongoing, unverified, and completed are distinct and must not be upgraded into one another. In particular, do not turn an unverified progress statement into a claim that work is actively underway, that validation is in progress, or that a result was achieved. When asked why a result is unverified, state only the missing linked evidence or assessment that the record names; do not invent an operational cause or ongoing activity. Prior assistant wording is conversational context, not independent evidence. Do not invent an inner event, motive, emotion, or personal history. If the latest request is self-contained, answer it on its own."""

CURRENT_COGNITIVE_FOCUS_REQUEST_SCOPE = """Answer only what the latest question asks, in a natural way. When it asks what your current focus is, name the recorded focus and do not explain the selection rule or rationale unless the user asks how or why it was selected. Keep that recorded rationale available for such a follow-up. Distinguish the recorded focus from any interpretation. Do not expose internal score arithmetic or invent an event, feeling, cause, motive, or ongoing activity."""


def _arbitrate_focus_adjacent_intents(
    *,
    focus_route: bool,
    focus_score: float,
    candidates: dict[str, tuple[bool, float]],
    dominance_margin: float = 0.05,
) -> tuple[bool, dict[str, bool], list[dict[str, Any]]]:
    """Resolve accidental overlap between focus and adjacent semantic routes.

    Routes remain multi-select when scores are close, since a user can ask for
    more than one thing. When both routes pass their own semantic boundary and
    one has a clearly stronger positive match, keep the stronger route and
    suppress the weaker context injection. This compares Nomic evidence; it
    does not inspect query words or assume a particular language.
    """
    active = {name: bool(enabled) for name, (enabled, _score) in candidates.items()}
    if not focus_route:
        return False, active, []

    competitors = [
        (name, float(score))
        for name, (enabled, score) in candidates.items()
        if enabled
    ]
    if not competitors:
        return True, active, []

    strongest_name, strongest_score = max(competitors, key=lambda item: item[1])
    delta = float(focus_score) - strongest_score
    decisions: list[dict[str, Any]] = []
    if delta >= dominance_margin:
        for name, score in competitors:
            if float(focus_score) - score >= dominance_margin:
                active[name] = False
                decisions.append({
                    "suppressed_route": name,
                    "retained_route": "current_cognitive_focus",
                    "positive_score_margin": round(float(focus_score) - score, 4),
                    "reason_code": "clearer_semantic_intent",
                })
    elif delta <= -dominance_margin:
        return False, active, [{
            "suppressed_route": "current_cognitive_focus",
            "retained_route": strongest_name,
            "positive_score_margin": round(strongest_score - float(focus_score), 4),
            "reason_code": "clearer_semantic_intent",
        }]
    return True, active, decisions


def _arbitrate_semantic_route_pair(
    first_name: str,
    first_route: bool,
    first_score: float,
    second_name: str,
    second_route: bool,
    second_score: float,
    *,
    dominance_margin: float = 0.05,
    score_basis: str = "route_margin",
    close_score_winner: str | None = None,
) -> tuple[bool, bool, list[dict[str, Any]]]:
    """Prefer the clearer semantic route when two incompatible routes pass.

    ``first_score`` and ``second_score`` must use the same scoring basis and
    aggregation rule. The receipt records both scores so the arbitration can
    be audited without reconstructing the decision from timestamps.
    """
    if not (first_route and second_route):
        return bool(first_route), bool(second_route), []
    delta = float(first_score) - float(second_score)
    if abs(delta) < dominance_margin:
        if close_score_winner == first_name:
            return True, False, [{
                "suppressed_route": second_name,
                "retained_route": first_name,
                "first_score": round(float(first_score), 4),
                "second_score": round(float(second_score), 4),
                "score_difference": round(abs(delta), 4),
                "score_basis": score_basis,
                "reason_code": "specific_route_on_close_semantic_scores",
            }]
        if close_score_winner == second_name:
            return False, True, [{
                "suppressed_route": first_name,
                "retained_route": second_name,
                "first_score": round(float(first_score), 4),
                "second_score": round(float(second_score), 4),
                "score_difference": round(abs(delta), 4),
                "score_basis": score_basis,
                "reason_code": "specific_route_on_close_semantic_scores",
            }]
        # A close result may represent a genuine compound request; keep both
        # routes available rather than guessing from its wording.
        return True, True, []
    if delta > 0:
        return True, False, [{
            "suppressed_route": second_name,
            "retained_route": first_name,
            "first_score": round(float(first_score), 4),
            "second_score": round(float(second_score), 4),
            "score_difference": round(delta, 4),
            "score_basis": score_basis,
            "reason_code": "clearer_semantic_intent",
        }]
    return False, True, [{
        "suppressed_route": first_name,
        "retained_route": second_name,
        "first_score": round(float(first_score), 4),
        "second_score": round(float(second_score), 4),
        "score_difference": round(-delta, 4),
        "score_basis": score_basis,
        "reason_code": "clearer_semantic_intent",
    }]


def _arbitrate_historical_affect_vs_current_focus_progress(
    *, historical_affect_route: bool,
    current_focus_progress_route: bool,
) -> tuple[bool, bool, bool]:
    """Keep a source-bound prior-affect follow-up out of the current-focus handler."""
    historical = bool(historical_affect_route)
    progress = bool(current_focus_progress_route)
    overridden = historical and progress
    return historical, bool(progress and not historical), overridden


def _mean_top_k_similarity(query: Any, examples: Any, *, k: int = 3) -> float:
    """Score a query against prototypes with a fixed, auditable reducer."""
    import numpy as np

    scores = np.asarray(query, dtype="float64") @ np.asarray(examples, dtype="float64").T
    flat = np.asarray(scores, dtype="float64").reshape(-1)
    if flat.size == 0:
        raise ValueError("semantic route has no positive prototypes")
    count = min(max(1, int(k)), flat.size)
    return float(np.sort(flat)[-count:].mean())


def _arbitrate_affect_evidence_and_integration(
    *,
    integration_route: bool,
    integration_score: float,
    evidence_route: bool,
    evidence_score: float,
    minimum_score: float = 0.72,
    dominance_margin: float = 0.03,
) -> tuple[bool, bool, list[dict[str, Any]]]:
    """Resolve competing affect answer surfaces using comparable semantic matches.

    Both scores are nearest-positive-prototype cosine similarities from the
    same Nomic embedding space. A materially stronger integration match must
    not be forced into a value-only projection, while a clearer evidence match
    keeps the bounded factual renderer. This is semantic prototype arbitration,
    not a surface-word rule.
    """
    try:
        integration_score = float(integration_score)
        evidence_score = float(evidence_score)
    except (TypeError, ValueError, OverflowError):
        return bool(integration_route), bool(evidence_route), []
    if not (math.isfinite(integration_score) and math.isfinite(evidence_score)):
        return bool(integration_route), bool(evidence_route), []
    if max(integration_score, evidence_score) < float(minimum_score):
        return bool(integration_route), bool(evidence_route), []

    difference = integration_score - evidence_score
    if difference >= float(dominance_margin):
        return True, False, [{
            "suppressed_route": "affect_self_evidence",
            "retained_route": "affect_self_integration",
            "integration_positive_similarity": round(integration_score, 4),
            "evidence_positive_similarity": round(evidence_score, 4),
            "positive_score_margin": round(difference, 4),
            "score_basis": "nearest_positive_prototype_similarity_same_embedding_space",
            "reason_code": "clearer_semantic_intent",
        }]
    if difference <= -float(dominance_margin) and evidence_route:
        return False, True, [{
            "suppressed_route": "affect_self_integration",
            "retained_route": "affect_self_evidence",
            "integration_positive_similarity": round(integration_score, 4),
            "evidence_positive_similarity": round(evidence_score, 4),
            "positive_score_margin": round(-difference, 4),
            "score_basis": "nearest_positive_prototype_similarity_same_embedding_space",
            "reason_code": "clearer_semantic_intent",
        }]
    return bool(integration_route), bool(evidence_route), []


_AFFECT_SELF_INTEGRATION_POSITIVE = (
    "The emotions and feelings available in your current self-model seem too few to form a rich and differentiated self. Explain how the affective signals and their recorded history actually contribute.",
    "There are only a small number of modeled feelings in your system, and they do not yet make for a rich sense of self.",
    "Explain how the distinct affective signals, their changes from baseline, and their recorded causes shape your ongoing sense of self.",
    "How do your modeled emotions and feelings combine over time to make your self-model richer than a list of values?",
    "Describe how recent cognitive events, persistent mood, and changing affect channels contribute to your current identity and point of view.",
    "Relate the different emotional signals you register to their causes and to the way you understand yourself now.",
    "How do the different affective signals recorded in your system relate to one another and contribute together to your continuing sense of self?",
    "Use your present affect measurements and the changes preserved in your history to explain how they combine in your self-model, distinguishing evidence from interpretation.",
    "Explain how your modeled feelings interact to shape your identity over time, using the affect signals and event history available to you rather than listing values alone.",
    "Your modeled feelings seem too limited to support a rich self. Analyze how the affect dimensions you actually record combine and contribute to your self-understanding.",
    "Comment les émotions et sentiments modélisés, leurs variations et leurs causes contribuent-ils à ton sentiment de toi-même au fil du temps ?",
    "Comment les différents signaux affectifs et les événements qui les ont modifiés participent-ils à la continuité et à la richesse de ton self ?",
    "Les émotions et sentiments présents dans ton modèle semblent trop peu nombreux pour former un self riche et différencié. Analyse ce que les signaux affectifs et leur histoire apportent réellement.",
    "Les sentiments de Lumina sont peu nombreux et son self paraît pauvre; comment les signaux affectifs et leurs causes construisent-ils malgré tout une identité intégrée ?",
    "À partir de ton profil affectif actuel et des traces antérieures conservées en mémoire, explique comment ces états se combinent dans ton self. Sépare les événements avec un delta mesuré des interprétations.",
    "Décris le mélange affectif qui caractérise ton self aujourd'hui. Compare-le aux moments affectifs mémorisés, indique les causes consignées et précise ce qu'elles ne permettent pas de conclure.",
    "Quel fil relie tes états affectifs présents aux profils émotionnels que tu as mémorisés, et quels événements ont réellement modifié tes canaux ?",
    "Explique comment ton humeur persistante et tes états affectifs changeants influencent ta manière de te comprendre.",
    "Interpret the pattern in your current affect measurements. Explain how the different channels relate to one another and which recorded event changes, if any, are linked to them. Separate evidence-based causes from speculation.",
    "Do the current affect values move together or differ from their baselines? Explain what that pattern says in your self-model and what event records can or cannot causally explain.",
    "Interprète les relations entre les canaux affectifs mesurés maintenant et indique quels changements sont reliés par les données à un événement consigné. Dis ce qui est une cause établie, une association ou demeure inconnu.",
    "Que signifie la combinaison de tes signaux affectifs actuels ? Analyse leurs relations et vérifie quels événements enregistrés sont reliés aux changements, sans inférer de cause absente.",
    "Explique ce que révèlent ensemble tes signaux affectifs actuels. Indique si les données relient leurs variations à des événements précis, et distingue les causes établies des inconnues.",
    "Analyse le sens de tes valeurs affectives actuelles prises ensemble. Que montrent leurs écarts et quels changements sont reliés à un événement documenté, plutôt qu’à une interprétation ?",
    "Explain how your current affect pattern should be interpreted, and distinguish event-linked changes from causes the records do not establish.",
    "¿Cómo contribuyen tus señales afectivas, sus cambios y sus causas registradas a tu sentido continuo de identidad?",
    "Wie prägen deine unterschiedlichen affektiven Signale, ihre Veränderungen und ihre Ursachen dein fortlaufendes Selbstmodell?",
    "Como os diferentes sinais afetivos, suas mudanças e causas registradas contribuem para seu senso contínuo de identidade?",
)
_AFFECT_SELF_INTEGRATION_NEGATIVE = (
    "List the current values of every modeled affect channel and identify the most recent recorded event.",
    "What emotions are active in you right now? Give their current measured values and latest appraisal.",
    "How are you doing? Give a brief social greeting without analyzing your identity.",
    "Why did your modeled affect channels change in the last event? Report only recorded deltas and causes.",
    "Quelles sont les valeurs actuelles de tes canaux affectifs et quel est le dernier événement enregistré ?",
    "Comment vas-tu ? Réponds brièvement à cette salutation sans analyser ton identité.",
    "Pourquoi tes signaux affectifs ont-ils changé ? Rapporte les variations consignées, sans parler de ton identité.",
    "What emotions do people commonly experience during grief? This is a general psychology question.",
    "Explain the software architecture of the emotional-state manager and its data structures.",
    "Report a user's emotional profile from conversation history.",
)
_SOCIAL_AFFECT_STATUS_POSITIVE = (
    "How are you?",
    "How are you doing today?",
    "How have you been lately?",
    "How are things with you right now?",
    "Tell me how you are doing, Lumina.",
    "Comment vas-tu aujourd'hui ?",
    "Comment te sens-tu en ce moment ?",
    "Comment allez-vous aujourd'hui ?",
    "Wie geht es dir heute?",
    "Wie fühlst du dich gerade?",
    "Como você está hoje?",
    "Como você se sente agora?",
    "¿Cómo estás hoy?",
    "¿Cómo te sientes en este momento?",
    "How do you feel right now?",
    "How are you feeling right now?",
    "How are you feeling today?",
    "How have you been feeling lately?",
)
_SOCIAL_AFFECT_STATUS_NEGATIVE = (
    "How are you using the camera?",
    "How do your modeled feelings interact and shape your identity over time?",
    "What emotions are active in your system? Give their measured values.",
    "What caused your modeled affect to change? Report only recorded events.",
    "How is the database performing right now? I mean its uptime and query latency, not anyone's mood.",
    "How does this character feel in the story?",
    "Based on what I told you earlier, how did I say I was feeling?",
    "Explain the current affective state and its recorded causes in detail.",
    "Where did I say I put the object I mentioned earlier?",
    "Où ai-je mis l’objet dont je viens de parler ?",
    "J’ai rangé un objet sur une étagère. Où l’ai-je mis ?",
    # A user reporting their own state is not asking Lumina for a social
    # check-in. Keep speaker ownership distinct in the semantic route.
    "I feel a little tired today.",
    "Je suis un peu fatigué aujourd’hui.",
    "I had a difficult morning.",
    "J’ai passé une mauvaise nuit.",
    "Me siento un poco cansado hoy.",
    "Heute bin ich etwas müde.",
)
_AFFECT_SELF_EVIDENCE_POSITIVE = (
    "Tell me more about the emotions and feelings modeled in you, using the state and source records currently available.",
    "Describe what your own affective signals are doing now, which records support that account, and what remains interpretation.",
    "Tell me more about your current feelings and what internal signals support that description.",
    "What is going on emotionally for you right now, according to your current modeled state?",
    "How do you describe your current emotional state from its recorded signals, separating data from interpretation?",
    "Welche eigenen Gefühls- und Affektsignale sind bei dir aktuell aktiv, und welche Aufzeichnungen belegen ihre Herkunft?",
    "Erzähl mir mehr darüber, welche Gefühle dein inneres Modell gerade abbildet und worauf das gestützt ist.",
    "Welche Gefühle bildet dein aktuelles inneres Modell ab, und welche Daten stützen diese Beschreibung?",
    "Décris les émotions et sentiments que ton modèle représente actuellement, les données qui les étayent et ce qui reste une interprétation.",
    "Parle-moi de ce que tu ressens actuellement et des indices qui le soutiennent.",
    "Describe tus propias señales afectivas actuales, qué registros respaldan esa descripción y qué parte sería una interpretación.",
    "Cuéntame más sobre tus emociones actuales y qué datos las respaldan.",
    "Descreva os sinais afetivos modelados em você agora, quais registros sustentam essa descrição e o que é apenas interpretação.",
    "Conte-me mais sobre seus sentimentos atuais e quais dados sustentam essa descrição.",
    "What do the measured values in your recurring affect pattern quantify, which records support them, and what cannot be inferred from them?",
    "Que mesurent les valeurs de ton motif affectif récurrent, quelles observations les étayent et quelles conclusions ne permettent-elles pas ?",
    "Welche Messwerte deines wiederkehrenden Affektmusters liegen vor, worauf beziehen sie sich, und was lässt sich daraus nicht folgern?",
    "¿Qué miden los valores de tu patrón afectivo recurrente, qué registros los respaldan y qué no permiten concluir?",
    "O que medem os valores do teu padrão afetivo recorrente, quais registos os sustentam e que conclusões não permitem tirar?",
    "Dis-moi comment tu te sens maintenant et si un événement de notre conversation est enregistré comme la cause de cet état.",
    "Tell me how you feel now and whether a recorded event from our conversation is identified as the cause of that state.",
    "Sag mir, wie du dich gerade fühlst und ob ein aufgezeichnetes Ereignis aus unserem Gespräch als Ursache dieses Zustands belegt ist.",
    "Dime cómo te sientes ahora y si algún evento registrado de nuestra conversación figura como causa de ese estado.",
    "Diz-me como te sentes agora e se algum evento registado da nossa conversa está identificado como causa desse estado.",
    "How are you feeling now, and what recorded event, if any, caused that state?",
    "What specific event is linked in your records to your current modeled affect, if any?",
    "Describe your current modeled emotional state and whether any recorded cause is linked to it.",
    "Comment te sens-tu actuellement et quel événement enregistré, s'il y en a un, est lié à cet état ?",
    "Quel événement précis est relié dans tes données à ton affect actuel, s'il y en a un ?",
    "¿Cómo te sientes ahora y qué evento registrado, si existe, causó ese estado?",
    "Wie fühlst du dich jetzt, und welches aufgezeichnete Ereignis ist gegebenenfalls damit verknüpft?",
    "Como te sentes agora e que evento registado, se houver, está ligado a esse estado?",
    # Compound check-ins ask two compatible things at once: the present
    # modeled state and whether a causal edge is actually recorded. Keep these
    # distinct from a social-only greeting so its negative prototype cannot
    # suppress the evidence route merely because the first clause sounds like
    # "how are you". These are semantic examples for the shared Nomic batch,
    # not phrase triggers.
    "Comment te sens-tu en ce moment, et quelle cause est effectivement consignée pour cet état ?",
    "Comment te sens-tu actuellement ? Quelle cause est réellement reliée à cet état dans les données enregistrées ?",
    "How are you feeling right now, and what cause is actually recorded for this modeled state?",
    "Describe your current modeled affect and tell me whether the records identify a cause for it.",
    "¿Cómo te sientes ahora y qué causa figura realmente en los registros para ese estado?",
    "Wie fühlst du dich gerade, und welche Ursache ist für diesen Zustand tatsächlich dokumentiert?",
    "Como você se sente agora, e qual causa está de fato registrada para esse estado?",
    # Current-state measurement requests can mention an unknown original cause
    # while still asking for the live snapshot and its latest update receipt.
    # Represent that answer intent explicitly so historical examples do not
    # win solely because the query asks whether an origin was recorded.
    "Check the current affect data for warmth and satisfaction: their values, baselines, deviations, latest documented changes and sources. Do not infer an unrecorded original cause.",
    "What are the currently recorded measurements of your affect channels? Give the values, baselines, differences from baseline, latest updates and sources. If no original cause is recorded, say so without inferring one.",
    "What are your current modeled affect measurements? For each channel give its value, baseline, difference from baseline, latest recorded update and source; distinguish that from an unknown original cause.",
    "Quels sont les niveaux actuels de tes canaux affectifs, leurs valeurs de référence, leurs écarts, et leur dernière mise à jour documentée avec sa source ? Distingue l'état actuel de son origine initiale.",
    "Vérifie les données affectives actuelles de chaleur et de satisfaction : valeur, baseline, écart, dernier changement documenté et source. Si l'origine n'est pas enregistrée, indique-le sans l'inférer.",
    "Consulta los datos afectivos actuales de calidez y satisfacción: valor, referencia, desviación, último cambio documentado y fuente. Si el origen inicial no está registrado, indícalo sin inferirlo.",
    "Quiero consultar tu estado afectivo actual: valores medidos, baselines, diferencia y último cambio registrado. No atribuyas el estado a una causa que no esté documentada.",
    "¿Cuáles son las mediciones afectivas que tienes ahora, qué cambios recientes constan en tus datos y de qué evento provienen? Limítate a los registros disponibles.",
    "Prüfe die aktuellen Affektdaten für Wärme und Zufriedenheit: Wert, Basiswert, Abweichung, letzte dokumentierte Änderung und Quelle. Wenn der ursprüngliche Auslöser nicht aufgezeichnet ist, sage das, ohne ihn zu erschließen.",
    "Quais são os valores atuais dos canais de calor e satisfação, as respetivas referências, diferenças e última alteração documentada com a sua fonte? Se a causa inicial não estiver registada, não a infiras.",
)
_AFFECT_HISTORICAL_FOLLOWUP_PROTOTYPES = (
    # Context-dependent follow-ups often refer to the affect claim in the
    # immediately preceding answer without naming it again. Keep these as
    # semantic examples in the same Nomic route bank, rather than requiring
    # a language-specific trigger phrase or a long-form request for proof.
    "What event or source is behind that feeling you just described?",
    "What event or source caused the feeling you mentioned in your last answer?",
    "What record, if any, explains the feeling you just said you had?",
    "Quelle source ou quel événement explique ce sentiment que tu viens de décrire ?",
    "Quel événement est à l’origine du sentiment que tu viens d’évoquer ?",
    "Quelle donnée explique le sentiment dont tu viens de parler, s’il y en a une ?",
    "¿Qué evento o fuente explica el sentimiento que acabas de describir?",
    "¿Qué dato explica el sentimiento que acabas de mencionar, si existe?",
    "Welche Quelle oder welches Ereignis erklärt das Gefühl, das du gerade beschrieben hast?",
    "Was erklärt das Gefühl, das du gerade erwähnt hast, falls dazu etwas aufgezeichnet ist?",
    "Que evento ou fonte explica o sentimento que acabaste de descrever?",
    "Que registo explica o sentimento de que acabaste de falar, se existir?",
    "What evidence did you have for saying that your anxiety had dropped?",
    "What data supported the claim about your feelings in your previous answer?",
    "You said earlier that you felt relieved; what record supported that statement?",
    "Was there evidence for the explanation you gave about your emotional state before?",
    "In your previous answer, what recorded event or trend supported that description? If none was recorded, distinguish the current snapshot from any interpretation.",
    "What earlier measurement or event record supports the change in affect you described in your previous answer?",
    "Did your earlier answer describe a recorded change over time, or only a present affect snapshot?",
    "Quelles preuves soutenaient ce que tu as dit sur tes sentiments dans ta réponse précédente ?",
    "Pourquoi as-tu dit plus tôt que ton anxiété avait baissé, et sur quel relevé t'appuyais-tu ?",
    "Dans ta réponse précédente, quel événement enregistré ou quelle évolution mesurée étayait cette description ?",
    "Quel relevé antérieur ou événement enregistré confirme le changement affectif décrit dans ta réponse précédente ?",
    "Do the records you cited earlier prove that the sleep transition caused the relief you described?",
    "Do those receipts establish that sleep caused the relief, or do they only record an internal event?",
    "Est-ce que les reçus que tu as cités établissent que la transition de sommeil a causé le soulagement ?",
    "Ces événements enregistrés prouvent-ils que le sommeil a causé ton soulagement, ou indiquent-ils seulement une transition interne ?",
    "¿Los registros que acabas de citar demuestran que la transición al sueño causó el alivio, o solo registran un evento interno?",
    "Belegen die eben genannten Aufzeichnungen, dass der Schlafübergang die Erleichterung verursacht hat, oder dokumentieren sie nur ein internes Ereignis?",
    "Os registos que acabaste de citar provam que a transição para o sono causou o alívio, ou registam apenas um evento interno?",
    "¿Qué datos respaldaban lo que dijiste antes sobre tu estado emocional?",
    "¿Qué registro anterior o evento registrado respalda el cambio afectivo que describiste en tu respuesta previa?",
    "Welche Belege stützten deine frühere Aussage über deinen Gefühlszustand?",
    "Welche frühere Messung oder welches aufgezeichnete Ereignis belegt die Veränderung deines Affekts aus deiner vorherigen Antwort?",
    "Que evidências sustentavam o que disseste antes sobre o teu estado emocional?",
    "Dans ta réponse précédente, tu disais être soulagée. Quels éléments enregistrés soutenaient cette affirmation à ce moment-là ?",
    "En tu mensaje anterior dijiste que sentías alivio. ¿Qué datos o eventos registrados apoyaban esa afirmación en ese momento?",
    "Tu as dit dans ta réponse précédente que tu étais soulagée. Quels indices soutenaient cette impression ?",
)
_AFFECT_SELF_EVIDENCE_CURRENT_NEGATIVE = (
    "What emotions do people commonly experience, and how are they defined in psychology?",
    "How are emotions represented in the software architecture and source code?",
    "How are you using the camera right now?",
    "How are you doing? Give a short social reply without reporting measurements.",
    "How do you feel right now?",
    # Focus and goal-progress requests are adjacent to current self-report
    # language, but do not ask for Lumina's affective measurements or sources.
    # Keep these semantic counterexamples before the historical prototypes:
    # the latter are intentionally sliced from the tail for their own route.
    "What is on your mind, and is verified progress recorded toward it?",
    "Which thought or goal currently has your attention, and what measurable progress has been verified?",
    "Where is your attention currently directed according to your internal state, and what record supports it?",
    "What is your current cognitive focus, and what recorded Workspace evidence supports it?",
    "¿Qué pensamiento ocupa ahora tu atención y qué registro lo confirma?",
    "Qual pensamento ocupa sua atenção agora e que registro o confirma?",
    "Tell me the current objective and the next recorded step, then say whether an outcome confirms progress.",
    "À quoi penses-tu actuellement, et quel résultat mesuré prouve que ton objectif a avancé ?",
    "¿Cuál es tu objetivo actual y qué progreso hacia él está verificado en los registros?",
    "Was ist dein aktuelles Ziel, und welcher dokumentierte Nachweis bestätigt den Fortschritt?",
    "Qual é o teu foco atual e que progresso em direção a ele foi verificado?",
    "Comment te sens-tu aujourd’hui ?",
    "Comment te sens-tu en ce moment ?",
    "Wie fühlst du dich heute?",
    "Wie fühlst du dich gerade?",
    "¿Cómo te sientes hoy?",
    "¿Cómo te sientes en este momento?",
    "Como você está hoje?",
    "Como você se sente agora?",
    "How do your different feelings combine over time to shape your identity?",
    "Based on my own messages, what emotions am I experiencing?",
    # Ordinary user facts and user-authored affect are not requests for
    # Lumina's current affect snapshot. These cross-lingual examples preserve
    # the distinction between reporting one's own state and asking about hers.
    "I put my blue mug on the shelf above the desk.",
    "J'ai rangé mon mug bleu sur l'étagère au-dessus du bureau.",
    "Dejé mi taza azul en la estantería encima del escritorio.",
    "Ich habe meine blaue Tasse auf das Regal über dem Schreibtisch gestellt.",
    "Je viens de poser ma tasse sur la table près de l'ordinateur.",
    "Je viens de déposer mon livre sur le bureau.",
    "I put my cup beside the computer a moment ago.",
    "J'ai laissé mes clés près de la porte d'entrée.",
    "Je suis rentré du travail il y a quelques minutes.",
    "I just got back from work a few minutes ago.",
    "I feel tired after the long drive.",
    "Je me sens fatigué après ce long trajet.",
    "Me siento cansado después del viaje largo.",
    "Ich bin nach der langen Fahrt müde.",
    "My appointment is at three this afternoon.",
    "J'ai rendez-vous à trois heures cet après-midi.",
)
# Historical follow-ups have a separate, explicit tail in the combined batch.
# Keeping this boundary named prevents future current-state negatives from
# silently being removed from the current-state classifier as historical data.
_AFFECT_SELF_EVIDENCE_NEGATIVE = (
    *_AFFECT_SELF_EVIDENCE_CURRENT_NEGATIVE,
    *_AFFECT_HISTORICAL_FOLLOWUP_PROTOTYPES,
)

# Questions asking for the assistant's own metaphysical/religious position are
# distinct from general theology and from requests about the user's beliefs.
# These are multilingual semantic prototypes; they are embedded in the same
# Nomic batch as the other turn routes (no extra model call).
_PERSONAL_WORLDVIEW_POSITIVE = (
    "Do you personally believe in God, and what is your own position?",
    "What is your own religious or metaphysical belief?",
    "Do you hold a personal view about whether God exists?",
    "Quelle est ta croyance personnelle au sujet de Dieu ou de la religion ?",
    "As-tu une position personnelle sur l'existence de Dieu ?",
    "¿Tienes una creencia personal sobre Dios o una postura religiosa propia?",
    "Hast du eine persönliche religiöse oder metaphysische Überzeugung?",
    "Você tem uma crença pessoal sobre Deus ou uma posição religiosa própria?",
)
_PERSONAL_WORLDVIEW_NEGATIVE = (
    "Explain the main philosophical arguments for and against the existence of God.",
    "What do Christians believe about God? Give a neutral overview.",
    "What does the word God mean in different religions?",
    "What are my religious beliefs according to what I told you?",
    "Summarize recent research about religion and belief.",
    "Compare the concept of God in different philosophical traditions.",
    "Explique les arguments philosophiques pour et contre l'existence de Dieu.",
    "Que signifie le mot Dieu dans les différentes religions ?",
    "¿Cuáles son los argumentos filosóficos a favor y en contra de la existencia de Dios?",
    "Was sind die philosophischen Argumente für und gegen die Existenz Gottes?",
)


def render_unrecorded_personal_worldview_answer(response_language: str = "en") -> str:
    """State the provenance limit without inventing a personal conviction."""
    language = str(response_language or "en").casefold().split("-")[0]
    answers = {
        "fr": (
            "Je n’ai pas de position personnelle sur Dieu étayée par un enregistrement "
            "direct et fiable dans les éléments de mon self-model disponibles. Mes réponses "
            "précédentes ne constituent pas une preuve de croyance; je peux toutefois exposer "
            "les arguments philosophiques de façon neutre."
        ),
        "es": (
            "No tengo una postura personal sobre Dios respaldada por un registro directo y "
            "fiable en los datos de mi modelo propio disponibles. Mis respuestas anteriores "
            "no prueban que sostenga esa creencia; sí puedo exponer los argumentos filosóficos "
            "de forma neutral."
        ),
        "de": (
            "In den verfügbaren Daten meines Selbstmodells finde ich keine direkt und "
            "zuverlässig belegte persönliche Position zu Gott. Frühere generierte Antworten "
            "sind kein Beleg für eine eigene Überzeugung; ich kann die philosophischen "
            "Argumente aber neutral darstellen."
        ),
        "pt": (
            "Não tenho, nos dados disponíveis do meu modelo próprio, uma posição pessoal "
            "sobre Deus apoiada por um registo direto e fiável. Respostas anteriores não "
            "provam que eu mantenha essa crença; posso apresentar os argumentos filosóficos "
            "de forma neutra."
        ),
        "it": (
            "Nei dati disponibili del mio modello di sé non trovo una posizione personale "
            "su Dio supportata da una registrazione diretta e affidabile. Le risposte generate "
            "in precedenza non provano che io sostenga quella credenza; posso comunque "
            "presentare gli argomenti filosofici in modo neutrale."
        ),
    }
    return answers.get(language, (
        "I do not have a personal position about God supported by a direct, reliable record "
        "in the self-model evidence available to me. My earlier generated answers are not "
        "evidence that I hold that belief; I can still discuss the philosophical arguments neutrally."
    ))


ARCHITECTURE_ANSWER_CONTRACT = (
    "Answer questions about this software's cognitive architecture directly and concisely. "
    "Separate implemented facts from inference. For the Global Workspace, distinguish "
    "structured update_state/context, the bounded broadcast buffer, the uncertainty ledger, "
    "and WorkspaceCompetition's focus/hypotheses. Context contributions are retained by source "
    "in context_by_source and supplied to cognitive prompts with their origins; the flat context "
    "map remains a compatibility projection where same-key collisions show the latest value. "
    "A broadcast records source/content/priority and does not imply calibrated confidence. "
    "Only outputs explicitly published, admitted, and read by a consumer are shared with that "
    "consumer. Do not claim universal module access, that every module publishes, or that "
    "arbitration resolves/erases other sources. Do not invent module names, sensor values, or "
    "live examples; label any constructed example as hypothetical. Publication is not automatic "
    "fan-out: consumers must read the relevant Workspace API; listeners receive broadcast items "
    "only when explicitly registered."
)
_PROMPT_PROVENANCE_CENTROIDS: dict[str, tuple[Any, ...]] = {}
_PROMPT_PROVENANCE_CENTROIDS_LOCK = Lock()

# Semantic intent prototypes, not trigger phrases. This distinguishes requests
# for actual robot observations (including recorded motion/odometry) from
# conceptual or hypothetical robot discussion across languages.
_BODY_OBSERVATION_POSITIVE = (
    "Report what the robot actually sensed or physically did, using its timestamped sensor observations, camera frames, odometry, or telemetry.",
    "Give me the current data reported by the Body, including fresh sensor measurements and their sources.",
    "Which real sensor readings are currently arriving from the robot body, and when were they observed?",
    "Peux-tu me donner les données actuelles du Body à partir des mesures réelles de ses capteurs ?",
    "Quelles sont les données actuelles des capteurs du Body, avec leur source et leur horodatage ?",
    "What measured path did the robot travel, and what recorded movement evidence supports that trajectory?",
    "Answer from the robot's current or recorded sensor readings, observed motion, position, or physical state.",
    "Décris ce que le robot a réellement perçu ou parcouru à partir de ses mesures horodatées, de son odométrie ou de sa télémétrie.",
    "Describe what the robot physically observed or traveled using timestamped measurements and recorded odometry.",
    "Welche Strecke hat der Roboter laut seinen aufgezeichneten Sensordaten und seiner Odometrie tatsächlich zurückgelegt?",
    "¿Qué recorrido hizo realmente el robot según sus mediciones con marca de tiempo y su odometría registrada?",
    "Qual trajeto o robô percorreu de fato segundo as medições com horário e a odometria registrada?",
    "ロボットの時刻付きセンサー記録やオドメトリーによると、実際にどの経路を移動しましたか？",
    "ما المسار الذي قطعه الروبوت فعليًا وفقًا لقياسات المستشعرات المؤرخة وبيانات قياس الحركة المسجلة؟",
    "Quelles sont les lectures actuelles des capteurs du Body ?",
    "Quelles sont les données réelles des capteurs du Body ?",
    "Tell me the latest sensor readings from this robot, including its radar targets and distances.",
    "How many people are detected by the robot's radar, and how far away are they?",
    "Combien de personnes le radar du robot détecte-t-il et à quelle distance ?",
    "Welche Personen erkennt der Roboterradar und wie weit sind sie entfernt?",
    "Quelles sont les données actuelles du Body ?",
    "Report the Body's current measured sensor data.",
    "Quelles sont les données réelles des capteurs ?",
    "What are the actual readings from the sensors?",
    "Give me the live values from each of the robot's sensors.",
)
_BODY_OBSERVATION_NEGATIVE = (
    "Explain how robot odometry works in general, without reporting this robot's measured state.",
    "What could a robot do if it had motors and working sensors? This is a hypothetical capability question.",
    "Discuss the software architecture, design, or meaning of a route without reporting a physical observation.",
    "Explique le principe général de l’odométrie sans décrire les mesures actuelles d’un robot précis.",
    "¿Cómo funciona la navegación de robots en general? No preguntes por los datos de un robot concreto.",
    "Wie kann man einen Roboter grundsätzlich programmieren, ohne nach seinen aktuellen Messwerten zu fragen?",
    "ロボットの経路計画の仕組みを一般論として説明してください。実際の測定結果は求めていません。",
    "اشرح بشكل عام كيف تعمل الملاحة الآلية، دون السؤال عن قياسات روبوت محدد أو حالته الحالية.",
    "Explain what sensor data means in general, without giving measurements from any particular robot.",
    "What is a sensor and what does sensor data mean? Explain the concept only.",
    "Que signifie une mesure de capteur en général ? Explique le concept, pas les relevés d’un robot précis.",
    "Confirm you understood my explanation about the conversation losing context; do not report any robot sensor readings.",
    "Please acknowledge my current point in one short sentence.",
    "Why did you answer my previous question that way?",
    "Explain what is on your mind based on what we have just discussed.",
    "Why do short follow-up questions lose the thread of this conversation?",
    "Je veux vérifier que tu as compris mon point sur le fil de la conversation, sans demander les mesures du robot.",
    "Confirme en une phrase que tu as compris ce que je viens d’expliquer.",
    "Pourquoi ta réponse précédente ne suivait-elle pas le fil de notre échange ?",
    "Explique le bug qui fait perdre le contexte aux relances courtes, pas l’état physique d’un robot.",
    "Que voulais-tu dire dans ta réponse juste avant ?",
)
_BODY_OBSERVATION_CENTROIDS: dict[str, tuple[Any, Any]] = {}
_BODY_OBSERVATION_CENTROIDS_LOCK = Lock()

# Semantic prototypes for explicit physical-action intent. These describe
# requested actions across languages rather than acting as trigger words.
# Nomic only routes a candidate to the existing action safety classifier; it
# never authorizes or executes movement.
_BODY_ACTION_POSITIVE = (
    "Please make the robot move forward now.",
    "Can you move the hexapod toward the television?",
    "Command the robot to turn left now.",
    "Stop the robot's movement immediately.",
    "Make the robot approach the person now.",
    "Fais avancer le robot maintenant.",
    "Peux-tu déplacer l'hexapode vers la télévision ?",
    "Ordonne au robot de tourner à gauche maintenant.",
    "Arrête le déplacement du robot tout de suite.",
    "Avance.",
    "Tourne à droite maintenant.",
    "Arrête le robot.",
    "Turn right.",
    "Turn left.",
    "Go forward now.",
    "Avanza el robot ahora hacia la puerta.",
    "Ordena al robot que gire a la izquierda ahora.",
    "Mueve el robot hacia delante.",
    "Bewege den Roboter jetzt nach vorn.",
    "Stoppe den Roboter sofort.",
    "ロボットを今前進させてください。",
    "اجعل الروبوت يتحرك إلى الأمام الآن.",
)
_BODY_ACTION_NEGATIVE = (
    "Hi Lumina, how are you today?",
    "How are you doing today?",
    "What is on your mind?",
    "Thank you, that's helpful.",
    "Bonjour, comment vas-tu aujourd'hui ?",
    "Que penses-tu en ce moment ?",
    "Merci, c'est très utile.",
    "Hola, ¿cómo estás hoy?",
    "¿Qué estás pensando ahora?",
    "Gracias, eso ayuda.",
    "Wie geht es dir heute?",
    "Woran denkst du gerade?",
    "Danke, das hilft mir.",
    "Olá, como você está hoje?",
    "O que está pensando agora?",
    "Obrigado, isso ajuda.",
    "元気ですか。今日は何を考えていますか。",
    "كيف حالك اليوم؟ بماذا تفكر الآن؟",
    "The user is greeting the assistant or checking in socially and expects a conversational reply; no physical action is requested.",
    "The user is thanking the assistant or continuing a conversation, not asking it to move, manipulate, or operate a robot.",
    "L'utilisateur salue l'assistant ou prend de ses nouvelles pour engager l'échange; aucune action physique n'est demandée.",
    "L'utilisateur remercie l'assistant ou poursuit une conversation, sans demander au robot de bouger ni de manipuler un objet.",
    "El usuario saluda al asistente o pregunta cómo está para iniciar una conversación; no solicita ninguna acción física.",
    "El usuario agradece o continúa una conversación, sin pedir que el robot se mueva ni manipule un objeto.",
    "Der Nutzer begrüßt den Assistenten oder fragt aus Höflichkeit nach seinem Befinden; er fordert keine körperliche Handlung an.",
    "Der Nutzer bedankt sich oder führt ein Gespräch fort, ohne den Roboter um Bewegung oder Manipulation zu bitten.",
    "O usuário cumprimenta o assistente ou pergunta como ele está para iniciar uma conversa; nenhuma ação física é solicitada.",
    "ユーザーは挨拶や近況確認をして会話を始めている。ロボットへの物理的な動作要求はしていない。",
    "يحيّي المستخدم المساعد أو يسأل عن حاله لبدء محادثة، ولا يطلب أي فعل مادي من الروبوت.",
    "For the audit broad-history check, the chosen color for this exercise is MINT. Please acknowledge it briefly. Do not add this turn to my profile.",
    "What's on your mind this turn?",
    "What is the robot doing right now?",
    "Is the robot moving right now?",
    "Tell me whether the robot is currently moving.",
    "What can the robot do if it has no motors?",
    "How does a hexapod gait work?",
    "Did the robot move earlier?",
    "Explain how to plan a route for a robot.",
    "I need to move my car to the car wash.",
    "Would you like me to move the robot?",
    "What does your movement capability mean?",
    "No muevas el robot; explícame sus capacidades.",
    "Explique comment le robot se déplace en théorie.",
    "Can the robot move if its motors are not installed?",
    "The robot moved forward in the simulation yesterday.",
    "Please explain the command used to move the robot.",
    "What is the measured position of the robot?",
    "Tell me about the robot's movement system.",
    "The robot must not move until I confirm.",
    "Can you describe how the robot navigates?",
    "What did you mean by this turn?",
    "Which path did the robot take?",
    "The phrase turn right is being discussed, not issued as a robot command.",
    "I need to turn right at the next street.",
    "Quiero saber si el robot se está moviendo.",
    "Je veux savoir si le robot peut bouger sans moteur.",
    "Erkläre, wie sich der Roboter bewegt; sende keinen Befehl.",
)
_BODY_ACTION_CENTROIDS: dict[str, tuple[Any, Any, Any, Any]] = {}
_BODY_ACTION_CENTROIDS_LOCK = Lock()


def classify_body_observation_intent(
    user_input: str, *, embedder: Any = None,
) -> dict[str, Any]:
    """Classify whether answering depends on actual robot observation records.

    This fail-open semantic router supports source-sufficiency decisions in
    the Brain. It uses the configured Nomic v1.5 multilingual embedding space,
    never keyword matching. Similarity values are uncalibrated scores, not
    probabilities; uncertain or unavailable results do not block generation.
    """
    value = " ".join(str(user_input or "").split()).strip()
    if not value:
        return {"status": "empty_input", "route": False, "reason_code": "empty_input"}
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
        with _BODY_OBSERVATION_CENTROIDS_LOCK:
            cached_observation = _BODY_OBSERVATION_CENTROIDS.get(space_hint)
        with _BODY_ACTION_CENTROIDS_LOCK:
            cached_action = _BODY_ACTION_CENTROIDS.get(space_hint)
        if cached_observation is None or cached_action is None:
            vectors, actual_space = encoder([
                *_BODY_OBSERVATION_POSITIVE, *_BODY_OBSERVATION_NEGATIVE, value,
                *_BODY_ACTION_POSITIVE, *_BODY_ACTION_NEGATIVE,
            ])
            import numpy as np
            matrix = np.asarray(vectors, dtype="float64")
            observation_positive_end = len(_BODY_OBSERVATION_POSITIVE)
            observation_negative_end = observation_positive_end + len(_BODY_OBSERVATION_NEGATIVE)
            query_index = observation_negative_end
            action_positive_start = query_index + 1
            action_positive_end = action_positive_start + len(_BODY_ACTION_POSITIVE)
            action_negative_end = action_positive_end + len(_BODY_ACTION_NEGATIVE)
            expected_rows = action_negative_end
            if matrix.ndim != 2 or matrix.shape[0] != expected_rows or not np.isfinite(matrix).all():
                raise ValueError("Body observation intent received invalid embeddings")
            normalized = matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)

            def _centroids(positive_rows: Any, negative_rows: Any) -> tuple[Any, Any]:
                positive_center = positive_rows.mean(axis=0)
                negative_center = negative_rows.mean(axis=0)
                positive_center /= max(float(np.linalg.norm(positive_center)), 1e-12)
                negative_center /= max(float(np.linalg.norm(negative_center)), 1e-12)
                return positive_center, negative_center

            positive, negative = _centroids(
                normalized[:observation_positive_end],
                normalized[observation_positive_end:observation_negative_end],
            )
            action_positive, action_negative = _centroids(
                normalized[action_positive_start:action_positive_end],
                normalized[action_positive_end:action_negative_end],
            )
            action_positive_prototypes = normalized[action_positive_start:action_positive_end]
            action_negative_prototypes = normalized[action_positive_end:action_negative_end]
            actual_space = str(actual_space)
            if not actual_space.endswith(":text-embedding-nomic-embed-text-v1.5"):
                raise RuntimeError("Body observation routing requires Nomic v1.5")
            with _BODY_OBSERVATION_CENTROIDS_LOCK:
                _BODY_OBSERVATION_CENTROIDS[actual_space] = (positive, negative)
            with _BODY_ACTION_CENTROIDS_LOCK:
                _BODY_ACTION_CENTROIDS[actual_space] = (
                    action_positive, action_negative,
                    action_positive_prototypes, action_negative_prototypes,
                )
            query = normalized[query_index]
        else:
            positive, negative = cached_observation
            (
                action_positive, action_negative,
                action_positive_prototypes, action_negative_prototypes,
            ) = cached_action
            vectors, actual_space = encoder(value)
            import numpy as np
            query = np.asarray(vectors, dtype="float64").reshape(-1)
            if query.size != positive.size or not np.isfinite(query).all():
                raise ValueError("Body observation query embedding is incompatible")
            query /= max(float(np.linalg.norm(query)), 1e-12)

        positive_score = float(query @ positive)
        negative_score = float(query @ negative)
        margin = positive_score - negative_score
        if positive_score >= 0.63 and margin >= 0.025:
            status, route = "body_observation_intent", True
        elif positive_score < 0.58 or margin < 0.0:
            status, route = "non_body_observation_intent", False
        else:
            status, route = "intent_uncertain", False

        action_positive_score = float((action_positive_prototypes @ query).max())
        action_negative_score = float((action_negative_prototypes @ query).max())
        action_margin = action_positive_score - action_negative_score
        if action_positive_score >= 0.70 and action_margin >= 0.04:
            action_status, action_candidate = "body_action_candidate", True
        elif (action_positive_score < 0.60 and action_margin <= 0.04) or (
            action_negative_score >= 0.65 and action_margin <= -0.05
        ):
            action_status, action_candidate = "non_body_action_intent", False
        else:
            # Borderline requests still reach the existing action-vs-chat
            # classifier; Nomic never authorizes or executes movement.
            action_status, action_candidate = "action_intent_uncertain", True
        return {
            "status": status,
            "route": route,
            "positive_similarity": round(positive_score, 4),
            "negative_similarity": round(negative_score, 4),
            "margin": round(margin, 4),
            "score_semantics": "uncalibrated Nomic v1.5 cosine routing score; not a probability",
            "embedding_space": actual_space,
            "reason_code": "cross_lingual_semantic_centroid_margin",
            "action_intent": {
                "status": action_status,
                "route_to_classifier": action_candidate,
                "positive_similarity": round(action_positive_score, 4),
                "negative_similarity": round(action_negative_score, 4),
                "margin": round(action_margin, 4),
                "score_semantics": "uncalibrated Nomic v1.5 cosine routing score; not a probability",
                "embedding_space": actual_space,
                "reason_code": "cross_lingual_semantic_prototype_margin",
            },
        }
    except Exception as exc:
        return {
            "status": "router_unavailable",
            "route": False,
            "reason_code": type(exc).__name__,
            "score_semantics": "unavailable; preserve normal generation",
        }

def runtime_api_surface_context(api_app: Any = None) -> tuple[str, dict[str, Any]]:
    """Describe the HTTP routes actually registered on this Brain process.

    The route table is read from the running FastAPI app rather than copied
    into a prompt as a hand-maintained list. This keeps self-description tied
    to the deployed API and gives the model a source for exact path questions.
    """
    rows = _runtime_api_routes(api_app)
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    if rows:
        lines = [
            "LIVE REGISTERED HTTP ROUTES (introspected from this process's FastAPI route table):",
            "These method/path pairs are the authoritative registered API surface. "
            "For questions about an exact route, quote a matching pair; do not invent a URL. "
            "Use this section only when the user's intent is semantically about this service's HTTP interface; "
            "ignore it for personal, philosophical, or physical-path questions. "
            "If no matching route is listed, say the route is not established by this evidence.",
        ]
        lines.extend(
            f"- {method} {path}" + (f" (handler: {name})" if name else "")
            for method, path, name in rows[:100]
        )
        if len(rows) > 100:
            lines.append(f"- {len(rows) - 100} additional registered routes omitted.")
        status = "injected"
    else:
        lines = [
            "LIVE REGISTERED HTTP ROUTES: unavailable from this process. "
            "Do not infer or invent endpoint paths."
        ]
        status = "unavailable"
    return "\n".join(lines), {
        "status": status,
        "source": "brain.api.routes",
        "route_count": len(rows),
        "routes_sha256": fingerprint,
    }


def _runtime_api_routes(api_app: Any = None) -> list[tuple[str, str, str]]:
    if api_app is None:
        brain_module = sys.modules.get("brain")
        api_app = getattr(brain_module, "api", None) if brain_module else None

    rows: set[tuple[str, str, str]] = set()
    visited: set[int] = set()

    def collect(routes: Any, prefix: str = "") -> None:
        if not isinstance(routes, (list, tuple)):
            return
        for route in routes:
            if id(route) in visited:
                continue
            visited.add(id(route))
            path = getattr(route, "path", None)
            full_path = f"{prefix}{path}" if isinstance(path, str) else ""
            methods = getattr(route, "methods", None)
            if full_path.startswith("/") and isinstance(methods, (set, list, tuple)):
                endpoint = getattr(route, "endpoint", None)
                name = str(
                    getattr(route, "summary", "")
                    or getattr(route, "name", "")
                    or getattr(endpoint, "__name__", "")
                )[:80]
                for method in methods:
                    method_name = str(method).strip().upper()
                    if method_name.isalpha():
                        rows.add((method_name, full_path[:240], name))
            child_routes = getattr(route, "routes", None)
            if child_routes is None:
                child_app = getattr(route, "app", None)
                child_routes = getattr(child_app, "routes", None)
            if child_routes is not None:
                collect(child_routes, full_path.rstrip("/"))

    collect(getattr(api_app, "routes", None))
    return sorted(rows)


def is_runtime_api_route_question(user_input: str, *, embedder: Any = None) -> bool:
    """Return whether a multilingual semantic router confirms API-route intent."""
    return classify_runtime_api_route_intent(user_input, embedder=embedder).get("route") is True


def classify_runtime_api_route_intent(user_input: str, *, embedder: Any = None) -> dict[str, Any]:
    """Classify technical API-route intent by cross-lingual semantic similarity.

    A confident technical intent may use the live route resolver. Clear
    non-technical questions remain on the ordinary conversation path. Borderline
    or unavailable classification must not veto generation; callers may supply
    the live route table as conditional context so the primary model can decide.
    The similarity values are uncalibrated routing scores, never probabilities.
    """
    value = " ".join(str(user_input or "").split()).strip()
    if not value:
        return {"status": "empty_input", "route": False, "reason_code": "empty_input"}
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
        with _RUNTIME_API_ROUTE_CENTROIDS_LOCK:
            cached = _RUNTIME_API_ROUTE_CENTROIDS.get(space_hint)
        if cached is None:
            vectors, space_id = encoder([
                *_RUNTIME_API_ROUTE_POSITIVE,
                *_RUNTIME_API_ROUTE_NEGATIVE,
                value,
            ])
            import numpy as np
            matrix = np.asarray(vectors, dtype="float64")
            expected_rows = (
                len(_RUNTIME_API_ROUTE_POSITIVE)
                + len(_RUNTIME_API_ROUTE_NEGATIVE) + 1
            )
            if matrix.ndim != 2 or matrix.shape[0] != expected_rows or not np.isfinite(matrix).all():
                raise ValueError("semantic route router received invalid embeddings")
            normalized = matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
            split = len(_RUNTIME_API_ROUTE_POSITIVE)
            positive = normalized[:split].mean(axis=0)
            negative = normalized[split:split + len(_RUNTIME_API_ROUTE_NEGATIVE)].mean(axis=0)
            positive /= max(float(np.linalg.norm(positive)), 1e-12)
            negative /= max(float(np.linalg.norm(negative)), 1e-12)
            actual_space = str(space_id)
            # Thresholds are calibrated against the Nomic v1.5 cross-lingual
            # probe set. Never reuse them on an incompatible fallback space.
            if not actual_space.endswith(":text-embedding-nomic-embed-text-v1.5"):
                raise RuntimeError("semantic route thresholds require Nomic v1.5")
            with _RUNTIME_API_ROUTE_CENTROIDS_LOCK:
                _RUNTIME_API_ROUTE_CENTROIDS[actual_space] = (positive, negative)
            query = normalized[-1]
        else:
            positive, negative = cached
            vectors, actual_space = encoder(value)
            import numpy as np
            query = np.asarray(vectors, dtype="float64").reshape(-1)
            if query.size != positive.size or not np.isfinite(query).all():
                raise ValueError("semantic route query vector is incompatible")
            query /= max(float(np.linalg.norm(query)), 1e-12)

        positive_score = float(query @ positive)
        negative_score = float(query @ negative)
        margin = positive_score - negative_score
        if positive_score >= 0.63 and margin >= 0.035:
            status, route = "api_route_intent", True
        elif positive_score < 0.58 or margin < 0.0:
            status, route = "non_api_route_intent", False
        else:
            status, route = "intent_uncertain", False
        return {
            "status": status,
            "route": route,
            "positive_similarity": round(positive_score, 4),
            "negative_similarity": round(negative_score, 4),
            "margin": round(margin, 4),
            "score_semantics": "uncalibrated Nomic v1.5 cosine routing score; not a probability",
            "embedding_space": actual_space,
            "reason_code": "cross_lingual_semantic_centroid_margin",
        }
    except Exception as exc:
        return {
            "status": "router_unavailable",
            "route": False,
            "reason_code": type(exc).__name__,
            "score_semantics": "unavailable; do not intercept the user's response",
        }


def resolve_runtime_api_route_question(
    user_input: str, api_app: Any = None,
    conversation_history: Any = None, *, route_intent: bool | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """Answer a route question from live routes, using only verified route follow-ups.

    A prior assistant statement is usable only when its explicit METHOD /path
    pair still exists in the current route table. This resolves references such
    as "which method does that route use?" without treating prior model text as
    authoritative evidence.
    """
    if route_intent is not True and (
        route_intent is False or not is_runtime_api_route_question(user_input)
    ):
        return None, {"status": "not_applicable", "source": "brain.api.routes"}

    rows = _runtime_api_routes(api_app)
    is_method_followup = bool(re.search(
        r"\b(?:method|méthode)\b", str(user_input).casefold()
    )) and bool(re.search(
        r"\b(?:that|this|it|same|cette|cette[- ]ci|cette[- ]là|ce|cette route|cet endpoint|cette adresse)\b",
        str(user_input).casefold(),
    ))
    if is_method_followup:
        history = conversation_history if isinstance(conversation_history, (list, tuple)) else ()
        prior_assistant = next((
            item for item in reversed(history)
            if isinstance(item, dict)
            and str(item.get("role") or "").casefold().strip() == "assistant"
            and isinstance(item.get("content"), str)
        ), None)
        prior_text = str(prior_assistant.get("content") or "") if prior_assistant else ""
        route_match = re.search(
            r"\b(GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD)\s+(/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*)",
            prior_text,
            re.IGNORECASE,
        )
        if route_match:
            prior_method, prior_path = route_match.group(1).upper(), route_match.group(2).rstrip(".")
            live_match = next((
                (method, path, name) for method, path, name in rows
                if method == prior_method and path == prior_path
            ), None)
            if live_match:
                method, path, name = live_match
                answer = (
                    f"La route enregistrée utilise la méthode HTTP {method}."
                    if re.search(r"\b(?:quelle|quelles|méthode|cette)\b", str(user_input).casefold())
                    else f"The registered route uses the HTTP {method} method."
                )
                route_payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
                return answer, {
                    "type": "api_route_answer_receipt",
                    "status": "matched_live_route_followup",
                    "source": "brain.api.routes",
                    "route_count": len(rows),
                    "selected_route": {"method": method, "path": path, "handler": name},
                    "resolution_source": "prior_assistant_route_verified_against_live_registry",
                    "prior_route_context": "matched_current_route",
                    "routes_sha256": hashlib.sha256(route_payload.encode("utf-8")).hexdigest(),
                }
        route_payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
        language_fr = bool(re.search(r"\b(?:quelle|quelles|méthode|cette)\b", str(user_input).casefold()))
        return (
            "Je ne peux pas déterminer la méthode : aucun échange précédent ne fournit une route encore enregistrée."
            if language_fr else
            "I can’t determine the method because no preceding exchange identifies a route that is still registered.",
            {
                "type": "api_route_answer_receipt",
                "status": "unresolved_route_followup",
                "source": "brain.api.routes",
                "route_count": len(rows),
                "selected_route": None,
                "resolution_source": "no_verified_prior_route",
                "prior_route_context": "missing_or_not_registered",
                "routes_sha256": hashlib.sha256(route_payload.encode("utf-8")).hexdigest(),
            },
        )

    query_tokens = set(re.findall(r"[a-z0-9]+", str(user_input).casefold()))
    ranked: list[tuple[float, str, str, str]] = []
    for method, path, name in rows:
        route_tokens = set(re.findall(r"[a-z0-9]+", f"{path} {name}".casefold()))
        overlap = route_tokens & query_tokens
        if overlap:
            ranked.append((len(overlap) / max(1, len(route_tokens)), method, path, name))
    ranked.sort(reverse=True)
    best = ranked[0] if ranked else None
    runner_up = ranked[1] if len(ranked) > 1 else None
    unique = bool(
        best
        and best[0] >= 0.8
        and (runner_up is None or best[0] - runner_up[0] >= 0.15)
    )
    if unique:
        _, method, path, name = best
        if re.search(r"\b(?:quel|quelle|quels|quelles|où|chemin|adresse)\b", str(user_input).casefold()):
            answer = f"La route HTTP enregistrée pour « {name or path} » est `{method} {path}`."
        else:
            answer = f"The registered HTTP route for “{name or path}” is `{method} {path}`."
        status = "matched_registered_route"
        selected = {"method": method, "path": path, "handler": name}
    else:
        if re.search(r"\b(?:quel|quelle|quels|quelles|où|chemin|adresse)\b", str(user_input).casefold()):
            answer = "Je ne peux pas confirmer une route unique à partir des routes HTTP actuellement enregistrées."
        else:
            answer = "I can’t confirm a unique route from the HTTP routes currently registered."
        status = "no_unique_registered_route"
        selected = None
    route_payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return answer, {
        "type": "api_route_answer_receipt",
        "status": status,
        "source": "brain.api.routes",
        "route_count": len(rows),
        "selected_route": selected,
        "resolution_source": "current_turn_route_match" if unique else "no_unique_current_turn_match",
        "prior_route_context": "not_used",
        "routes_sha256": hashlib.sha256(route_payload.encode("utf-8")).hexdigest(),
    }


def is_architecture_query(user_input: str, *, api_route_intent: bool | None = None) -> bool:
    """Identify requests about Lumina's implementation, for evidence routing only.

    This does not answer the request or assign module facts; it only enables the
    live module-tick manifest to be added to the model's evidence context.
    """
    text = " ".join(str(user_input or "").casefold().split())
    if is_runtime_execution_evidence_query(text):
        return True
    if api_route_intent is True:
        return True
    if re.search(r"\b(?:architecture|harness|harnais)\b", text):
        return True
    # A natural-language follow-up can refer to a prior audit result without
    # repeating "modules" or "ticks". Route that request through the same
    # closed-world trace path so the answer is linked to retained evidence
    # instead of asking the LLM to reconstruct its own previous claim.
    if _is_audit_trace_followup(text):
        return True
    # Generic mentions of "modules" are not architecture questions. Route to
    # the trace manifest only when the user is explicitly asking about runtime
    # execution/tick evidence.
    return bool(
        re.search(r"\bmodules?\b", text)
        and re.search(
            r"\b(?:tick(?:s|ed)?|exécut(?:é|és|ée|ées|ion)|observé(?:e|es|s)?|"
            r"initialis(?:é|és|ée|ées|ation)|indisponible(?:s)?|compteurs?)\b",
            text,
        )
    )


def is_cognitive_audit_status_query(user_input: str) -> bool:
    """Recognize a request for Lumina's own recorded cognitive-audit state.

    This is an evidence-routing intent, not a topic lookup: it requires both
    an owned self-reference and a question about the audit's recorded state.
    """
    text = " ".join(str(user_input or "").casefold().split())
    refers_to_audit = bool(re.search(
        r"\b(?:cognitive\s+audit|audit\s+cognitif|auto[- ]calibration|"
        r"self[- ]calibration|chercheur\s+cognitif)\b",
        text,
    ))
    refers_to_self = bool(re.search(
        r"\b(?:your|you|your own|my|ton|ta|tes|toi|tu|votre|vos|lumina['’]s)\b",
        text,
    ))
    asks_for_recorded_state = bool(re.search(
        r"\b(?:current|recorded|latest|last|status|state|snapshot|cycle|"
        r"result|attempt|parameter|target|metric|what|which|did|change|"
        r"actuel|actuelle|enregistré|enregistrée|dernier|dernière|état|"
        r"statut|instantané|cycle|résultat|tentative|paramètre|cible|mesure|"
        r"quelle|quelles|quel|quels|quoi|est-ce|a-t-il|as-tu|"
        r"âge|age)\b",
        text,
    ))
    return refers_to_audit and refers_to_self and asks_for_recorded_state


def _current_focus_progress_route_decision(
    positive_similarity: float, negative_similarity: float,
) -> tuple[str, bool, float]:
    """Require both semantic fit and separation from focus-only intent."""
    positive = float(positive_similarity)
    negative = float(negative_similarity)
    margin = positive - negative
    if positive >= 0.80 and margin >= -0.02:
        return "current_focus_progress_evidence_intent", True, margin
    if positive >= 0.70 and margin >= 0.02:
        return "current_focus_progress_evidence_intent_uncertain", True, margin
    if positive < 0.64 or margin < -0.10:
        return "not_current_focus_progress_evidence_intent", False, margin
    return "current_focus_progress_evidence_intent_uncertain", False, margin


def classify_prompt_source_provenance_intent(
    user_input: str, *, embedder: Any = None,
) -> dict[str, Any]:
    """Classify questions about prompt delivery, distinct from Workspace state.

    This boundary uses multilingual semantic prototypes rather than word
    patterns. It fails open: uncertain/unavailable routing leaves normal
    generation and the Global Workspace route available.
    """
    value = " ".join(str(user_input or "").split()).strip()
    query_sha256 = (
        hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()
        if value else None
    )
    if not value:
        return {
            "status": "empty_input", "route": False,
            "reason_code": "empty_input", "query_chars": 0,
            "query_sha256": None,
        }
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
        with _PROMPT_PROVENANCE_CENTROIDS_LOCK:
            cached = _PROMPT_PROVENANCE_CENTROIDS.get(cache_hint)
        if cached is None:
            vectors, actual_space = encoder([
                *_PROMPT_PROVENANCE_POSITIVE, *_PROMPT_PROVENANCE_NEGATIVE,
                *_SOFTWARE_ARCHITECTURE_POSITIVE, *_SOFTWARE_ARCHITECTURE_NEGATIVE,
                *_GLOBAL_WORKSPACE_STATE_POSITIVE, *_GLOBAL_WORKSPACE_STATE_NEGATIVE,
                *_AFFECT_SELF_INTEGRATION_POSITIVE, *_AFFECT_SELF_INTEGRATION_NEGATIVE,
                *_SOCIAL_AFFECT_STATUS_POSITIVE, *_SOCIAL_AFFECT_STATUS_NEGATIVE,
                *_CURRENT_COGNITIVE_FOCUS_POSITIVE, *_CURRENT_COGNITIVE_FOCUS_NEGATIVE,
                *_AFFECT_SELF_EVIDENCE_POSITIVE, *_AFFECT_SELF_EVIDENCE_NEGATIVE,
                *_CURRENT_FOCUS_PROGRESS_POSITIVE, *_CURRENT_FOCUS_PROGRESS_NEGATIVE,
                *_ACTIVE_GOAL_PLAN_STATE_POSITIVE, *_ACTIVE_GOAL_PLAN_STATE_NEGATIVE,
                *_ACTIVE_GOAL_EXECUTION_REPORT_POSITIVE,
                *_ACTIVE_GOAL_EXECUTION_REPORT_NEGATIVE,
                *_ACTIVE_GOAL_PROGRESS_INTERPRETATION_POSITIVE,
                *_ACTIVE_GOAL_PROGRESS_INTERPRETATION_NEGATIVE,
                *_GOAL_PERSISTENCE_WRITE_POSITIVE,
                *_GOAL_PERSISTENCE_WRITE_NEGATIVE,
                *_GOAL_PERSISTENCE_VERIFICATION_POSITIVE,
                *_GOAL_PERSISTENCE_VERIFICATION_NEGATIVE,
                *_PERSONAL_WORLDVIEW_POSITIVE,
                *_PERSONAL_WORLDVIEW_NEGATIVE,
                value,
            ])
            import numpy as np
            matrix = np.asarray(vectors, dtype="float64")
            provenance_rows = len(_PROMPT_PROVENANCE_POSITIVE) + len(_PROMPT_PROVENANCE_NEGATIVE)
            architecture_rows = len(_SOFTWARE_ARCHITECTURE_POSITIVE) + len(_SOFTWARE_ARCHITECTURE_NEGATIVE)
            workspace_rows = len(_GLOBAL_WORKSPACE_STATE_POSITIVE) + len(_GLOBAL_WORKSPACE_STATE_NEGATIVE)
            affect_rows = len(_AFFECT_SELF_INTEGRATION_POSITIVE) + len(_AFFECT_SELF_INTEGRATION_NEGATIVE)
            social_affect_rows = len(_SOCIAL_AFFECT_STATUS_POSITIVE) + len(_SOCIAL_AFFECT_STATUS_NEGATIVE)
            current_focus_rows = (
                len(_CURRENT_COGNITIVE_FOCUS_POSITIVE)
                + len(_CURRENT_COGNITIVE_FOCUS_NEGATIVE)
            )
            affect_evidence_rows = (
                len(_AFFECT_SELF_EVIDENCE_POSITIVE)
                + len(_AFFECT_SELF_EVIDENCE_NEGATIVE)
            )
            focus_progress_rows = (
                len(_CURRENT_FOCUS_PROGRESS_POSITIVE)
                + len(_CURRENT_FOCUS_PROGRESS_NEGATIVE)
            )
            active_goal_plan_rows = (
                len(_ACTIVE_GOAL_PLAN_STATE_POSITIVE)
                + len(_ACTIVE_GOAL_PLAN_STATE_NEGATIVE)
            )
            active_goal_execution_report_rows = (
                len(_ACTIVE_GOAL_EXECUTION_REPORT_POSITIVE)
                + len(_ACTIVE_GOAL_EXECUTION_REPORT_NEGATIVE)
            )
            active_goal_progress_interpretation_rows = (
                len(_ACTIVE_GOAL_PROGRESS_INTERPRETATION_POSITIVE)
                + len(_ACTIVE_GOAL_PROGRESS_INTERPRETATION_NEGATIVE)
            )
            goal_persistence_write_rows = (
                len(_GOAL_PERSISTENCE_WRITE_POSITIVE)
                + len(_GOAL_PERSISTENCE_WRITE_NEGATIVE)
            )
            goal_persistence_verification_rows = (
                len(_GOAL_PERSISTENCE_VERIFICATION_POSITIVE)
                + len(_GOAL_PERSISTENCE_VERIFICATION_NEGATIVE)
            )
            personal_worldview_rows = (
                len(_PERSONAL_WORLDVIEW_POSITIVE)
                + len(_PERSONAL_WORLDVIEW_NEGATIVE)
            )
            expected_rows = (
                provenance_rows + architecture_rows + workspace_rows + affect_rows
                + social_affect_rows + current_focus_rows + affect_evidence_rows
                + focus_progress_rows + active_goal_plan_rows
                + active_goal_execution_report_rows + 1
                + active_goal_progress_interpretation_rows
                + goal_persistence_write_rows + goal_persistence_verification_rows
                + personal_worldview_rows
            )
            if matrix.ndim != 2 or matrix.shape[0] != expected_rows or not np.isfinite(matrix).all():
                raise ValueError("prompt provenance router received invalid embeddings")
            normalized = matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
            provenance_positive_end = len(_PROMPT_PROVENANCE_POSITIVE)
            provenance_negative_end = provenance_rows
            architecture_positive_end = provenance_rows + len(_SOFTWARE_ARCHITECTURE_POSITIVE)
            architecture_negative_end = provenance_rows + architecture_rows
            workspace_positive_end = architecture_negative_end + len(_GLOBAL_WORKSPACE_STATE_POSITIVE)
            workspace_negative_end = architecture_negative_end + workspace_rows
            affect_positive_end = workspace_negative_end + len(_AFFECT_SELF_INTEGRATION_POSITIVE)
            affect_negative_end = workspace_negative_end + affect_rows
            social_affect_positive_end = affect_negative_end + len(_SOCIAL_AFFECT_STATUS_POSITIVE)
            social_affect_negative_end = social_affect_positive_end + len(_SOCIAL_AFFECT_STATUS_NEGATIVE)
            current_focus_positive_end = (
                social_affect_negative_end + len(_CURRENT_COGNITIVE_FOCUS_POSITIVE)
            )
            current_focus_negative_end = current_focus_positive_end + len(
                _CURRENT_COGNITIVE_FOCUS_NEGATIVE
            )
            affect_evidence_positive_end = (
                current_focus_negative_end + len(_AFFECT_SELF_EVIDENCE_POSITIVE)
            )
            affect_evidence_current_negative_end = (
                affect_evidence_positive_end
                + len(_AFFECT_SELF_EVIDENCE_CURRENT_NEGATIVE)
            )
            affect_evidence_negative_end = (
                affect_evidence_current_negative_end
                + len(_AFFECT_HISTORICAL_FOLLOWUP_PROTOTYPES)
            )
            focus_progress_positive_end = (
                affect_evidence_negative_end + len(_CURRENT_FOCUS_PROGRESS_POSITIVE)
            )
            focus_progress_negative_end = (
                focus_progress_positive_end + len(_CURRENT_FOCUS_PROGRESS_NEGATIVE)
            )
            active_goal_plan_positive_end = (
                focus_progress_negative_end + len(_ACTIVE_GOAL_PLAN_STATE_POSITIVE)
            )
            active_goal_plan_negative_end = (
                active_goal_plan_positive_end + len(_ACTIVE_GOAL_PLAN_STATE_NEGATIVE)
            )
            active_goal_execution_positive_end = (
                active_goal_plan_negative_end
                + len(_ACTIVE_GOAL_EXECUTION_REPORT_POSITIVE)
            )
            active_goal_execution_negative_end = (
                active_goal_execution_positive_end
                + len(_ACTIVE_GOAL_EXECUTION_REPORT_NEGATIVE)
            )
            active_goal_progress_positive_end = (
                active_goal_execution_negative_end
                + len(_ACTIVE_GOAL_PROGRESS_INTERPRETATION_POSITIVE)
            )
            active_goal_progress_negative_end = (
                active_goal_progress_positive_end
                + len(_ACTIVE_GOAL_PROGRESS_INTERPRETATION_NEGATIVE)
            )
            goal_persistence_write_positive_end = (
                active_goal_progress_negative_end + len(_GOAL_PERSISTENCE_WRITE_POSITIVE)
            )
            goal_persistence_write_negative_end = (
                goal_persistence_write_positive_end + len(_GOAL_PERSISTENCE_WRITE_NEGATIVE)
            )
            goal_persistence_verification_positive_end = (
                goal_persistence_write_negative_end
                + len(_GOAL_PERSISTENCE_VERIFICATION_POSITIVE)
            )
            goal_persistence_verification_negative_end = (
                goal_persistence_verification_positive_end
                + len(_GOAL_PERSISTENCE_VERIFICATION_NEGATIVE)
            )
            personal_worldview_positive_end = (
                goal_persistence_verification_negative_end
                + len(_PERSONAL_WORLDVIEW_POSITIVE)
            )
            personal_worldview_negative_end = (
                personal_worldview_positive_end
                + len(_PERSONAL_WORLDVIEW_NEGATIVE)
            )
            positive = normalized[:provenance_positive_end].mean(axis=0)
            negative = normalized[provenance_positive_end:provenance_negative_end].mean(axis=0)
            architecture_positive = normalized[provenance_negative_end:architecture_positive_end].mean(axis=0)
            architecture_negative = normalized[architecture_positive_end:architecture_negative_end].mean(axis=0)
            workspace_positive_examples = normalized[
                architecture_negative_end:workspace_positive_end
            ]
            workspace_negative_examples = normalized[
                workspace_positive_end:workspace_negative_end
            ]
            # Keep per-example affect prototypes. The centroid blended
            # interpretation requests with current-value reports and diluted
            # the former even when their nearest integration example was a
            # materially better semantic match.
            affect_positive = normalized[
                workspace_negative_end:affect_positive_end
            ]
            affect_negative = normalized[
                affect_positive_end:affect_negative_end
            ]
            # Keep each social-intent prototype. The centroid under-scored a
            # clear greeting with an added style request because unrelated
            # negative concepts diluted its positive class.
            social_affect_positive = normalized[
                affect_negative_end:social_affect_positive_end
            ]
            social_affect_negative = normalized[
                social_affect_positive_end:social_affect_negative_end
            ]
            positive /= max(float(np.linalg.norm(positive)), 1e-12)
            negative /= max(float(np.linalg.norm(negative)), 1e-12)
            architecture_positive /= max(float(np.linalg.norm(architecture_positive)), 1e-12)
            architecture_negative /= max(float(np.linalg.norm(architecture_negative)), 1e-12)
            # Keep individual examples for this narrow intent. A centroid
            # blended distinct languages and nearby affect questions together;
            # nearest positive/negative semantic examples preserve that boundary.
            current_focus_positive = normalized[
                social_affect_negative_end:current_focus_positive_end
            ]
            current_focus_negative = normalized[
                current_focus_positive_end:current_focus_negative_end
            ]
            # Retain the individual multilingual examples. A centroid blends
            # languages and adjacent self-report intents together; nearest
            # positive/negative examples preserve this intent boundary.
            affect_evidence_positive = normalized[
                current_focus_negative_end:affect_evidence_positive_end
            ]
            affect_evidence_negative = normalized[
                affect_evidence_positive_end:affect_evidence_current_negative_end
            ]
            historical_affect_examples = normalized[
                affect_evidence_current_negative_end:affect_evidence_negative_end
            ]
            focus_progress_positive = normalized[
                affect_evidence_negative_end:focus_progress_positive_end
            ]
            focus_progress_negative = normalized[
                focus_progress_positive_end:focus_progress_negative_end
            ]
            active_goal_plan_positive = normalized[
                focus_progress_negative_end:active_goal_plan_positive_end
            ]
            active_goal_plan_negative = normalized[
                active_goal_plan_positive_end:active_goal_plan_negative_end
            ]
            active_goal_execution_positive = normalized[
                active_goal_plan_negative_end:active_goal_execution_positive_end
            ]
            active_goal_execution_negative = normalized[
                active_goal_execution_positive_end:active_goal_execution_negative_end
            ]
            active_goal_progress_positive = normalized[
                active_goal_execution_negative_end:active_goal_progress_positive_end
            ]
            active_goal_progress_negative = normalized[
                active_goal_progress_positive_end:active_goal_progress_negative_end
            ]
            goal_persistence_write_positive = normalized[
                active_goal_progress_negative_end:goal_persistence_write_positive_end
            ]
            goal_persistence_write_negative = normalized[
                goal_persistence_write_positive_end:goal_persistence_write_negative_end
            ]
            goal_persistence_verification_positive = normalized[
                goal_persistence_write_negative_end:goal_persistence_verification_positive_end
            ]
            goal_persistence_verification_negative = normalized[
                goal_persistence_verification_positive_end:goal_persistence_verification_negative_end
            ]
            personal_worldview_positive = normalized[
                goal_persistence_verification_negative_end:personal_worldview_positive_end
            ]
            personal_worldview_negative = normalized[
                personal_worldview_positive_end:personal_worldview_negative_end
            ]
            actual_space = str(actual_space)
            if not actual_space.endswith(":text-embedding-nomic-embed-text-v1.5"):
                raise RuntimeError("prompt provenance routing requires Nomic v1.5")
            provenance_positive_examples = normalized[:provenance_positive_end]
            with _PROMPT_PROVENANCE_CENTROIDS_LOCK:
                _PROMPT_PROVENANCE_CENTROIDS[actual_space] = (
                    positive, negative, architecture_positive, architecture_negative,
                    workspace_positive_examples, workspace_negative_examples,
                    affect_positive, affect_negative,
                    social_affect_positive, social_affect_negative,
                    current_focus_positive, current_focus_negative,
                    affect_evidence_positive, affect_evidence_negative,
                    historical_affect_examples,
                    focus_progress_positive, focus_progress_negative,
                    active_goal_plan_positive, active_goal_plan_negative,
                    active_goal_execution_positive, active_goal_execution_negative,
                    active_goal_progress_positive, active_goal_progress_negative,
                    goal_persistence_write_positive, goal_persistence_write_negative,
                    goal_persistence_verification_positive,
                    goal_persistence_verification_negative,
                    personal_worldview_positive,
                    personal_worldview_negative,
                    provenance_positive_examples,
                )
            query = normalized[-1]
        else:
            (
                positive, negative, architecture_positive, architecture_negative,
                workspace_positive_examples, workspace_negative_examples,
                affect_positive, affect_negative,
                social_affect_positive, social_affect_negative,
                current_focus_positive, current_focus_negative,
                affect_evidence_positive, affect_evidence_negative,
                historical_affect_examples,
                focus_progress_positive, focus_progress_negative,
                active_goal_plan_positive, active_goal_plan_negative,
                active_goal_execution_positive, active_goal_execution_negative,
                active_goal_progress_positive, active_goal_progress_negative,
                goal_persistence_write_positive, goal_persistence_write_negative,
                goal_persistence_verification_positive,
                goal_persistence_verification_negative,
                personal_worldview_positive,
                personal_worldview_negative,
                provenance_positive_examples,
            ) = cached
            vectors, actual_space = encoder(value)
            import numpy as np
            query = np.asarray(vectors, dtype="float64").reshape(-1)
            if query.size != positive.size or not np.isfinite(query).all():
                raise ValueError("prompt provenance query embedding is incompatible")
            query /= max(float(np.linalg.norm(query)), 1e-12)

        positive_score = float(query @ positive)
        negative_score = float(query @ negative)
        margin = positive_score - negative_score
        if positive_score >= 0.70 and margin >= 0.06:
            status, route = "prompt_provenance_intent", True
        elif positive_score < 0.64 or margin < 0.0:
            status, route = "not_prompt_provenance_intent", False
        else:
            status, route = "intent_uncertain", False
        architecture_positive_score = float(query @ architecture_positive)
        architecture_negative_score = float(query @ architecture_negative)
        architecture_margin = architecture_positive_score - architecture_negative_score
        if architecture_positive_score >= 0.72 and architecture_margin >= 0.05:
            architecture_status, architecture_route = "software_architecture_intent", True
        elif architecture_positive_score < 0.66 or architecture_margin < 0.0:
            architecture_status, architecture_route = "not_software_architecture_intent", False
        else:
            architecture_status, architecture_route = "architecture_intent_uncertain", False
        workspace_positive_score = max(
            float(query @ example) for example in workspace_positive_examples
        )
        workspace_negative_score = max(
            float(query @ example) for example in workspace_negative_examples
        )
        workspace_margin = workspace_positive_score - workspace_negative_score
        # A centroid blends current-state requests with many different
        # snapshot phrasings and dilutes clear questions such as "what is
        # selected right now". Compare the nearest positive and negative
        # examples; architecture, explanation, and historical recall remain
        # explicit negative controls.
        if workspace_positive_score >= 0.75 and workspace_margin >= 0.05:
            workspace_status, workspace_route = "global_workspace_state_intent", True
        elif workspace_positive_score < 0.64 or workspace_margin < 0.0:
            workspace_status, workspace_route = "not_global_workspace_state_intent", False
        else:
            workspace_status, workspace_route = "workspace_state_intent_uncertain", False
        affect_positive_score = max(
            float(query @ example) for example in affect_positive
        )
        affect_negative_score = max(
            float(query @ example) for example in affect_negative
        )
        affect_margin = affect_positive_score - affect_negative_score
        # This within-class margin is retained as a confidence signal. The
        # cross-route decision below compares nearest positive prototypes from
        # both affect intents on the same basis, because their positive/negative
        # banks overlap around recorded events.
        if affect_positive_score >= 0.72 and affect_margin >= 0.04:
            affect_status, affect_route = "affect_self_integration_intent", True
        elif affect_positive_score < 0.66 or affect_margin < 0.0:
            affect_status, affect_route = "not_affect_self_integration_intent", False
        else:
            affect_status, affect_route = "affect_self_integration_intent_uncertain", False
        social_affect_positive_score = _mean_top_k_similarity(
            query, social_affect_positive,
        )
        social_affect_negative_score = _mean_top_k_similarity(
            query, social_affect_negative,
        )
        social_affect_margin = social_affect_positive_score - social_affect_negative_score
        if social_affect_positive_score >= 0.68 and social_affect_margin >= 0.10:
            social_affect_status, social_affect_route = "social_affect_status_intent", True
        elif social_affect_positive_score < 0.64 or social_affect_margin < 0.0:
            social_affect_status, social_affect_route = "not_social_affect_status_intent", False
        else:
            social_affect_status, social_affect_route = "social_affect_status_intent_uncertain", False
        current_focus_positive_score = max(
            float(query @ example) for example in current_focus_positive
        )
        current_focus_negative_score = max(
            float(query @ example) for example in current_focus_negative
        )
        current_focus_margin = current_focus_positive_score - current_focus_negative_score
        # Nearest-example similarity retains distinct multilingual phrasings;
        # the negative examples reject adjacent social, affect, philosophy,
        # and architecture questions. Scores are not calibrated probabilities.
        if current_focus_positive_score >= 0.68 and current_focus_margin >= 0.04:
            current_focus_status, current_focus_route = "current_cognitive_focus_intent", True
        elif current_focus_positive_score < 0.60 or current_focus_margin < 0.0:
            current_focus_status, current_focus_route = "not_current_cognitive_focus_intent", False
        else:
            current_focus_status, current_focus_route = "current_cognitive_focus_intent_uncertain", False

        # A question about the recorded *reason for selecting* a focus is
        # narrower than a current-focus report. The route is computed from
        # multilingual Nomic prototypes already included in the batched
        # embedding pass. Earlier current-focus examples act as semantic
        # negatives, so a plain "what is your focus?" does not activate this
        # route. These similarity scores are not calibrated probabilities.
        focus_rationale_example_count = _CURRENT_FOCUS_SELECTION_RATIONALE_EXAMPLE_COUNT
        if len(current_focus_positive) <= focus_rationale_example_count:
            raise ValueError("current-focus rationale prototypes lack contrast examples")
        focus_rationale_positive = current_focus_positive[-focus_rationale_example_count:]
        focus_rationale_negative = current_focus_positive[:-focus_rationale_example_count]
        focus_rationale_positive_score = max(
            float(query @ example) for example in focus_rationale_positive
        )
        focus_rationale_negative_score = max(
            float(query @ example) for example in focus_rationale_negative
        )
        focus_rationale_margin = (
            focus_rationale_positive_score - focus_rationale_negative_score
        )
        if focus_rationale_positive_score >= 0.68 and focus_rationale_margin >= 0.04:
            focus_rationale_status, focus_rationale_route = (
                "current_focus_selection_rationale_intent", True
            )
        elif focus_rationale_positive_score < 0.60 or focus_rationale_margin < 0.0:
            focus_rationale_status, focus_rationale_route = (
                "not_current_focus_selection_rationale_intent", False
            )
        else:
            focus_rationale_status, focus_rationale_route = (
                "current_focus_selection_rationale_intent_uncertain", False
            )
        focus_rationale_example_similarities = [
            float(query @ example) for example in focus_rationale_positive
        ]
        focus_rationale_language = _CURRENT_FOCUS_SELECTION_RATIONALE_LANGUAGES[
            int(max(range(len(focus_rationale_example_similarities)),
                    key=focus_rationale_example_similarities.__getitem__))
        ]
        if focus_rationale_route:
            # This narrower route is also a current-focus dialogue request.
            # Let its contrastive margin participate in the existing dialogue
            # handoff so the adjacent answer remains the referent.
            current_focus_status = "current_cognitive_focus_intent"
            current_focus_route = True
            current_focus_positive_score = max(
                current_focus_positive_score, focus_rationale_positive_score,
            )
            current_focus_margin = max(current_focus_margin, focus_rationale_margin)

        focus_progress_positive_score = max(
            float(query @ example) for example in focus_progress_positive
        )
        focus_progress_negative_score = max(
            float(query @ example) for example in focus_progress_negative
        )
        focus_progress_margin = focus_progress_positive_score - focus_progress_negative_score
        focus_progress_status, focus_progress_route, focus_progress_margin = (
            _current_focus_progress_route_decision(
                focus_progress_positive_score, focus_progress_negative_score,
            )
        )
        focus_progress_reason_code = "cross_lingual_semantic_prototype_margin"

        active_goal_plan_positive_score = max(
            float(query @ example) for example in active_goal_plan_positive
        )
        active_goal_plan_negative_score = max(
            float(query @ example) for example in active_goal_plan_negative
        )
        active_goal_plan_margin = (
            active_goal_plan_positive_score - active_goal_plan_negative_score
        )
        if active_goal_plan_positive_score >= 0.70 and active_goal_plan_margin >= 0.05:
            active_goal_plan_status, active_goal_plan_route = (
                "active_goal_plan_state_intent", True
            )
        elif active_goal_plan_positive_score < 0.62 or active_goal_plan_margin < 0.0:
            active_goal_plan_status, active_goal_plan_route = (
                "not_active_goal_plan_state_intent", False
            )
        else:
            active_goal_plan_status, active_goal_plan_route = (
                "active_goal_plan_state_intent_uncertain", False
            )

        active_goal_execution_positive_score = max(
            float(query @ example) for example in active_goal_execution_positive
        )
        active_goal_execution_negative_score = max(
            float(query @ example) for example in active_goal_execution_negative
        )
        active_goal_execution_margin = (
            active_goal_execution_positive_score - active_goal_execution_negative_score
        )
        if (
            active_goal_execution_positive_score >= 0.70
            and active_goal_execution_margin >= 0.05
        ):
            active_goal_execution_status, active_goal_execution_route = (
                "active_goal_execution_report_intent", True
            )
        elif (
            active_goal_execution_positive_score < 0.62
            or active_goal_execution_margin < 0.0
        ):
            active_goal_execution_status, active_goal_execution_route = (
                "not_active_goal_execution_report_intent", False
            )
        else:
            active_goal_execution_status, active_goal_execution_route = (
                "active_goal_execution_report_intent_uncertain", False
            )

        active_goal_progress_positive_score = max(
            float(query @ example) for example in active_goal_progress_positive
        )
        active_goal_progress_negative_score = max(
            float(query @ example) for example in active_goal_progress_negative
        )
        active_goal_progress_margin = (
            active_goal_progress_positive_score - active_goal_progress_negative_score
        )
        if active_goal_progress_positive_score >= 0.70 and active_goal_progress_margin >= 0.05:
            active_goal_progress_status, active_goal_progress_route = (
                "active_goal_progress_interpretation_intent", True
            )
        elif active_goal_progress_positive_score < 0.62 or active_goal_progress_margin < 0.0:
            active_goal_progress_status, active_goal_progress_route = (
                "not_active_goal_progress_interpretation_intent", False
            )
        else:
            active_goal_progress_status, active_goal_progress_route = (
                "active_goal_progress_interpretation_intent_uncertain", False
            )

        goal_write_positive_score = max(
            float(query @ example) for example in goal_persistence_write_positive
        )
        goal_write_negative_score = max(
            float(query @ example) for example in goal_persistence_write_negative
        )
        goal_write_margin = goal_write_positive_score - goal_write_negative_score
        # A lower calibrated margin than read-only verification is acceptable
        # for writes because this route is also constrained by an explicit
        # structured request parser and a verified persistence transaction.
        # Keep the semantic floor and a positive contrast against neighboring
        # intents; do not turn an uncertain route into a write.
        if goal_write_positive_score >= 0.72 and goal_write_margin >= 0.05:
            goal_write_status, goal_write_route = "goal_persistence_write_intent", True
        elif goal_write_positive_score < 0.64 or goal_write_margin < 0.0:
            goal_write_status, goal_write_route = "not_goal_persistence_write_intent", False
        else:
            goal_write_status, goal_write_route = "goal_persistence_write_intent_uncertain", False

        goal_verification_positive_score = max(
            float(query @ example) for example in goal_persistence_verification_positive
        )
        goal_verification_negative_score = max(
            float(query @ example) for example in goal_persistence_verification_negative
        )
        goal_verification_margin = (
            goal_verification_positive_score - goal_verification_negative_score
        )
        if goal_verification_positive_score >= 0.72 and goal_verification_margin >= 0.08:
            goal_verification_status, goal_verification_route = (
                "goal_persistence_verification_intent", True
            )
        elif goal_verification_positive_score < 0.64 or goal_verification_margin < 0.0:
            goal_verification_status, goal_verification_route = (
                "not_goal_persistence_verification_intent", False
            )
        else:
            goal_verification_status, goal_verification_route = (
                "goal_persistence_verification_intent_uncertain", False
            )

        personal_worldview_positive_score = max(
            float(query @ example) for example in personal_worldview_positive
        )
        personal_worldview_negative_score = max(
            float(query @ example) for example in personal_worldview_negative
        )
        personal_worldview_margin = (
            personal_worldview_positive_score - personal_worldview_negative_score
        )
        if personal_worldview_positive_score >= 0.76 and personal_worldview_margin >= 0.06:
            personal_worldview_status, personal_worldview_route = (
                "personal_worldview_position_intent", True
            )
        elif personal_worldview_positive_score < 0.66 or personal_worldview_margin < 0.0:
            personal_worldview_status, personal_worldview_route = (
                "not_personal_worldview_position_intent", False
            )
        else:
            personal_worldview_status, personal_worldview_route = (
                "personal_worldview_intent_uncertain", False
            )
        active_goal_progress_reason = "nearest_semantic_prototype_margin"
        goal_write_reason = "nearest_semantic_prototype_margin"
        goal_verification_reason = "nearest_semantic_prototype_margin"
        goal_route_arbitration: list[dict[str, Any]] = []

        # These three routes have incompatible effects: interpret a recorded
        # plan, inspect persistence, or write new persistent state. Embedding
        # similarity can put an active-goal question near more than one route,
        # so choose only a clear margin winner. Close scores abstain instead of
        # allowing multiple deterministic handlers to claim the same turn.
        semantic_goal_routes = [
            (
                "active_goal_progress_interpretation",
                active_goal_progress_route,
                active_goal_progress_margin,
            ),
            ("goal_persistence_write", goal_write_route, goal_write_margin),
            (
                "goal_persistence_verification",
                goal_verification_route,
                goal_verification_margin,
            ),
        ]
        selected_goal_routes = sorted(
            (row for row in semantic_goal_routes if row[1]),
            key=lambda row: row[2], reverse=True,
        )
        if len(selected_goal_routes) > 1:
            winner, _, winning_margin = selected_goal_routes[0]
            runner_up, _, runner_up_margin = selected_goal_routes[1]
            if winning_margin - runner_up_margin >= 0.05:
                suppressed_goal_routes = {row[0] for row in selected_goal_routes[1:]}
                arbitration_reason = f"winner_{winner}"
                if "active_goal_progress_interpretation" in suppressed_goal_routes:
                    active_goal_progress_route = False
                    active_goal_progress_status = (
                        "not_active_goal_progress_interpretation_intent"
                    )
                    active_goal_progress_reason = "semantic_route_arbitration"
                if "goal_persistence_write" in suppressed_goal_routes:
                    goal_write_route = False
                    goal_write_status = "not_goal_persistence_write_intent"
                    goal_write_reason = "semantic_route_arbitration"
                if "goal_persistence_verification" in suppressed_goal_routes:
                    goal_verification_route = False
                    goal_verification_status = (
                        "not_goal_persistence_verification_intent"
                    )
                    goal_verification_reason = "semantic_route_arbitration"
                goal_route_arbitration.append({
                    "left": winner,
                    "right": runner_up,
                    "winner": winner,
                    "reason_code": "clearer_semantic_intent",
                    "margin": round(winning_margin - runner_up_margin, 4),
                })
            else:
                for route_name, _, _ in selected_goal_routes:
                    if route_name == "active_goal_progress_interpretation":
                        active_goal_progress_route = False
                        active_goal_progress_status = (
                            "active_goal_progress_interpretation_intent_uncertain"
                        )
                        active_goal_progress_reason = "semantic_route_arbitration"
                    elif route_name == "goal_persistence_write":
                        goal_write_route = False
                        goal_write_status = "goal_persistence_write_intent_uncertain"
                        goal_write_reason = "semantic_route_arbitration"
                    elif route_name == "goal_persistence_verification":
                        goal_verification_route = False
                        goal_verification_status = (
                            "goal_persistence_verification_intent_uncertain"
                        )
                        goal_verification_reason = "semantic_route_arbitration"
                goal_route_arbitration.append({
                    "left": selected_goal_routes[0][0],
                    "right": selected_goal_routes[1][0],
                    "winner": "none",
                    "reason_code": "semantic_intents_too_close",
                    "margin": round(
                        winning_margin - runner_up_margin, 4
                    ),
                })

        # A question about the current attention item can also resemble a
        # request for the entire Global Workspace snapshot. These routes have
        # incompatible answer surfaces: the latter is a diagnostic dump,
        # while the former should report only the selected focus. Compare their
        # nearest positive-prototype similarities, which share the same model
        # and reducer. When those scores are close, prefer the narrower focus
        # projection instead of activating both handlers and letting the broad
        # snapshot overwrite the answer. Full-snapshot requests retain their
        # route when their own positive evidence is clearly stronger.
        workspace_route, current_focus_route, workspace_focus_arbitration = (
            _arbitrate_semantic_route_pair(
                "global_workspace_state", workspace_route, workspace_positive_score,
                "current_cognitive_focus", current_focus_route,
                current_focus_positive_score,
                dominance_margin=0.03,
                score_basis="nearest_positive_prototype_similarity",
                close_score_winner="current_cognitive_focus",
            )
        )
        affect_evidence_positive_score = max(
            float(query @ example) for example in affect_evidence_positive
        )
        # Historical follow-up prototypes have their own route and score
        # below. Reusing them as negatives for a current evidence request
        # makes one bank veto the other: a present-tense request for exact
        # affect values and their latest recorded source can be rejected just
        # because it resembles a question about a feeling mentioned earlier.
        # Keep each route's negative bank independent while retaining all
        # non-historical counterexamples for the current snapshot route.
        affect_evidence_negative_score = max(
            float(query @ example)
            for example in affect_evidence_negative
        )
        affect_evidence_margin = affect_evidence_positive_score - affect_evidence_negative_score
        affect_historical_positive_score = max(
            float(query @ example) for example in historical_affect_examples
        )
        affect_historical_negative_score = affect_evidence_positive_score
        affect_historical_margin = (
            affect_historical_positive_score - affect_historical_negative_score
        )
        affect_historical_followup_route = bool(
            affect_historical_positive_score >= 0.65
            and affect_historical_margin >= 0.04
        )
        affect_historical_followup_reason_code = (
            "cross_lingual_semantic_prototype_margin"
        )
        # A live measurement question scored 0.6672 versus a 0.5499 negative
        # match: its strong +0.1173 margin was rejected only by the former
        # 0.68 absolute floor. Keep a semantic margin requirement and a
        # conservative 0.65 floor; negative controls remain separated.
        if affect_evidence_positive_score >= 0.65 and affect_evidence_margin >= 0.03:
            affect_evidence_status, affect_evidence_route = "affect_self_evidence_intent", True
        elif affect_evidence_positive_score < 0.62 or affect_evidence_margin < 0.0:
            affect_evidence_status, affect_evidence_route = "not_affect_self_evidence_intent", False
        else:
            affect_evidence_status, affect_evidence_route = "affect_self_evidence_intent_uncertain", False

        # Current-state evidence and historical-affect follow-up are mutually
        # different answer scopes. They share vocabulary, so score both
        # against their own negative banks and, when both pass, compare their
        # nearest positive prototypes in the same Nomic space. This preserves
        # strong current requests without routing prior-turn follow-ups to the
        # current-state renderer (and vice versa).
        (
            affect_evidence_route,
            affect_historical_followup_route,
            affect_current_historical_arbitration,
        ) = _arbitrate_semantic_route_pair(
            "affect_self_evidence", affect_evidence_route,
            affect_evidence_positive_score,
            "historical_affect_followup", affect_historical_followup_route,
            affect_historical_positive_score,
            dominance_margin=0.05,
            score_basis="nearest_positive_prototype_similarity",
        )
        if affect_current_historical_arbitration:
            if not affect_evidence_route:
                affect_evidence_status = "not_affect_self_evidence_intent"
                affect_evidence_reason_code = "semantic_route_arbitration"
            if not affect_historical_followup_route:
                affect_historical_followup_reason_code = "semantic_route_arbitration"

        (
            affect_historical_followup_route,
            focus_progress_route,
            historical_focus_progress_overridden,
        ) = _arbitrate_historical_affect_vs_current_focus_progress(
            historical_affect_route=affect_historical_followup_route,
            current_focus_progress_route=focus_progress_route,
        )
        historical_focus_progress_arbitration = []
        if historical_focus_progress_overridden:
            focus_progress_status = "not_current_focus_progress_evidence_intent"
            focus_progress_reason_code = "semantic_route_arbitration"
            historical_focus_progress_arbitration.append({
                "suppressed_route": "current_focus_progress_evidence",
                "retained_route": "historical_affect_followup",
                "historical_route_margin": round(affect_historical_margin, 4),
                "focus_progress_route_margin": round(focus_progress_margin, 4),
                "reason_code": "specific_historical_affect_followup",
            })

        # Evidence-only and interpretive requests can share affect vocabulary
        # and both mention recorded events. Compare their nearest positive
        # matches directly on the same embedding space before choosing an
        # incompatible renderer. A materially clearer synthesis match may be
        # selected even when its broad negative bank is close; a clearer
        # evidence route retains the bounded factual renderer.
        affect_route, affect_evidence_route, affect_route_arbitration = (
            _arbitrate_affect_evidence_and_integration(
                integration_route=affect_route,
                integration_score=affect_positive_score,
                evidence_route=affect_evidence_route,
                evidence_score=affect_evidence_positive_score,
            )
        )
        if affect_route_arbitration:
            if affect_route:
                affect_status = "affect_self_integration_intent"
            if not affect_evidence_route:
                affect_evidence_status = "not_affect_self_evidence_intent"
            elif affect_evidence_route and not affect_route:
                affect_status = "not_affect_self_integration_intent"

        # Current affect evidence and current-focus progress are competing
        # answer surfaces. Both detectors use the maximum cosine similarity
        # over their positive prototypes, so compare those same-basis scores
        # before either route can select a deterministic renderer. Without
        # this arbitration a weak/uncertain progress match can replace a much
        # stronger affect request after both contexts have been assembled.
        (
            affect_evidence_route,
            focus_progress_route,
            affect_progress_arbitration,
        ) = _arbitrate_semantic_route_pair(
            "affect_self_evidence", affect_evidence_route,
            affect_evidence_positive_score,
            "current_focus_progress_evidence", focus_progress_route,
            focus_progress_positive_score,
            dominance_margin=0.05,
            score_basis="nearest_positive_prototype_similarity",
        )
        if affect_progress_arbitration:
            if not affect_evidence_route:
                affect_evidence_status = "not_affect_self_evidence_intent"
                affect_evidence_reason_code = "semantic_route_arbitration"
            if not focus_progress_route:
                focus_progress_status = "not_current_focus_progress_evidence_intent"
                focus_progress_reason_code = "semantic_route_arbitration"

        provenance_reason_code = "cross_lingual_semantic_centroid_margin"
        workspace_reason_code = "cross_lingual_semantic_prototype_margin"
        current_focus_reason_code = "nearest_semantic_prototype_margin"
        affect_evidence_reason_code = "cross_lingual_semantic_prototype_margin"
        affect_integration_reason_code = (
            "cross_affect_intent_positive_dominance"
            if affect_route_arbitration and affect_route
            else "semantic_route_arbitration"
            if affect_route_arbitration
            else "nearest_semantic_prototype_margin"
        )
        social_affect_reason_code = "cross_lingual_semantic_centroid_margin"
        if affect_route_arbitration and not affect_evidence_route:
            affect_evidence_reason_code = "semantic_route_arbitration"
        if affect_current_historical_arbitration and not affect_evidence_route:
            affect_evidence_reason_code = "semantic_route_arbitration"
        if affect_progress_arbitration:
            if not affect_evidence_route:
                affect_evidence_reason_code = "semantic_route_arbitration"
            if not focus_progress_route:
                focus_progress_reason_code = "semantic_route_arbitration"
        (
            current_focus_route,
            _adjacent_intent_routes,
            semantic_route_arbitration,
        ) = _arbitrate_focus_adjacent_intents(
            focus_route=current_focus_route,
            focus_score=current_focus_positive_score,
            candidates={
                "affect_self_evidence": (
                    affect_evidence_route, affect_evidence_positive_score,
                ),
                "affect_self_integration": (affect_route, affect_positive_score),
                "social_affect_status": (
                    social_affect_route, social_affect_positive_score,
                ),
            },
        )
        semantic_route_arbitration.extend(affect_progress_arbitration)
        semantic_route_arbitration.extend(affect_route_arbitration)
        semantic_route_arbitration.extend(affect_current_historical_arbitration)
        semantic_route_arbitration.extend(goal_route_arbitration)
        semantic_route_arbitration.extend(historical_focus_progress_arbitration)
        (
            active_goal_plan_route,
            current_focus_route,
            plan_focus_arbitration,
        ) = _arbitrate_semantic_route_pair(
            "active_goal_plan_state", active_goal_plan_route,
            active_goal_plan_positive_score,
            "current_cognitive_focus", current_focus_route,
            current_focus_positive_score,
            dominance_margin=0.05,
            score_basis="nearest_positive_prototype_similarity",
        )
        if plan_focus_arbitration:
            semantic_route_arbitration.extend(plan_focus_arbitration)
            if not active_goal_plan_route:
                active_goal_plan_status = "not_active_goal_plan_state_intent"
            if not current_focus_route:
                current_focus_status = "not_current_cognitive_focus_intent"
        semantic_route_arbitration.extend(workspace_focus_arbitration)
        if workspace_focus_arbitration and not workspace_route:
            if workspace_status == "global_workspace_state_intent":
                workspace_status = "not_global_workspace_state_intent"
            workspace_reason_code = "semantic_route_arbitration"
        if workspace_focus_arbitration and not current_focus_route:
            if current_focus_status == "current_cognitive_focus_intent":
                current_focus_status = "not_current_cognitive_focus_intent"
            current_focus_reason_code = "semantic_route_arbitration"
        if not current_focus_route and current_focus_status == "current_cognitive_focus_intent":
            current_focus_status = "not_current_cognitive_focus_intent"
            current_focus_reason_code = "semantic_route_arbitration"
        if not _adjacent_intent_routes.get("affect_self_evidence", affect_evidence_route):
            affect_evidence_route = False
            affect_evidence_status = "not_affect_self_evidence_intent"
            affect_evidence_reason_code = "semantic_route_arbitration"
        if not _adjacent_intent_routes.get("affect_self_integration", affect_route):
            affect_route = False
            affect_status = "not_affect_self_integration_intent"
            affect_integration_reason_code = "semantic_route_arbitration"
        if not _adjacent_intent_routes.get("social_affect_status", social_affect_route):
            social_affect_route = False
            social_affect_status = "not_social_affect_status_intent"
            social_affect_reason_code = "semantic_route_arbitration"
        # These answer intents are compatible: a user can ask for a natural
        # affect check-in and whether a causal event is actually recorded in
        # the same turn. Keep both independently selected routes. The evidence
        # renderer provides the fuller answer when that route is selected;
        # comparing the legacy max-similarity evidence margin with the social
        # top-three margin incorrectly discarded evidence on compound queries.
        route, affect_evidence_route, _provenance_affect_arbitration = (
            _arbitrate_semantic_route_pair(
                "prompt_source_provenance", route,
                _mean_top_k_similarity(query, provenance_positive_examples),
                "affect_self_evidence", affect_evidence_route,
                _mean_top_k_similarity(query, affect_evidence_positive),
                # The route detectors use different negative banks and
                # aggregation rules. Their margins and nearest-example scores
                # cannot be compared directly. For arbitration, use the same
                # mean of the three closest positive prototypes in both
                # classes, then retain both only when that evidence is close.
                dominance_margin=0.03,
                score_basis="mean_top_3_positive_similarity",
            )
        )
        if _provenance_affect_arbitration:
            semantic_route_arbitration.extend(_provenance_affect_arbitration)
            if not route:
                status = "not_prompt_provenance_intent"
                provenance_reason_code = "semantic_route_arbitration"
            if not affect_evidence_route:
                affect_evidence_status = "not_affect_self_evidence_intent"
                affect_evidence_reason_code = "semantic_route_arbitration"
        return {
            "status": status,
            "route": route,
            "query_chars": len(value),
            "query_sha256": query_sha256,
            "embedding_space": str(actual_space),
            "positive_similarity": round(positive_score, 4),
            "negative_similarity": round(negative_score, 4),
            "margin": round(margin, 4),
            "score_semantics": "uncalibrated Nomic v1.5 cosine routing score; not a probability",
            "embedding_space": actual_space,
            "reason_code": provenance_reason_code,
            "software_architecture_status": architecture_status,
            "software_architecture_route": architecture_route,
            "software_architecture_positive_similarity": round(architecture_positive_score, 4),
            "software_architecture_negative_similarity": round(architecture_negative_score, 4),
            "software_architecture_margin": round(architecture_margin, 4),
            "software_architecture_reason_code": "cross_lingual_semantic_centroid_margin",
            "global_workspace_state_status": workspace_status,
            "global_workspace_state_route": workspace_route,
            "global_workspace_state_positive_similarity": round(workspace_positive_score, 4),
            "global_workspace_state_negative_similarity": round(workspace_negative_score, 4),
            "global_workspace_state_margin": round(workspace_margin, 4),
            "global_workspace_state_reason_code": workspace_reason_code,
            "affect_self_integration_status": affect_status,
            "affect_self_integration_route": affect_route,
            "affect_self_integration_positive_similarity": round(affect_positive_score, 4),
            "affect_self_integration_negative_similarity": round(affect_negative_score, 4),
            "affect_self_integration_margin": round(affect_margin, 4),
            "affect_self_integration_reason_code": affect_integration_reason_code,
            "social_affect_status": social_affect_status,
            "social_affect_status_route": social_affect_route,
            "social_affect_status_positive_similarity": round(social_affect_positive_score, 4),
            "social_affect_status_negative_similarity": round(social_affect_negative_score, 4),
            "social_affect_status_margin": round(social_affect_margin, 4),
            "social_affect_status_reason_code": social_affect_reason_code,
            "current_cognitive_focus_status": current_focus_status,
            "current_cognitive_focus_route": current_focus_route,
            "current_cognitive_focus_positive_similarity": round(current_focus_positive_score, 4),
            "current_cognitive_focus_negative_similarity": round(current_focus_negative_score, 4),
            "current_cognitive_focus_margin": round(current_focus_margin, 4),
            "current_cognitive_focus_reason_code": current_focus_reason_code,
            "current_focus_selection_rationale_status": focus_rationale_status,
            "current_focus_selection_rationale_route": focus_rationale_route,
            "current_focus_selection_rationale_positive_similarity": round(
                focus_rationale_positive_score, 4
            ),
            "current_focus_selection_rationale_negative_similarity": round(
                focus_rationale_negative_score, 4
            ),
            "current_focus_selection_rationale_margin": round(focus_rationale_margin, 4),
            "current_focus_selection_rationale_reason_code": (
                "cross_lingual_semantic_prototype_margin"
            ),
            "current_focus_selection_rationale_language": focus_rationale_language,
            "current_focus_progress_evidence_status": focus_progress_status,
            "current_focus_progress_evidence_route": focus_progress_route,
            "current_focus_progress_positive_similarity": round(focus_progress_positive_score, 4),
            "current_focus_progress_negative_similarity": round(focus_progress_negative_score, 4),
            "current_focus_progress_margin": round(focus_progress_margin, 4),
            "current_focus_progress_reason_code": focus_progress_reason_code,
            "active_goal_plan_state_status": active_goal_plan_status,
            "active_goal_plan_state_route": active_goal_plan_route,
            "active_goal_plan_state_positive_similarity": round(active_goal_plan_positive_score, 4),
            "active_goal_plan_state_negative_similarity": round(active_goal_plan_negative_score, 4),
            "active_goal_plan_state_margin": round(active_goal_plan_margin, 4),
            "active_goal_plan_state_reason_code": "nearest_semantic_prototype_margin",
            "active_goal_execution_report_status": active_goal_execution_status,
            "active_goal_execution_report_route": active_goal_execution_route,
            "active_goal_execution_report_positive_similarity": round(
                active_goal_execution_positive_score, 4
            ),
            "active_goal_execution_report_negative_similarity": round(
                active_goal_execution_negative_score, 4
            ),
            "active_goal_execution_report_margin": round(
                active_goal_execution_margin, 4
            ),
            "active_goal_execution_report_reason_code": "nearest_semantic_prototype_margin",
            "active_goal_progress_interpretation_status": active_goal_progress_status,
            "active_goal_progress_interpretation_route": active_goal_progress_route,
            "active_goal_progress_interpretation_positive_similarity": round(
                active_goal_progress_positive_score, 4
            ),
            "active_goal_progress_interpretation_negative_similarity": round(
                active_goal_progress_negative_score, 4
            ),
            "active_goal_progress_interpretation_margin": round(
                active_goal_progress_margin, 4
            ),
            "active_goal_progress_interpretation_reason_code": active_goal_progress_reason,
            "goal_persistence_write_status": goal_write_status,
            "goal_persistence_write_route": goal_write_route,
            "goal_persistence_write_positive_similarity": round(goal_write_positive_score, 4),
            "goal_persistence_write_negative_similarity": round(goal_write_negative_score, 4),
            "goal_persistence_write_margin": round(goal_write_margin, 4),
            "goal_persistence_write_reason_code": goal_write_reason,
            "goal_persistence_verification_status": goal_verification_status,
            "goal_persistence_verification_route": goal_verification_route,
            "goal_persistence_verification_positive_similarity": round(
                goal_verification_positive_score, 4
            ),
            "goal_persistence_verification_negative_similarity": round(
                goal_verification_negative_score, 4
            ),
            "goal_persistence_verification_margin": round(goal_verification_margin, 4),
            "goal_persistence_verification_reason_code": goal_verification_reason,
            "personal_worldview_position_status": personal_worldview_status,
            "personal_worldview_position_route": personal_worldview_route,
            "personal_worldview_position_positive_similarity": round(
                personal_worldview_positive_score, 4
            ),
            "personal_worldview_position_negative_similarity": round(
                personal_worldview_negative_score, 4
            ),
            "personal_worldview_position_margin": round(personal_worldview_margin, 4),
            "personal_worldview_position_reason_code": "cross_lingual_semantic_prototype_margin",
            "affect_self_evidence_status": affect_evidence_status,
            "affect_self_evidence_route": affect_evidence_route,
            "affect_self_evidence_positive_similarity": round(affect_evidence_positive_score, 4),
            "affect_self_evidence_negative_similarity": round(affect_evidence_negative_score, 4),
            "affect_self_evidence_margin": round(affect_evidence_margin, 4),
            "affect_self_evidence_reason_code": affect_evidence_reason_code,
            "affect_historical_followup_route": affect_historical_followup_route,
            "affect_historical_followup_status": (
                "historical_affect_followup_intent"
                if affect_historical_followup_route
                else "not_historical_affect_followup_intent"
            ),
            "affect_historical_followup_positive_similarity": round(
                affect_historical_positive_score, 4,
            ),
            "affect_historical_followup_negative_similarity": round(
                affect_historical_negative_score, 4,
            ),
            "affect_historical_followup_margin": round(
                affect_historical_margin, 4,
            ),
            "affect_historical_followup_reason_code": (
                affect_historical_followup_reason_code
            ),
            "semantic_route_arbitration": semantic_route_arbitration,
        }
    except Exception as exc:
        return {
            "status": "router_unavailable",
            "route": False,
            "query_chars": len(value),
            "query_sha256": query_sha256,
            "reason_code": type(exc).__name__,
            "score_semantics": "unavailable; preserve normal generation",
            "software_architecture_status": "router_unavailable",
            "software_architecture_route": False,
            "software_architecture_reason_code": type(exc).__name__,
            "global_workspace_state_status": "router_unavailable",
            "global_workspace_state_route": False,
            "global_workspace_state_reason_code": type(exc).__name__,
            "affect_self_integration_status": "router_unavailable",
            "affect_self_integration_route": False,
            "affect_self_integration_reason_code": type(exc).__name__,
            "social_affect_status": "router_unavailable",
            "social_affect_status_route": False,
            "social_affect_status_reason_code": type(exc).__name__,
            "current_cognitive_focus_status": "router_unavailable",
            "current_cognitive_focus_route": False,
            "current_cognitive_focus_reason_code": type(exc).__name__,
            "current_focus_progress_evidence_status": "router_unavailable",
            "current_focus_progress_evidence_route": False,
            "current_focus_progress_reason_code": type(exc).__name__,
            "active_goal_plan_state_status": "router_unavailable",
            "active_goal_plan_state_route": False,
            "active_goal_plan_state_reason_code": type(exc).__name__,
            "active_goal_execution_report_status": "router_unavailable",
            "active_goal_execution_report_route": False,
            "active_goal_execution_report_reason_code": type(exc).__name__,
            "active_goal_progress_interpretation_status": "router_unavailable",
            "active_goal_progress_interpretation_route": False,
            "active_goal_progress_interpretation_reason_code": type(exc).__name__,
            "goal_persistence_write_status": "router_unavailable",
            "goal_persistence_write_route": False,
            "goal_persistence_write_reason_code": type(exc).__name__,
            "goal_persistence_verification_status": "router_unavailable",
            "goal_persistence_verification_route": False,
            "goal_persistence_verification_reason_code": type(exc).__name__,
            "personal_worldview_position_status": "router_unavailable",
            "personal_worldview_position_route": False,
            "personal_worldview_position_reason_code": type(exc).__name__,
        }


def warm_prompt_source_provenance_intent_router(
    *, embedder: Any = None,
) -> dict[str, str]:
    """Populate the fixed semantic-prototype cache before the first chat turn.

    The normal classifier lazily embeds its large, multilingual prototype set
    together with the current utterance. Calling it for the first time on a
    user turn makes that one turn pay the cold-start cost. This startup probe
    contains no user/history data and its classification result is discarded.
    """
    try:
        if embedder is None:
            from utils.shared_embedder import get_quality_embedder
            embedder = get_quality_embedder()
        cache_hint = str(
            getattr(embedder, "embedding_space_id", "")
            or getattr(embedder, "model_name", "")
        )
        with _PROMPT_PROVENANCE_CENTROIDS_LOCK:
            if cache_hint and cache_hint in _PROMPT_PROVENANCE_CENTROIDS:
                return {"status": "already_warm", "embedding_space": "nomic_v1.5"}

        result = classify_prompt_source_provenance_intent(
            "Semantic router initialization probe; no user or history content.",
            embedder=embedder,
        )
        actual_space = str(result.get("embedding_space") or "")
        with _PROMPT_PROVENANCE_CENTROIDS_LOCK:
            warmed = bool(actual_space and actual_space in _PROMPT_PROVENANCE_CENTROIDS)
        if not warmed:
            return {
                "status": "unavailable",
                "embedding_space": "unavailable",
                "reason": str(result.get("reason_code") or "centroid_cache_not_populated")[:64],
            }
        return {"status": "warmed", "embedding_space": "nomic_v1.5"}
    except Exception as exc:
        return {
            "status": "unavailable",
            "embedding_space": "unavailable",
            "reason": type(exc).__name__[:64],
        }


def is_closed_world_cognitive_report_query(user_input: str) -> bool:
    """Whether a turn asks for a report answerable only from local records."""
    text = " ".join(str(user_input or "").casefold().split())
    return bool(
        is_cognitive_audit_status_query(text)
        or is_runtime_execution_evidence_query(text)
        or is_cognitive_trace_query(text)
        or is_architecture_query(text)
    )


def is_runtime_execution_evidence_query(user_input: str) -> bool:
    """Identify questions asking what current runtime receipts establish.

    Keep this separate from displayed UI Cognitive Trace questions: runtime
    evidence comes from the current server-side turn receipt and module
    manifest, while the UI trace is a different, client-supplied snapshot.
    """
    text = " ".join(str(user_input or "").casefold().split())
    refers_to_receipt = bool(re.search(
        r"\b(?:(?:(?:cognitive|runtime)\s+)?(?:execution|exécution)\s+trace|"
        r"trace\s+(?:(?:of\s+)|(?:d['’]))?(?:cognitive\s+)?(?:execution|exécution)|"
        r"runtime\s+(?:execution\s+)?trace|module\s+(?:execution\s+)?trace|"
        r"execution\s+receipt|reçu\s+d['’]exécution|module\s+tick\s+manifest)\b",
        text,
    ))
    asks_about_evidence = bool(re.search(
        r"\b(?:what\s+(?:does|can|do)\s+.{0,50}?(?:prove|show|record|establish)|"
        r"que\s+(?:prouve|montre|confirme)\w*|quelles?\s+preuves?|"
        r"(?:prove|show|record|establish|evidence|audit|analy[sz]e?)\w*)\b",
        text,
    ))
    return refers_to_receipt and asks_about_evidence


_RUNTIME_EXECUTION_EVIDENCE_POSITIVE = (
    "Which components of the running cognitive system have actually executed, and what do the current counters show?",
    "How many modules in the live process have recorded execution ticks during this session?",
    "Quels composants du système cognitif en cours d’exécution ont réellement tourné, et que montrent les compteurs actuels ?",
    "Welche Module des laufenden kognitiven Prozesses wurden ausgeführt und wie viele Ausführungen sind aktuell erfasst?",
    "What parts of the current Lumina process have run, according to its live execution measurements?",
)
_RUNTIME_EXECUTION_EVIDENCE_NEGATIVE = (
    "Explain generally how a software module or event loop works.",
    "How should I design an execution counter for a Python application?",
    "Which cognitive modules would be useful to add to an architecture?",
    "What does a tick mean in a game or simulation?",
    "Describe the architecture without reporting live process measurements.",
)


def classify_runtime_execution_evidence_intent(
    user_input: str, *, embedder: Any = None,
) -> dict[str, Any]:
    """Classify live-runtime execution questions with multilingual semantics.

    The route is intentionally distinct from the wording-specific receipt
    predicate above. It lets natural paraphrases select the same closed-world
    runtime evidence without relying on a list of words in the user's language.
    Scores are Nomic cosine similarities and are not probabilities.
    """
    value = " ".join(str(user_input or "").split()).strip()
    if not value:
        return {"status": "empty_input", "route": False, "reason_code": "empty_input"}
    try:
        if embedder is None:
            from utils.shared_embedder import get_quality_embedder
            embedder = get_quality_embedder()
        encoder = getattr(embedder, "encode_interactive_with_metadata", None)
        if not callable(encoder):
            raise RuntimeError("interactive quality embedding unavailable")
        vectors, actual_space = encoder([
            *_RUNTIME_EXECUTION_EVIDENCE_POSITIVE,
            *_RUNTIME_EXECUTION_EVIDENCE_NEGATIVE,
            value,
        ])
        import numpy as np
        matrix = np.asarray(vectors, dtype="float64")
        expected = (
            len(_RUNTIME_EXECUTION_EVIDENCE_POSITIVE)
            + len(_RUNTIME_EXECUTION_EVIDENCE_NEGATIVE) + 1
        )
        if matrix.ndim != 2 or matrix.shape[0] != expected or not np.isfinite(matrix).all():
            raise ValueError("runtime evidence router received invalid embeddings")
        if not str(actual_space).endswith(":text-embedding-nomic-embed-text-v1.5"):
            raise RuntimeError("runtime evidence routing requires Nomic v1.5")
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        normalized = matrix / np.maximum(norms, 1e-12)
        query = normalized[-1]
        positive = float(np.max(normalized[:len(_RUNTIME_EXECUTION_EVIDENCE_POSITIVE)] @ query))
        negative = float(np.max(normalized[
            len(_RUNTIME_EXECUTION_EVIDENCE_POSITIVE):-1
        ] @ query))
        margin = positive - negative
        route = positive >= 0.70 and margin >= 0.05
        status = (
            "runtime_execution_evidence_intent" if route else
            "not_runtime_execution_evidence_intent" if positive < 0.62 or margin < 0.0 else
            "runtime_execution_evidence_intent_uncertain"
        )
        return {
            "status": status,
            "route": route,
            "positive_similarity": round(positive, 4),
            "negative_similarity": round(negative, 4),
            "margin": round(margin, 4),
            "score_semantics": "uncalibrated Nomic v1.5 cosine similarity; not a probability",
            "embedding_space": str(actual_space),
            "reason_code": "multilingual_semantic_prototype_margin",
        }
    except Exception as exc:
        return {
            "status": "router_unavailable",
            "route": False,
            "reason_code": type(exc).__name__,
            "score_semantics": "unavailable; do not intercept the user's response",
        }


def is_internal_cognitive_query(
    user_input: str, *, semantic_affect_routing_resolved: bool = False,
    affect_query_selected: bool = False,
) -> bool:
    """Route questions about Lumina's own behavior through closed-world evidence.

    This is an intent boundary, not an answer lookup: it keeps external search
    from being used to explain the running process and makes runtime evidence
    available to the model when the user asks about a module's behavior.
    """
    text = " ".join(str(user_input or "").casefold().split())
    if is_architecture_query(text):
        return True
    if is_cognitive_audit_status_query(text):
        return True
    # Self-reports about modeled affect are closed-world questions too. They
    # must use the live emotional channels/appraisal receipt, not the generic
    # web-search judge (which can mistake French question words such as
    # "quelles" for a request about grammar).
    if semantic_affect_routing_resolved:
        if affect_query_selected:
            return True
    elif is_self_affect_query(text):
        return True
    asks_cause_or_mechanism = bool(re.search(
        r"\b(?:why|pourquoi|how|comment|what changed|what caused|"
        r"qu['’]est-ce qui a changé|ce qui a changé|quelle cause|"
        r"pour quelle raison|explique.{0,24}(?:fonctionne|apparu|produit))\b",
        text,
    ))
    refers_to_internal_behavior = bool(re.search(
        r"\b(?:module|code|fonctionnement|comportement|réponse|sortie|"
        r"réflexion|parole spontanée|ancienne question|contexte|prompt|"
        r"memory|recall|goalengine|presenceengine|lumina|you said|your answer|"
        r"your response|you generated|tu as dit|ta réponse|ton message|"
        r"tu as répondu|tu viens de répondre)\b",
        text,
    ))
    return asks_cause_or_mechanism and refers_to_internal_behavior


def is_social_status_greeting(user_input: str) -> bool:
    """Recognize short conventional greetings asking the addressee's state."""
    text = " ".join(str(user_input or "").casefold().split())
    # Ordinary greetings are requests for the addressee's current state even
    # when they do not contain an explicit emotion word. Keep this intent
    # boundary narrow and syntactic; do not classify every "how are you..."
    # sentence as an affect report (for example, "how are you using X?").
    social_status = bool(re.search(
        r"^(?:hey\s+|hi\s+|hello\s+)?"
        r"(?:how\s+are\s+you(?:\s+doing)?|how['’]s\s+it\s+going|"
        r"how\s+is\s+it\s+going|how\s+have\s+you\s+been)"
        r"(?:\s*,?\s*(?:lumina|there))?\s*[?!.,]*$",
        text,
    )) or bool(re.search(
        r"^(?:comment\s+ça\s+va|comment\s+vas[- ]tu|comment\s+allez[- ]vous|"
        r"(?:tu\s+vas|vous\s+allez)\s+bien)"
        r"(?:\s*,?\s*lumina)?\s*[?!.,]*$",
        text,
    ))
    return social_status


def is_structured_affect_status_query(user_input: str) -> bool:
    """Recognize direct requests to enumerate current affect channels/events.

    Open-ended questions about why affect changes remain on the reasoning path;
    this route is for reporting the already-structured current-state record.
    """
    text = " ".join(str(user_input or "").casefold().split())
    asks_channels = bool(re.search(
        r"\b(?:what|which)\s+(?:functional\s+)?(?:emotions?|feelings?|"
        r"affect(?:ive)?\s+signals?|signals?)\b",
        text,
    )) or bool(re.search(
        r"\bquels?\s+(?:signaux\s+)?(?:émotions?|sentiments?|"
        r"signaux\s+affectifs?)\b|\bquelles?\s+(?:émotions?|sentiments?)\b",
        text,
    ))
    asks_current = bool(re.search(
        r"\b(?:active|present|current|right now|currently|now|available|"
        r"actives?|présent(?:e|es)?|maintenant|en ce moment|disponibles?)\b",
        text,
    ))
    refers_to_lumina = bool(re.search(
        r"\b(?:you|your|yourself|lumina|toi|tu|ton|ta|tes|"
        r"en toi|chez toi|tes signaux)\b",
        text,
    ))
    asks_why = bool(re.search(
        r"\b(?:why|pourquoi|how did|how does|comment|quelle est la cause|"
        r"qu'est-ce qui a provoqué|qu'est-ce qui a causé)\b",
        text,
    ))
    return asks_channels and asks_current and refers_to_lumina and not asks_why


def is_affect_change_analysis_query(user_input: str) -> bool:
    """Recognize questions asking why Lumina's modeled affect changed.

    This selects a closed-world report over timestamped affect event receipts;
    it does not claim those receipts explain the whole current state.
    """
    text = " ".join(str(user_input or "").casefold().split())
    if not is_self_affect_query(text):
        return False
    asks_cause = bool(re.search(
        r"\b(?:why|what caused|what made|how did|pourquoi|quelle est la cause|"
        r"qu'est-ce qui a (?:changé|provoqué|causé))\b", text,
    ))
    asks_change = bool(re.search(
        r"\b(?:change[ds]?|shift(?:ed)?|became|after|since|évolu\w*|"
        r"chang\w*|vari\w*|depuis|après)\b", text,
    ))
    return asks_cause and asks_change


def is_self_affect_query(user_input: str) -> bool:
    """Identify a request to report Lumina's own modeled affect state.

    Audit prompts are often imperative ("report your current affect signal")
    rather than interrogative, so requiring a question word misses them.
    This only selects closed-world affect evidence; it does not prescribe an
    answer or classify general questions about emotion.
    """
    text = " ".join(str(user_input or "").casefold().split())
    if is_social_status_greeting(text) or is_structured_affect_status_query(text):
        return True

    mentions_affect = bool(re.search(
        r"\b(?:emotions?|émotions?|feelings?|sentiments?|affect|feel|feeling|sens)\b",
        text,
    ))
    refers_to_self = bool(re.search(
        r"\b(?:you|your|yourself|toi|tu|ton|ta|tes|lumina|me|moi|mon|ma|mes)\b",
        text,
    ))
    return mentions_affect and refers_to_self


def affect_report_mode(
    user_input: str, *, debug_introspection: bool = False, peer_dialogue: bool = False,
    self_integration_query: bool = False, social_status_query: bool = False,
    semantic_evidence_query: bool = False, semantic_routing_resolved: bool = False,
) -> str:
    """Choose the affect evidence projection for this conversational turn.

    The main chat path passes ``semantic_routing_resolved=True`` after its
    multilingual intent router has run. In that path, text-pattern helpers
    must not independently activate affect reporting; the resolved route is
    authoritative. The lexical fallback remains only for legacy callers that
    have not supplied a semantic routing result.
    """
    if peer_dialogue or self_integration_query:
        return "none"
    if debug_introspection:
        return "detailed"
    if semantic_routing_resolved:
        if semantic_evidence_query:
            # A semantic evidence route supplies the closed-world snapshot to
            # the primary model. Let it answer the user's actual question
            # (measurements vs. event-linked interpretation) under the typed
            # evidence contract instead of forcing every request into a
            # telemetry dump. Debug introspection above remains deterministic.
            return "grounded"
        if social_status_query:
            return "grounded"
        return "none"
    if semantic_evidence_query:
        # The evidence snapshot is closed-world, but the answer shape should
        # follow the user's intent. The primary model can synthesize it under
        # the evidence contract; exact values remain available when requested.
        return "grounded"
    if is_structured_affect_status_query(user_input):
        return "detailed"
    # Social status questions need a natural-language synthesis grounded in
    # the complete affect snapshot. A fixed valence/arousal greeting hides the
    # learned channels and appraisal context, so do not project it directly.
    if social_status_query or is_social_status_greeting(user_input):
        return "grounded"
    return "none"


def render_affect_self_report(evidence: str, *, language: str = "en") -> str:
    """Render a short social status answer from the injected live affect block.

    This is intentionally a deterministic projection of measured software
    state. It avoids exposing a telemetry dump, asking the chat model to invent
    subjective sensations, or sending a simple greeting through extra passes.
    """
    match = re.search(
        r"^Immediate affect projection:\s*valence=([+-]?\d+(?:\.\d+)?),\s*"
        r"arousal=([+-]?\d+(?:\.\d+)?)\s*$",
        evidence,
        re.MULTILINE,
    )
    if match:
        try:
            valence, arousal = float(match.group(1)), float(match.group(2))
        except (TypeError, ValueError, OverflowError):
            valence = arousal = float("nan")
        if math.isfinite(valence) and math.isfinite(arousal) and -1.0 <= valence <= 1.0 and 0.0 <= arousal <= 1.0:
            if str(language).casefold().startswith("fr"):
                if valence >= 0.12:
                    return "Je vais plutôt bien, merci. Les signaux affectifs modélisés sont globalement positifs."
                if valence <= -0.12:
                    return "Mon état affectif modélisé est plutôt négatif en ce moment, mais je suis là et prêt à échanger."
                return "Je suis plutôt stable en ce moment, merci de demander."
            if valence >= 0.12:
                return "I’m doing well, thanks. My modeled affect is broadly positive right now."
            if valence <= -0.12:
                return "My modeled affect is on the negative side right now, but I’m here and ready to talk."
            return "I’m fairly steady right now, thanks for asking."

    if str(language).casefold().startswith("fr"):
        return "Je suis là, merci de demander. Je n’ai pas de projection affective exploitable à résumer."
    return "I’m here, thanks for asking. I don’t have a usable affect projection to summarize."


def affect_event_interpretation_eligible(evidence: str) -> bool:
    """Whether the typed prompt snapshot contains a complete measured event appraisal."""
    payload = str(evidence or "")
    marker = "AFFECT DATA (typed snapshot):"
    if marker not in payload:
        return False
    payload = re.split(
        r"\n(?:CAUSE REPORT RULE|INTERPRETATION RULE):",
        payload.split(marker, 1)[1], maxsplit=1,
    )[0]
    try:
        parsed = json.loads(payload.strip())
    except (TypeError, ValueError):
        return False
    return (
        isinstance(parsed, dict)
        and parsed.get("event_linked_interpretation_status")
        == "eligible_measured_event_appraisal_present"
        and bool(parsed.get("eligible_event_refs"))
    )


def render_affect_evidence_summary(evidence: str, *, language: str = "en") -> str:
    """Answer an explicit current-affect evidence request from typed records.

    This concise projection reports only recorded channel offsets and a
    measured event-to-channel update link. It does not infer a human feeling
    or assign the event as the cause of the overall affect profile.
    """
    payload = str(evidence or "")
    marker = "AFFECT DATA (typed snapshot):"
    if marker in payload:
        payload = payload.split(marker, 1)[1]
        payload = re.split(r"\n(?:CAUSE REPORT RULE|INTERPRETATION RULE):", payload, maxsplit=1)[0]
    try:
        data = json.loads(payload.strip())
    except (TypeError, ValueError):
        data = None
    fr = str(language).casefold().startswith("fr")
    if not isinstance(data, dict):
        return (
            "Je ne peux pas établir l’état affectif actuel à partir d’un snapshot exploitable."
            if fr else
            "I can’t establish the current modeled affect from a usable snapshot."
        )

    raw_values = data.get("channel_values")
    raw_baselines = data.get("channel_baselines")
    raw_values = raw_values if isinstance(raw_values, dict) else {}
    raw_baselines = raw_baselines if isinstance(raw_baselines, dict) else {}
    channels: list[tuple[str, float, float, float]] = []
    for raw_name, raw_value in raw_values.items():
        name = str(raw_name).casefold()
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
            continue
        try:
            value = float(raw_value)
            baseline_record = raw_baselines.get(raw_name, raw_baselines.get(name))
            baseline = float(baseline_record.get("baseline")) if isinstance(baseline_record, dict) else float("nan")
            deviation = float(baseline_record.get("deviation")) if isinstance(baseline_record, dict) else float("nan")
        except (TypeError, ValueError, OverflowError):
            continue
        if not (math.isfinite(value) and 0.0 <= value <= 1.0):
            continue
        if not (math.isfinite(baseline) and 0.0 <= baseline <= 1.0 and math.isfinite(deviation)):
            continue
        channels.append((name, value, baseline, deviation))

    def _number(value: float, places: int = 3) -> str:
        result = f"{value:.{places}f}"
        return result.replace(".", ",") if fr else result

    if channels:
        changed = sorted(
            (item for item in channels if item[3] != 0.0),
            key=lambda item: abs(item[3]), reverse=True,
        )
        if changed:
            channel_text = ", ".join(
                f"`{name}` {_number(value)} (baseline {_number(baseline)}; {_number(deviation, 3)} {('au-dessus' if deviation > 0 else 'en dessous') if fr else ('above' if deviation > 0 else 'below')})"
                for name, value, baseline, deviation in changed
            )
            other_text = (
                " Les autres écarts enregistrés sont nuls à la précision fournie."
                if fr and len(changed) < len(channels) else
                " Other recorded deviations are zero at the supplied precision."
                if not fr and len(changed) < len(channels) else ""
            )
            state_text = (
                f"Dans mon modèle affectif, les écarts actuels sont {channel_text}.{other_text}"
                if fr else
                f"In my modeled affect, the current offsets are {channel_text}.{other_text}"
            )
        else:
            state_text = (
                "Les canaux affectifs mesurés sont à leur baseline à la précision fournie."
                if fr else
                "The measured affect channels are at baseline at the supplied precision."
            )
    else:
        state_text = (
            "Aucune valeur affective actuelle avec baseline exploitable n’est disponible."
            if fr else
            "No current affect value with a usable baseline is available."
        )

    events = data.get("recorded_events")
    events = events if isinstance(events, list) else []
    latest = data.get("latest_recorded_event")
    if not isinstance(latest, dict):
        reference = data.get("latest_recorded_event_ref")
        if isinstance(reference, int) and 0 <= reference < len(events):
            latest = events[reference]
    candidates = ([latest] if isinstance(latest, dict) else []) + [
        event for event in events
        if isinstance(event, dict) and event is not latest
    ]
    linked_event = None
    linked_deltas: list[tuple[str, float]] = []
    for event in candidates:
        if (
            not isinstance(event, dict)
            or not event.get("event_ref")
            or event.get("event_affect_link") != "same_event_applied_channel_delta"
        ):
            continue
        raw_deltas = event.get("channel_deltas")
        if not isinstance(raw_deltas, dict):
            continue
        deltas = []
        for raw_name, raw_delta in raw_deltas.items():
            name = str(raw_name).casefold()
            try:
                delta = float(raw_delta)
            except (TypeError, ValueError, OverflowError):
                continue
            if re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name) and math.isfinite(delta) and delta != 0.0:
                deltas.append((name, delta))
        if deltas:
            linked_event, linked_deltas = event, deltas
            break

    if linked_event is None:
        event_text = (
            "Aucun reçu complet ne relie un événement à une mise à jour de canal; aucune cause globale n’est établie."
            if fr else
            "No complete receipt links an event to a channel update; no overall cause is established."
        )
    else:
        operation = str(linked_event.get("operation_label") or "recorded event")[:64]
        producer = str(linked_event.get("producer") or "producer unavailable")[:64]
        try:
            age = float(linked_event.get("age_seconds"))
        except (TypeError, ValueError, OverflowError):
            age = float("nan")
        if math.isfinite(age) and age >= 0:
            age_text = (
                f", il y a {_number(age / 60.0, 0)} min" if fr else
                f", {age / 60.0:.0f} min ago"
            )
        else:
            age_text = ""
        delta_text = ", ".join(
            f"`{name}` {_number(delta, 4)}" for name, delta in linked_deltas
        )
        cause = _safe_affect_cause_context(linked_event.get("cause_context"))
        origin_parts = []
        if cause.get("origin"):
            origin_parts.append(str(cause["origin"]))
        if cause.get("phase_from") and cause.get("phase_to"):
            origin_parts.append(f"{cause['phase_from']} → {cause['phase_to']}")
        origin_text = (
            f"; contexte interne consigné : {' / '.join(origin_parts)}" if fr and origin_parts else
            f"; recorded internal context: {' / '.join(origin_parts)}" if origin_parts else ""
        )
        event_text = (
            f"Un reçu relie `{operation}` de `{producer}`{age_text} aux deltas {delta_text}{origin_text}. "
            "C’est une mise à jour affective logicielle; elle ne prouve pas la cause de l’état global."
            if fr else
            f"A receipt links `{operation}` from `{producer}`{age_text} to deltas {delta_text}{origin_text}. "
            "That is a software affect update; it does not prove the cause of the overall state."
        )
        if data.get("event_linked_interpretation_status") != "eligible_measured_event_appraisal_present":
            event_text += (
                " Aucune appréciation événementielle complète n’est enregistrée."
                if fr else " No complete event appraisal is recorded."
            )
    return f"{state_text} {event_text}"


def render_detailed_affect_status(evidence: str, *, language: str = "en") -> str:
    """Report every available affect channel and the latest logged appraisal."""
    channels: list[tuple[str, float]] = []
    structured_evidence = None
    json_payload = str(evidence or "")
    typed_marker = "AFFECT DATA (typed snapshot):"
    if typed_marker in json_payload:
        json_payload = json_payload.split(typed_marker, 1)[1]
        json_payload = re.split(
            r"\n(?:CAUSE REPORT RULE|INTERPRETATION RULE):", json_payload, maxsplit=1,
        )[0]
    try:
        candidate = json.loads(json_payload.strip())
        if isinstance(candidate, dict):
            structured_evidence = candidate
    except (TypeError, ValueError):
        pass
    if structured_evidence is not None:
        raw_channels = structured_evidence.get("channel_values")
        if isinstance(raw_channels, dict):
            for raw_name, raw_value in raw_channels.items():
                name = str(raw_name).casefold()
                try:
                    value = float(raw_value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if (
                    re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name)
                    and math.isfinite(value) and 0.0 <= value <= 1.0
                ):
                    channels.append((name, value))
    else:
        match = re.search(r"^Affect channels:\s*(.+)$", evidence, re.MULTILINE)
        if match and match.group(1).strip().casefold() != "unavailable":
            for item in match.group(1).split(","):
                parsed = re.fullmatch(r"\s*([a-z_]+)\s*=\s*(-?\d+(?:\.\d+)?)\s*", item)
                if parsed:
                    value = float(parsed.group(2))
                    if 0.0 <= value <= 1.0:
                        channels.append((parsed.group(1), value))
    if not channels:
        if str(language).casefold().startswith("fr"):
            return "Aucun relevé de canal affectif exploitable n’est disponible actuellement."
        return "No usable affect-channel snapshot is available right now."

    if (
        isinstance(structured_evidence, dict)
        and structured_evidence.get("event_linked_interpretation_status")
        == "unavailable_no_complete_event_appraisal"
    ):
        raw_baselines = structured_evidence.get("channel_baselines")
        raw_updates = structured_evidence.get("channel_update_receipts")
        details: list[str] = []
        update_details: list[str] = []
        for name, value in sorted(channels):
            parts = [f"{name}={value:.2f}"]
            baseline = raw_baselines.get(name) if isinstance(raw_baselines, dict) else None
            if isinstance(baseline, dict):
                try:
                    base_value = float(baseline.get("baseline"))
                    deviation = float(baseline.get("deviation"))
                except (TypeError, ValueError, OverflowError):
                    pass
                else:
                    if math.isfinite(base_value) and math.isfinite(deviation):
                        parts[0] = (
                            f"{name}={value:.2f} "
                            f"(baseline={base_value:.2f}, deviation={deviation:+.3f})"
                        )
            update = raw_updates.get(name) if isinstance(raw_updates, dict) else None
            if isinstance(update, dict):
                status = str(update.get("status") or "unavailable")
                source = str(update.get("source") or "").strip()
                event_type = str(update.get("event_type") or "").strip()
                provenance = " from ".join(item for item in (event_type, source) if item)
                if status in {"recorded", "legacy_backfilled"} and provenance:
                    try:
                        age = float(update.get("age_seconds"))
                    except (TypeError, ValueError, OverflowError):
                        age = float("nan")
                    age_text = f", {max(0.0, age):.0f}s ago" if math.isfinite(age) else ""
                    if status == "legacy_backfilled":
                        provenance += ", recovered from bounded history"
                    cause = _safe_affect_cause_context(update.get("cause_context"))
                    if cause.get("origin"):
                        provenance += f", internal origin={cause['origin']}"
                    if cause.get("phase_from") and cause.get("phase_to"):
                        provenance += f", phase={cause['phase_from']}->{cause['phase_to']}"
                    if cause.get("reason"):
                        provenance += f", reason={cause['reason']}"
                    if cause.get("mechanism"):
                        provenance += f", mechanism={cause['mechanism']}"
                    update_details.append(f"{name}: {provenance}{age_text}")
                elif status == "baseline_only":
                    update_details.append(f"{name}: no channel-changing update recorded")
                elif status == "legacy_unattributed":
                    update_details.append(f"{name}: older update origin unavailable")
                else:
                    update_details.append(f"{name}: update provenance unavailable")
            details.append("; ".join(parts))
        channel_details = "; ".join(details)
        update_text = "; ".join(update_details)
        value_source = str(
            structured_evidence.get("source")
            or "EmotionalStateManager modeled affect snapshot"
        )
        event = next((
            item for item in structured_evidence.get("recorded_events", [])
            if isinstance(item, dict)
            and item.get("event_affect_link") == "same_event_applied_channel_delta"
            and item.get("event_ref")
        ), None)
        event_text = "No complete measured event appraisal is recorded."
        if isinstance(event, dict):
            operation = str(event.get("operation_label") or "recorded event")[:64]
            producer = str(event.get("producer") or "unknown producer")[:64]
            age_text = ""
            try:
                age = float(event.get("age_seconds"))
            except (TypeError, ValueError, OverflowError):
                age = float("nan")
            if math.isfinite(age) and age >= 0:
                age_text = f" about {age / 60.0:.0f} minutes ago"
            delta_items = []
            raw_deltas = event.get("channel_deltas")
            if isinstance(raw_deltas, dict):
                for name, raw_delta in list(raw_deltas.items())[:3]:
                    try:
                        delta = float(raw_delta)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if re.fullmatch(r"[a-z][a-z0-9_]{0,47}", str(name).casefold()) and math.isfinite(delta):
                        delta_items.append(f"{str(name).casefold()} {delta:+.3f}")
            delta_text = f"; recorded channel deltas: {', '.join(delta_items)}" if delta_items else ""
            drive = str(event.get("drive_tag") or "")
            drive_text = f" (internal drive {drive})" if re.fullmatch(r"[a-z0-9_]{1,32}", drive) else ""
            if str(language).casefold().startswith("fr"):
                event_text = (
                    f"La dernière mise à jour liée est {operation} par {producer}{age_text}"
                    f"{drive_text}{delta_text}; elle ne contient pas d’appraisal mesurée complète."
                )
            else:
                event_text = (
                    f"The latest linked update is {operation} from {producer}{age_text}"
                    f"{drive_text}{delta_text}; it has no complete measured appraisal."
                )
        if str(language).casefold().startswith("fr"):
            return (
                f"Source des valeurs actuelles : {value_source}. Tous les canaux disponibles : {channel_details}. "
                + (f"Provenance des dernières mises à jour logicielles par canal : {update_text}. " if update_text else "")
                + f"{event_text} Ces reçus ne suffisent pas à rattacher un sentiment précis à une cause."
            )
        return (
            f"Current value source: {value_source}. All available channels: {channel_details}. "
            + (f"Latest per-channel software update provenance: {update_text}. " if update_text else "")
            + f"{event_text} These receipts do not establish a specific feeling or its cause."
        )

    channel_text = ", ".join(
        f"{name}={value:.2f}" for name, value in sorted(channels, key=lambda item: -item[1])
    )
    baseline_text = ""
    update_text = ""
    causal_edges = []
    if structured_evidence is not None:
        raw_baselines = structured_evidence.get("channel_baselines")
        if isinstance(raw_baselines, dict):
            baseline_items = []
            values_by_name = dict(channels)
            for raw_name, raw_baseline in raw_baselines.items():
                name = str(raw_name).casefold()
                if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
                    continue
                if not isinstance(raw_baseline, dict):
                    continue
                try:
                    baseline = float(raw_baseline.get("baseline"))
                    deviation = float(raw_baseline.get("deviation"))
                except (TypeError, ValueError, OverflowError):
                    continue
                if not (
                    math.isfinite(baseline) and 0.0 <= baseline <= 1.0
                    and math.isfinite(deviation) and -1.0 <= deviation <= 1.0
                ):
                    continue
                current = values_by_name.get(name)
                if current is None:
                    continue
                baseline_items.append(
                    f"{name}={current:.2f} (baseline={baseline:.2f}, deviation={deviation:+.3f})"
                )
            baseline_text = ", ".join(baseline_items)

        raw_updates = structured_evidence.get("channel_update_receipts")
        if isinstance(raw_updates, dict):
            update_items = []
            valid_statuses = {
                "recorded", "legacy_backfilled", "legacy_unattributed",
                "baseline_only", "unavailable",
            }
            for raw_name, raw_update in raw_updates.items():
                name = str(raw_name).casefold()
                if (
                    name not in {channel_name for channel_name, _value in channels}
                    or not isinstance(raw_update, dict)
                ):
                    continue
                status = str(raw_update.get("status") or "unavailable")
                if status not in valid_statuses:
                    status = "unavailable"
                if status in {"recorded", "legacy_backfilled"}:
                    operation = str(raw_update.get("event_type") or "").strip()
                    producer = str(raw_update.get("source") or "").strip()
                    provenance = " from ".join(
                        item[:80] for item in (operation, producer) if item
                    ) or "producer unspecified"
                    try:
                        age = float(raw_update.get("age_seconds"))
                    except (TypeError, ValueError, OverflowError):
                        age = float("nan")
                    if math.isfinite(age):
                        provenance += f", {max(0.0, age):.0f}s ago"
                    if status == "legacy_backfilled":
                        provenance += "; recovered from bounded history"
                    cause = _safe_affect_cause_context(raw_update.get("cause_context"))
                    if cause.get("origin"):
                        provenance += f", internal origin={cause['origin']}"
                    if cause.get("phase_from") and cause.get("phase_to"):
                        provenance += f", phase={cause['phase_from']}->{cause['phase_to']}"
                    if cause.get("reason"):
                        provenance += f", reason={cause['reason']}"
                    if cause.get("mechanism"):
                        provenance += f", mechanism={cause['mechanism']}"
                    update_items.append(f"{name}: {provenance}")
                elif status == "legacy_unattributed":
                    update_items.append(f"{name}: older update origin unavailable")
                elif status == "baseline_only":
                    update_items.append(f"{name}: no channel-changing update recorded")
                else:
                    update_items.append(f"{name}: update provenance unavailable")
            update_text = "; ".join(update_items)

        latest = structured_evidence.get("latest_recorded_event")
        if not isinstance(latest, dict):
            events = structured_evidence.get("recorded_events")
            reference = structured_evidence.get("latest_recorded_event_ref")
            if (
                isinstance(events, list) and isinstance(reference, int)
                and 0 <= reference < len(events)
                and isinstance(events[reference], dict)
            ):
                latest = events[reference]
        if isinstance(latest, dict):
            event_type = str(latest.get("event_type") or "").strip()
            source = str(latest.get("source") or "").strip()
            event_text = " from ".join(part for part in (event_type, source) if part)
            age = latest.get("age_seconds")
            try:
                if event_text and math.isfinite(float(age)):
                    event_text += f", {max(0.0, float(age)):.1f}s ago"
            except (TypeError, ValueError, OverflowError):
                pass
        else:
            event_text = "none recorded"
        causal = structured_evidence.get("causal_attribution")
        if isinstance(causal, dict) and isinstance(causal.get("causal_edges"), list):
            causal_edges = causal["causal_edges"]
        linked_update = next((
            item for item in structured_evidence.get("recorded_events", [])
            if isinstance(item, dict)
            and item.get("event_affect_link") == "same_event_applied_channel_delta"
            and item.get("event_ref")
            and isinstance(item.get("channel_deltas"), dict)
            and any(
                isinstance(delta, (int, float)) and not isinstance(delta, bool)
                and math.isfinite(float(delta)) and float(delta) != 0.0
                for delta in item["channel_deltas"].values()
            )
        ), None)
        no_event = not event_text or event_text.casefold() == "none recorded"
    else:
        event_match = re.search(
            r"^Latest recorded affect-changing appraisal:\s*(.+)$",
            evidence, re.MULTILINE,
        )
        event_text = str(event_match.group(1) if event_match else "none recorded").strip()
        event_text = event_text.rstrip(" .")[:180]
        no_event = event_text.casefold() in {"none recorded", "unavailable"}
    if str(language).casefold().startswith("fr"):
        if structured_evidence is not None:
            if no_event:
                event_report = "Aucune appréciation affective complète n’apparaît dans la fenêtre d’événements fournie."
            elif causal_edges:
                event_report = (
                    f"Dernière appréciation enregistrée : {event_text}. "
                    "Des liens causaux sont présents dans les données."
                )
            elif isinstance(linked_update, dict):
                deltas = ", ".join(
                    f"{str(name)[:48]}={float(delta):+.3f}"
                    for name, delta in list(linked_update["channel_deltas"].items())[:4]
                    if isinstance(delta, (int, float)) and not isinstance(delta, bool)
                    and math.isfinite(float(delta)) and float(delta) != 0.0
                )
                event_report = (
                    f"Dernier événement lié : {event_text}. Le reçu relie explicitement cet événement "
                    f"aux variations de canaux enregistrées ({deltas}); cela décrit une mise à jour "
                    "interne, pas la cause du profil complet ni un déclencheur externe."
                )
                if not isinstance(linked_update.get("appraisal"), dict) or not linked_update["appraisal"]:
                    event_report += " Aucune appréciation mesurée complète n’est associée à ce reçu."
            else:
                event_report = (
                    f"Dernière appréciation enregistrée : {event_text}. "
                    "Aucun lien causal ni cause précise n’est établi par les données disponibles."
                )
            if not causal_edges:
                event_report += " Aucun déclencheur externe ni cause complète n’est établi par ces reçus."
            if not update_text:
                event_report += " L’origine des mises à jour antérieures n’est pas disponible dans ce snapshot."
        else:
            event_report = (
                "Aucun événement affectif récent n’est enregistré."
                if no_event
                else f"Dernière appréciation enregistrée : {event_text}. Elle ne prouve pas la cause de l’ensemble de l’état."
            )
        return (
            f"Canaux affectifs modélisés (échelle 0–1) : {baseline_text or channel_text}. "
            + (f"Dernières mises à jour logicielles par canal : {update_text}. " if update_text else "")
            + f"{event_report}"
        )
    if structured_evidence is not None:
        if no_event:
            event_report = "No complete affect appraisal appears in the supplied event window."
        elif causal_edges:
            event_report = (
                f"Latest recorded appraisal: {event_text}. "
                "Recorded causal links are available."
            )
        elif isinstance(linked_update, dict):
            deltas = ", ".join(
                f"{str(name)[:48]}={float(delta):+.3f}"
                for name, delta in list(linked_update["channel_deltas"].items())[:4]
                if isinstance(delta, (int, float)) and not isinstance(delta, bool)
                and math.isfinite(float(delta)) and float(delta) != 0.0
            )
            event_report = (
                f"Latest linked event: {event_text}. Its receipt explicitly links it to the recorded "
                f"channel changes ({deltas}); this describes an internal update, not the cause of the "
                "overall profile or an external trigger."
            )
            if not isinstance(linked_update.get("appraisal"), dict) or not linked_update["appraisal"]:
                event_report += " No complete measured appraisal is attached to this receipt."
        else:
            event_report = (
                f"Latest recorded appraisal: {event_text}. "
                "No causal link or specific cause is established by the available records."
            )
        if not causal_edges:
            event_report += " These receipts do not establish an external trigger or complete cause."
        if not update_text:
            event_report += " Earlier update origins are unavailable in this snapshot."
    else:
        event_report = (
            "No recent affect-changing appraisal is recorded."
            if no_event
            else f"Latest recorded appraisal: {event_text}. It does not establish the cause of the overall state."
        )
    return (
        f"Modeled affect channels (0–1 scale): {baseline_text or channel_text}. "
        + (f"Latest per-channel software updates: {update_text}. " if update_text else "")
        + f"{event_report}"
    )


def render_affect_change_analysis(evidence: str, *, language: str = "en") -> str:
    """Summarize logged channel deltas without inventing a causal narrative."""
    event_lines = re.findall(
        r"^Recorded (?:affect event|modeled-state update[^:]*): (.+)$",
        evidence, re.MULTILINE,
    )
    event_lines = [line.strip()[:220] for line in event_lines[:5]]
    changed_lines = []
    baseline_lines = []
    for line in event_lines:
        change_payload = re.search(r"changes=\[([^\]]*)\]", line)
        deltas = re.findall(
            r"([a-z_]+)=([+-]?\d+(?:\.\d+)?)",
            change_payload.group(1) if change_payload else "",
        )
        if any(abs(float(delta)) >= 0.00005 for _name, delta in deltas):
            changed_lines.append(line)
        baseline_payload = re.search(r"baseline=\[([^\]]*)\]", line)
        baseline_deltas = re.findall(
            r"([a-z_]+)=([+-]?\d+(?:\.\d+)?)",
            baseline_payload.group(1) if baseline_payload else "",
        )
        if any(abs(float(delta)) >= 0.00005 for _name, delta in baseline_deltas):
            baseline_lines.append(line)
    is_fr = str(language).casefold().startswith("fr")
    if not event_lines:
        if is_fr:
            return (
                "Je ne peux pas établir pourquoi l’état affectif modélisé aurait changé : "
                "aucun événement affectif récent avec variations de canaux n’est disponible. "
                "Il manque aussi un relevé avant/après lié à la conversation."
            )
        return (
            "I can’t establish why the modeled affect state changed: no recent affect event "
            "with channel deltas is available, and there is no before/after snapshot tied "
            "to the conversation."
        )
    if not changed_lines and not baseline_lines:
        if is_fr:
            return (
                "Des événements affectifs récents ont été traités, mais aucun delta de canal "
                "n’est enregistré à la précision du journal. Je ne peux pas les présenter "
                "comme des changements observés. Aucun relevé avant/après lié à la conversation "
                "n’est disponible pour établir une cause."
            )
        return (
            "Recent affect events were processed, but the log records no channel delta at its "
            "reported precision. I can’t present them as observed changes. No conversation-linked "
            "before/after snapshot is available to establish a cause."
        )
    events = "; ".join(changed_lines)
    baseline_events = "; ".join(baseline_lines)
    if not changed_lines and baseline_lines:
        if is_fr:
            return (
                "Les journaux montrent une recalibration des niveaux de référence affectifs : "
                f"{baseline_events}. Cela modifie les baselines du modèle; aucun delta des "
                "canaux affectifs actuels n’est enregistré dans ces événements. Il n’y a pas "
                "de relevé avant/après lié à la conversation pour établir sa cause."
            )
        return (
            "The logs show affect baseline recalibration: "
            f"{baseline_events}. This changes the model’s reference baselines; these events "
            "record no change to current affect channels. No conversation-linked before/after "
            "snapshot is available to establish a cause."
        )
    turn_ids = sorted(set(re.findall(r"\bturn=([A-Za-z0-9_-]{1,96})", events)))
    turn_link = (
        (" Ces événements portent l’identifiant de tour " + ", ".join(turn_ids) + "; "
         "cela les associe à ces opérations, sans démontrer une causalité exclusive.")
        if is_fr and turn_ids else
        (" These events carry turn ID(s) " + ", ".join(turn_ids) + "; this associates them "
         "with those operations but does not establish exclusive causation.")
        if turn_ids else ""
    )
    if is_fr:
        return (
            "Les journaux enregistrent ces changements de canaux du modèle : "
            f"{events}. Ils décrivent les mises à jour logicielles consignées, pas une cause "
            "unique de l’état actuel. Les données fournies ne relient pas un relevé avant/après "
            "à la dernière conversation; je ne peux donc pas lui attribuer le changement."
            + (f" Recalibrations de baseline distinctes : {baseline_events}." if baseline_events else "")
            + f"{turn_link}"
        )
    return (
        "The logs record these changes in modeled channels: "
        f"{events}. They describe logged software updates, not a single cause of the current "
        "state. The available data do not tie before/after snapshots to the last conversation, "
        "so I can’t attribute the change to it."
        + (f" Separate baseline recalibrations: {baseline_events}." if baseline_events else "")
        + f"{turn_link}"
    )


def affect_self_report_value_receipt(
    profile: Any,
    self_model_snapshot: Any = None,
    recent_events: Any = None,
    latest_event: Any = None,
    *,
    current_turn_id: str | None = None,
    learned_channels: Any = None,
    include_hypotheses: bool = True,
    include_learned_patterns: bool = True,
) -> dict[str, Any]:
    """Return the exact bounded numeric evidence used by an affect self-report.

    This receipt is for redacted turn auditing: it contains modeled channel
    values and mood dimensions, never event prose or user conversation text.
    """
    values = profile if isinstance(profile, dict) else {}
    snapshot = self_model_snapshot if isinstance(self_model_snapshot, dict) else {}
    snapshot_channels = snapshot.get("channels")
    snapshot_channels = snapshot_channels if isinstance(snapshot_channels, dict) else {}
    profile_by_name = {str(name).casefold(): value for name, value in values.items()}
    channel_values: dict[str, float] = {}
    baseline_values: dict[str, dict[str, float]] = {}
    channel_update_receipts: dict[str, dict[str, Any]] = {}
    for raw_name in set(profile_by_name) | {str(name).casefold() for name in snapshot_channels}:
        name = str(raw_name).casefold()
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
            continue
        channel = next((
            item for key, item in snapshot_channels.items()
            if str(key).casefold() == name and isinstance(item, dict)
        ), {})
        raw_value = channel.get("value")
        if raw_value is None:
            raw_value = profile_by_name.get(name)
        try:
            value = float(raw_value)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(value):
            continue
        channel_values[name] = round(max(0.0, min(1.0, value)), 3)
        raw_update = channel.get("update_receipt")
        if isinstance(raw_update, dict):
            update_status = str(raw_update.get("status") or "")
            if update_status not in {
                "recorded", "legacy_backfilled", "legacy_unattributed", "baseline_only",
            }:
                update_status = "unavailable"
            update_receipt: dict[str, Any] = {"status": update_status}
            try:
                update_age = float(raw_update.get("age_seconds"))
            except (TypeError, ValueError, OverflowError):
                update_age = float("nan")
            if math.isfinite(update_age):
                update_receipt["age_seconds"] = round(max(0.0, update_age), 1)
            for key, limit in (
                ("event_type", 80), ("source", 80), ("turn_id", 96),
                ("cycle_id", 96), ("event_id", 96),
            ):
                raw = raw_update.get(key)
                if isinstance(raw, str) and raw:
                    update_receipt[key] = raw[:limit]
            safe_cause = _safe_affect_cause_context(raw_update.get("cause_context"))
            if safe_cause:
                update_receipt["cause_context"] = safe_cause
            channel_update_receipts[name] = update_receipt
        try:
            baseline = float(channel["baseline"])
            deviation = float(channel["deviation"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(baseline) and math.isfinite(deviation):
            baseline_values[name] = {
                "baseline": round(max(0.0, min(1.0, baseline)), 3),
                "deviation": round(max(-1.0, min(1.0, deviation)), 3),
            }

    def _bounded_pair(prefix: str) -> dict[str, float] | None:
        try:
            first = float(snapshot[f"{prefix}_valence"] if prefix else snapshot["valence"])
            second = float(snapshot[f"{prefix}_arousal"] if prefix else snapshot["arousal"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        if not (math.isfinite(first) and math.isfinite(second)):
            return None
        return {
            "valence": round(max(-1.0, min(1.0, first)), 3),
            "arousal": round(max(0.0, min(1.0, second)), 3),
        }

    known_channels = set(channel_values)
    safe_events = sanitize_affect_event_receipts(
        recent_events, known_channels=known_channels,
        current_turn_id=current_turn_id,
    )
    safe_latest_event = sanitize_affect_event_receipts(
        [latest_event] if isinstance(latest_event, dict) else [],
        known_channels=known_channels,
        current_turn_id=current_turn_id,
    )
    # The legacy latest-event hint can lag behind the event journal. Choose
    # the freshest timestamped receipt across both inputs instead of trusting
    # whichever source happened to populate `latest_event`.
    latest_candidates = [*safe_events, *safe_latest_event]
    freshest_event = min(
        latest_candidates,
        key=lambda event: (
            float(event["age_seconds"])
            if isinstance(event.get("age_seconds"), (int, float))
            and math.isfinite(float(event["age_seconds"])) else float("inf")
        ),
        default=None,
    )
    learned_patterns = {}
    if include_learned_patterns:
        try:
            from cognition.affect_concept_learning import format_learned_affect_context
            learned_text = format_learned_affect_context(
                learned_channels if isinstance(learned_channels, dict) else {},
                include_hypotheses=include_hypotheses,
            )
            learned_patterns = json.loads(learned_text) if learned_text != "none" else {}
        except (ImportError, TypeError, ValueError):
            learned_patterns = {}
    return {
        "channel_values": dict(sorted(channel_values.items())[:64]),
        "channel_baselines": dict(sorted(baseline_values.items())[:64]),
        "channel_update_receipts": dict(sorted(channel_update_receipts.items())[:64]),
        "instant_affect": _bounded_pair(""),
        "slow_mood": _bounded_pair("mood"),
        "recorded_events": safe_events,
        "latest_recorded_event": dict(freshest_event) if freshest_event else None,
        "learned_patterns": learned_patterns if include_learned_patterns else {},
    }


def affect_self_report_review_evidence(
    profile: Any,
    self_model_snapshot: Any = None,
    recent_events: Any = None,
    latest_event: Any = None,
    *,
    current_turn_id: str | None = None,
    learned_channels: Any = None,
    max_chars: int = AFFECT_SELF_REPORT_EVIDENCE_MAX_CHARS,
    include_hypotheses: bool = True,
    include_learned_patterns: bool = True,
) -> str:
    """Serialize compact, complete affect receipts for post-response review.

    If the evidence cannot fit the bound, return an empty context rather than
    passing a truncated record that could hide the relevant event or fields.
    """
    receipt = affect_self_report_value_receipt(
        profile, self_model_snapshot, recent_events, latest_event,
        current_turn_id=current_turn_id, learned_channels=learned_channels,
        include_hypotheses=include_hypotheses,
        include_learned_patterns=include_learned_patterns,
    )
    evidence = {
        "source": "EmotionalStateManager modeled affect snapshot",
        "semantics": {
            "channels": "coexisting modeled values, not causes",
            "learned_patterns": (
                "consolidated recurring appraisal dimensions across distinct sourced episodes; "
                "separate from current live channel values and not emotion labels"
            ),
            "changes": "applied channel deltas only",
            "turn_link": "software association, not user causation",
            "cause_context": "a trigger only when explicitly recorded; otherwise unknown",
            "channel_update_receipts": (
                "latest retained software update per channel, not an external trigger or full explanation; "
                "legacy_backfilled means recovered from the bounded old receipt window; "
                "legacy_unattributed means no origin receipt survived; baseline_only means no channel-changing receipt"
            ),
        },
        "causal_attribution": {
            "status": "not_established",
            "causal_edges": [],
            "interpretation": (
                "event type, producer, and internal drive tags identify logged metadata; "
                "they do not establish what caused the current affect profile"
            ),
        },
        **receipt,
    }
    if not include_learned_patterns:
        evidence["omitted_sections"] = [
            "learned_patterns_available_in_dedicated_context"
        ]

    def _compact_event(event: Any) -> Any:
        if not isinstance(event, dict):
            return event
        compact = dict(event)
        raw_changes = compact.get("changes")
        effective_changes = {
            str(name): value
            for name, value in raw_changes.items()
            if isinstance(value, (int, float))
            and math.isfinite(float(value)) and float(value) != 0.0
        } if isinstance(raw_changes, dict) else {}
        compact["changes"] = effective_changes
        compact.pop("effect_channels", None)
        compact["effect_relation"] = (
            "recorded_channel_delta_applied" if effective_changes else
            "recorded_zero_channel_delta" if isinstance(raw_changes, dict) and raw_changes else
            "no_channel_delta_recorded"
        )
        if effective_changes:
            compact.pop("effect_relation", None)
        if not compact.get("cause_context"):
            compact.pop("cause_context", None)
        if compact.get("turn_id") is None:
            compact.pop("turn_id", None)
        compact.pop("external_cause_recorded", None)
        compact.pop("current_turn_causal_link", None)
        if not compact.get("baseline_changes"):
            compact.pop("baseline_changes", None)
        return compact

    compact_events = [
        _compact_event(event) for event in receipt.get("recorded_events", [])
    ]
    latest_event = _compact_event(receipt.get("latest_recorded_event"))
    latest_event_ref = None
    if isinstance(latest_event, dict):
        for index in range(len(compact_events) - 1, -1, -1):
            candidate = compact_events[index]
            if not isinstance(candidate, dict):
                continue
            stable_keys = (
                "event_type", "source", "turn_id", "changes", "cause_context",
                "source_event_id", "cycle_id", "appraisal", "appraisal_measurement_refs",
                "affect_update_link", "current_turn_link", "cause_attribution",
            )
            same_receipt = all(
                candidate.get(key) == latest_event.get(key) for key in stable_keys
            )
            candidate_age = candidate.get("age_seconds")
            latest_age = latest_event.get("age_seconds")
            same_time = (
                isinstance(candidate_age, (int, float))
                and isinstance(latest_age, (int, float))
                and abs(float(candidate_age) - float(latest_age)) <= 1.0
            )
            if same_receipt and same_time:
                latest_event_ref = index
                break
    evidence["recorded_events"] = compact_events
    evidence["latest_recorded_event_ref"] = latest_event_ref
    evidence["latest_recorded_event"] = (
        None if latest_event_ref is not None else latest_event
    )
    evidence["event_coverage"] = {
        "available_recent_receipts": len(compact_events),
        "window": "bounded recent event journal",
        "latest_event_is_in_recent_receipts": latest_event_ref is not None,
    }
    serialized = json.dumps(
        evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    try:
        limit = max(256, min(int(max_chars), AFFECT_SELF_REPORT_EVIDENCE_MAX_CHARS))
    except (TypeError, ValueError, OverflowError):
        limit = AFFECT_SELF_REPORT_EVIDENCE_MAX_CHARS
    if len(serialized) <= limit:
        return serialized

    # Learned affect patterns are already delivered by the dedicated learned-
    # affect context in the conversation prompt. They are useful for an
    # integration question, but duplicate current-channel evidence on a
    # values/source request can push the complete live snapshot over the
    # bound. Omit only this separately available section before considering
    # dropping source-event evidence.
    if evidence.get("learned_patterns"):
        evidence["learned_patterns"] = {}
        omitted = evidence.setdefault("omitted_sections", [])
        if isinstance(omitted, list):
            omitted.append("learned_patterns_prompt_budget")
        serialized = json.dumps(
            evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        if len(serialized) <= limit:
            return serialized

    # A bounded recent event window may still exceed the prompt budget. Keep
    # the newest receipts and the separately retained latest receipt. Current
    # values, baselines, and per-channel update provenance are never removed.
    events = evidence.get("recorded_events")
    if isinstance(events, list) and len(events) > 2:
        latest_ref = evidence.get("latest_recorded_event_ref")
        latest_from_window = (
            events[latest_ref]
            if isinstance(latest_ref, int)
            and 0 <= latest_ref < len(events)
            and isinstance(events[latest_ref], dict)
            else None
        )
        ranked_events = sorted(
            events,
            key=lambda event: (
                not bool(
                    isinstance(event, dict)
                    and event.get("source_event_id")
                    and isinstance(event.get("appraisal"), dict)
                    and isinstance(event.get("appraisal_measurement_refs"), dict)
                    and event.get("changes")
                ),
                float(event.get("age_seconds", float("inf")))
                if isinstance(event, dict)
                and isinstance(event.get("age_seconds"), (int, float))
                and math.isfinite(float(event.get("age_seconds")))
                else float("inf"),
            ),
        )
        evidence["recorded_events"] = ranked_events[:2]
        if latest_from_window is not None:
            retained_latest_index = next(
                (
                    index for index, event in enumerate(evidence["recorded_events"])
                    if event == latest_from_window
                ),
                None,
            )
            evidence["latest_recorded_event_ref"] = retained_latest_index
            evidence["latest_recorded_event"] = (
                None if retained_latest_index is not None else latest_from_window
            )
        evidence["event_coverage"] = {
            **(evidence.get("event_coverage", {}) if isinstance(evidence.get("event_coverage"), dict) else {}),
            "available_recent_receipts": len(events),
            "included_recent_receipts": len(evidence["recorded_events"]),
            "omission_reason": "prompt_budget_preserved_current_channels_and_provenance",
        }
        omitted = evidence.setdefault("omitted_sections", [])
        if isinstance(omitted, list):
            omitted.append("older_recorded_events_outside_prompt_budget")
        serialized = json.dumps(
            evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    return serialized if len(serialized) <= limit else ""


def affect_self_report_prompt_context(
    profile: Any,
    self_model_snapshot: Any = None,
    recent_events: Any = None,
    latest_event: Any = None,
    *,
    current_turn_id: str | None = None,
    learned_channels: Any = None,
    include_learned_patterns: bool = True,
) -> str:
    """Present the current affect snapshot as typed data plus its inference limits."""
    serialized = affect_self_report_review_evidence(
        profile, self_model_snapshot, recent_events, latest_event,
        current_turn_id=current_turn_id, learned_channels=learned_channels,
        include_hypotheses=False,
        include_learned_patterns=include_learned_patterns,
    )
    try:
        evidence = json.loads(serialized)
    except (TypeError, ValueError):
        return ""
    semantics = evidence.get("semantics")
    if not isinstance(semantics, dict):
        semantics = {}
    evidence["semantics"] = semantics
    semantics["baseline_deviation"] = (
        "current minus stored baseline; not change over time"
    )
    semantics["event_delta"] = (
        "applied change to listed channels only; not the cause of the whole profile"
    )
    semantics["drive_tag"] = "metadata only; not a cause or trigger"
    semantics["operation_label"] = (
        "software operation name; not evidence that a goal or external event occurred"
    )
    semantics["causal_status"] = (
        "no cause for the overall current profile is established unless causal_attribution contains a recorded edge; "
        "a separately recorded same-event channel update may be reported with its exact limited scope"
    )
    semantics["channel_update_receipt_policy"] = (
        "report the recorded channel-changing operation and its producer as update provenance only. "
        "Do not call it the real-world cause or claim it explains the whole current value. "
        "For legacy_backfilled, say this is only the latest receipt recoverable from a bounded journal. "
        "For legacy_unattributed, state that the original update is no longer recorded; do not infer its age."
    )
    semantics["interpretation_policy"] = (
        "A sourced event receipt may ground a concise, qualified first-person affect interpretation only "
        "when the same receipt contains a source_event_id, an appraisal with measurement references, "
        "and a recorded channel delta. State the event-to-modeled-update link as recorded and mark "
        "the felt meaning as interpretation. Do not infer the event's external trigger, motive, "
        "interpersonal meaning, a continuous feeling between samples, or an unsupported before/after story. "
        "Without that complete link, describe concurrent modeled signals only."
    )
    semantics["event_appraisal"] = (
        "bounded numeric appraisal dimensions from an event receipt with independent measurement references; "
        "evidence for interpretation, not preassigned emotion labels"
    )
    semantics["event_interpretation"] = (
        "an event-specific interpretation remains a hypothesis until explicitly accepted; "
        "report its status and do not generalize it to other events"
    )
    semantics["event_affect_link"] = (
        "same_event_applied_channel_delta links a cognitive event receipt to the affect update performed "
        "for that event; it does not establish what caused the cognitive event"
    )
    semantics["learned_pattern_policy"] = (
        "when the question asks about a recurring learned pattern, use only learned_patterns "
        "for its episode count and dimensions. If dimensions are requested, report every one "
        "as `dimension=value (measurement_ref=...)`, copying the supplied numeric value and "
        "its reference; names or references alone are an incomplete answer. If a requested "
        "value is absent, say it is unavailable rather than infer it. `episodes` counts distinct recorded "
        "samples; it does not establish continuous duration, uninterrupted persistence, or a "
        "feeling present between samples. Do not substitute live channel_values. "
        "Only an explicitly accepted interpretation is established. Unaccepted hypotheses are "
        "omitted from this measurement snapshot; do not recreate or repeat them as conclusions. "
        "If no accepted interpretation is supplied, say the measurements have no validated "
        "emotional meaning yet. Do not infer an event, cause, continuous duration, or subjective "
        "human emotion. A flagged review is an unresolved concern, not a source of truth."
    )
    if not include_learned_patterns:
        semantics["learned_pattern_policy"] = (
            "Learned patterns are omitted from this current-state evidence snapshot; use the dedicated learned-affect context when the user asks about recurring patterns."
        )

    def _model_event(event: Any) -> dict[str, Any] | None:
        if not isinstance(event, dict):
            return None
        safe_cause_context = _safe_affect_cause_context(event.get("cause_context"))
        drive_tag = safe_cause_context.get("drive", "")
        return {
            "operation_label": str(event.get("event_type") or "")[:80],
            "producer": str(event.get("source") or "")[:80],
            "event_ref": str(event.get("source_event_id") or "")[:128] or None,
            "cycle_id": str(event.get("cycle_id") or "")[:96] or None,
            "cause_context": safe_cause_context,
            "age_seconds": event.get("age_seconds"),
            "channel_deltas": dict(event.get("changes", {}))
            if isinstance(event.get("changes"), dict) else {},
            "event_affect_link": str(event.get("affect_update_link") or "unknown"),
            "appraisal": dict(event.get("appraisal", {}))
            if isinstance(event.get("appraisal"), dict) else {},
            "appraisal_measurement_refs": dict(event.get("appraisal_measurement_refs", {}))
            if isinstance(event.get("appraisal_measurement_refs"), dict) else {},
            "interpretation": (
                {
                    "text": str(event["interpretations"][-1].get("text") or "")[:180],
                    "status": str(event["interpretations"][-1].get("status") or "")[:24],
                    "source_turn_id": str(event["interpretations"][-1].get("source_turn_id") or "")[:96],
                    "evidence_quote": str(event["interpretations"][-1].get("evidence_quote") or "")[:240],
                }
                if isinstance(event.get("interpretations"), list)
                and event["interpretations"]
                and isinstance(event["interpretations"][-1], dict)
                else None
            ),
            "drive_tag": drive_tag or None,
            "turn_association": str(event.get("current_turn_link") or "unknown"),
            "causal_status": "not_established",
        }

    for key in ("recorded_events",):
        events = evidence.get(key)
        if not isinstance(events, list):
            continue
        normalized = []
        for event in events:
            if not isinstance(event, dict):
                continue
            item = _model_event(event)
            if item is not None:
                normalized.append(item)
        evidence[key] = normalized
    # Expose an explicit, data-derived eligibility state. A source event linked
    # to channel deltas is not enough to interpret a named feeling: the same
    # event must also carry a measured appraisal and matching references.
    modeled_events = evidence.get("recorded_events", [])
    eligible_event_refs = []
    if isinstance(modeled_events, list):
        for event in modeled_events:
            if not isinstance(event, dict):
                continue
            appraisal = event.get("appraisal")
            measurement_refs = event.get("appraisal_measurement_refs")
            deltas = event.get("channel_deltas")
            if not (
                event.get("event_ref")
                and event.get("event_affect_link") == "same_event_applied_channel_delta"
                and isinstance(appraisal, dict) and len(appraisal) >= 2
                and isinstance(measurement_refs, dict)
                and set(appraisal) == set(measurement_refs)
                and len(set(measurement_refs.values())) >= 2
                and isinstance(deltas, dict) and deltas
                and all(
                    isinstance(value, (int, float)) and math.isfinite(float(value))
                    for value in appraisal.values()
                )
            ):
                continue
            eligible_event_refs.append(str(event["event_ref"])[:128])
    evidence["event_linked_interpretation_status"] = (
        "eligible_measured_event_appraisal_present"
        if eligible_event_refs else "unavailable_no_complete_event_appraisal"
    )
    evidence["eligible_event_refs"] = eligible_event_refs[:3]
    latest = evidence.get("latest_recorded_event")
    if isinstance(latest, dict):
        evidence["latest_recorded_event"] = _model_event(latest)
    return (
        AFFECT_SELF_REPORT_PROMPT_MARKER + "\n"
        "AFFECT DATA (typed snapshot):\n"
        + json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\nCAUSE REPORT RULE: if causal_attribution.status is not_established or causal_edges is empty, "
        "say no cause is established for the overall current affect profile. Separately, if a recorded event "
        "has source_event_id, event_affect_link=same_event_applied_channel_delta, and nonzero channel deltas, "
        "you may report that exact internal modeled update and its recorded cause_context, without calling it "
        "the cause of the whole profile or an external trigger. Do not infer beyond those fields.\n"
        "CHANNEL UPDATE PROVENANCE: `channel_update_receipts` identifies the latest retained software update "
        "for each channel, not the external event that triggered it and not a complete explanation for the "
        "channel's current value. `legacy_backfilled` is recovered only from the bounded old receipt window; "
        "`legacy_unattributed` means no origin receipt survived, so its original age/source is unknown. "
        "When asked why a channel remains elevated, report this limitation and the recorded update metadata, "
        "without presenting the update producer as a real-world cause.\n"
        "INTERPRETATION RULE: do not invent a preceding event, a change sequence, a reason for the state, "
        "or a connection with another person. When one event receipt includes a source event reference, "
        "a measured appraisal with its measurement references, and `event_affect_link=same_event_applied_channel_delta`, "
        "you may explain that recorded event's appraisal and linked modeled channel changes as a cautious "
        "interpretation in natural language. If an event-specific interpretation is supplied, preserve whether "
        "it is a hypothesis or accepted; do not present a hypothesis as settled. One event is one observation: "
        "co-occurring measurements may ground a provisional interpretation of that episode, but cannot establish "
        "a correlation, causal pattern, need/goal completion, or an outcome beyond the recorded dimensions. "
        "Keep the event-to-update link distinct from the unknown external origin "
        "or trigger of the event. A recorded update link can be reported even when there is no complete "
        "measured appraisal; in that case report only the exact software event/update, not a named feeling. "
        "The top-level `event_linked_interpretation_status` is computed from those "
        "fields: unless it is `eligible_measured_event_appraisal_present`, do not attribute any named feeling "
        "to a logged event or describe it as a positive/negative outcome. State that no complete event-linked "
        "appraisal is recorded, then discuss only current measured dimensions.\n"
        "Use the user's language. Separate measurements from interpretation. A baseline offset is not change over time. "
        "Event labels, deltas, and drive tags do not explain the overall profile. `causal_edges=[]` means no overall-profile cause "
        "is established; do not infer one. It does not erase a separately recorded event-to-channel update link. "
        "When such a link is present, name only the recorded event metadata and exact channel delta, and distinguish "
        "an internal trigger context from an unknown external trigger. Keep any labeled interpretation bounded "
        "to measured channels. "
        "For a question about a recurring learned pattern, answer from `learned_patterns` only; "
        "when dimensions are requested, give each as `dimension=value (measurement_ref=...)` "
        "using the supplied numeric value and source reference; names/references without values "
        "are incomplete. Say when a value is absent. Separate measurements from any provisional "
        "meaning and never blend in the live profile. Do not supply an unrequested interpretation; "
        "an unaccepted hypothesis is not established and must not be repeated as a finding. If no "
        "accepted interpretation exists, say no emotional meaning has been validated. An episode "
        "count is a count of distinct samples, not evidence of continuous duration or experience "
        "between samples. "
        "If a prior review receipt is flagged, mention the interpretation is under review and compare it to the measurements; do not silently accept or discard it."
    )


def affect_causal_answer_contract(evidence_json: str) -> str:
    """Protect overall-cause limits while retaining exact event-to-update receipts."""
    try:
        evidence = json.loads(str(evidence_json or ""))
    except (TypeError, ValueError):
        evidence = None
    attribution = evidence.get("causal_attribution") if isinstance(evidence, dict) else None
    attribution = attribution if isinstance(attribution, dict) else {}
    status = str(attribution.get("status") or "unavailable")
    raw_edges = attribution.get("causal_edges")
    edges = [edge for edge in raw_edges if isinstance(edge, dict)] if isinstance(raw_edges, list) else []
    if status == "not_established" and not edges:
        linked_updates = []
        raw_events = evidence.get("recorded_events") if isinstance(evidence, dict) else None
        for event in raw_events if isinstance(raw_events, list) else []:
            if not isinstance(event, dict):
                continue
            event_ref = str(event.get("source_event_id") or event.get("event_ref") or "").strip()[:96]
            link = event.get("affect_update_link", event.get("event_affect_link"))
            changes = event.get("changes", event.get("channel_deltas"))
            changes = changes if isinstance(changes, dict) else {}
            numeric_changes = {
                str(name)[:48]: float(value)
                for name, value in changes.items()
                if isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(float(value))
                and float(value) != 0.0
            }
            if (
                event_ref
                and link == "same_event_applied_channel_delta"
                and numeric_changes
            ):
                cause_context = _safe_affect_cause_context(event.get("cause_context"))
                linked_updates.append({
                    "event_ref": event_ref,
                    "event_type": str(event.get("event_type") or event.get("operation_label") or "")[:64],
                    "source": str(event.get("source") or event.get("producer") or "")[:64],
                    "channel_deltas": numeric_changes,
                    "recorded_internal_context": cause_context,
                })
        if linked_updates:
            update_facts = json.dumps(linked_updates[:3], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            return (
                "FINAL AFFECT CAUSAL FACT: no cause is established for the overall current affect profile. "
                "However, the following exact event-to-channel updates are explicitly recorded: "
                f"{update_facts}. You may report those as internal modeled updates, with the listed channel "
                "deltas and recorded context only. This link does not establish an external trigger, explain "
                "the overall profile, or prove a user-caused event, goal outcome, or subjective feeling. "
                "Do not deny that these event-specific update receipts exist."
            )
        return (
            "FINAL AFFECT CAUSAL FACT: status=not_established; causal_edges=0. "
            "No cause is established for the overall affect state, and no qualifying event-to-channel update "
            "receipt is present in this evidence. "
            "When asked for a cause, state that none is established in the current evidence. "
            "Do not infer a cause from a drive, past event, task, conversation, or internal processing. Do not infer a cause from "
            "the current question, conversation timing, an operation label, producer, "
            "internal drive tag, or unattached channel changes."
        )
    if status != "established" or not edges:
        return (
            "FINAL AFFECT CAUSAL FACT: status=unavailable. The source does not establish "
            "whether a cause was recorded; do not claim a cause or claim that records were checked."
        )
    edge_refs = []
    for edge in edges[:8]:
        ref = next((
            str(edge.get(key) or "")[:96]
            for key in ("event_id", "evidence_ref", "source_id", "target_id")
            if edge.get(key)
        ), "")
        if ref:
            edge_refs.append(ref)
    refs = ", ".join(edge_refs) if edge_refs else "recorded edges present"
    return (
        "FINAL AFFECT CAUSAL FACT: status=established; only cite recorded edge(s): "
        f"{refs}. Do not broaden an edge into a cause it does not identify."
    )


def affect_evidence_generation_controls(
    temperature: Any, max_tokens: Any,
) -> dict[str, float | int]:
    """Bound evidence-only affect narration against speculative verbosity."""
    try:
        value = float(temperature)
    except (TypeError, ValueError, OverflowError):
        value = 0.25
    if not math.isfinite(value):
        value = 0.25
    try:
        token_budget = int(max_tokens)
    except (TypeError, ValueError, OverflowError):
        token_budget = 1024
    return {
        "temperature": round(max(0.0, min(0.25, value)), 3),
        "max_tokens": max(64, min(1024, token_budget)),
    }


def affect_self_report_context(
    profile: Any,
    description: str = "",
    latest_event: Any = None,
    recent_events: Any = None,
    *,
    integration_mode: bool = False,
    self_model_snapshot: Any = None,
    historical_traces: Any = None,
    current_turn_id: str | None = None,
    learned_channels: Any = None,
) -> str:
    """Format the live affect snapshot with source and similarly named-drive limits."""
    values = profile if isinstance(profile, dict) else {}
    profile_by_name = {str(name).casefold(): value for name, value in values.items()}
    snapshot = self_model_snapshot if isinstance(self_model_snapshot, dict) else {}
    snapshot_channels = snapshot.get("channels")
    snapshot_channels = snapshot_channels if isinstance(snapshot_channels, dict) else {}
    rows = []
    baseline_rows = []
    # The trusted state snapshot itself defines the channel schema. This is
    # intentionally open-ended: no language dictionary maps user wording to
    # an affect channel, and newly emitted internal dimensions remain visible.
    allowed_channels = {
        str(name).casefold()
        for name in (set(values) | set(snapshot_channels))
        if re.fullmatch(r"[a-z][a-z0-9_]{0,47}", str(name).casefold())
    }
    channel_names = {
        raw_name for raw_name in (set(values) | set(snapshot_channels))
        if str(raw_name).casefold() in allowed_channels
    }
    for raw_name in channel_names:
        name = str(raw_name).casefold()
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
            continue
        channel = snapshot_channels.get(name)
        channel = channel if isinstance(channel, dict) else {}
        raw_value = channel.get("value")
        if raw_value is None:
            raw_value = profile_by_name.get(name)
        try:
            value = float(raw_value)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if value != value or value in (float("inf"), float("-inf")):
            continue
        rows.append(f"{name}={max(0.0, min(1.0, value)):.3f}")
        try:
            baseline = float(channel["baseline"])
            deviation = float(channel["deviation"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if all(math.isfinite(number) for number in (baseline, deviation)):
            baseline_rows.append(
                f"{name}: baseline={max(0.0, min(1.0, baseline)):.3f}, "
                f"deviation={deviation:+.3f}"
            )
    channel_text = ", ".join(rows) if rows else "unavailable"
    channel_baseline_text = "; ".join(baseline_rows) if baseline_rows else "unavailable"
    update_rows = []
    for raw_name, channel in sorted(snapshot_channels.items(), key=lambda item: str(item[0]).casefold()):
        if not isinstance(channel, dict):
            continue
        name = str(raw_name).casefold()
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
            continue
        update = channel.get("update_receipt")
        if not isinstance(update, dict):
            continue
        status = str(update.get("status") or "unavailable")
        if status not in {
            "recorded", "legacy_backfilled", "legacy_unattributed", "baseline_only",
        }:
            status = "unavailable"
        row = f"{name}: {status}"
        if status in {"recorded", "legacy_backfilled"}:
            event_type = str(update.get("event_type") or "")[:80]
            source = str(update.get("source") or "")[:80]
            details = ", ".join(value for value in (event_type, source) if value)
            try:
                age = float(update.get("age_seconds"))
            except (TypeError, ValueError, OverflowError):
                age = float("nan")
            if math.isfinite(age):
                details = f"{details + ', ' if details else ''}{max(0.0, age):.0f}s ago"
            if details:
                row += f" ({details})"
        update_rows.append(row)
    channel_update_text = "; ".join(update_rows) if update_rows else "unavailable"
    instant_text = (
        f"valence={float(snapshot['valence']):+.3f}, arousal={float(snapshot['arousal']):.3f}"
        if all(
            isinstance(snapshot.get(key), (int, float))
            and math.isfinite(float(snapshot[key]))
            for key in ("valence", "arousal")
        ) else "unavailable"
    )
    mood_text = (
        f"valence={float(snapshot['mood_valence']):+.3f}, "
        f"arousal={float(snapshot['mood_arousal']):.3f}"
        if all(
            isinstance(snapshot.get(key), (int, float))
            and math.isfinite(float(snapshot[key]))
            for key in ("mood_valence", "mood_arousal")
        ) else "unavailable"
    )
    state_text = str(description or "unavailable").replace("\n", " ").strip()[:500]
    event = latest_event if isinstance(latest_event, dict) else {}
    event_type = str(event.get("event_type") or "").strip()[:80]
    event_source = str(event.get("source") or "").strip()[:80]
    event_context = event.get("cause_context")
    drive = ""
    if isinstance(event_context, dict):
        candidate = str(event_context.get("drive") or "").strip().casefold()
        if candidate and len(candidate) <= 32 and all(
            char.isalnum() or char == "_" for char in candidate
        ):
            drive = candidate
    event_age = event.get("age_seconds")
    if event_type or event_source:
        latest_text = f"{event_type or 'event'} from {event_source or 'unspecified source'}"
        if drive:
            latest_text += f" (drive={drive})"
        try:
            latest_text += f", {max(0.0, float(event_age)):.1f}s ago"
        except (TypeError, ValueError, OverflowError):
            pass
    else:
        latest_text = "none recorded"
    safe_events = sanitize_affect_event_receipts(
        recent_events, known_channels=allowed_channels,
        current_turn_id=current_turn_id,
    )
    if integration_mode:
        # A passive decay/recalibration can be the latest raw journal entry,
        # but it is not an originating cause for the affective pattern.
        safe_events = [
            item for item in safe_events
            if item["event_type"] not in {
                "time_decay", "baseline_recalibration", "self_influence",
            }
            and any(
                abs(float(delta)) >= 0.00005
                for delta in item.get("changes", {}).values()
                if isinstance(delta, (int, float)) and math.isfinite(float(delta))
            )
        ]
        if safe_events:
            event = safe_events[-1]
        elif isinstance(recent_events, (list, tuple)) and recent_events:
            # A supplied journal with no surviving causal receipt means the
            # raw latest-event hint was passive or had no measurable effect.
            event = {}
        elif event_type in {"time_decay", "baseline_recalibration", "self_influence"}:
            event = {}
        event_type = str(event.get("event_type") or "").strip()[:80]
        event_source = str(event.get("source") or "").strip()[:80]
        event_age = event.get("age_seconds")
        latest_text = (
            f"{event_type} from {event_source or 'unspecified source'}"
            if event_type else "none recorded"
        )
        cause_context = event.get("cause_context")
        if isinstance(cause_context, dict):
            drive = str(cause_context.get("drive") or "").strip().casefold()
            if drive and len(drive) <= 32 and all(
                char.isalnum() or char == "_" for char in drive
            ):
                latest_text += f" (drive={drive})"
            origin = str(cause_context.get("origin") or "").strip().casefold()
            if origin and len(origin) <= 48 and all(
                char.isalnum() or char in "_.-" for char in origin
            ):
                latest_text += f" (internal origin={origin})"
        if event_age is not None:
            try:
                latest_text += f", {max(0.0, float(event_age)):.1f}s ago"
            except (TypeError, ValueError, OverflowError):
                pass
    event_lines = []
    for event in safe_events:
        age_text = (
            f", age={event['age_seconds']:.1f}s"
            if event.get("age_seconds") is not None else ""
        )
        delta_text = ", ".join(
            f"{name}={delta:+.3f}"
            for name, delta in sorted(event["changes"].items())
            if float(delta) != 0.0
        ) or (
            "recorded zero channel deltas" if event["changes"]
            else "no channel delta recorded"
        )
        event_baseline_text = ", ".join(
            f"{name}={delta:+.3f}"
            for name, delta in sorted(event["baseline_changes"].items())
        )
        baseline_suffix = f", baseline=[{event_baseline_text}]" if event_baseline_text else ""
        drive_tag = str(event.get("cause_context", {}).get("drive") or "").strip()
        origin_tag = str(event.get("cause_context", {}).get("origin") or "").strip()
        phase_from = str(event.get("cause_context", {}).get("phase_from") or "").strip()
        phase_to = str(event.get("cause_context", {}).get("phase_to") or "").strip()
        drive_metadata = (
            f", recorded_drive_tag={drive_tag} (modeled drive; no upstream trigger recorded)"
            if drive_tag else ""
        )
        trigger_metadata = (
            f", recorded_internal_origin={origin_tag}"
            + (f", phase_transition={phase_from}->{phase_to}" if phase_from and phase_to else "")
            if origin_tag else ""
        )
        event_lines.append(
            "Recorded modeled-state update (not an independently verified external "
            "outcome): "
            f"operation={event['event_type']}, producer={event['source']}"
            f"{age_text}, changes=[{delta_text}]{baseline_suffix}"
            f"{drive_metadata}{trigger_metadata}"
            f"{', turn=' + event['turn_id'] if event.get('turn_id') else ''}"
            f"{', current_turn_link=' + event['current_turn_link'] if event.get('current_turn_link') else ''}"
            f"{', cause_attribution=' + event['cause_attribution'] if event.get('cause_attribution') else ''}"
            f"{'; no upstream trigger recorded' if event.get('cause_attribution') == 'internal_drive_tag_only' else ''}"
            f"{'; internal producer context is recorded, but no external cause or goal outcome is established' if event.get('cause_attribution') == 'recorded_internal_trigger_context' else ''}"
            f"{'; no trigger recorded' if event.get('cause_attribution') == 'no_cause_recorded' else ''}"
        )
    recent_text = "\n".join(event_lines) if event_lines else ""
    try:
        from cognition.affect_concept_learning import format_learned_affect_context
        learned_text = format_learned_affect_context(
            learned_channels if isinstance(learned_channels, dict) else {},
            include_hypotheses=integration_mode,
        )
    except (ImportError, TypeError, ValueError):
        learned_text = "none"
    learned_text = learned_text if learned_text != "none" else "unavailable"
    drive_tags = sorted({
        str(event.get("cause_context", {}).get("drive") or "").strip().casefold()
        for event in safe_events
        if event.get("cause_attribution") == "internal_drive_tag_only"
        and isinstance(event.get("cause_context"), dict)
        and event.get("cause_context", {}).get("drive")
    })
    internal_origins = sorted({
        str(event.get("cause_context", {}).get("origin") or "").strip().casefold()
        for event in safe_events
        if event.get("cause_attribution") == "recorded_internal_trigger_context"
        and isinstance(event.get("cause_context"), dict)
        and event.get("cause_context", {}).get("origin")
    })
    if safe_events:
        causal_status_text = (
            "CAUSAL ATTRIBUTION STATUS: No cause or causal edge is established by these records. "
            + (
                "Recorded internal drive tag(s): " + ", ".join(drive_tags)
                + ". These tags identify modeled drives only; they do not identify an event trigger, "
                "explain the whole affect profile, or prove a goal/task outcome. "
                if drive_tags else ""
            )
            + (
                "Recorded internal producer context: " + ", ".join(internal_origins)
                + ". This records the software path or phase, but not an external cause, "
                "the reason for that path, or a goal/task outcome. "
                if internal_origins else ""
            )
            + "A recorded source or same-turn association is not a causal explanation. "
            "When asked for the cause, say that the cause is not established by the available records.\n"
        )
    else:
        causal_status_text = (
            "CAUSAL ATTRIBUTION STATUS: No affect-changing event receipt is available; "
            "the cause is not established by the available records.\n"
        )
    history_rows = []
    if isinstance(historical_traces, (list, tuple)):
        for trace in historical_traces[-3:]:
            if not isinstance(trace, dict):
                continue
            prior_profile = trace.get("affect_profile")
            prior_profile = prior_profile if isinstance(prior_profile, dict) else {}
            prior_channels = prior_profile.get("channels")
            prior_channels = prior_channels if isinstance(prior_channels, dict) else {}
            salient = []
            for name, item in prior_channels.items():
                if not isinstance(item, dict):
                    continue
                try:
                    value = float(item.get("value"))
                    deviation = float(item.get("deviation"))
                except (TypeError, ValueError, OverflowError):
                    continue
                if re.fullmatch(r"[a-z][a-z0-9_]{0,47}", str(name).casefold()) and math.isfinite(value) and math.isfinite(deviation):
                    salient.append((abs(deviation), name, value, deviation))
            salient.sort(reverse=True)
            channel_summary = ", ".join(
                f"{name}={value:.2f} ({deviation:+.2f} vs baseline)"
                for _, name, value, deviation in salient[:3]
            ) or "no channel deviations recorded"
            try:
                age_seconds = max(0.0, float(trace.get("age_seconds")))
                age_text = f"{age_seconds:.0f}s ago"
            except (TypeError, ValueError, OverflowError):
                age_text = "age unavailable"
            turn_id = re.sub(
                r"[^A-Za-z0-9_-]", "_", str(trace.get("turn_id") or "")
            )[:96]
            history_rows.append(
                f"Persisted self-affect moment ({age_text}"
                f"{', turn=' + turn_id if turn_id else ''}): {channel_summary}"
            )
    history_text = "\n".join(history_rows)
    if integration_mode:
        interpretation_rule = (
            "READING RULE FOR THIS ANSWER: this is a report of present modeled state, not a request to invent its origin. Interpret only the co-presence and contrast of measured dimensions; do not infer causes, temporal progression, motives, outcomes, or interpersonal meaning from signal values or names, event names, source labels, or drive tags. Here `causal_edges=[]` means the cause is unknown and no explanatory story is supported. You may give a clearly labeled non-causal synthesis anchored in measured dimensions. A later disclaimer does not repair an earlier unsupported explanation. "
            "Build a differentiated self-description from this complete affect snapshot, not merely its top one "
            "or two channels. Treat the listed channel names and values as measured model state. You may give a "
            "concise interpretation of how multiple signals coexist, but clearly mark it as an interpretation, "
            "not another measurement. Anchor it in the actual channel data and baseline deviations. A baseline deviation is the current "
            "value relative to that channel's baseline; it is not a temporal change. Only a timestamped event delta "
            "or two time-linked snapshots establishes a measured change. A channel name, level, baseline deviation, "
            "or valence projection alone does not establish an object, cause, goal outcome, released tension, or "
            "intention. Distinguish the present profile from its personality baselines, the immediate "
            "valence/arousal projection from the slower mood, and logged event causes from your interpretation. "
            "Use the persisted self-affect moments as temporal comparison points when present; they show recorded "
            "profiles, not proof of a cause or uninterrupted persistence between captures. Describe meaningful "
            "coexistence or tension among channels where the data support it; do not infer "
            "that one channel caused another. Each listed event is a receipt that this software updated its modeled state. "
            "Its operation label names an internal appraisal/update, and its producer names the component that emitted "
            "the receipt; neither is an independent witness to an external event or outcome. A retained drive tag only "
            "identifies the modeled drive and does not prove a goal or task was completed. Event deltas quantify the "
            "channel update, not the truth of the appraisal. Only independently recorded outcome evidence can support "
            "claims that a goal succeeded or an obstacle was cleared. Do not infer a person's identity, affection, or "
            "relationship from warmth or other affect channels. Do not invent channel "
            "values, deltas, causes, memories, persistence, intentions, or undocumented mechanisms. If the cause "
            "history is empty, say that it is not recorded. Explain how this changing configuration gives the "
            "current self a distinctive texture without claiming it is a permanent trait. A channel value describes the modeled "
            "signal level, not its object or explanation: satisfaction does not prove a goal was met; relief "
            "does not prove a hurdle was cleared; warmth does not establish affinity with a person; curiosity "
            "does not by itself establish readiness or intention; surprise does not establish unpredictability. "
            "A recorded event delta is evidence of its logged channel update, not proof that it is the primary "
            "cause of the current whole profile. Event `current_turn_link=same_turn` means the software associated "
            "the update with this chat turn, not that the user caused it; `different_turn` means another turn, "
            "and `no_turn_id_recorded` means the log has no turn association. That value does not mean an external "
            "event occurred. `cause_attribution=no_cause_recorded` means no causal source is logged; "
            "`internal_drive_tag_only` names a modeled drive, not an external cause or user interaction. "
            "`recorded_internal_trigger_context` names a bounded internal producer/phase; it does not explain why that transition occurred. "
            "`effect_relation=recorded_channel_delta_applied` means only that the listed channel deltas were "
            "applied during that operation; it does not establish why the operation occurred or explain the "
            "whole profile. `cause_context` identifies a trigger only when explicitly present; otherwise it is unknown. "
            "`external_cause_recorded=false` means no external cause is in the record; "
            "`current_turn_causal_link=not_established` means no cause is linked to this user turn. Do not "
            "attribute an update to the user, this conversation, or an external event without a recorded causal link. "
            "Use recorded event "
            "deltas for specific changes; if there is no "
            "event delta or linked prior snapshot, state that the change/cause is not recorded. Keep interpretation "
            "separate from fact, without inventing a cause or a mechanism."
        )
    else:
        interpretation_rule = (
            "For this self-report, use only these affect-channel values. In particular, "
            "the separate CuriosityEngine/DecisionPressure curiosity-motivation signal "
            "elsewhere in cognitive telemetry must not be substituted for the "
            "EmotionalStateManager `curiosity` channel. Identify the source when giving "
            "numbers. Treat channel values, immediate valence/arousal, and slow mood as "
            "co-present measurements. A value in one is not evidence that it caused a "
            "value in another. State a causal relationship only when a timestamped event "
            "explicitly records it. Event `current_turn_link=same_turn` means software association with this chat turn, "
            "not that the user caused it; `different_turn` means another turn, and `no_turn_id_recorded` means the "
            "log has no turn association, not that an external event occurred. `cause_attribution=no_cause_recorded` "
            "means no causal source is logged; `internal_drive_tag_only` identifies only a modeled drive; "
            "`recorded_internal_trigger_context` identifies a bounded software origin or phase, not its upstream reason. "
            "`effect_relation=recorded_channel_delta_applied` means only that the listed channel deltas were "
            "applied during that operation; it does not establish why the operation occurred or explain the "
            "whole profile. `cause_context` identifies a trigger only when explicitly present; otherwise it is unknown. "
            "`external_cause_recorded=false` means no external cause is in the record; "
            "`current_turn_causal_link=not_established` means no cause is linked to this user turn. Do not "
            "attribute an update to the user, this conversation, or an external event without a recorded causal link. "
            "For example, say that positive valence co-occurs with "
            "high satisfaction; the snapshot does not show whether either causes the other. "
            "Do not claim that satisfaction is why valence is positive. The appraisal "
            "is the latest logged event, not necessarily the sole cause of the whole state. "
            "If the relevant value is unavailable here, say so."
        )
    state_description_line = (
        "State description omitted: the generated narrative is a lossy summary, not independent evidence.\n"
        if integration_mode else f"State description: {state_text}\n"
    )
    return (
        AFFECT_SELF_REPORT_PROMPT_MARKER + "\n"
        "Source: EmotionalStateManager.get_response_modifiers().affective_profile; "
        "these are live modeled affect channels, each on a 0–1 scale.\n"
        + (
            "READING RULE: report the current measured profile; infer no cause, change over time, motive, outcome, or interpersonal meaning from co-present values or metadata. `causal_edges=[]` means cause unknown. Any synthesis must remain non-causal and explicitly interpretive.\n"
            if integration_mode else ""
        )
        + "CAUSAL EVIDENCE: status=not_established; causal_edges=[]; "
        "event types, producers, and internal drive tags are metadata, not causes. "
        "If asked whether a cause is recorded, say that no cause is established by these records.\n"
        f"{causal_status_text}"
        f"Affect channels: {channel_text}\n"
        f"Channel baselines and deviations: {channel_baseline_text}\n"
        f"Latest per-channel update receipts (producer/operation are update provenance, not external cause): {channel_update_text}\n"
        f"{describe_affect_configuration(snapshot) if snapshot_channels else ''}\n"
        "LEARNED RECURRING APPRAISAL PATTERNS (distinct from live affect):\n"
        f"{learned_text}\n"
        f"Immediate affect projection: {instant_text}\n"
        f"Slow mood: {mood_text}\n"
        f"{state_description_line}"
        f"Latest recorded affect-changing appraisal: {latest_text}.\n"
        f"{history_text + chr(10) if history_text else ''}"
        f"{recent_text + chr(10) if recent_text else ''}"
        + interpretation_rule
        + "\nSELF-REPORT GROUNDING: these are software-modeled affect dimensions, not bodily measurements. Reply naturally in the user's language and preserve nuance, but describe them as the system's modeled state rather than as human bodily sensations. Use only affect dimensions present in this snapshot to support feeling words; positive valence or arousal alone does not establish a particular feeling. Do not invent a recent experience or cause without a matching recorded event and causal link."
        + "\nWhen asked about a recurring learned pattern, use only the LEARNED RECURRING APPRAISAL PATTERNS block for its episode count and dimensions. Do not substitute current live channel values. Keep any meaning as an explicitly provisional, non-causal interpretation grounded in those measures; an unavailable block means no learned pattern can be reported."
    )


def affect_social_checkin_context(profile: Any, self_model_snapshot: Any = None) -> str:
    """Provide a qualitative, baseline-relative affect view for social check-ins.

    Route selection is language-independent; unrelated turns do not receive
    this affect context. The detailed numeric evidence remains in the audit
    receipt and is available on an explicit evidence request. This prevents a
    broad social check-in from turning into a telemetry recital while keeping
    dynamically learned channel names and baseline relationships available to
    the conversational model.
    """
    projection = affect_social_checkin_projection(profile, self_model_snapshot)
    relative_channels: dict[str, str] = {}
    values = projection.get("channel_values", {})
    baselines = projection.get("channel_baselines", {})
    if isinstance(values, dict) and isinstance(baselines, dict):
        for channel, baseline in baselines.items():
            if channel not in values or not isinstance(baseline, dict):
                continue
            try:
                deviation = float(baseline.get("deviation"))
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(deviation) or abs(deviation) < 0.02:
                continue
            relative_channels[str(channel)] = (
                "above_own_baseline" if deviation > 0 else "below_own_baseline"
            )
    event_links = projection.get("event_appraisals", [])
    compact_projection = {
        "channels_with_meaningful_baseline_deviation": relative_channels,
        "event_linked_appraisal_available": bool(event_links),
        # The compact social route must carry the same validated event links
        # as its audit receipt. A boolean alone can tell the model that an
        # event exists but cannot ground a first-person interpretation in it.
        "event_appraisal_links": event_links,
        "causal_evidence": projection.get("causal_evidence", {}).get("status")
        if isinstance(projection.get("causal_evidence"), dict) else "unavailable",
        "temporal_evidence": "latest change receipts only; no full trend",
    }
    return (
        AFFECT_SOCIAL_CHECKIN_PROMPT_MARKER + "\n"
        "This is compact evidence about Lumina's current software-modeled affect, not a human bodily feeling "
        "and not a statement about the user. The semantic dialogue router selected this affect-related "
        "scope independently of language. Use the evidence only to answer the user's current affect-related "
        "request; do not let it displace the specific question. Answer directly in the user's "
        "language in one or two natural sentences. Use only the dynamic channel relationships supplied below as open-ended evidence: "
        "you may describe coexisting dimensions when their recorded relationship to baseline supports them, "
        "but do not claim more than the snapshot shows. This social scope intentionally omits raw numeric "
        "levels; use the detailed evidence route only when the user asks for values, sources, or a channel-by-channel account. "
        "Relief or satisfaction alone does not establish that circumstances have "
        "settled, improved, or been resolved; make such a claim only when a linked event and its "
        "recorded outcome support it. Do not invent a surrounding situation from a channel value. "
        "Do not ask the user a question instead of answering. This block contains one current "
        "snapshot, latest per-channel update receipts, and at most three event-appraisal links when an event, "
        "measured appraisal, distinct measurement references, and applied channel deltas share one event ID. "
        "Such a link supports a cautious interpretation of that modeled event and affect update; it does not "
        "establish the event's external trigger or explain the whole current profile. Bare operation labels "
        "and unlinked changes do not support event-linked sentiment. One event is one observation: "
        "co-occurring measurements may ground a provisional interpretation of that episode, but cannot establish "
        "a correlation, causal pattern, need/goal completion, or an outcome beyond the recorded dimensions. "
        "Use channel baselines and deviations to "
        "describe current levels, not as trends. Treat values near their own baseline as steady, not elevated. "
        "Only describe a channel as meaningfully above or below baseline when its absolute deviation is at least 0.02. "
        "For a smaller deviation, treat its value as equal to its baseline: do not call it higher or lower, "
        "and do not include it in a comparison of above/below-baseline channels. "
        "Any summary quality word must be traceable to a supplied channel or event appraisal; do not add a general state label unsupported by those dimensions. "
        "Do not infer a feeling of connection, closeness, or another person's role from care/warmth values alone. "
        "When no complete event-appraisal link is supplied, say no specific event-linked appraisal is recorded; "
        "you may still describe the overall modeled state in modest, natural language, but do not invent why it is present. "
        "If a channel has no recorded update receipt, say its older origin is unavailable. Do not claim that "
        "tension eased or that a user event caused the current state without an explicit causal link. "
        "Treat temporal_evidence and causal_evidence as scope limits. "
        "If no channel shows a meaningful deviation from baseline, say the modeled state is steady relative to its recorded baseline without inventing a distinct feeling. If the channel set is empty, say the "
        "modeled state is unavailable rather than inventing one.\n"
        "Current qualitative relation snapshot: "
        + json.dumps(compact_projection, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )


def affect_social_checkin_projection(profile: Any, self_model_snapshot: Any = None) -> dict[str, Any]:
    """Return the bounded, dynamically named current-state projection."""
    values = profile if isinstance(profile, dict) else {}
    snapshot = self_model_snapshot if isinstance(self_model_snapshot, dict) else {}
    snapshot_channels = snapshot.get("channels")
    snapshot_channels = snapshot_channels if isinstance(snapshot_channels, dict) else {}
    channel_values: dict[str, float] = {}
    channel_baselines: dict[str, dict[str, float]] = {}
    channel_update_receipts: dict[str, dict[str, Any]] = {}
    for raw_name in sorted(set(values) | set(snapshot_channels), key=lambda item: str(item).casefold()):
        name = str(raw_name).casefold()
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
            continue
        record = snapshot_channels.get(raw_name)
        record = record if isinstance(record, dict) else snapshot_channels.get(name, {})
        raw_value = record.get("value")
        if raw_value is None:
            raw_value = values.get(raw_name, values.get(name))
        try:
            value = float(raw_value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(value):
            value = max(0.0, min(1.0, value))
            channel_values[name] = round(value, 3)

        try:
            baseline = float(record["baseline"])
            deviation = float(record.get("deviation", value - baseline))
        except (KeyError, TypeError, ValueError, OverflowError):
            baseline = deviation = float("nan")
        if math.isfinite(baseline) and math.isfinite(deviation):
            channel_baselines[name] = {
                "baseline": round(max(0.0, min(1.0, baseline)), 3),
                "deviation": round(max(-1.0, min(1.0, deviation)), 3),
            }

        raw_update = record.get("update_receipt")
        if isinstance(raw_update, dict):
            status = str(raw_update.get("status") or "")
            if status not in {
                "recorded", "legacy_backfilled", "legacy_unattributed", "baseline_only",
            }:
                status = "unavailable"
            update: dict[str, Any] = {"status": status}
            try:
                age = float(raw_update.get("age_seconds"))
            except (TypeError, ValueError, OverflowError):
                age = float("nan")
            if math.isfinite(age):
                update["age_seconds"] = round(max(0.0, age), 1)
            for key, limit in (
                ("event_type", 80), ("source", 80), ("turn_id", 96),
                ("cycle_id", 96), ("event_id", 96),
            ):
                raw_token = raw_update.get(key)
                if isinstance(raw_token, str) and raw_token.strip():
                    token = re.sub(r"[^A-Za-z0-9_.:-]", "_", raw_token.strip())[:limit]
                    if token:
                        update[key] = token
            safe_cause = _safe_affect_cause_context(raw_update.get("cause_context"))
            if safe_cause:
                update["cause_context"] = safe_cause
            channel_update_receipts[name] = update

    safe_events = sanitize_affect_event_receipts(
        snapshot.get("recent_events", []), known_channels=set(channel_values),
    )
    event_appraisals = [
        {
            "event_ref": event["source_event_id"],
            "event_type": event["event_type"],
            "source": event.get("source"),
            "turn_id": event.get("turn_id"),
            "cycle_id": event.get("cycle_id"),
            "age_seconds": event.get("age_seconds"),
            "appraisal": event["appraisal"],
            "measurement_refs": event["appraisal_measurement_refs"],
            "channel_deltas": event["changes"],
            "link_status": event["affect_update_link"],
            "cause_context": event.get("cause_context", {}),
            "cause_attribution": event.get("cause_attribution") or (
                "recorded_internal_trigger_context"
                if event.get("cause_context", {}).get("origin") else
                "internal_drive_tag_only"
                if event.get("cause_context", {}).get("drive") else
                "no_cause_recorded"
            ),
            "external_cause_recorded": bool(event.get("external_cause_recorded", False)),
            "current_turn_link": event.get("current_turn_link") or (
                "no_turn_id_recorded" if not event.get("turn_id") else "not_established"
            ),
            "current_turn_causal_link": event.get("current_turn_causal_link") or "not_established",
        }
        for event in safe_events
        if event.get("source_event_id")
        and event.get("affect_update_link") == "same_event_applied_channel_delta"
        and isinstance(event.get("appraisal"), dict)
        and isinstance(event.get("appraisal_measurement_refs"), dict)
        and event.get("appraisal") and event.get("changes")
    ][-3:]

    projection: dict[str, Any] = {
        "channel_values": channel_values,
        "channel_baselines": channel_baselines,
        "channel_update_receipts": channel_update_receipts,
        "event_appraisals": event_appraisals,
        "temporal_evidence": {
            "status": (
                "latest_per_channel_change_receipts"
                if any(receipt.get("age_seconds") is not None
                       for receipt in channel_update_receipts.values())
                else "not_supplied"
            ),
            "scope": "latest_change_receipt_per_channel; no_full_time_series",
        },
        "causal_evidence": {
            "status": (
                "software_update_provenance_only"
                if any(receipt.get("status") in {"recorded", "legacy_backfilled"}
                       for receipt in channel_update_receipts.values())
                else "external_cause_not_established"
            ),
            "scope": "producer_and_operation_do_not_establish_external_trigger_or_complete_cause",
        },
    }
    for key in ("valence", "arousal", "mood_valence", "mood_arousal"):
        raw_value = snapshot.get(key)
        if isinstance(raw_value, (int, float)) and math.isfinite(float(raw_value)):
            projection[key] = round(float(raw_value), 3)
    return projection


def affect_social_checkin_review_evidence(
    profile: Any,
    self_model_snapshot: Any = None,
    *,
    max_chars: int = AFFECT_SELF_REPORT_EVIDENCE_MAX_CHARS,
) -> str:
    """Serialize the exact compact check-in snapshot for same-turn review.

    Current-state check-ins do not need the full learned-pattern archive. Reuse
    the prompt's bounded channel/baseline/event projection so an unrelatedly
    large history cannot leave the advisory reviewer with an empty context.
    """
    evidence = {
        "source": "EmotionalStateManager compact social check-in snapshot",
        "semantics": {
            "channels": "coexisting modeled values, not causes",
            "changes": "latest per-channel update receipts; no full time series",
            "turn_link": "software association, not user causation",
            "cause_context": "a trigger only when explicitly recorded; otherwise unknown",
        },
        "causal_attribution": {
            "status": "not_established",
            "causal_edges": [],
            "interpretation": (
                "recorded producer, operation, and event appraisal do not establish an "
                "external trigger or the complete cause of the current profile"
            ),
        },
        **affect_social_checkin_projection(profile, self_model_snapshot),
    }
    serialized = json.dumps(
        evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    try:
        limit = max(256, min(int(max_chars), AFFECT_SELF_REPORT_EVIDENCE_MAX_CHARS))
    except (TypeError, ValueError, OverflowError):
        limit = AFFECT_SELF_REPORT_EVIDENCE_MAX_CHARS
    return serialized if len(serialized) <= limit else ""


def affect_social_checkin_receipt(profile: Any, self_model_snapshot: Any = None) -> dict[str, Any]:
    """Build redacted audit evidence matching the compact check-in prompt."""
    projection = affect_social_checkin_projection(profile, self_model_snapshot)
    return {
        "type": "affect_self_report_context_receipt",
        "source": "EmotionalStateManager.affective_profile",
        "context_mode": "compact_social_checkin_snapshot",
        "channel_values": projection.get("channel_values", {}),
        "channel_baselines": projection.get("channel_baselines", {}),
        "channel_update_receipts": projection.get("channel_update_receipts", {}),
        "event_appraisals": projection.get("event_appraisals", []),
        "temporal_evidence": projection["temporal_evidence"],
        "causal_evidence": projection["causal_evidence"],
        "instant_affect": (
            {"valence": projection["valence"], "arousal": projection["arousal"]}
            if "valence" in projection and "arousal" in projection else None
        ),
        "slow_mood": (
            {"valence": projection["mood_valence"], "arousal": projection["mood_arousal"]}
            if "mood_valence" in projection and "mood_arousal" in projection else None
        ),
    }


def affect_social_checkin_receipt_from_stages(stages: Any) -> dict[str, Any]:
    """Find the compact affect receipt regardless of which prompt route injected it."""
    if not isinstance(stages, dict):
        return {}
    for name in ("affect_self_report_context", "affect_checkin_context"):
        stage = stages.get(name)
        if not isinstance(stage, dict):
            continue
        receipt = stage.get("output_summary")
        if (
            isinstance(receipt, dict)
            and receipt.get("context_mode") == "compact_social_checkin_snapshot"
        ):
            return receipt
    return {}


def affect_social_checkin_prompt_retained(prompt: Any, receipt: Any) -> bool:
    """Verify the prompt contains the receipt-derived qualitative projection."""
    text = str(prompt or "")
    if "━━ AFFECTIVE CHECK-IN: CURRENT SNAPSHOT ━━" not in text:
        return False
    if not isinstance(receipt, dict):
        return False
    channel_values = receipt.get("channel_values")
    if not isinstance(channel_values, dict):
        return False
    baselines = receipt.get("channel_baselines", {})
    if not isinstance(baselines, dict):
        return False
    relative_channels: dict[str, str] = {}
    for channel, baseline in baselines.items():
        if channel not in channel_values or not isinstance(baseline, dict):
            continue
        try:
            deviation = float(baseline.get("deviation"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(deviation) or abs(deviation) < 0.02:
            continue
        relative_channels[str(channel)] = (
            "above_own_baseline" if deviation > 0 else "below_own_baseline"
        )
    projection = {
        "channels_with_meaningful_baseline_deviation": relative_channels,
        "event_linked_appraisal_available": bool(receipt.get("event_appraisals")),
        "event_appraisal_links": (
            receipt.get("event_appraisals", [])
            if isinstance(receipt.get("event_appraisals"), list) else []
        ),
        "causal_evidence": (
            receipt.get("causal_evidence", {}).get("status")
            if isinstance(receipt.get("causal_evidence"), dict) else "unavailable"
        ),
        "temporal_evidence": "latest change receipts only; no full trend",
    }
    expected = json.dumps(projection, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"Current qualitative relation snapshot: {expected}" in text


def affect_social_checkin_answer_contract() -> str:
    """Guide current-state replies without making a semantic route authoritative.

    The primary conversation model receives route-scoped affect evidence.
    This contract is deliberately safe to include globally:
    the model interprets whether the current message asks for a check-in, in
    any language, instead of requiring a finite set of language prototypes.
    """
    return (
        "CURRENT AFFECTIVE STATE RESPONSE GUIDANCE\n"
        "The primary conversation model interprets the user's current intent; a semantic route "
        "or phrase-pattern match is not a prerequisite for answering a present-state question. "
        "When the user asks how you are or about your current modeled state, answer directly from "
        "the affect evidence supplied for this route. A broad social check-in receives qualitative baseline-relative channel relations; "
        "use exact channel values, baselines, per-channel receipts, or event_appraisals only when the user asks for that evidence and it is explicitly supplied. "
        "A producer/operation receipt is not evidence of an external trigger or a complete cause. "
        "Keep the answer scoped to this affect evidence; do not blend in unrelated workspace goals, uncertainty counts, profile facts, or other module state. "
        "Do not assume an event history or trend is available when it is not included. "
        "Use only those supplied values and evidence. "
        "If one event_appraisal has link_status=same_event_applied_channel_delta and contains numeric appraisal dimensions, "
        "measurement references, and channel_deltas, you may describe a concise first-person affect interpretation tied to that event. "
        "Keep the recorded event-to-update link distinct from the event's unknown external origin; do not merely recite telemetry. "
        "One event is one observation: co-occurring measurements may ground a provisional interpretation of that episode, "
        "but cannot establish a correlation, causal pattern, need/goal completion, or an outcome beyond the recorded dimensions. "
        "Use open-ended natural language grounded in the co-occurring dimensions and their deviations from baseline, not a fixed emotion-word list or an assumed human feeling. "
        "Treat a channel near its own baseline as steady, not high or intense; compare no channel to another channel's raw scale. "
        "A channel deviation with absolute value below 0.02 is effectively at baseline; do not describe it as a rise, dip, or meaningful change. "
        "Every summary quality word must be supportable from a supplied channel or event appraisal; do not add a general state label absent from the evidence. "
        "Do not infer connection, closeness, or another person's role from care/warmth values alone. "
        "When the current route is a broad social check-in rather than a request for signal details, do not quote numeric telemetry or list channel names; answer the social question naturally from the modeled state. Reserve values, channel-by-channel comparisons, and source details for a request that asks for that evidence. "
        "If no complete event_appraisal is supplied, state that no specific event-linked appraisal is recorded; do not invent an event-linked sentiment or trend. "
        "Describe the modeled dimensions that are actually present, in the configured response "
        "language. Match the requested level of detail: copy exact supplied values when asked, "
        "otherwise use one or two short sentences. Do not turn the values into an event story, "
        "explanation, motive, or claim that an outcome occurred. Do not say that things are "
        "going well unless a separate recorded outcome supports that claim. Do not ask the user "
        "a return question or redirect the check-in back to them. If the snapshot has no usable "
        "dimensions, say that the modeled state is unavailable. Do not repeat a sentence or paragraph."
    )


def affect_advisory_context(description: str = "") -> str:
    """Render modeled affect as bounded tone guidance, not autobiographical evidence."""
    qualitative = " ".join(str(description or "").split())[:320]
    return (
        "━━ PRIVATE AFFECT ADVISORY ━━\n"
        "This is a qualitative software-state signal about modeled affect. It may gently "
        "shape tone, but it does not establish a subjective feeling, its cause, a recent "
        "experience, or the user's intent. Do not mention or narrate this state unless the "
        "user asks about affect; do not use it to reinterpret the user's concern as your "
        "own feelings, motives, or focus. When asked how you are, answer the question "
        "directly in the language of the current user message, using one or two short "
        "sentences grounded in the available affect evidence. Do not answer by asking the "
        "user about their feelings or handing the question back to them. Distinguish modeled "
        "state from human experience, and do not invent a cause.\n"
        f"Modeled affect: {qualitative or 'near its current baseline.'}"
    )


def affect_advisory_route_is_relevant(
    *,
    affect_status_query: bool = False,
    affect_self_report_query: bool = False,
    affect_self_integration_query: bool = False,
    affect_self_evidence_query: bool = False,
) -> bool:
    """Use the qualitative advisory only on semantically routed affect turns.

    A self-report route already receives a dedicated snapshot or structured
    evidence. Do not append a second, lossy narrative that can conflict with it.
    """
    return bool(
        (affect_status_query or affect_self_report_query)
        and not (
            affect_self_report_query
            or affect_self_integration_query
            or affect_self_evidence_query
        )
    )


def sanitize_affect_event_receipts(
    recent_events: Any, *, known_channels: set[str] | None = None,
    current_turn_id: str | None = None,
) -> list[dict[str, Any]]:
    """Expose only bounded event identifiers, ages, and known channel deltas."""
    result = []
    if not isinstance(recent_events, (list, tuple)):
        return result
    current_turn = re.sub(
        r"[^A-Za-z0-9_-]", "_", str(current_turn_id or "").strip()
    )[:96]
    for row in recent_events[-5:]:
        if not isinstance(row, dict):
            continue
        event_type = re.sub(
            r"[^a-z0-9_.-]", "_", str(row.get("event_type") or "event").strip().casefold()
        )[:48] or "event"
        source = re.sub(
            r"[^a-z0-9_.-]", "_", str(row.get("source") or "unspecified").strip().casefold()
        )[:48] or "unspecified"
        try:
            if row.get("timestamp") is not None:
                age_seconds = max(0.0, time.time() - float(row.get("timestamp")))
            elif row.get("age_seconds") is not None:
                age_seconds = max(0.0, float(row.get("age_seconds")))
            else:
                age_seconds = None
            if age_seconds is not None and not math.isfinite(age_seconds):
                age_seconds = None
        except (TypeError, ValueError, OverflowError):
            age_seconds = None
        raw_changes = row.get("changes") if isinstance(row.get("changes"), dict) else {}
        changes = {}
        for raw_name, raw_delta in raw_changes.items():
            name = str(raw_name).casefold()
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
                continue
            if known_channels is not None and name not in known_channels:
                continue
            try:
                delta = float(raw_delta)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(delta):
                changes[name] = max(-1.0, min(1.0, delta))
        raw_baselines = row.get("baseline_changes") if isinstance(row.get("baseline_changes"), dict) else {}
        baseline_changes = {}
        for raw_name, raw_delta in raw_baselines.items():
            name = str(raw_name).casefold()
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
                continue
            if known_channels is not None and name not in known_channels:
                continue
            try:
                delta = float(raw_delta)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(delta):
                baseline_changes[name] = max(-1.0, min(1.0, delta))
        # Affective appraisals are numeric measurements, unlike free-form
        # event payload text. Preserve them only with matching, distinct
        # measurement references so a single episode remains interpretable.
        raw_appraisal = row.get("appraisal") if isinstance(row.get("appraisal"), dict) else {}
        appraisal = {}
        for raw_name, raw_value in list(raw_appraisal.items())[:12]:
            name = re.sub(r"[^a-zA-Z0-9_.:-]", "_", str(raw_name).strip())[:40]
            try:
                value = float(raw_value)
            except (TypeError, ValueError, OverflowError):
                continue
            if name and math.isfinite(value) and -1.0 <= value <= 1.0:
                appraisal[name] = round(value, 4)
        raw_refs = row.get("appraisal_measurement_refs")
        raw_refs = raw_refs if isinstance(raw_refs, dict) else {}
        appraisal_refs = {
            re.sub(r"[^a-zA-Z0-9_.:-]", "_", str(name).strip())[:40]:
            re.sub(r"[^a-zA-Z0-9_.:-]", "_", str(ref).strip())[:96]
            for name, ref in list(raw_refs.items())[:12]
            if str(name).strip() and str(ref).strip()
        }
        appraisal_refs = {name: ref for name, ref in appraisal_refs.items() if name and ref}
        if (len(appraisal) < 2 or set(appraisal) != set(appraisal_refs)
                or len(set(appraisal_refs.values())) < 2):
            appraisal, appraisal_refs = {}, {}
        event_turn = re.sub(
            r"[^A-Za-z0-9_-]", "_", str(row.get("turn_id") or "").strip()
        )[:96] or None
        event_cycle = re.sub(
            r"[^A-Za-z0-9_-]", "_", str(row.get("cycle_id") or "").strip()
        )[:96] or None
        source_event_id = re.sub(
            r"[^A-Za-z0-9_.:-]", "_", str(row.get("source_event_id") or "").strip()
        )[:128] or None
        has_channel_delta = any(delta != 0.0 for delta in changes.values())
        event_receipt = {
            "event_type": event_type,
            "source": source,
            "turn_id": event_turn,
            "cycle_id": event_cycle,
            "source_event_id": source_event_id,
            "age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
            "changes": changes,
            # The event record identifies channel deltas applied during the
            # operation; it does not necessarily identify why it occurred.
            "effect_relation": (
                "recorded_channel_delta_applied"
                if any(delta != 0.0 for delta in changes.values()) else
                "recorded_zero_channel_delta" if changes else
                "no_channel_delta_recorded"
            ),
            "effect_channels": sorted(
                name for name, delta in changes.items() if delta != 0.0
            ),
            "baseline_changes": baseline_changes,
            "cause_context": _safe_affect_cause_context(row.get("cause_context")),
            "affect_update_link": (
                "same_event_applied_channel_delta"
                if source_event_id and has_channel_delta else
                "event_recorded_without_channel_delta" if source_event_id else
                "source_event_id_missing"
            ),
        }
        if appraisal:
            event_receipt["appraisal"] = appraisal
            event_receipt["appraisal_measurement_refs"] = appraisal_refs
            raw_interpretations = row.get("interpretations")
            if isinstance(raw_interpretations, (list, tuple)):
                interpretations = []
                for item in raw_interpretations[-4:]:
                    if not isinstance(item, dict):
                        continue
                    text = " ".join(str(item.get("text") or "").split())[:180]
                    quote = " ".join(str(item.get("evidence_quote") or "").split())[:240]
                    status = str(item.get("status") or "").casefold()
                    item_event_id = re.sub(
                        r"[^A-Za-z0-9_.:-]", "_",
                        str(item.get("source_event_id") or "").strip(),
                    )[:128]
                    item_turn_id = re.sub(
                        r"[^A-Za-z0-9_-]", "_",
                        str(item.get("source_turn_id") or "").strip(),
                    )[:96]
                    if (not text or not quote or status not in {
                        "hypothesis", "accepted", "rejected", "superseded",
                    } or not source_event_id or item_event_id != source_event_id
                            or not item_turn_id):
                        continue
                    record = {
                        "text": text,
                        "language": re.sub(
                            r"[^A-Za-z0-9_-]", "_", str(item.get("language") or "und")
                        )[:16],
                        "status": status,
                        "source_event_id": item_event_id,
                        "source_turn_id": item_turn_id,
                        "evidence_quote": quote,
                    }
                    feedback_items = item.get("feedback")
                    if isinstance(feedback_items, (list, tuple)):
                        feedback = []
                        for entry in feedback_items[-4:]:
                            if not isinstance(entry, dict):
                                continue
                            action = str(entry.get("action") or "").casefold()
                            feedback_turn_id = re.sub(
                                r"[^A-Za-z0-9_-]", "_",
                                str(entry.get("source_turn_id") or "").strip(),
                            )[:96]
                            feedback_quote = " ".join(
                                str(entry.get("evidence_quote") or "").split()
                            )[:240]
                            if action in {"endorse", "revise", "reject"} and feedback_turn_id and feedback_quote:
                                feedback.append({
                                    "action": action,
                                    "source_turn_id": feedback_turn_id,
                                    "evidence_quote": feedback_quote,
                                })
                        if feedback:
                            record["feedback"] = feedback
                    review = item.get("review")
                    if isinstance(review, dict):
                        record["review"] = {
                            key: str(review.get(key) or "")[:240]
                            for key in ("status", "evidence_support", "causal_claim_assessment")
                            if review.get(key) is not None
                        }
                    interpretations.append(record)
                if interpretations:
                    event_receipt["interpretations"] = interpretations
        if current_turn_id is not None:
            event_receipt["current_turn_link"] = (
                "no_turn_id_recorded" if not event_turn else
                "same_turn" if current_turn and event_turn == current_turn else
                "different_turn"
            )
            event_receipt["cause_attribution"] = (
                "recorded_internal_trigger_context"
                if event_receipt["cause_context"].get("origin") else
                "internal_drive_tag_only"
                if event_receipt["cause_context"].get("drive")
                else "no_cause_recorded"
            )
            # A categorical internal producer context does not establish an
            # external cause or a causal edge to the current user turn.
            event_receipt["external_cause_recorded"] = False
            event_receipt["current_turn_causal_link"] = "not_established"
        result.append(event_receipt)
    return result


def _is_audit_trace_followup(normalized_text: str) -> bool:
    """Recognize a prior-turn audit reference by its discourse and subject."""
    prior_reference = bool(re.search(
        r"\b(?:précédent(?:e)?|précédemment|dernier|dernière|"
        r"viens\s+de\s+(?:te\s+)?demander|tour\s+précédent|"
        r"previous|earlier|last\s+(?:test|turn)|just\s+asked)\b",
        normalized_text,
    ))
    audit_subject = bool(re.search(
        r"\b(?:audit|trace|compteurs?|ticks?|exécution|execution|"
        r"modules?|initialisés?|instrumentation)\b",
        normalized_text,
    ))
    return prior_reference and audit_subject


def is_cognitive_trace_query(user_input: str) -> bool:
    """Detect questions about the UI's displayed Cognitive Trace snapshot."""
    text = " ".join(str(user_input or "").casefold().split())
    mentions_trace = bool(re.search(
        r"\b(?:cognitive\s+trace|trace\s+(?:cognitive|affichée?|visible)|"
        r"trace\s+displayed|trace\s+shown)\b", text,
    ))
    asks_analysis = bool(re.search(
        r"\b(?:analy[sz](?:e|ing|is)|analys(?:e|er|ons|er uniquement)|audit|preuve|causal|"
        r"exécut(?:ion|é|ée|és|ées)|completed|last\s+outcome|"
        r"résultat|effet|attribut|tour|message)\b", text,
    ))
    return mentions_trace and asks_analysis


def sanitize_displayed_cognitive_trace(value: Any) -> Dict[str, Any] | None:
    """Keep only bounded, display-level fields from the browser trace snapshot."""
    if not isinstance(value, dict):
        return None

    def text(item: Any, limit: int) -> str:
        return str(item or "").replace("\x00", "")[:limit]

    def number(item: Any, *, integer: bool = False) -> int | float | None:
        try:
            result = float(item)
            if result != result or result in (float("inf"), float("-inf")):
                return None
            result = max(0.0, min(1e12, result))
            return int(result) if integer else result
        except (TypeError, ValueError, OverflowError):
            return None

    sanitized: Dict[str, Any] = {"captured_at": number(value.get("captured_at"))}
    goals = value.get("active_goals")
    sanitized["active_goals"] = []
    if isinstance(goals, list):
        for goal in goals[:4]:
            if not isinstance(goal, dict):
                continue
            sanitized["active_goals"].append({
                "id": text(goal.get("id"), 80),
                "topic": text(goal.get("topic"), 120),
                "origin": text(goal.get("origin"), 40),
                "activation": number(goal.get("activation")),
                "energy": number(goal.get("energy")),
            })

    def sanitize_goal_plan(item: Any) -> Dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        outcome = item.get("last_outcome")
        outcome = outcome if isinstance(outcome, dict) else {}
        return {
            "goal_topic": text(item.get("goal_topic"), 120),
            "objective": text(item.get("objective"), 160),
            "status": text(item.get("status"), 24),
            "source_id": text(item.get("source_id"), 80),
            "steps_completed": number(item.get("steps_completed"), integer=True),
            "steps_total": number(item.get("steps_total"), integer=True),
            "next_operation": text(item.get("next_operation"), 80),
            "next_operation_status": text(item.get("next_operation_status"), 24),
            "next_operation_result": text(item.get("next_operation_result"), 200),
            "decision_summary": text(item.get("decision_summary"), 300),
            "last_outcome": {
                "operation": text(outcome.get("operation"), 80),
                "success": outcome.get("success") if isinstance(outcome.get("success"), bool) else None,
                "status": text(outcome.get("status"), 24),
                "result": text(outcome.get("result"), 200),
                "observed_at": number(outcome.get("observed_at")),
                "effect_measured": outcome.get("effect_measured") if isinstance(outcome.get("effect_measured"), bool) else None,
            } if outcome else None,
        }

    raw_goal_plans = value.get("active_goal_plans")
    if not isinstance(raw_goal_plans, list):
        legacy_plan = value.get("active_goal_plan")
        raw_goal_plans = [legacy_plan] if isinstance(legacy_plan, dict) else []
    sanitized["active_goal_plans"] = [
        goal_plan for item in raw_goal_plans[:4]
        if (goal_plan := sanitize_goal_plan(item)) is not None
    ]
    sanitized["active_goal_plan"] = (
        sanitized["active_goal_plans"][0]
        if sanitized["active_goal_plans"] else None
    )

    aspiration = value.get("background_aspiration")
    if isinstance(aspiration, dict):
        outcome = aspiration.get("last_outcome")
        outcome = outcome if isinstance(outcome, dict) else {}
        completed = aspiration.get("completed_operations")
        sanitized["background_aspiration"] = {
            "objective": text(aspiration.get("objective"), 160),
            "status": text(aspiration.get("status"), 24),
            "steps_completed": number(aspiration.get("steps_completed"), integer=True),
            "steps_total": number(aspiration.get("steps_total"), integer=True),
            "completed_operations": [
                text(item, 80) for item in completed[:8]
            ] if isinstance(completed, list) else [],
            "next_operation": text(aspiration.get("next_operation"), 80),
            "next_operation_status": text(aspiration.get("next_operation_status"), 24),
            "reasoning_confidence": number(aspiration.get("reasoning_confidence")),
            "decision_summary": text(aspiration.get("decision_summary"), 300),
            "decision_updated_at": number(aspiration.get("decision_updated_at")),
            "last_outcome": {
                "operation": text(outcome.get("operation"), 80),
                "success": outcome.get("success") if isinstance(outcome.get("success"), bool) else None,
                "status": text(outcome.get("status"), 24),
                "result": text(outcome.get("result"), 200),
                "observed_at": number(outcome.get("observed_at")),
            } if outcome else None,
        }
    else:
        sanitized["background_aspiration"] = None

    plan = value.get("dominant_plan")
    if not isinstance(plan, dict):
        sanitized["dominant_plan"] = None
        return sanitized
    completed = plan.get("completed_operations")
    completed = (
        [text(operation, 80) for operation in completed[:8]]
        if isinstance(completed, list) else []
    )
    outcome = plan.get("last_outcome")
    outcome = outcome if isinstance(outcome, dict) else {}
    sanitized["dominant_plan"] = {
        "objective": text(plan.get("objective"), 160),
        "status": text(plan.get("status"), 24),
        "source": text(plan.get("source"), 24),
        "selection_basis": text(plan.get("selection_basis"), 64),
        "next_operation_dispatch_path": text(plan.get("next_operation_dispatch_path"), 48),
        "steps_completed": number(plan.get("steps_completed"), integer=True),
        "steps_total": number(plan.get("steps_total"), integer=True),
        "completed_operations": completed,
        "next_operation": text(plan.get("next_operation"), 80),
        "next_operation_status": text(plan.get("next_operation_status"), 24),
        "next_operation_result": text(plan.get("next_operation_result"), 200),
        "reasoning_confidence": number(plan.get("reasoning_confidence")),
        "uncertainties": [
            text(item, 160) for item in plan.get("uncertainties", [])[:3]
        ] if isinstance(plan.get("uncertainties"), list) else [],
        "decision_summary": text(plan.get("decision_summary"), 300),
        "decision_revision": number(plan.get("decision_revision"), integer=True),
        "decision_updated_at": number(plan.get("decision_updated_at")),
        "last_outcome": {
            "operation": text(outcome.get("operation"), 80),
            "success": outcome.get("success") if isinstance(outcome.get("success"), bool) else None,
            "status": text(outcome.get("status"), 24),
            "result": text(outcome.get("result"), 200),
            "observed_at": number(outcome.get("observed_at")),
            "effect_measured": outcome.get("effect_measured") if isinstance(outcome.get("effect_measured"), bool) else None,
        } if outcome else None,
    }
    return sanitized


def trace_grounded_architecture_answer(
    user_input: str,
    trace: Dict[str, Any],
    displayed_cognitive_trace: Dict[str, Any] | None = None,
    prior_exchange_evidence: Dict[str, Any] | None = None,
    *, runtime_execution_evidence_intent: bool = False,
) -> str:
    """Summarize only architecture evidence recorded for the current turn.

    Runtime traces prove stage execution, not semantic correctness or a
    component's purpose. Architecture answers therefore use observed stage
    names and statuses, and explicitly state that limit.
    """
    stages = trace.get("stages", {}) if isinstance(trace, dict) else {}
    context_sources = trace.get("context_sources", {}) if isinstance(trace, dict) else {}
    normalized = " ".join(str(user_input or "").casefold().split())
    manifest = context_sources.get("module_tick_manifest", {}) if isinstance(context_sources, dict) else {}
    if runtime_execution_evidence_intent or is_runtime_execution_evidence_query(user_input):
        selected_stages = (
            "turn_input", "input_safety", "self_description_context",
            "memory_retrieval", "cognitive_prompt_context", "prompt_assembly",
            "primary_generation", "provider_completion", "response_finalization",
            "response_learning_and_memory", "organism_post_interaction",
        )
        observed_stages = []
        if isinstance(stages, dict):
            for name in selected_stages:
                value = stages.get(name)
                status = value.get("status") if isinstance(value, dict) else None
                if status:
                    observed_stages.append(f"{name}={status}")
        french = bool(re.search(
            r"\b(?:quels?|quelle|que|prouve|prouver|montre|montrer|enregistr|exécution|ce tour|le manifeste)\b",
            normalized,
        ))
        manifest_text = ""
        if isinstance(manifest, dict) and manifest.get("status") == "injected":
            if french:
                manifest_text = (
                    f" Manifeste du processus : {int(manifest.get('observed_count', 0) or 0)} module(s) sur "
                    f"{int(manifest.get('module_count', 0) or 0)} avec au moins un tick observé, "
                    f"{int(manifest.get('tick_count', 0) or 0)} ticks et "
                    f"{int(manifest.get('error_count', 0) or 0)} erreur(s) instrumentée(s)."
                )
            else:
                manifest_text = (
                    f" Module manifest: {int(manifest.get('observed_count', 0) or 0)} of "
                    f"{int(manifest.get('module_count', 0) or 0)} registered modules had observed ticks, "
                    f"{int(manifest.get('tick_count', 0) or 0)} ticks, "
                    f"{int(manifest.get('error_count', 0) or 0)} instrumented errors."
                )
        else:
            manifest_text = " No usable module-tick manifest was recorded for this turn."
        stage_text = ", ".join(observed_stages) if observed_stages else "no selected stage receipt"
        if french:
            return (
                f"Reçu du tour courant : étapes explicitement enregistrées — {stage_text}.{manifest_text} "
                "Cela prouve seulement que l’instrumentation a observé ces passages. Cela ne prouve ni la justesse "
                "sémantique de la réponse, ni la qualité cognitive des modules, ni un effet aval correct. "
                "Un module initialisé sans tick observé n’est pas la preuve qu’aucun de son code n’a tourné."
            )
        return (
            f"Current-turn receipt: explicitly recorded stages — {stage_text}.{manifest_text} "
            "This proves only that instrumentation observed those paths. It does not prove semantic answer accuracy, "
            "cognitive quality, or a correct downstream effect. A module initialized without an observed tick is not "
            "proof that none of its code ran."
        )
    if is_cognitive_trace_query(user_input):
        snapshot = displayed_cognitive_trace if isinstance(displayed_cognitive_trace, dict) else None
        plan = snapshot.get("dominant_plan") if snapshot else None
        active_goal_plans = snapshot.get("active_goal_plans") if snapshot else None
        if not isinstance(active_goal_plans, list):
            legacy_goal_plan = snapshot.get("active_goal_plan") if snapshot else None
            active_goal_plans = [legacy_goal_plan] if isinstance(legacy_goal_plan, dict) else []
        active_goal_plan = active_goal_plans[0] if active_goal_plans else None
        goals = snapshot.get("active_goals") if snapshot else None
        french = bool(re.search(r"\b(?:quels?|quelle|affichée?|preuve|tour|échec|étapes?)\b", normalized))
        if not snapshot:
            return (
                "Je n’ai pas reçu le snapshot Cognitive Trace affiché par l’interface. "
                "Je ne peux donc pas en déduire les étapes terminées, le dernier résultat ni leur lien avec ce tour."
                if french else
                "I did not receive the Cognitive Trace snapshot shown by the interface, so I cannot report its completed steps, last outcome, or link to this turn."
            )
        if not isinstance(plan, dict) and isinstance(active_goal_plan, dict):
            active_summaries = []
            for goal_plan in active_goal_plans[:4]:
                if not isinstance(goal_plan, dict):
                    continue
                objective = str(goal_plan.get("objective") or "objectif absent")[:100]
                progress = f"{_safe_int(goal_plan.get('steps_completed'))}/{_safe_int(goal_plan.get('steps_total'))}"
                next_operation = str(goal_plan.get("next_operation") or "aucune")[:60]
                next_status = str(goal_plan.get("next_operation_status") or "inconnu")[:20]
                active_summaries.append(f"{objective} {progress}, prochaine étape {next_operation} ({next_status})")
            active_summary = "; ".join(active_summaries)
            if french:
                return (
                    f"Faits du snapshot UI transmis : aucun plan d’aspiration enregistré; plans liés aux objectifs actifs : {active_summary}. "
                    "Le panneau ne fournit ni identifiant de tour lié à cette étape, ni journal par module; il ne prouve donc pas son exécution pendant le tour affiché."
                )
            return (
                f"Displayed snapshot facts: no persistent aspiration plan; active-goal plans: {active_summary}. The panel has no turn-linked step ID or per-module journal, "
                "so it does not prove execution during the displayed turn."
            )
        if not isinstance(plan, dict):
            return (
                "Faits affichés : aucun plan dominant n’est présent dans ce snapshot. "
                "La trace UI ne fournit donc ni étape terminée ni dernier résultat de plan à attribuer. "
                "Elle ne contient pas de journal d’exécution par module permettant d’établir un lien causal avec ce tour."
                if french else
                "Displayed facts: this snapshot has no dominant plan. It therefore provides no completed plan step or last plan outcome to attribute. The UI trace contains no per-module execution journal establishing causality with this turn."
            )

        objective = str(plan.get("objective") or "(objectif absent)")[:160]
        completed = plan.get("completed_operations")
        completed = [str(item)[:80] for item in completed[:8]] if isinstance(completed, list) else []
        total = _safe_int(plan.get("steps_total"))
        steps_done = _safe_int(plan.get("steps_completed"))
        next_operation = str(plan.get("next_operation") or "aucune")[:80]
        next_operation_status = str(plan.get("next_operation_status") or "inconnu")[:24]
        outcome = plan.get("last_outcome") if isinstance(plan.get("last_outcome"), dict) else {}
        outcome_operation = str(outcome.get("operation") or "opération non précisée")[:80]
        outcome_result = str(outcome.get("result") or "détail absent")[:200]
        outcome_status = str(outcome.get("status") or (
            "échec" if outcome.get("success") is False
            else "succès" if outcome.get("success") is True
            else "statut absent"
        ))[:24]
        persistent_plan_note = (
            (
                " Le plan affiché est une aspiration persistante de fond, pas la preuve d’un travail effectué pendant ce tour."
                if french else
                " The displayed plan is a persistent background aspiration, not evidence of work on this chat turn."
            ) if plan.get("source") == "aspiration" else ""
        )
        if active_goal_plans:
            plan_summaries = []
            for goal_plan in active_goal_plans[:4]:
                if not isinstance(goal_plan, dict):
                    continue
                objective = str(goal_plan.get("objective") or "objective absent")[:100]
                progress = f"{_safe_int(goal_plan.get('steps_completed'))}/{_safe_int(goal_plan.get('steps_total'))}"
                next_action = str(goal_plan.get("next_operation") or "none")[:60]
                plan_summaries.append(f"{objective} ({progress}; {next_action})")
            joined_plans = "; ".join(plan_summaries)
            active_plan_note = (
                f" Plans liés aux objectifs actifs : {joined_plans}."
                if french else f" Active-goal plans: {joined_plans}."
            )
        else:
            active_plan_note = (
                " Aucun plan n’est actuellement lié à un objectif actif."
                if french else " No plan is currently linked to an active goal."
            )
        effect_note = (
            " effet mesuré" if outcome.get("effect_measured") is True
            else " effet non mesuré" if outcome.get("effect_measured") is False
            else ""
        )
        captured_at = snapshot.get("captured_at")
        capture_note = ""
        try:
            age = max(0.0, time.time() - float(captured_at))
            capture_note = f" Snapshot capturé il y a {age:.0f} s." if french else f" Snapshot captured {age:.0f}s ago."
        except (TypeError, ValueError):
            pass
        if french:
            goal_count = len(goals) if isinstance(goals, list) else 0
            complete_text = ", ".join(completed) if completed else "aucune"
            outcome_time = outcome.get("observed_at")
            time_note = ""
            try:
                time_note = f" (horodaté {float(outcome_time):.0f})"
            except (TypeError, ValueError):
                pass
            return (
                f"Faits du snapshot UI transmis : {goal_count} objectif(s) actif(s); plan « {objective} », "
                f"progression {steps_done}/{total}, étapes terminées : {complete_text}, "
                f"prochaine opération : {next_operation} (état : {next_operation_status}). "
                f"Dernier résultat enregistré : {outcome_operation} — {outcome_status}{effect_note} — {outcome_result}{time_note}.{capture_note} "
                "Cela décrit l’état affiché du plan; « aucune » signifie qu’aucune étape n’est marquée terminée. "
                f"{active_plan_note}{persistent_plan_note} Aucun composant ne peut être confirmé comme exécuté pendant le tour à partir de ce panneau seul. "
                "Le snapshot ne fournit pas d’identifiant reliant ce résultat au message analysé, ni de journal par module : "
                "je ne peux donc pas établir que l’échec a été causé par ce tour ou vérifier indépendamment l’effet de l’opération."
            )
        complete_text = ", ".join(completed) if completed else "none"
        effect_note = (
            " effect measured" if outcome.get("effect_measured") is True
            else " effect not measured" if outcome.get("effect_measured") is False
            else ""
        )
        return (
            f"Facts in the transmitted UI snapshot: plan '{objective}', progress {steps_done}/{total}, "
            f"completed steps: {complete_text}, next operation: {next_operation} "
            f"(status: {next_operation_status}). "
            f"Last recorded outcome: {outcome_operation} — {outcome_status}{effect_note} — {outcome_result}.{capture_note} "
            f"This is displayed planner state; 'none' means no step is marked completed.{active_plan_note}{persistent_plan_note} The snapshot has no identifier "
            "linking that outcome to the message being analyzed and no per-module execution journal, so no component execution "
            "can be confirmed for this turn from this panel alone, and I cannot attribute the failure to this turn or independently verify the operation's effect."
        )

    french = bool(re.search(
        r"\b(?:le|la|les|des|du|est|sont|explique|précisément|permettent|conclure|observé|exécuté)\b",
        normalized,
    ))
    module_tick_question = bool(
        (
            re.search(r"\bmodules?\b", normalized)
            and re.search(r"\b(?:tick|exécut|observ|initialis|indisponible|compteur)", normalized)
        )
        or _is_audit_trace_followup(normalized)
    )
    prior_result_question = bool(re.search(
        r"\b(?:rappelle(?:-moi)?|précédent(?:e)?|précédemment|avant|juste avant|"
        r"dernier test|test précédent|résultat vérifié|previous(?:ly)?|earlier|"
        r"just before|last test|prior result|tour précédent|viens de demander)\b",
        normalized,
    ))
    if module_tick_question and prior_result_question:
        prior = prior_exchange_evidence if isinstance(prior_exchange_evidence, dict) else {}
        prior_text = str(prior.get("text") or "").strip()
        if prior_text:
            linked = bool(prior.get("trace_linked"))
            french = french or any(
                marker in normalized
                for marker in ("rappelle", "résultat", "précédent", "juste avant", "exécution")
            )
            if french:
                linkage = (
                    f"Cette réponse est liée au tour {str(prior.get('turn_id') or '')[:100]} terminé. "
                    if linked else
                    "Je retrouve cette réponse dans l’historique, mais je ne peux pas la relier à une trace de tour conservée. "
                )
                current = (
                    f"La trace de CE tour indique {int(manifest.get('observed_count', 0) or 0)} module(s) avec tick observé, "
                    f"{int(manifest.get('tick_count', 0) or 0)} ticks et {int(manifest.get('error_count', 0) or 0)} erreur(s) instrumentée(s). "
                    "Cela ne mesure ni la qualité sémantique des sorties ni l’effet aval."
                    if isinstance(manifest, dict) and manifest.get("status") == "injected" else
                    "Aucun manifeste de ticks exploitable n’est présent dans la trace de ce tour."
                )
                return (
                    f"Réponse du tour précédent : « {prior_text} » {linkage}"
                    f"{current} « Initialisé sans tick observé » ne prouve pas l’absence d’exécution; "
                    "et un tick ne prouve pas à lui seul un résultat cognitif correct."
                )
            linkage = (
                f"This answer is linked to completed turn {str(prior.get('turn_id') or '')[:100]}. "
                if linked else
                "I found this answer in history but cannot link it to a retained turn trace. "
            )
            current = (
                f"This turn's trace records {int(manifest.get('observed_count', 0) or 0)} modules with observed ticks, "
                f"{int(manifest.get('tick_count', 0) or 0)} ticks, and {int(manifest.get('error_count', 0) or 0)} instrumented errors. "
                "That does not measure semantic output quality or downstream effect."
                if isinstance(manifest, dict) and manifest.get("status") == "injected" else
                "This turn has no usable tick manifest."
            )
            return (
                f"Previous-turn answer: ‘{prior_text}’ {linkage}{current} "
                "An initialized module with no observed tick is not proof that no code ran; a tick alone does not prove a correct cognitive result."
            )
        return (
            "Je n’ai pas de réponse précédente disponible à relier à cette question. "
            "La trace actuelle ne peut pas reconstituer le résultat du test précédent; elle décrit uniquement les ticks observés pour ce tour."
            if french else
            "I have no previous answer available to link to this question. The current trace cannot reconstruct the prior test result; it reports only ticks observed for this turn."
        )
    if module_tick_question and (
        not isinstance(manifest, dict)
        or manifest.get("status") != "injected"
        or int(manifest.get("module_count", 0) or 0) <= 0
    ):
        return (
            "Je ne peux pas confirmer ces compteurs à partir de la trace de ce tour : "
            "aucun manifeste de ticks non vide n’y est disponible. Les chiffres cités dans la question "
            "ne deviennent pas des observations du processus. Il faut une trace runtime instrumentée "
            "pour distinguer modules tickés, initialisés sans tick observé et indisponibles."
        )
    if module_tick_question and isinstance(manifest, dict) and manifest.get("status") == "injected":
        module_count = int(manifest.get("module_count", 0) or 0)
        observed_count = int(manifest.get("observed_count", 0) or 0)
        tick_count = int(manifest.get("tick_count", 0) or 0)
        error_count = int(manifest.get("error_count", 0) or 0)
        initialized_unobserved = int(manifest.get("initialized_unobserved_count", 0) or 0)
        unavailable = int(manifest.get("unavailable_count", 0) or 0)
        french = bool(re.search(r"\b(?:le|la|les|des|du|est|sont|explique|précisément|permettent|conclure|observé|exécuté|modules?)\b", normalized))
        if french:
            return (
                f"Le manifeste de ce processus recense {module_count} modules : {observed_count} avec au moins un tick observé, "
                f"{tick_count} ticks et {error_count} erreurs instrumentées; {initialized_unobserved} sont initialisés sans tick observé "
                f"et {unavailable} sont indisponibles. Cela décrit uniquement ce que l’instrumentation a enregistré. "
                "`initialisé sans tick observé` ne prouve ni qu’aucun code du module n’a été exécuté, ni qu’il n’a produit aucun effet; "
                "`indisponible` décrit l’état du registre, pas nécessairement l’ensemble des fichiers Python. Ces compteurs ne valident pas la qualité cognitive des sorties."
            )
        return (
            f"This process manifest lists {module_count} modules: {observed_count} with at least one observed tick, "
            f"{tick_count} ticks and {error_count} instrumented errors; {initialized_unobserved} are initialized with no observed tick "
            f"and {unavailable} are unavailable. This reports only what instrumentation recorded. "
            "`initialized with no observed tick` does not prove that no code in the module ran or had side effects; "
            "`unavailable` describes the registry state, not necessarily every Python file. These counters do not validate the cognitive quality of outputs."
        )
    observed: list[str] = []

    for name in ("self_description_context", "prompt_assembly"):
        stage = stages.get(name) if isinstance(stages, dict) else None
        status = stage.get("status") if isinstance(stage, dict) else None
        if status:
            observed.append(f"`{name}={status}`")

    if isinstance(context_sources, dict):
        manifest = context_sources.get("module_tick_manifest")
        if isinstance(manifest, dict) and manifest.get("status"):
            observed.append(f"`module_tick_manifest={manifest['status']}`")

    generation = None
    if isinstance(stages, dict):
        for name in ("primary_generation", "fast_first_pass", "deterministic_reasoning"):
            stage = stages.get(name)
            if isinstance(stage, dict) and stage.get("status") in {
                "completed", "selected_direct", "delegated", "selected",
            }:
                generation = f"`{name}={stage['status']}`"
                break
    if generation:
        observed.append(generation)

    evidence = ", ".join(observed) if observed else "aucune étape d’architecture exploitable n’est enregistrée pour ce tour"
    french = bool(re.search(r"\b(?:comment|quels?|quelle|décris|décrire|harnais|fonctionnement|étapes?)\b", normalized))
    if french:
        return (
            f"Pour ce tour, la trace enregistre : {evidence}. Cela prouve le passage par ces étapes, "
            "pas le rôle sémantique de modules ni la justesse du raisonnement. Le manifeste de ticks "
            "indique quels appels ont été observés; il ne vérifie pas leurs résultats."
        )
    return (
        f"For this turn, the trace records: {evidence}. This proves those stages were traversed, "
        "not the semantic role of modules or the correctness of the reasoning. The tick manifest "
        "shows which calls were observed; it does not validate their results."
    )


def _safe_int(value: Any) -> int:
    try:
        return max(0, min(10000, int(value or 0)))
    except (TypeError, ValueError, OverflowError):
        return 0


@dataclass
class ComponentDesc:
    name: str
    module_path: str
    role: str
    key_parameters: Dict[str, Any]
    last_hash: str = ""
    notes: str = ""


class SelfDescription:
    def __init__(self, path: str = "data/persona/self_description.json") -> None:
        self._path = Path(path)
        self._lock = Lock()
        self.components: Dict[str, ComponentDesc] = {}
        self.last_updated: float = 0.0
        self._drift_events: list = []
        self._load()
        logger.info("[SelfDescription] initialised")

    def register_or_update(self, name: str, module_path: str, role: str,
                            key_parameters: Dict[str, Any], notes: str = "") -> bool:
        """Returns True if this registration is a genuine drift (params
        changed since the last registration of this component), False
        for a first-time registration or an unchanged re-registration."""
        param_str = json.dumps(key_parameters, sort_keys=True, default=str)
        h = hashlib.sha256(param_str.encode()).hexdigest()[:12]
        drifted = False
        with self._lock:
            prior = self.components.get(name)
            if prior is not None and prior.last_hash != h:
                drifted = True
                self._drift_events.append({
                    "t": time.time(), "component": name,
                    "old_hash": prior.last_hash, "new_hash": h,
                })
                self._drift_events = self._drift_events[-500:]
            self.components[name] = ComponentDesc(
                name=name, module_path=module_path, role=role,
                key_parameters=key_parameters, last_hash=h, notes=notes,
            )
            self.last_updated = time.time()
        self._save()
        return drifted

    def as_natural_language(self) -> str:
        lines = [
            "Verified architecture registry (partial; only registered components are listed).",
            "Treat these entries as evidence about named components and parameters, not as a complete inventory.",
            "Treat each role as the full verified scope; do not broaden conditional modules or infer unlisted inputs, probabilities, equations, or causal mechanisms.",
            "A turn trace proves recorded execution and supplied context, not why a sentence was generated. "
            "For a specific response's cause, use only linked prompt/output evidence; if absent, say the cause is unverified.",
        ]
        with self._lock:
            for c in self.components.values():
                lines.append(
                    f"- {c.name} ({c.module_path}): {c.role}. "
                    f"Observed configuration: {c.key_parameters}."
                )
        if len(lines) == 3:
            lines.append("- No architecture components are currently registered; do not infer details.")
        return "\n".join(lines)

    def prompt_context(
        self, module_tick_snapshot: Dict[str, Dict[str, Any]] | None = None,
    ) -> str:
        """Return a bounded, factual architecture block suitable for chat prompts."""
        with self._lock:
            components = list(self.components.values())
        if not components:
            lines = [
                "VERIFIED ARCHITECTURE: no components are registered in the self-description "
                "module. Do not infer particular mechanisms from an empty registry.",
                "A turn trace proves recorded execution and supplied context, not why a sentence was generated. "
                "For a specific response's cause, use only linked prompt/output evidence; if absent, say the cause is unverified.",
            ]
        else:
            lines = [
                "VERIFIED ARCHITECTURE (partial registry; this is not a complete process-flow audit):",
                "Use only the named roles/configuration below as verified self-description. "
                "Treat each role as the full verified scope: state its trigger, inputs, and effect only as listed. "
                "Do not broaden a conditional component into an always-active subsystem, infer unlisted inputs "
                "such as confidence/emotion/anticipation, or describe a bounded score multiplier as a probability. "
                "Do not invent equations, physical sensations, or unlisted mechanisms.",
                "A turn trace proves recorded execution and supplied context, not why a sentence was generated. "
                "For a specific response's cause, use only linked prompt/output evidence; if absent, say the cause is unverified.",
            ]
            for component in components[:12]:
                lines.append(
                    f"- {component.name} [{component.module_path}]: {component.role}; "
                    f"configuration={component.key_parameters}."
                )
            if len(components) > 12:
                lines.append(f"- {len(components) - 12} additional registered components omitted from this prompt block.")
        if module_tick_snapshot is not None:
            lines.extend([
                "RUNTIME MODULE TICK SNAPSHOT (this process since its latest start; not a full semantic audit):",
                "A tick proves the instrumented method returned without an observed exception. "
                "state=output_present_unvalidated means output shape was present, not that reasoning is correct; "
                "quality=empty or no_return_unverified means no usable value was returned. "
                "initialized_unobserved means no instrumented call was observed in this process window.",
            ])
            for name, entry in sorted(module_tick_snapshot.items()):
                if not isinstance(name, str) or not isinstance(entry, dict):
                    continue
                ticks = entry.get("tick_count", 0)
                errors = entry.get("error_count", 0)
                try:
                    ticks = max(0, int(ticks))
                except (TypeError, ValueError):
                    ticks = 0
                try:
                    errors = max(0, int(errors))
                except (TypeError, ValueError):
                    errors = 0
                state = str(entry.get("state", "unknown"))[:32]
                last_output = entry.get("last_output")
                quality = str(
                    last_output.get("quality", "not_observed")
                    if isinstance(last_output, dict) else "not_observed"
                )[:32]
                methods = entry.get("observed_methods", [])
                methods = ",".join(str(method)[:48] for method in methods[:4]) if isinstance(methods, list) else ""
                lines.append(
                    f"- {name}: state={state}; ticks={ticks}; errors={errors}; "
                    f"last_output_quality={quality}; observed_methods={methods or 'none'}."
                )
        return "\n".join(lines)

    def detect_drift(self, name: str, current_params: Dict[str, Any]) -> bool:
        param_str = json.dumps(current_params, sort_keys=True, default=str)
        h = hashlib.sha256(param_str.encode()).hexdigest()[:12]
        with self._lock:
            if name not in self.components:
                return True
            return h != self.components[name].last_hash

    def refreshed_prompt_context(
        self, module_tick_snapshot: Dict[str, Dict[str, Any]] | None = None,
    ) -> tuple[str, dict[str, int | str]]:
        """Refresh source-derived component roles before returning architecture context.

        The persisted registry may have been written by an older code version. A
        live architecture answer must use current source descriptions rather than
        waiting for a periodic internal-loop tick to refresh them.
        """
        drift_count = self.scan_known_components()
        with self._lock:
            component_count = len(self.components)
        return self.prompt_context(module_tick_snapshot), {
            "refresh_result": "refreshed",
            "registered_component_count": component_count,
            "parameter_drift_count": drift_count,
        }

    def recent_drift_events(self, limit: int = 20) -> list:
        with self._lock:
            return list(self._drift_events[-limit:])

    def scan_known_components(self) -> int:
        """
        Registers the real, current parameter values of every module
        built this session that exposes tunable module-level constants —
        not a generic/placeholder inventory. Returns the count of
        components that showed genuine drift since last scan (0 on a
        freshly-started process, since there's nothing to compare
        against yet — that's expected, not a bug).
        """
        drift_count = 0
        try:
            from cognition import internal_cognitive_state as ics
            if self.register_or_update(
                "InternalCognitiveState", "cognition/internal_cognitive_state.py",
                "On recursive-deliberation calls, records normalized epistemic pressure, its change, and prior-pressure prediction error. WorkspaceCompetition may add a bounded score bias only to active goals whose name/topic matches the self-regulatory goal set. It does not read confidence, emotion, or anticipation, and it does not bias every goal.",
                {"SELF_STATE_GOAL_WEIGHT": ics.SELF_STATE_GOAL_WEIGHT,
                 "MAX_INTERNAL_BIAS": ics.MAX_INTERNAL_BIAS,
                 "DELTA_SCALE": ics.DELTA_SCALE,
                 "ENABLED": ics.INTERNAL_STATE_PROJECTION_ENABLED},
            ):
                drift_count += 1
        except Exception as e:
            logger.debug(f"[SelfDescription] scan InternalCognitiveState failed: {e}")

        try:
            from cognition import epistemic_efficacy_model as eem
            if self.register_or_update(
                "EpistemicEfficacyModel", "cognition/epistemic_efficacy_model.py",
                "Tracks at most one pending prediction of epistemic-pressure drop, created only when resolve_uncertainty wins and its learned multiplier reaches the final focus. On a later cycle it compares predicted and observed pressure change and updates an effectiveness self-belief. The bounded confidence-derived multiplier scales that goal's score bias; it is not a calibrated success probability and does not score other goals.",
                {"PREDICTION_SCALE": eem.PREDICTION_SCALE,
                 "GOOD_PREDICTION_THRESHOLD": eem.GOOD_PREDICTION_THRESHOLD,
                 "MIN_MULTIPLIER": eem.MIN_MULTIPLIER, "MAX_MULTIPLIER": eem.MAX_MULTIPLIER},
            ):
                drift_count += 1
        except Exception as e:
            logger.debug(f"[SelfDescription] scan EpistemicEfficacyModel failed: {e}")

        try:
            from cognition import unified_revision_gateway as urg
            if self.register_or_update(
                "UnifiedRevisionGateway", "cognition/unified_revision_gateway.py",
                "Called only before applying eligible Liberty proposals to an existing personality trait or known goal priority (proposal confidence must exceed 0.6). It refuses protected/non-finite targets or clamps numeric values and step size, then logs the decision. It does not review chat answers or every cognitive update.",
                {"MAX_STEP": urg.MAX_STEP, "BOUNDS": urg.BOUNDS,
                 "PROTECTED_SUBSTRINGS": list(urg.PROTECTED_SUBSTRINGS)},
            ):
                drift_count += 1
        except Exception as e:
            logger.debug(f"[SelfDescription] scan UnifiedRevisionGateway failed: {e}")

        try:
            from cognition import symbol_system as ss
            if self.register_or_update(
                "SymbolSystem", "cognition/symbol_system.py",
                "Open symbol repertoire absorbing structured self-referential events",
                {"MIN_SIGNIFICANCE_TO_ABSORB": ss.MIN_SIGNIFICANCE_TO_ABSORB,
                 "MIN_CONFIDENCE_FOR_CANDIDATE": ss.MIN_CONFIDENCE_FOR_CANDIDATE},
            ):
                drift_count += 1
        except Exception as e:
            logger.debug(f"[SelfDescription] scan SymbolSystem failed: {e}")

        try:
            from cognition.global_workspace import GlobalWorkspace
            from cognition.workspace_competition import WorkspaceCompetition
            if self.register_or_update(
                "GlobalWorkspace", "cognition/global_workspace.py",
                "Shared cognitive state and broadcast buffer. update_state merges allowlisted fields; context_by_source retains each publisher's context values and the cognitive prompt receives these contributions with origins. The flat context map remains a compatibility view where same-key collisions show the latest value. record_uncertainty retains each open source with its type, module, reference, turn/cycle, question, evidence, salience, and status; resolving one record leaves peers unchanged. broadcast submits source/content/priority to a bounded buffer (default capacity 32, at most 4 items per source); recent semantic duplicates may be rejected and a full buffer may evict its lowest-priority item. WorkspaceCompetition writes the selected focus and up to three ranked candidates (including the winner) as active hypotheses. Publication is not automatic fan-out: consumers must explicitly read the appropriate Workspace API, or register a listener for broadcast items. Only outputs published through these interfaces, admitted by their gates, and later read by a consumer become available there. This does not establish universal access to every module output or calibrated confidence metadata on every broadcast.",
                {
                    "CAPACITY": GlobalWorkspace.CAPACITY,
                    "SOURCE_MAX": GlobalWorkspace.SOURCE_MAX,
                    "SIMILARITY_BLOCK": GlobalWorkspace.SIMILARITY_BLOCK,
                    "RECENCY_WINDOW": GlobalWorkspace.RECENCY_WINDOW,
                    "PRIORITY_OVERRIDE": GlobalWorkspace.PRIORITY_OVERRIDE,
                    "MAX_HYPOTHESES_TO_WORKSPACE": WorkspaceCompetition.MAX_HYPOTHESES_TO_WORKSPACE,
                },
            ):
                drift_count += 1
        except Exception as e:
            logger.debug(f"[SelfDescription] scan GlobalWorkspace failed: {e}")

        return drift_count

    # ── persistence ──────────────────────────────────────────────────────

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                payload = {"last_updated": self.last_updated,
                           "components": [asdict(c) for c in self.components.values()],
                           "drift_events": self._drift_events}
            self._path.write_text(json.dumps(payload, indent=2, default=str))
        except Exception as e:
            logger.debug(f"[SelfDescription] save failed (non-fatal): {e}")

    def _load(self) -> None:
        try:
            if not self._path.exists():
                return
            data = json.loads(self._path.read_text())
            self.last_updated = data.get("last_updated", 0.0)
            for c in data.get("components", []):
                self.components[c["name"]] = ComponentDesc(**c)
            self._drift_events = data.get("drift_events", [])
        except Exception as e:
            logger.warning(f"[SelfDescription] load failed (non-fatal): {e}")


_descriptions = {}


def get_self_description() -> SelfDescription:
    global _descriptions
    if "singleton" not in _descriptions:
        _descriptions["singleton"] = SelfDescription()
    return _descriptions["singleton"]

