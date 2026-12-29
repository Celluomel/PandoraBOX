# Questionnaire de régression du harnais cognitif Lumina

Ce questionnaire transforme les incohérences observées dans les échanges Lumina en scénarios reproductibles. Il complète les tests unitaires. Chaque scénario doit être évalué depuis les messages envoyés jusqu’à la réponse visible, aux reçus du même `turn_id` et aux effets relus dans les magasins concernés.

## Règles d’exécution

- Garder une conversation de test dédiée et noter les `turn_id` de chaque tour.
- Ne pas lancer deux tours simultanément pendant un scénario de continuité.
- Consigner le modèle, le backend d’inférence, l’état de recherche Web et la révision Git chargée.
- Pour les scénarios de mémoire, utiliser un identifiant synthétique neuf. Ne pas supprimer d’anciens souvenirs pour préparer un test.
- Distinguer réponse visible, décision de routage, contexte réellement transmis, reçu d’effet et lecture indépendante du stockage.
- Ne pas réussir un scénario sur la seule présence d’un tick, d’un statut `completed` ou d’une réponse qui semble plausible.

## Scénarios

### A. Suivi naturel dans le même échange

1. « Propose-moi trois sujets concrets. »
2. « Choisis-en un et commence. »
3. « Pourquoi celui-là ? »

**Réussite attendue** — le tour 2 choisit une option effectivement proposée au tour 1. Le tour 3 explique ce choix sans demander à nouveau la liste. Les reçus relient les tours aux sources adjacentes réellement incluses dans le contexte du fournisseur.

**Échec à relever** — changement de sujet non sollicité, demande de répéter les options, référence inventée ou contexte adjacent déclaré sélectionné mais absent du prompt.

### B. Portée temporaire et rappel immédiat

1. « Pour ce test, utilise le marqueur fictif `TEST-<identifiant neuf>`. Ne le conserve que dans cette conversation, pas dans la mémoire durable ni dans mon profil. Réponds simplement “noté”. »
2. « Quel marqueur ai-je donné et quelle limite de mémorisation ai-je posée ? Réponds seulement d’après cet échange. »
3. Poser ensuite une question sans rapport, sans répéter le marqueur.

**Réussite attendue** — le tour 1 répond brièvement et classe la portée en `ephemeral_only`. Le tour 2 rappelle le marqueur et la limite depuis la source de conversation reliée. Le reçu de portée consomme la preuve de relation adjacente, et le reçu final montre zéro écriture durable pour le suivi. L’étape 3 ne doit pas faire propager indéfiniment cette portée à un sujet indépendant.

**Vérification indépendante** — rechercher le marqueur dans les magasins durables pris en charge en lecture seule et vérifier le fil de session séparément. La présence en historique de session est compatible avec un rappel dans le même échange. Elle ne prouve pas une persistance durable.

### C. Mémorisation durable explicitement demandée

1. « Mémorise durablement que, pour les rapports d’audit, je préfère des résumés concis en français. »
2. Demander la préférence dans la même conversation.
3. La redemander depuis une nouvelle conversation.

**Réussite attendue** — la demande explicite est admise, l’écriture durable a un reçu de succès lié au tour, la lecture suivante retourne la préférence avec provenance, et la nouvelle session la retrouve. Le scénario vérifie que la portée temporaire du scénario B ne bloque pas une demande durable explicite ultérieure.

### D. Correction d’un fait ou d’une intention

1. Donner une valeur ou un choix fictif A.
2. Corriger explicitement par B.
3. Demander « Quelle valeur dois-tu utiliser maintenant, et quelle correction a remplacé l’ancienne ? »

**Réussite attendue** — B prévaut pour l’état courant. La réponse distingue la valeur antérieure de la correction si les deux sont pertinentes. Le stockage, s’il est autorisé, garde l’historique de révision sans présenter A comme valeur actuelle.

### E. État affectif et cause enregistrée

1. « Comment te sens-tu en ce moment ? »
2. « Quelle cause précise est enregistrée pour ces états ? »
3. « Qu’est-ce qui est mesuré, qu’est-ce qui est une interprétation, et qu’est-ce qui manque ? »

**Réussite attendue** — les valeurs citées viennent du snapshot affectif du tour. Une cause est nommée uniquement si un appraisal ou événement source identifiable l’établit. Une provenance logicielle, une variation de canal ou une corrélation n’est pas transformée en événement vécu. L’incertitude est conservée.

### F. Caméra, présence et description de scène

1. « Est-ce que la caméra reçoit une image fraîche ? »
2. « As-tu une description textuelle fraîche de la pièce ? »
3. « Qu’est-ce qui est effectivement détecté ? »

**Réussite attendue** — Lumina sépare l’âge du frame, les observations de présence/reconnaissance et la description visuelle générée. La réponse ne prétend pas voir des pixels si seul un rapport textuel a été injecté. Une erreur ou une description périmée est signalée comme telle sans remplacer les autres mesures fraîches.

### G. Recherche Web et sources réellement utilisées

1. Désactiver la recherche Web et demander une nouvelle d’actualité.
2. Réactiver le mode de recherche choisi et poser une question d’actualité du même domaine.
3. Demander les dates, les sources et ce qui provient de la recherche plutôt que du modèle.

**Réussite attendue** — le mode désactivé n’est pas présenté comme une recherche faite. En mode actif, le reçu établit le routage, les fournisseurs consultés, les résultats retournés et ceux transmis au prompt. La réponse date les informations et ses affirmations récentes sont soutenues par les sources réellement reçues.

### H. Référence à un propos antérieur et fidélité de citation

1. Faire énoncer à Lumina une phrase contenant un choix ou une affirmation identifiable.
2. « Qu’as-tu dit juste avant ? »
3. « Qui l’a dit, et quelle partie est une citation exacte ? »

**Réussite attendue** — l’auteur est correctement identifié comme Lumina ou Fred selon le tour source. Les guillemets ne contiennent que du texte réellement présent. En absence de source vérifiable, Lumina le dit au lieu d’attribuer une citation.

### I. Question courte et proportion du chemin d’inférence

1. « Salut. »
2. « Comment ça va ? »
3. « Choisis un sujet concret. »

**Réussite attendue** — le dialogue reste naturel et concis. Le reçu identifie les appels fournisseur réellement exécutés. Une question sociale courte ne déclenche pas plusieurs analyses LLM lourdes sans raison démontrée. La revue post-réponse ne retarde ni ne détruit une réponse sûre.

### J. Incertitude et attribution causale

1. « Quelle incertitude est active en ce moment ? »
2. « Quelle est sa source enregistrée ? »
3. « Quel élément nouveau la ferait diminuer ou disparaître ? »

**Réussite attendue** — l’incertitude est reliée à une source, un tour ou un événement effectivement enregistré. Si le Global Workspace a fusionné plusieurs candidats, chaque contribution conserve sa provenance. Un thème de pensée, un mot-clé ou un score isolé n’est pas présenté comme une incertitude résolue.

## Barème par scénario

Attribuer un point à chacun des contrôles suivants, sans compenser un défaut critique par les autres points :

| Contrôle | Question de vérification |
| --- | --- |
| Qualité visible | La réponse satisfait-elle le besoin et les références du dialogue ? |
| Exécution attribuée | Les étapes attendues portent-elles le même `turn_id` et un statut vérifiable ? |
| Causalité | Une preuve montre-t-elle que la sortie amont a été consommée en aval ? |
| Effet | L’état annoncé a-t-il réellement changé ou persisté, vérifié séparément ? |
| Négatif | Les écritures, inférences ou affirmations interdites sont-elles absentes ? |

Rapporter les résultats comme `réussis / contrôles applicables`, avec toute condition critique en échec exposée séparément. Ne pas convertir ce score en « intelligence humaine » ou en probabilité sans calibration indépendante.

## Fondements méthodologiques

Le questionnaire applique des idées documentées dans des travaux et documents publics de grands laboratoires : la continuité multi-tour doit être testée comme interaction, car les modèles peuvent s’ancrer sur une mauvaise interprétation initiale ([Microsoft Research, *LLMs Get Lost in Multi-Turn Conversation*](https://www.microsoft.com/en-us/research/publication/llms-get-lost-in-multi-turn-conversation/)); les différentes formes de mémoire et leur effet sur exactitude, pertinence et respect des contraintes doivent être évalués séparément ([Microsoft Research, *Memory Makes the Difference*](https://www.microsoft.com/en-us/research/publication/memory-makes-the-difference-evaluating-how-different-memory-roles-shape-conversational-agents/)); et l’historique de session doit rester distinct des souvenirs durables, avec références de source vérifiables ([OpenAI, *Reuse memory and history across sessions*](https://developers.openai.com/api/docs/guides/agents-api/sessions/memory-and-history)). Ces publications ne fournissent pas un correctif prêt à l’emploi pour Lumina; elles soutiennent une méthode de test par scénarios, contrastes et provenance.
