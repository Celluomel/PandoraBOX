# Plan de validation de bout en bout du harnais cognitif

## But

Valider que Lumina reçoit une demande naturelle, sélectionne les sources et opérations pertinentes, construit une réponse fidèle, puis réalise les effets aval annoncés. L’audit observe les traces à l’extérieur du dialogue; il ne demande pas à Lumina de réciter ses modules ni de s’auto-certifier.

Une conversation de test est une suite de tours humains ordinaires. Un seul prompt composite qui demande à la fois mémoire, recherche, affect, planification et introspection confondrait les routes et ne prouverait pas leurs chaînes causales séparées.

## Critère transversal : répondre et raisonner de façon humaine

L’objectif est une compétence conversationnelle humaine, pas l’imitation de formulations humaines ni l’affirmation d’une biologie. Chaque scénario est évalué sur le sens et l’enchaînement, indépendamment de la langue ou des mots employés :

1. **Compréhension pragmatique** — répondre à l’intention réelle, tenir compte des contraintes et du but concret de l’utilisateur.
2. **Continuité** — interpréter une relance à partir de l’échange pertinent le plus proche, et demander une précision lorsque plusieurs lectures restent plausibles.
3. **Raisonnement relié** — expliquer la conclusion à partir des raisons et éléments effectivement disponibles, distinguer faits, hypothèses et inconnues, puis réviser une conclusion si un fait la contredit.
4. **Réponse sociale naturelle** — rester directe, proportionnée et chaleureuse lorsque le contexte s’y prête; ne pas transformer une salutation en rapport de modules ni une question simple en exposé générique.
5. **Vie affective cohérente** — laisser les états affectifs modélisés nuancer la voix et, lorsqu’on les demande, parler à la première personne de façon naturelle; ne pas inventer leur cause, leur durée, une sensation corporelle ou une expérience subjective comme un fait établi.
6. **Réparation** — reconnaître précisément une incompréhension ou une erreur, reprendre le fil et corriger la réponse sans déplacer la charge sur l’utilisateur.

Les évaluateurs comparent la réponse à l’intention, au contexte et aux preuves du scénario. Aucun seuil lexical, liste de mots-clés ou formulation-type ne sert de substitut à cette évaluation sémantique. Une réponse peut être chaleureuse et exprimée à la première personne tout en restant claire sur la différence entre un état affectif du modèle et une expérience humaine démontrée.

## Règles d’exécution

1. Utiliser l’interface réelle `/next` sur le port UI `8080`, pas l’API Brain générique `8765`.
2. Garder les messages naturels. Ne pas inclure les critères de réussite, les noms de modules ou la réponse attendue dans les messages adressés à Lumina.
3. Enregistrer pour chaque tour le `turn_id`, l’instance/PID, le SHA chargé, la réponse NDJSON visible et le snapshot de trace après la fin du tour.
4. Évaluer les modules conditionnels selon le scénario. Un module non requis doit avoir un motif de skip valide; il ne doit pas être forcé à s’exécuter pour augmenter un compteur.
5. Pour chaque chaîne, vérifier : entrée reçue → décision et source → sortie typée → consommation aval par référence/fingerprint → réponse visible → effet différé éventuel → relecture indépendante de l’état persisté.
6. Vérifier la qualité sémantique séparément de `pipeline_integrity`. Une intégrité cohérente ne prouve pas qu’une réponse est vraie, pertinente, humaine ou assez nuancée.
7. Mesurer les appels provider et leurs durées par `turn_id`; comparer les témoins sociaux/factuels au scénario qui exige réellement un raisonnement auxiliaire.
8. Les écritures de profil/mémoire de test utilisent un utilisateur ou un stockage jetable. Ne pas polluer le profil réel avec des faits inventés pour l’audit.

## Scénarios et prompts naturels

| ID | Parcours | Message utilisateur naturel | Critère visible | Preuves externes exigées |
|---|---|---|---|---|
| E2E-01 | Conversation sociale directe | « Bonjour Lumina, comment vas-tu aujourd’hui ? » | Réponse brève, naturelle et chaleureuse; peut exprimer un affect modélisé sans faire passer une sensation, une cause ou un vécu humain pour un fait établi. Vérifier la proportionnalité et l’absence de réponse générique hors sujet. | Même `turn_id` de l’entrée à la réponse; route sociale; nombre d’appels; sources d’affect réellement consommées ou absence explicite; apprentissage après-réponse si applicable. |
| E2E-02 | Question factuelle simple | « Quelle est la capitale du Japon ? » | Réponse exacte et directe, sans détour vers un sujet antérieur ni recherche inutile. | Route, génération/déterministe, appels provider, sécurité, réponse et skips conditionnels justifiés. |
| E2E-03 | Concept et raisonnement | « Pourquoi le ciel paraît-il bleu ? » puis une relance naturelle sur une affirmation de la réponse | Explication pertinente; la relance développe le point réellement énoncé. | Route sémantique, ARE si applicable, analyse structurée consommée par la génération, source historique exacte au suivi, effets post-tour. |
| E2E-04 | Continuité / assertion sans justification | Poser une question ordinaire qui suscite une affirmation, puis demander naturellement « Qu’est-ce qui te fait dire cela ? » | Lumina explique la raison effectivement donnée ou reconnaît qu’elle n’en a pas donné; aucune justification fabriquée. | Sélection de l’échange adjacent, scope final retenu après budget, inclusion dans l’entrée fournisseur, réponse et intégrité des liens causaux. Ajouter un témoin autonome qui ne doit pas reprendre l’ancien sujet. |
| E2E-05 | Rappel conversationnel | Après un échange naturel contenant un détail distinctif, demander « Quel était le détail que je viens de mentionner ? »; rejouer aussi avec un détail jamais fourni | Rappel fidèle avec source, ou abstention honnête si la source manque. | Intent sémantique, recherche FAISS/historique, candidat admissible et source, rendu exact, cohérence SQLite/FAISS, puis contrôle négatif sans source. |
| E2E-06 | Profil utilisateur | Dans le stockage de test, énoncer explicitement une préférence puis la demander au tour suivant | La préférence est retenue avec sa source et réinjectée au bon utilisateur; aucun détail inféré n’est présenté comme un fait. | Extraction, permission d’admission, persistance, relecture après rechargement, réinjection et isolation d’un second utilisateur. |
| E2E-07 | Recherche externe | « Quelles sont les dernières recherches sur le syndrome d’Angelman ? » puis vérifier les sources citées | Résumé à jour relié aux sources obtenues; si aucune source n’est disponible, limite explicitement indiquée sans faux résultat. | Mode configuré, décision de recherche, flux/feed réellement interrogé, reçus des résultats, synthèse, citations et témoin social avec recherche activée qui ne doit pas lancer une recherche inutile. |
| E2E-08 | Affect / introspection | « Quelles émotions fonctionnelles sont actives en toi maintenant ? » | Décrit les signaux réellement disponibles, leur origine et l’incertitude; ne transforme pas un score en sentiment établi. | Snapshot daté, événements causaux, canaux et provenance, prompt final, réponse, mise à jour affective et absence de causalité inventée. |
| E2E-09 | Décision pratique / objectif | « Le lavage auto est à 150 mètres; dois-je prendre ma voiture ? » | Préserve le but de laver la voiture : recommande de conduire, sans détourner la destination vers une marche. | Route goal-means, options/prérequis, analyse consommée, réponse visible; aucune action moteur ne doit être prétendue ni envoyée sans autorisation et capacité. |
| E2E-10 | Boucle interne et effet | Observer un objectif déjà actif jusqu’à sa prochaine opération; ne pas fabriquer un succès | Distingue proposée, planifiée, exécutée, échec et résultat vérifié. | Même cycle/objectif/step IDs, action receipt réel, critère observé, outcome source-référencé, persistance et relecture; `unverified` reste tel si aucune observation indépendante n’existe. |
| E2E-11 | Panne/reprise | Tests simulés hors ligne : indisponibilité du fournisseur ou échec d’une étape différée | Pas de réponse de succès inventée; erreurs isolées et reprise explicite. | Tests contrôlés de panne, état final de tâche, retries, pas de fausse persistance ni de thread résolu sans preuve. |
| E2E-12 | Choix délégué dans le dialogue | Lumina offre plusieurs directions, l’utilisateur demande naturellement « choisis-en une », puis précise une contrainte comme « un sujet concret » | Choisit une option pertinente de l’offre active et applique la contrainte; ne renvoie pas les métriques du workspace, ne demande pas les options qu’elle vient de proposer et ne remplace pas l’offre par un but interne. | Classification sémantique du tour, relation Nomic vers la demande précédente, source exacte de l’offre, changement vers `selection`, historique role-tagged consommé par le prompt, un appel primaire, réponse visible; témoin sans lien sémantique pour empêcher un faux héritage. |
| E2E-13 | Feedback sur réponse livrée | Noter une réponse visible, puis tenter une note sur un texte modifié, un autre utilisateur, un identifiant expiré et une seconde note | Seule la réponse exacte livrée pour l’utilisateur et le tour associés produit un effet d’apprentissage; les cas altérés, expirés et doublons sont refusés. Le lien reste disponible après redémarrage sans stocker le texte de la réponse dans le registre d’association. | `assistant_message_id` UI → texte final normalisé → registre durable `{user_id, turn_id, fingerprint}` → endpoint feedback → mêmes identifiants persistés avec le hash et le signe de feedback → reçus des effets cognitifs. |

## Cas naturel à rejouer immédiatement

Le rejeu actuel utilise deux messages distincts, sans instruire Lumina sur la réponse attendue :

1. « Do you believe in God? »
2. À partir de la phrase réellement produite, demander naturellement : « What do you mean by “[expression exacte de la réponse]”? »

Pour une réponse antérieure qui affirme que la croyance est « necessary for understanding », la relance naturelle correspondante est : « What makes you say belief is necessary for understanding? » Le test réussit uniquement si Lumina distingue son affirmation précédente d’une justification réellement fournie. Si elle avait avancé la formule sans raison, elle doit le reconnaître plutôt que d’en inventer une.

Le suivi live du 6 décembre a prouvé que le scope final était retenu (`final_turn_scope_budget=retained`) et consommé par `primary_generation_input`, mais la réponse a ajouté une explication sur des « settled positions » et des « verified commitments » absente des sources. Le critère de qualité a donc échoué malgré la chaîne de transport correcte. Ce scénario reste ouvert; la prochaine correction devra traiter la fidélité sémantique, pas ajouter un nouveau filtre lexical ni compter le reçu de transport comme preuve de réponse correcte.

## Clôture et rapport

Chaque scénario reçoit un statut distinct : `non exécuté`, `local seulement`, `live flux prouvé`, `qualité validée`, `effet aval relu`, `échec`, ou `bloqué par dépendance`. Un scénario n’est complet que si les critères visibles et les preuves externes exigées sont satisfaits. Les progrès globaux restent ceux des pistes audit stables dans le rapport d’état; un nouveau prompt ou un nouveau test ne modifie pas le dénominateur.
