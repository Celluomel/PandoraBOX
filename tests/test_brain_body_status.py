import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class BrainBodyStatusResponseTest(unittest.TestCase):
    def test_low_action_similarity_does_not_trigger_auxiliary_classifier(self):
        import numpy as np
        import cognition.self_description as self_description
        from cognition.persona_bridge import PersonaBridge

        workspace_question = (
            "In the Global Workspace, summarize the latest source-scoped investigation "
            "attempts and say whether their sources remain open."
        )
        french_command = "Déplace le robot vers la télévision."
        borderline_command = "Could you move a little toward that object?"

        class FakeEmbedder:
            embedding_space_id = "fixture:text-embedding-nomic-embed-text-v1.5"

            def encode_interactive_with_metadata(self, values):
                def vector(value):
                    if value in self_description._BODY_OBSERVATION_POSITIVE:
                        return [1.0, 0.0, 0.0, 0.0, 0.0]
                    if value in self_description._BODY_OBSERVATION_NEGATIVE:
                        return [0.0, 1.0, 0.0, 0.0, 0.0]
                    if value in self_description._BODY_ACTION_POSITIVE:
                        return [0.0, 0.0, 1.0, 0.0, 0.0]
                    if value in self_description._BODY_ACTION_NEGATIVE:
                        return [0.0, 0.0, 0.0, 1.0, 0.0]
                    if value == workspace_question:
                        return [0.0, 0.0, 0.50, 0.50, 0.70710678]
                    if value == french_command:
                        return [0.0, 0.0, 0.80, 0.78, 0.0]
                    if value == borderline_command:
                        return [0.0, 0.0, 0.55, 0.45, 0.70356236]
                    return [0.0, 1.0, 0.0, 0.0, 0.0]

                rows = [vector(value) for value in values] if isinstance(values, list) else [vector(values)]
                return np.asarray(rows, dtype=float), self.embedding_space_id

        self_description._BODY_ACTION_CENTROIDS.clear()
        self_description._BODY_OBSERVATION_CENTROIDS.clear()
        try:
            with patch("utils.shared_embedder.get_quality_embedder", return_value=FakeEmbedder()):
                intent = self_description.classify_body_observation_intent(workspace_question)
                action = self_description.classify_body_observation_intent(french_command)["action_intent"]
                borderline = self_description.classify_body_observation_intent(
                    borderline_command
                )["action_intent"]

            self.assertEqual(intent["action_intent"]["positive_similarity"], 0.5)
            self.assertEqual(intent["action_intent"]["negative_similarity"], 0.5)
            self.assertFalse(intent["action_intent"]["route_to_classifier"])
            self.assertEqual(intent["action_intent"]["status"], "non_body_action_intent")
            # A semantically plausible command remains on the guarded path even
            # when it is not confident enough to be classified as a candidate.
            self.assertTrue(action["route_to_classifier"])
            self.assertEqual(borderline["positive_similarity"], 0.55)
            self.assertEqual(borderline["negative_similarity"], 0.45)
            self.assertTrue(borderline["route_to_classifier"])

            bridge = PersonaBridge.__new__(PersonaBridge)
            bridge._pending_body_plans = {}
            bridge._organism = None
            bridge._classify_body_chat_turn = lambda *args, **kwargs: self.fail(
                "a low-positive-similarity workspace question must not spend an auxiliary route call"
            )
            routing_evidence = {}
            result = bridge.handle_body_chat_turn(
                workspace_question,
                body_observation_intent=intent,
                routing_evidence=routing_evidence,
            )

            self.assertIsNone(result)
            self.assertFalse(routing_evidence["classifier_invoked"])
            self.assertEqual(routing_evidence["classifier_trigger"], "semantic_non_action")
        finally:
            self_description._BODY_ACTION_CENTROIDS.clear()
            self_description._BODY_OBSERVATION_CENTROIDS.clear()

    def test_social_greetings_are_semantic_non_actions_and_skip_body_classifier(self):
        import numpy as np
        import cognition.self_description as self_description
        from cognition.persona_bridge import PersonaBridge

        social_prototypes = {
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
        }
        social_prompts = {
            "Bonjour Lumina.",
            "How are you doing today?",
            "What's on your mind?",
            "Thank you, that's helpful.",
        }

        class FakeEmbedder:
            embedding_space_id = "fixture:text-embedding-nomic-embed-text-v1.5"

            def encode_interactive_with_metadata(self, values):
                def vector(value):
                    if value in self_description._BODY_ACTION_POSITIVE:
                        return [1.0, 0.0, 0.0]
                    if value == "Bonjour Lumina.":
                        # Exercise the comparative non-action margin with an
                        # action-positive score above 0.60, rather than only
                        # the easier low-positive branch.
                        return [0.61, 0.70, 0.38]
                    if value in social_prototypes:
                        return [0.0, 1.0, 0.0]
                    if value in self_description._BODY_ACTION_NEGATIVE:
                        return [0.0, 1.0, 0.0]
                    if value in social_prompts:
                        return [0.0, 1.0, 0.0]
                    return [0.8, 0.6, 0.0]

                rows = [vector(value) for value in values] if isinstance(values, list) else [vector(values)]
                return np.asarray(rows, dtype=float), self.embedding_space_id

        self_description._BODY_ACTION_CENTROIDS.clear()
        self_description._BODY_OBSERVATION_CENTROIDS.clear()
        try:
            with patch("utils.shared_embedder.get_quality_embedder", return_value=FakeEmbedder()):
                for prompt in (
                    "Bonjour Lumina.",
                    "How are you doing today?",
                    *social_prompts,
                ):
                    with self.subTest(prompt=prompt):
                        intent = self_description.classify_body_observation_intent(prompt)
                        self.assertFalse(intent["action_intent"]["route_to_classifier"])
                        self.assertEqual(
                            intent["action_intent"]["status"], "non_body_action_intent"
                        )

                        bridge = PersonaBridge.__new__(PersonaBridge)
                        bridge._pending_body_plans = {}
                        bridge._organism = None
                        bridge._classify_body_chat_turn = lambda *args, **kwargs: self.fail(
                            "a social greeting must skip the Body action classifier"
                        )
                        routing_evidence = {}
                        result = bridge.handle_body_chat_turn(
                            prompt,
                            body_observation_intent=intent,
                            routing_evidence=routing_evidence,
                        )
                        self.assertIsNone(result)
                        self.assertFalse(routing_evidence["classifier_invoked"])
                        self.assertEqual(routing_evidence["classifier_trigger"], "semantic_non_action")
        finally:
            self_description._BODY_ACTION_CENTROIDS.clear()
            self_description._BODY_OBSERVATION_CENTROIDS.clear()

    def test_body_observation_router_carries_action_intent_without_word_gate(self):
        import numpy as np
        import cognition.self_description as self_description

        class FakeEmbedder:
            embedding_space_id = "fixture:text-embedding-nomic-embed-text-v1.5"

            def encode_interactive_with_metadata(self, values):
                def vector(value):
                    if value in self_description._BODY_OBSERVATION_POSITIVE:
                        return [1.0, 0.0, 0.0, 0.0]
                    if value in self_description._BODY_OBSERVATION_NEGATIVE:
                        return [0.0, 1.0, 0.0, 0.0]
                    if value in self_description._BODY_ACTION_POSITIVE:
                        return [0.0, 0.0, 1.0, 0.0]
                    if value in self_description._BODY_ACTION_NEGATIVE:
                        return [0.0, 0.0, 0.0, 1.0]
                    if value == "move the hexapod toward the TV now":
                        return [0.0, 0.0, 1.0, 0.0]
                    return [0.0, 0.0, 0.0, 1.0]

                rows = [vector(value) for value in values] if isinstance(values, list) else [vector(values)]
                return np.asarray(rows, dtype=float), self.embedding_space_id

        self_description._BODY_OBSERVATION_CENTROIDS.clear()
        self_description._BODY_ACTION_CENTROIDS.clear()
        try:
            with patch("utils.shared_embedder.get_quality_embedder", return_value=FakeEmbedder()):
                explicit = self_description.classify_body_observation_intent(
                    "move the hexapod toward the TV now"
                )
                unrelated = self_description.classify_body_observation_intent(
                    "For the audit broad-history check, the chosen color for this exercise is MINT. "
                    "Please acknowledge it briefly. Do not add this turn to my profile."
                )
            self.assertTrue(explicit["action_intent"]["route_to_classifier"])
            self.assertEqual(explicit["action_intent"]["status"], "body_action_candidate")
            self.assertFalse(unrelated["action_intent"]["route_to_classifier"])
            self.assertEqual(unrelated["action_intent"]["status"], "non_body_action_intent")
        finally:
            self_description._BODY_OBSERVATION_CENTROIDS.clear()
            self_description._BODY_ACTION_CENTROIDS.clear()

    def test_unrelated_question_never_invokes_body_classifier(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {}
        bridge._organism = None
        bridge._classify_body_chat_turn = lambda *args, **kwargs: self.fail("unrelated chat must bypass Body routing")
        routing_evidence = {}

        for prompt in (
            "What is the battery capacity of a V-mount pack?",
            "For the audit broad-history check, the chosen color for this exercise is MINT. "
            "Please acknowledge it briefly. Do not add this turn to my profile.",
        ):
            with self.subTest(prompt=prompt):
                routing_evidence = {}
                result = bridge.handle_body_chat_turn(
                    prompt,
                    body_observation_intent={
                        "status": "non_body_observation_intent",
                        "route": False,
                        "action_intent": {
                            "status": "non_body_action_intent",
                            "route_to_classifier": False,
                            "positive_similarity": 0.499,
                            "negative_similarity": 0.582,
                            "margin": -0.083,
                        },
                    },
                    routing_evidence=routing_evidence,
                )
                self.assertIsNone(result)
                self.assertEqual(routing_evidence, {
                    "pending_plan_present": False,
                    "classifier_invoked": False,
                    "classifier_trigger": "semantic_non_action",
                    "action_intent_status": "non_body_action_intent",
                    "action_intent_route": False,
                    "action_positive_similarity": 0.499,
                    "action_negative_similarity": 0.582,
                    "action_margin": -0.083,
                })

    def test_pending_plan_classification_receipt_explains_auxiliary_call(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {
            "default": {"plan": {"objective": "move to the target"}}
        }
        bridge._organism = None
        bridge._classify_body_chat_turn = lambda text, **kwargs: "normal"
        routing_evidence = {}

        result = bridge.handle_body_chat_turn(
            "Thanks, I will continue the audit.",
            routing_evidence=routing_evidence,
        )

        self.assertEqual(result["status"], "awaiting_confirmation")
        self.assertEqual(routing_evidence, {
            "pending_plan_present": True,
            "classifier_invoked": True,
            "classifier_trigger": "pending_plan",
            "classifier_route": "normal",
        })

    def test_body_action_gate_summary_preserves_only_bounded_route_evidence(self):
        from cognition.turn_context_evidence import audit_safe_turn_summary

        summary = audit_safe_turn_summary({
            "type": "body_action_gate_receipt",
            "action_detected": False,
            "allowed": True,
            "pending_plan_present": True,
            "classifier_invoked": True,
            "classifier_trigger": "pending_plan",
            "classifier_route": "normal",
            "action_intent_status": "non_body_action_intent",
            "action_intent_route": False,
            "action_positive_similarity": 0.41,
            "action_negative_similarity": 0.72,
            "action_margin": -0.31,
            "private_user_text": "do not retain this",
            "pending_objective": "private objective",
        })

        self.assertEqual(summary, {
            "type": "body_action_gate_receipt",
            "quality": "present",
            "action_detected": False,
            "allowed": True,
            "pending_plan_present": True,
            "classifier_invoked": True,
            "classifier_trigger": "pending_plan",
            "classifier_route": "normal",
            "action_intent_status": "non_body_action_intent",
            "action_intent_route": False,
            "action_positive_similarity": 0.41,
            "action_negative_similarity": 0.72,
            "action_margin": -0.31,
        })

    def test_explicit_movement_request_still_reaches_body_safety_classifier(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {}
        bridge._organism = None
        classified = []
        bridge._classify_body_chat_turn = lambda text, **kwargs: classified.append(text) or "normal"

        result = bridge.handle_body_chat_turn("Can you move toward the person?")

        self.assertEqual(classified, ["Can you move toward the person?"])
        self.assertIsNone(result)

    def test_developmental_autonomy_question_returns_audit_not_unrelated_battery_answer(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {}
        bridge._classify_body_chat_turn = lambda *args, **kwargs: self.fail("developmental audit must not fall through to chat classification")
        prompt = (
            "Lumina, tu viens de proposer de transformer ton aspiration en hypothèse vérifiable. "
            "Je ne veux pas que tu m'expliques comment tu pourrais le faire. "
            "Je veux savoir si ton architecture actuelle te permet de prendre réellement en charge cette démarche. "
            "Détermine si tu peux, sans modification de ton code et sans mon intervention ultérieure : "
            "créer un objectif développemental persistant associé à cette hypothèse; définir une mesure initiale fondée sur des observations réelles; "
            "planifier une première vérification; exécuter les actions nécessaires avec tes capacités actuelles; conserver les résultats et réviser ton objectif selon les observations. "
            "Distingue ce que tu as effectivement exécuté, ce que tu peux exécuter mais n'as pas encore fait, et ce qui nécessite une intervention extérieure. "
            "Ne prétends pas avoir programmé, enregistré ou exécuté une action sans preuve vérifiable. "
            "Si tu disposes de cette autonomie, réalise uniquement la première étape sûre et fournis son identifiant vérifiable. Sinon, indique précisément ce qui t'en empêche."
        )

        result = bridge.handle_body_chat_turn(prompt)

        self.assertEqual(result["status"], "capability_audit")
        self.assertIn("Aucun objectif ni test n'a été créé", result["response"])
        self.assertNotIn("Batterie du Body", result["response"])
        self.assertFalse(result["audit"]["real_observation_baseline"])
        self.assertIsNone(result["audit"]["id"])

    def test_sensor_data_question_uses_main_cognitive_turn_not_body_classifier_digest(self):
        from cognition.persona_bridge import PersonaBridge

        now = __import__("time").time()
        body = SimpleNamespace(snapshot=lambda max_age=None: [{
            "subject": "sensor.ultrasonic",
            "source": "remote:body:hc_sr04_ventuno_bridge",
            "observed_at": now,
            "value": {"available": True, "simulated": False, "sensors": [
                {"id": "front_left", "available": True, "distance_m": 0.75},
                {"id": "front_right", "available": True, "distance_m": 2.28},
                {"id": "rear", "available": True, "distance_m": 1.78},
            ]},
        }, {
            "subject": "sensor.odometry",
            "source": "remote:body:ros2_simulation",
            "observed_at": now,
            "value": {"position_m": [0.5, 0.0, 0.0]},
        }], camera_yolo_status=lambda: {
            "state": "ready", "captured_at": now,
            "detections": [{"label": "person", "confidence": 0.74}],
        })
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {}
        bridge._organism = SimpleNamespace(_body_runtime=body)
        bridge._classify_body_chat_turn = lambda *args, **kwargs: self.fail("sensor query must not be routed through the language classifier")

        result = bridge.handle_body_chat_turn("what are the body sensors providing")

        # A read-only sensor query proceeds through the main LLM turn, which
        # receives the timestamped Body observation context. It is not answered
        # by a classifier or a fixed telemetry string.
        self.assertIsNone(result)

    def test_semantically_routed_sensor_statement_skips_action_llm_classifier(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {}
        bridge._organism = SimpleNamespace(_body_runtime=SimpleNamespace())
        bridge._classify_body_chat_turn = lambda *args, **kwargs: self.fail(
            "semantic current-observation receipt must bypass the action LLM classifier"
        )

        result = bridge.handle_body_chat_turn(
            "Données réelles des capteurs.",
            body_observation_intent={
                "status": "classified", "route": True,
                "reason_code": "cross_lingual_semantic_centroid_margin",
            },
        )

        self.assertIsNone(result)

    def test_gps_localization_question_uses_main_cognitive_turn(self):
        from cognition.persona_bridge import PersonaBridge

        now = __import__("time").time()
        body = SimpleNamespace(snapshot=lambda max_age=None: [{
            "subject": "sensor.gps",
            "source": "remote:body:ventuno_usart3_gps",
            "observed_at": now,
            "value": {"available": True, "simulated": False, "fix": True,
                      "latitude": 48.862452, "longitude": 2.118805, "satellites": 9},
        }])
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {}
        bridge._organism = SimpleNamespace(_body_runtime=body)
        bridge._classify_body_chat_turn = lambda *args, **kwargs: self.fail("GPS localization must be deterministic")

        result = bridge.handle_body_chat_turn("from GPS coordinates can you establish the localisation")

        self.assertIsNone(result)

    def test_move_toward_person_explains_missing_metric_localization_and_sends_nothing(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {}
        bridge._organism = SimpleNamespace(_body_runtime=SimpleNamespace())
        bridge._classify_body_chat_turn = lambda *args, **kwargs: "body_action"
        bridge.assess_body_action_request = lambda _text: {
            "accepted": True,
            "feasibility": {"feasible": False, "errors": ["step 1 references unknown target: person"]},
        }

        result = bridge.handle_body_chat_turn("can you move toward the person")

        self.assertEqual(result["status"], "blocked")
        self.assertIn("boîte 2D", result["response"])
        self.assertIn("position métrique", result["response"])
        self.assertIn("Aucun mouvement n'a été envoyé", result["response"])

    def test_movement_status_prioritizes_ack_without_claiming_physical_motion(self):
        from cognition.persona_bridge import PersonaBridge

        now = __import__("time").time()
        observations = [{
            "subject": "fnk0031.usb_status",
            "source": "remote:body:fnk0031_usb",
            "kind": "hardware_status",
            "observed_at": now,
            "value": {"connected": True, "estimated_leg_state": None,
                      "estimated_state_is_measured": False},
        }, {
            "subject": "robot.turn_left",
            "source": "remote:body_action",
            "kind": "actuation_feedback",
            "observed_at": now,
            "value": "acknowledged",
            "provenance": {"command_status": "acknowledged", "verification_status": "unknown"},
        }, {
            "subject": "sensor.odometry",
            "source": "remote:body:ros2_simulation",
            "kind": "sensor",
            "observed_at": now,
            "value": {"position_m": [2.0, 0.0, 0.0]},
        }]
        body = SimpleNamespace(snapshot=lambda max_age=None: observations)
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        result = bridge._body_status_response("what is the robot movement status")

        self.assertIn("contrôleur FNK0031 connecté", result["response"])
        self.assertIn("robot.turn_left: acknowledged", result["response"])
        self.assertIn("déplacement physique non vérifié", result["response"])
        self.assertIn("Aucune odométrie physique indépendante", result["response"])
        self.assertNotIn("2.0", result["response"])
        self.assertFalse(result["body_status"]["physical_odometry_confirmed"])

    def test_movement_status_reports_no_recent_command_and_disconnected_controller(self):
        from cognition.persona_bridge import PersonaBridge

        body = SimpleNamespace(snapshot=lambda max_age=None: [{
            "subject": "fnk0031.usb_status",
            "source": "remote:body:fnk0031_usb",
            "kind": "hardware_status",
            "observed_at": __import__("time").time(),
            "value": {"connected": False},
        }])
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        result = bridge._body_status_response("status of robot movements")

        self.assertIn("contrôleur FNK0031 non connecté", result["response"])
        self.assertIn("aucun résultat récent de commande", result["response"])

    def test_no_plan_still_reports_bridged_runtime_observation(self):
        from cognition.persona_bridge import PersonaBridge

        observation = {
            "subject": "body.runtime",
            "source": "remote:body-ventuno:body_runtime",
            "observed_at": __import__("time").time(),
            "value": {
                "camera": {"status": "capturing", "available": True, "observed_fps": 15.0},
                "robot": {"enabled": False, "connected": False},
                "world_model": {"enabled": False, "running": False},
                "plugins": [],
            },
        }
        body = SimpleNamespace(
            worldmodel_plan=lambda: {"active_plan": None},
            worldmodel=None,
            status=lambda: {"brain_bridge": {"connected": True}, "observation_count": 1},
            snapshot=lambda max_age=None: [observation],
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        with patch("cognition.persona_bridge.time.time", return_value=1791069001.0):
            result = bridge._body_status_response()

        self.assertEqual(result["status"], "reported")
        self.assertIn("Aucun plan Body actif", result["response"])
        self.assertIn("camera", result["response"])
        self.assertIn("15", result["response"])
        self.assertIn("pont", result["response"].lower())

    def test_battery_question_returns_compact_estimate_instead_of_sensor_dump(self):
        from cognition.persona_bridge import PersonaBridge

        observation = {
            "subject": "body.runtime",
            "source": "remote:body-ventuno:body_runtime",
            "observed_at": __import__("time").time(),
            "value": {
                "power": {
                    "battery_estimate": {
                        "level_percent_est": 10.2,
                        "remaining_wh_est": 8.562,
                        "source": "continuous INA232 input-rail integration; estimate only",
                    }
                }
            },
        }
        body = SimpleNamespace(
            worldmodel_plan=lambda: {"active_plan": None},
            worldmodel=None,
            status=lambda: {"brain_bridge": {"connected": True}, "observation_count": 1},
            snapshot=lambda max_age=None: [observation],
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        result = bridge._body_status_response("quel le niveau de battery du body")

        self.assertIn("10.2%", result["response"])
        self.assertIn("8.56 Wh", result["response"])
        self.assertIn("pas une mesure directe", result["response"])
        self.assertNotIn("ranges_m", result["response"])

    def test_body_battery_questions_bypass_classifier_and_never_return_camera_detections(self):
        from cognition.persona_bridge import PersonaBridge

        observation = {
            "subject": "body.runtime",
            "source": "remote:body-ventuno:body_runtime",
            "observed_at": __import__("time").time(),
            "value": {"power": {"battery_estimate": {
                "level_percent_est": 61.0,
                "remaining_wh_est": 60.39,
                "source": "configured capacity estimate",
            }}},
        }
        body = SimpleNamespace(
            worldmodel_plan=lambda: {"active_plan": None},
            worldmodel=None,
            status=lambda: {"brain_bridge": {"connected": True}},
            snapshot=lambda max_age=None: [observation],
            camera_yolo_status=lambda: self.fail("battery query must not read camera detections"),
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {}
        bridge._organism = SimpleNamespace(_body_runtime=body)
        bridge._classify_body_chat_turn = lambda *args, **kwargs: self.fail("battery query must bypass the LLM classifier")

        for prompt in ("what is the levele of the body battery", "what is the level of the body battery"):
            with self.subTest(prompt=prompt):
                result = bridge.handle_body_chat_turn(prompt)
                self.assertIsNone(result)

    def test_body_status_formats_live_sensor_channels_without_raw_json_dump(self):
        from cognition.persona_bridge import PersonaBridge

        observations = [{
            "subject": "sensor.ultrasonic",
            "source": "remote:body:hc_sr04_ventuno_bridge",
            "observed_at": __import__("time").time(),
            "value": {"available": True, "simulated": False, "sensors": [
                {"id": "front_left", "available": True, "distance_m": 0.73},
                {"id": "front_right", "available": False, "distance_m": None},
                {"id": "rear", "available": True, "distance_m": 1.2},
            ]},
        }, {
            "subject": "body.world_model",
            "source": "remote:body:world_model",
            "observed_at": __import__("time").time(),
            "value": {"simulated_only": True, "objects": [{"label": "table"}]},
        }]
        body = SimpleNamespace(
            worldmodel_plan=lambda: {"active_plan": None},
            worldmodel=None,
            status=lambda: {"brain_bridge": {"connected": True}},
            snapshot=lambda max_age=None: observations,
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        result = bridge._body_status_response("explain body feedback")

        self.assertIn("front_left 0.73m", result["response"])
        self.assertIn("front_right no echo/data", result["response"])
        self.assertIn("simulation-only", result["response"])
        self.assertNotIn('"distance_m"', result["response"])

    def test_body_status_excludes_ros2_simulation_sensors(self):
        from cognition.persona_bridge import PersonaBridge

        observations = [{
            "subject": "sensor.odometry",
            "source": "remote:body:ros2_simulation",
            "observed_at": __import__("time").time(),
            "value": {"position_m": [0.5, 0.0, 0.0]},
        }, {
            "subject": "sensor.gps",
            "source": "remote:body:ventuno_usart3_gps",
            "observed_at": __import__("time").time(),
            "value": {"available": True, "fix": True, "latitude": 48.86,
                      "longitude": 2.11, "satellites": 6},
        }]
        body = SimpleNamespace(
            worldmodel_plan=lambda: {"active_plan": None},
            worldmodel=None,
            status=lambda: {"brain_bridge": {"connected": True}},
            snapshot=lambda max_age=None: observations,
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        result = bridge._body_status_response("explain body feedback")

        self.assertIn("gps live: fix 48.860000, 2.110000", result["response"])
        self.assertIn("Nav2 simulés", result["response"])
        self.assertNotIn("0.5", result["response"])
        self.assertNotIn("sensor.odometry [remote", result["response"])

    def test_body_status_shows_older_hardware_samples_as_stale_not_missing(self):
        from cognition.persona_bridge import PersonaBridge

        observation = {
            "subject": "sensor.gps",
            "source": "remote:body:ventuno_usart3_gps",
            "observed_at": __import__("time").time() - 24,
            "value": {"available": True, "fix": True, "latitude": 48.86,
                      "longitude": 2.11, "satellites": 6},
        }
        body = SimpleNamespace(
            worldmodel_plan=lambda: {"active_plan": None},
            worldmodel=None,
            status=lambda: {"brain_bridge": {"connected": True}},
            snapshot=lambda max_age=None: [observation],
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        result = bridge._body_status_response("body status")

        self.assertIn("STALE sample (24s)", result["response"])
        self.assertIn("gps live: fix", result["response"])

    def test_body_status_never_expands_simulation_snapshot_without_flag(self):
        from cognition.persona_bridge import PersonaBridge

        observation = {
            "subject": "body.world_model",
            "source": "remote:body:world_model",
            "observed_at": __import__("time").time(),
            "value": {"source": "ros2_simulation", "objects": [{"label": "simulated chair"}]},
        }
        body = SimpleNamespace(
            worldmodel_plan=lambda: {"active_plan": None},
            worldmodel=None,
            status=lambda: {"brain_bridge": {"connected": True}},
            snapshot=lambda max_age=None: [observation],
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        result = bridge._body_status_response("body status")

        self.assertIn("simulation-only scene", result["response"])
        self.assertNotIn("simulated chair", result["response"])

    def test_perception_response_uses_real_sensor_telemetry_when_scene_is_simulated(self):
        from cognition.persona_bridge import PersonaBridge

        body = SimpleNamespace(
            snapshot=lambda max_age=None: [{
                "subject": "sensor.gps",
                "value": {"available": True, "fix": True, "latitude": 48.8625,
                          "longitude": 2.1187, "satellites": 7},
            }],
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)
        bridge.current_body_perception = lambda: {
            "available": True,
            "snapshot": {"ground_truth_available": True, "objects": [{"label": "simulated chair"}]},
        }

        result = bridge._body_perception_response()

        self.assertIn("simulation, pas une observation du robot réel", result["response"])
        self.assertIn("48.862500, 2.118700", result["response"])
        self.assertNotIn("simulated chair", result["response"])

    def test_perception_response_still_reports_sensors_without_scene_snapshot(self):
        from cognition.persona_bridge import PersonaBridge

        body = SimpleNamespace(snapshot=lambda max_age=None: [{
            "subject": "sensor.tof",
            "value": {"available": True, "distance_m": 0.62, "simulated": False},
        }])
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)
        bridge.current_body_perception = lambda: {"available": False, "error": "stale world model"}

        result = bridge._body_perception_response()

        self.assertEqual(result["status"], "reported")
        self.assertIn("Capteurs réels", result["response"])
        self.assertIn("0.62m", result["response"])
        self.assertFalse(result["perception"]["scene_available"])

    def test_perception_response_rejects_simulation_source_without_flag(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=SimpleNamespace(snapshot=lambda max_age=None: []))
        bridge.current_body_perception = lambda: {
            "available": True,
            "snapshot": {"source": "ros2_simulation", "objects": [{"label": "simulated chair"}]},
        }

        result = bridge._body_perception_response()

        self.assertIn("simulation, pas une observation", result["response"])
        self.assertNotIn("simulated chair", result["response"])

    def test_perception_response_rejects_simulated_room_source(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=SimpleNamespace(snapshot=lambda max_age=None: []))
        bridge.current_body_perception = lambda: {
            "available": True,
            "snapshot": {"source": "simulated_room", "objects": [{"label": "moving obstacle"}]},
        }

        result = bridge._body_perception_response()

        self.assertIn("simulation, pas une observation", result["response"])
        self.assertNotIn("moving obstacle", result["response"])

    def test_perception_response_prefers_fresh_live_yolox_over_simulated_map(self):
        from cognition.persona_bridge import PersonaBridge

        now = __import__("time").time()
        body = SimpleNamespace(
            camera_yolo_status=lambda: {
                "state": "ready", "frame_id": "camera-42", "captured_at": now,
                "detections": [
                    {"label": "person", "confidence": 0.7931},
                    {"label": "person", "confidence": 0.4156},
                ],
            },
            body_snapshot=lambda: {
                "source": "simulated_room", "objects": [{"label": "simulated chair"}],
            },
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        result = bridge._body_perception_response()

        self.assertIn("YOLOX", result["response"])
        self.assertIn("2 détection(s) 2D", result["response"])
        self.assertIn("person (79%)", result["response"])
        self.assertIn("simulateur", result["response"])
        self.assertNotIn("simulated chair", result["response"])

    def test_perception_response_reports_stale_yolox_as_stale_not_live(self):
        from cognition.persona_bridge import PersonaBridge

        now = __import__("time").time()
        body = SimpleNamespace(
            camera_yolo_status=lambda: {
                "state": "ready", "frame_id": "camera-old", "captured_at": now - 28,
                "detections": [{"label": "person", "confidence": 0.77}],
            },
            body_snapshot=lambda: {"source": "simulated_room", "objects": []},
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._organism = SimpleNamespace(_body_runtime=body)

        result = bridge._body_perception_response()

        self.assertIn("dernière analyse il y a 28s · STALE", result["response"])
        self.assertIn("person (77%)", result["response"])
        self.assertTrue(result["perception"]["camera"]["stale"])


if __name__ == "__main__":
    unittest.main()
