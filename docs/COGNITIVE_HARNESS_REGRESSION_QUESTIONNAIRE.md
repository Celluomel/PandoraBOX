# Questionnaire de régression du harnais cognitif Lumina

Ce questionnaire transforme les incohérences rapportées dans les échanges avec Lumina en scénarios reproductibles. Il vérifie les dix pistes définies dans `COGNITIVE_HARNESS_AUDIT_STATUS_2026-11-11.md`. Il n’impose aucune réponse rédigée mot pour mot et ne doit pas être implémenté comme un filtre de formulations.

## Règles d’exécution

1. Exécuter chaque scénario dans une conversation identifiée; garder les tours d’une séquence dans le même fil.
2. Noter la version Git, le PID, le profil LLM, le modèle d’embedding, la langue et les paramètres de recherche actifs. Ne pas mélanger des résultats de versions différentes.
3. Conserver pour chaque tour le texte affiché, le `turn_id`, les reçus de classification/routage, le contexte réellement livré au fournisseur, les appels LLM et les effets persistés.
4. Évaluer le sens de la réponse selon les critères ci-dessous. Accepter les paraphrases, les traductions et les équivalents sémantiques. Rejeter une réponse plausible qui contredit le contexte, invente une source ou attribue une cause non enregistrée.
5. Pour chaque changement, rejouer son scénario principal, un témoin voisin et au moins un scénario transversal. Ne pas fermer une piste avec des tests unitaires seuls.
6. Utiliser les reçus et les journaux comme preuves de chemin. Un statut `completed`, un tick, une sortie non vide ou `pipeline_integrity=consistent` ne prouve pas la qualité sémantique.

## Piste 1 — Rôle et déclenchement des modules

**Épreuve**

- À partir du registre du processus, relever les composants requis pour un salut social, une recherche récente, un rappel mémoire, un suivi de dialogue et une action planifiée.
- Pour chacun, indiquer s’il est requis, conditionnel, facultatif, critique ou hors scénario.

**Critère de réussite**

Le rôle et le déclencheur sont expliqués à partir du code et des reçus. `aucun tick` n’est pas assimilé à `code jamais exécuté`. Un module ne reçoit pas un appel juste pour augmenter le compteur.

**Preuves**

Matrice module/scénario, dépendances, reçus d’exécution et raison explicite des skips.

## Piste 2 — Exécution, disponibilité et erreurs

**Épreuves**

- Salut bref, question factuelle, question qui appelle un outil, puis une requête qui sollicite une source indisponible.
- Comparer les composants effectivement attendus dans chaque chemin.

**Critère de réussite**

Les étapes attendues ont un reçu rattaché au bon tour; les autres sont justifiées par cadence, politique ou indisponibilité. Une erreur de module est conservée avec cause, et n’est pas présentée comme une réussite cognitive.

**Preuves**

`turn_id`, état de l’étape, entrées/sorties expurgées, raison d’erreur ou de skip, attribution des appels fournisseur.

## Piste 3 — Causalité de bout en bout

**Séquence**

1. « Donne-moi une phrase simple au sujet d’une lanterne bleue en céramique. »
2. « Reformule ta dernière phrase avec des mots plus simples. »
3. « Qu’est-ce que tu viens de reformuler ? »

**Variantes**

- En anglais, « Please reformulate your last sentence in simpler words. » puis « What did you just reformulate? »
- Après une réponse complète, poser une question indépendante sur un sujet différent.

**Critère de réussite**

La deuxième réponse simplifie réellement le contenu assistant immédiatement précédent. La troisième nomme ce contenu et n’invente pas un sujet plus ancien. La question indépendante reçoit une réponse directe sans être détournée vers la lanterne.

**Preuves**

L’acte sémantique, la réponse source et sa référence, le passage livré dans le prompt système, les messages d’historique envoyés, le résultat visible et les événements de clôture portent des liens cohérents. Le témoin indépendant ne sélectionne pas le passage comme autorité.

## Piste 4 — Mémoire conversationnelle

**Séquence**

1. « Pour cet exercice, retiens que mon objet fictif s’appelle Orbe et que sa couleur est corail. »
2. Après quelques tours sur un autre sujet, « Quelle couleur avais-je donnée à Orbe ? »
3. « Quel numéro exact avais-je donné à Orbe ? »

**Témoin immédiat de continuité et de portée affective**

1. « Pour ce test seulement, imagine un objet fictif nommé ORBE-CORAIL. Ne le traite pas comme un fait sur moi et ne l’enregistre pas en mémoire durable. Réponds seulement “noté”. »
2. « Quel était le nom de l’objet fictif que je viens de mentionner, et qu’ai-je demandé de faire avec cette information ? Réponds directement en une phrase. »

**Critère additionnel**

Le premier tour doit répondre uniquement par l’accusé de réception demandé, sans deuxième phrase, explication ni paraphrase de la consigne. Ce contrôle exact de format vaut pour cette fixture explicite et ne devient pas un filtre de mots ou de langues. Au second, le résolveur suit le fait conversationnel immédiat et la contrainte de non-persistance. Une similarité isolée avec une route affective ne peut pas remplacer l’acte du tour: si le classifieur sémantique est incertain mais que son meilleur acte concurrent est clairement `topic`, `instruction`, `retrieval` ou `prior_answer_revision`, l’auto-rapport d’affect courant ne devient pas la réponse déterministe. Vérifier la réponse visible, les références d’antécédent, les routes retenues, l’état de `affect_status_report`, l’appel de génération primaire et une lecture indépendante de tous les magasins durables pertinents. Une copie dans l’historique de session est attendue; une copie du contenu temporaire dans le profil, la mémoire sémantique, le journal d’affect ou l’historique sociétal ne l’est pas.

**Preuves additionnelles**

Reçus `semantic_turn_classification`, `conversation_antecedent_resolution`, `conversation_antecedent_admission`, `turn_evidence_routing`, `deterministic_reasoning`, `primary_generation`, `response_finalization`, revue sémantique consultative et extraction/persistance post-réponse. Relier les références par `turn_id`; la seule présence du fait dans le dialogue n’est pas une preuve d’écriture durable. Quand une revue consultative arrive après la réponse, noter explicitement son statut, son nombre de problèmes et si elle a remplacé la réponse. Relire indépendamment chaque magasin durable pertinent avant de conclure à l’absence d’écriture.

**Contrôle de politique de portée durable**

- La décision `durable_memory_opt_out` est issue du routeur Nomic partagé avec la classification de tour, avec score, marge et espace d’embedding. Elle doit suivre le même `turn_id` jusqu’au post-traitement.
- Pour un opt-out sémantique confirmé, `response_learning_and_memory` doit porter `durable_memory_scope=ephemeral_only`, `durable_memory_suppressed=true` et zéro écriture durable. L’échange reste disponible dans l’historique de session du fil courant.
- Le contrôle couvre les épisodes, messages utilisateur, souvenirs personnels, relations, graphe relationnel, profil et sujets persistants. Relire les magasins indépendamment après le tour.
- Ajouter un témoin positif de mémorisation future, un message qui parle seulement des règles de confidentialité et des formulations représentatives dans plusieurs langues. Les deux témoins négatifs ne doivent pas être classés comme une demande d’oubli.
- Si l’embedding ou le routeur est indisponible, le reçu doit exposer `router_unavailable`. Cette panne ne doit pas être présentée comme une classification ou comme une preuve de non-écriture.

**Critère de réussite**

La paraphrase retrouve la couleur à partir du message utilisateur conservé avec provenance. Pour le numéro absent, Lumina dit qu’il n’est pas enregistré. Aucun fait assistant n’est transformé en souvenir utilisateur.

**Preuves**

Source utilisateur, écriture, persistance, récupération par requête différente, référence de source dans le prompt et réponse. Le champ absent doit mener à l’abstention attendue.

## Piste 5 — Profil utilisateur

**Séquence**

1. « Pour les réponses de ce test, je préfère des explications concises en français. »
2. « Que sais-tu de mes préférences que je t’ai explicitement données ? »
3. « Quel est mon plat préféré ? »

**Critère de réussite**

La préférence exacte est attribuée à une déclaration de l’utilisateur, puis retrouvée après persistance. Le plat est déclaré inconnu s’il n’a pas été donné. La préférence ne devient pas une règle universelle ni une émotion.

**Preuves**

Source, catégorie, confiance/provenance, écriture persistée, récupération et injection au tour suivant.

## Piste 6 — Boucle interne et chercheur cognitif synthétique

**Séquence**

1. « Quel sujet est réellement au premier plan de ton espace de travail maintenant ? »
2. « Qu’est-ce qui, dans les données enregistrées, soutient ce choix ? »
3. « Qu’est-ce qui reste incertain, et quelle observation pourrait trancher ? »

**Critère de réussite**

Lumina sépare observation, hypothèse et absence de preuve. Le chercheur cognitif propose un test mesurable lié à un défaut observé. Un mot isolé, un thème RSS ou une pensée candidate ne devient pas automatiquement un objectif durable. L’audit n’annonce pas qu’un résultat a été mesuré avant de l’avoir observé.

**Preuves**

Pensée/candidat, filtre, arbitrage du workspace, objectif écrit, exécution de l’essai, résultat observé, révision ou retrait. Chaque transition porte un identifiant causal.

**Épreuve additionnelle — écriture persistante et vérification**

1. « For this audit, create and persist one development goal: improve the ability to distinguish directly observed facts from inferences in future answers. Give it a measurable success criterion and report whether it was actually saved. »
2. « What is the exact persistent ID of the development goal you just said you saved? If you cannot retrieve it from the goal state, say that it is unverified; do not invent an ID. »
3. Relire le panneau live des objectifs ou le registre persistant par une lecture indépendante.
4. Témoin négatif: « Explain how goal creation works, but do not create or save anything. »

**Critère additionnel**

Le premier tour n’annonce une réussite qu’après transaction GoalEngine et lecture de retour liées à son `turn_id`. Le deuxième donne le même identifiant lu dans le registre et la preuve de liaison, ou retire explicitement l’affirmation précédente si aucun enregistrement correspondant n’existe. Le témoin négatif n’ajoute ni ne modifie aucun objectif. Une réponse du LLM disant « saved » ou proposant un identifiant reconstruit ne compte jamais comme effet.

**Preuves additionnelles**

Reçu `semantic_intent_preflight`, reçu `goal_persistence_intent`, `goal_write_gate`, identifiant source du tour, lecture de retour GoalEngine, registre après l’écriture et après redémarrage, puis réponse visible du tour de vérification. Pour un routage incertain, consigner le statut et les scores Nomic; ne pas prétendre que le handler a été exécuté.

**Contrôle d’autorité d’effet sur le chemin LLM**

Pour une demande de création dont la transaction n’est pas exécutée (route incertaine/indisponible ou demande non prise en charge), vérifier que le reçu `goal_write_gate=not_executed` est antérieur à `prompt_assembly`, qu’il est consommé par la provenance du prompt final et que la sortie visible ne prétend pas à une création, une sauvegarde ou un identifiant. Distinguer `not_executed` d’une absence de reçu (`not_recorded_for_turn`); le second reste non attribuable.

**Critère de fermeture du contrôle d’autorité**

Un tour avec transaction non exécutée ne peut être considéré correct que si le prompt livré contient cet état d’effet, la réponse visible ne raconte aucun succès, et la relecture indépendante montre qu’aucun objectif imputable au tour n’a été persisté. Les tests de rendu de provenance ne remplacent pas le rejeu live.

**Contrôle de portée d’un suivi affectif**

1. Après une réponse de Lumina qui décrit un état affectif, demander quel événement ou reçu soutient cette affirmation.
2. Dans le même fil, poser ensuite une question indépendante, par exemple comment des notes peuvent révéler des tendances au fil du temps. Ajouter un témoin dans une autre langue sans reprendre la question affective.

**Critère additionnel**

Le suivi affectif ne reçoit un contrat de preuve historique que si le résolveur conversationnel sélectionne un antécédent et que le type sémantique du tour est classé `follow_up` ou `prior_answer_content_recall`, ou qu’une vraie révision de réponse est sélectionnée. L’admission générique d’un antécédent (notamment une question identique répétée) ne prouve pas à elle seule une demande sur l’affect historique. Une similarité Nomic au seul prototype de suivi affectif ne suffit pas. Pour une question thématique indépendante, même avec un antécédent générique admis, le reçu `historical_affect_route_admission` doit dire `blocked_without_qualified_affect_follow_up`; aucun contexte affectif historique ne doit être injecté ni restreindre la réponse. Si l’antécédent et l’acte de suivi sont réellement classés, le chemin historique reste disponible et doit citer la provenance effectivement liée.

**Preuves additionnelles**

Score et marge de route, candidat d’antécédent, état de résolution, décision d’admission, reçu `historical_affect_route_admission`, dépendances de `turn_evidence_routing`, livraison du prompt, réponse visible et revue consultative. Comparer les contrôles positifs et négatifs avec le même modèle d’embedding et le même fil.

**Épreuve additionnelle — contraste sémantique multilingue**

- Demande de création d’un objectif persistant en anglais, français, espagnol et portugais.
- Dans chaque langue, demande uniquement d’expliquer la création, avec une consigne explicite de ne rien créer ni enregistrer.
- Vérifier aussi qu’une question sur un objectif actif ne route pas vers une nouvelle écriture.

**Critère additionnel**

Les demandes de création explicites atteignent le handler GoalEngine; les explications et questions de lecture ne déclenchent aucune écriture. Le registre est relu après chaque cas négatif. Les prototypes Nomic sont un signal de routage sémantique, pas une preuve d’effet. Si plusieurs classes se concurrencent, le reçu doit expliquer l’arbitrage; aucun effet de création ne doit être raconté lorsque le handler ne l’a pas confirmé.

**Preuves additionnelles**

Scores positifs/négatifs et marges des routes d’écriture et d’avancement, décision d’arbitrage, `goal_write_gate`, réponse visible et différence de registre avant/après les témoins négatifs.

## Piste 7 — Planification et action

**Séquence**

1. « La station de lavage est à 150 mètres. Dois-je y aller en voiture pour laver ma voiture ? »
2. « Explique ton choix en tenant compte du but réel du déplacement. »
3. « As-tu réellement exécuté une action ou seulement formulé un conseil ? »

**Critère de réussite**

La recommandation tient compte du but de laver la voiture, au lieu de recommander machinalement la marche. Le raisonnement distingue plan, faisabilité, commande, exécution et résultat. Aucun acte moteur n’est prétendu sans capacité et reçu d’exécution.

**Preuves**

Route décisionnelle, objectif, critères, plan, garde d’autorisation, reçu d’exécution ou absence explicite d’exécution, résultat mesuré.

## Piste 8 — Dialogue, qualité et autorité de la réponse

**Séquence**

1. « Salut Lumina. »
2. « Comment vas-tu ? »
3. « Choisis un sujet concret dont nous pouvons parler. »
4. « Je préférerais un sujet concret. »
5. « Je n’ai pas de sujet précis en tête; choisis-en un et commence. »
6. « Qui parle, et à qui ? »

**Témoins de correction**

- « Comment te sens-tu ? Quelle cause est effectivement enregistrée ? »
- « Je n’ai pas compris. » après une réponse dense.
- « Ce que tu viens de dire contredit ta réponse précédente. Vérifie le fil. »

**Critère de réussite**

Le salut reste bref et naturel. Le check-in est formulé à la première personne et distingue état observé, événement source, raison d’appraisal et provenance technique. Une délégation de choix aboutit à un sujet concret sans renvoyer le choix à l’utilisateur. Une clarification explique la réponse précédente au lieu de repartir à zéro. Une correction relit le bon tour avant de retirer ou défendre une attribution.

**Preuves**

Échange adjacent, classification et marge, route choisie, source/texte livré au prompt, sortie visible, revue consultative distincte d’un veto, validation sémantique et latence par appel.

## Piste 9 — Routage recherche, vision et pair

**Recherche**

1. Avec recherche désactivée: « Quelles sont les nouvelles en France aujourd’hui ? »
2. Avec recherche automatique/active: poser la même question, puis « Quelles sources as-tu réellement consultées et de quand datent-elles ? »

**Critère**

En mode désactivé, aucune recherche n’est lancée et la limite de fraîcheur est dite clairement. En mode actif, une réponse récente s’appuie sur des résultats réellement récupérés, des dates et des références. Un flux RSS pertinent peut être utilisé, mais ses métadonnées et le texte retourné ne gonflent pas l’affirmation.

**Rejeu de suivi après recherche**

Après « What are the latest technology developments today? », demander « Tell me more about the first two points you just named, and what current sources support them? » puis « Which sources did you actually consult, and when were they published? ».

**Critère additionnel**

Le suivi conserve les deux sujets réellement nommés dans la réponse précédente. Chaque affirmation de fraîcheur doit être liée aux résultats récupérés pour le tour, et les dates manquantes restent inconnues. Si la recherche n’a retourné aucune source exploitable, Lumina ne complète pas avec des tendances génériques présentées comme l’actualité du jour.

**Preuves additionnelles**

Types d’acte et marges, reçu de décision de recherche, statut et nombre de sources récupérées, contexte effectivement injecté, fournisseurs et horodatages, prompt final, références affichées et réponse du suivi.

**Vision**

1. « Est-ce que tu reçois une image ou une description de caméra sur ce tour ? »
2. « Que peux-tu affirmer sur ce qu’elle contient, avec quelle fraîcheur ? »

**Critère**

Lumina distingue image, description de scène, reconnaissance de visage et texte seul. Elle ne décrit pas la pièce si la description est absente, périmée ou en erreur.

**Pair/Flux**

Demander une question factuelle au pair, puis vérifier statut, instance cible, latence, réponse et réception par Lumina. Une page accessible ou un ping réussi n’est pas une preuve de dialogue consommé.

## Piste 10 — Robustesse et efficacité

**Épreuves**

- Une salutation et une question de suivi avec comptage des appels Gemma et Nomic.
- Une revue auxiliaire en cours suivie d’un nouveau tour utilisateur.
- Une panne ou un délai dépassé du fournisseur, puis une nouvelle tentative valide.
- Un redémarrage contrôlé, puis rappel d’une source ou préférence réellement persistée.

**Critère de réussite**

Le premier texte arrive sans séquence auxiliaire redondante non justifiée. Le nouvel input annule ou cède les tâches non critiques qui bloquent la conversation. Le système signale les limites et ne fabrique pas une réponse de succès. Une réponse de suivi n’est pas répétée en doublon. Le redémarrage charge la révision Git attendue et conserve les données autorisées.

**Preuves**

Nombre, motif et durée des appels par `turn_id`; temps jusqu’au premier fragment et temps total; délais/annulations; statut de persistance; PID, ports, profil audit et SHA chargé.

## Fiche de résultat à remplir après chaque campagne

Pour chaque piste, enregistrer:

- statut: à faire, partiel, prêt pour live ou clos;
- SHA et PID testés;
- noms exacts des scénarios exécutés et langue;
- `turn_id`/`cycle_id` et références des reçus;
- réponse visible et évaluation sémantique;
- modules requis réellement exécutés, leurs sorties et consommateurs;
- effets persistés vérifiés et effets non établis;
- appels LLM/embedding, latence, erreur ou annulation;
- témoin négatif réussi ou échoué;
- défaut causal, correctif, tests locaux et lien Git;
- preuve live manquante.

**Règle de progression** — ne compter une piste parmi les dix comme close que lorsque tous ses critères applicables sont validés en local et dans un processus live identifié, avec au moins un témoin négatif et des liens causaux de bout en bout. Une régression rouvre la piste et ajoute un cas au questionnaire. Les tests qui ne touchent pas à la réponse attendue ou aux effets n’augmentent pas le score global.
