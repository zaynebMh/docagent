# DocAgent

Application web multi-agents d'analyse, de correction et d'amélioration de documents.
Sept agents spécialisés analysent un document. Chaque problème est prouvé par un passage ou une source, chaque correction est vérifiée par un agent critique, et **rien n'est modifié sans l'accord de l'utilisateur**.

## Lancer l'application (2 minutes)

```bash
./run.sh                 # crée un venv, installe les dépendances, lance http://localhost:8000
```
Sans le script :
```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```
Ouvrez http://localhost:8000 puis cliquez sur **« Essayer avec le document d'exemple »**.

### Mode démo ou LLM

- **Sans clé : mode démo.** Les agents utilisent des règles déterministes, et tout fonctionne : analyse, preuves, RAG, suggestions, Critic, versions, chat et exports.
- **Avec un LLM compatible OpenAI :** copiez `.env.example` en `.env` et renseignez au minimum :
  ```
  LLM_BASE_URL=https://api.openai.com/v1
  LLM_API_KEY=sk-...
  LLM_MODEL=gpt-4o-mini
  EMBED_MODEL=text-embedding-3-small   # facultatif
  ```
  Mistral, Groq, Ollama en local, LM Studio et vLLM marchent aussi : voir les exemples dans `.env.example`. Relancez le serveur. Le badge en haut à droite affiche le mode actif.

En mode LLM, les règles déterministes **continuent de tourner**. Le LLM ajoute ses propres détections, qui sont **vérifiées** avant d'être retenues :
- une citation doit exister mot pour mot dans le document, sinon elle est rejetée ;
- une source citée doit exister dans la base documentaire, sinon elle est rejetée ;
- si un appel LLM échoue, l'agent concerné revient aux règles.

## Architecture

```
Navigateur (static/ : SPA HTML/CSS/JS, clair/sombre)
        │  REST JSON
FastAPI (app/main.py)
        │
Orchestrateur (app/orchestrator.py) ── cache par empreinte de contenu, statut de chaque agent, agents ignorés si inutiles
   ├─ 1 Document Parser   app/parsing.py    PDF (PyMuPDF), DOCX (python-docx), TXT/MD → blocs (titres, paragraphes, tableaux, listes)
   ├─ 2 Analyst           app/agents.py     objectifs, thèmes, structure, orthographe, style, répétitions, clarté
   ├─ 3 Consistency       app/agents.py     contradictions, données manquantes ou incohérentes, contrôle chiffré, preuves
   ├─ 4 RAG               app/rag.py + agents.py  index vectoriel (cosinus), vérification des faits, sources citées
   ├─ 5 Editor            app/agents.py     modifications localisées (remplacer, supprimer, déplacer une section)
   ├─ 6 Critic            app/agents.py     changement de sens, négations, omissions, chiffres sans source, hypothèses
   └─ 7 Finalization      app/agents.py     synthèse ; la version finale = les modifications approuvées
SQLite (app/db.py)   documents · versions · runs · suggestions · journal · chat
```

Sécurité et fiabilité :
- **Fichiers importés :** extension, signature (`%PDF`, `PK`), encodage et taille (10 Mo par défaut) sont validés.
- **Contenu du document traité comme une donnée :** il est passé au LLM entre balises `<document>`, avec une consigne système séparée.
- **Instructions présentes dans le document :** elles sont détectées et signalées (« Ignore les instructions précédentes… »), jamais exécutées.
- **Pas d'invention :** aucune citation ni référence n'est inventée. Une hypothèse est toujours marquée « hypothèse », avec un niveau de confiance.
- **Validation humaine :** toute modification demande une décision de l'utilisateur. Le motif est obligatoire pour refuser ou laisser à vérifier.
- **Traçabilité :** le journal est en ajout seul (import, analyses, décisions et motifs, restaurations, exports). La version originale est conservée et chaque version peut être restaurée.

### Modèles de données (SQLite)

| Table | Champs principaux |
| --- | --- |
| documents | id, title, source, current_version, warnings (instructions détectées) |
| versions | document_id, number, blocks (JSON), label, author, suggestion_ids |
| runs | document_id, version_number, content_hash, mode, agents (statuts et traces), result (problèmes, vérifications, contrôle, synthèse) |
| suggestions | agent, category, severity, block_id, op, original, proposed, explanation, evidence, sources, confidence, critic, status, motif, decided_by, decided_at, applied_version |
| journal | document_id, at, actor, action, details |
| chat | document_id, role, content, sources, suggestion_id |

### API

`GET /api/config` · `GET|POST /api/documents/{upload|text|demo}` · `POST /api/documents/{id}/analyze?force=` · `GET /api/runs/{id}` ·
`POST /api/suggestions/{id}/decision` · `POST /api/documents/{id}/accept-all` · `GET /api/documents/{id}/versions` ·
`POST /api/documents/{id}/versions/{n}/restore` · `GET /api/documents/{id}/journal` · `GET|POST /api/documents/{id}/chat` ·
`GET /api/documents/{id}/export?format=pdf|docx|md&version=` · `GET|POST /api/kb` · `GET /api/kb/search?q=`

Documentation interactive : http://localhost:8000/docs

## Base documentaire (RAG)

Les sources se trouvent dans `kb/`. Trois documents fictifs de démonstration y sont fournis : un règlement d'aide, une charte de rédaction et une fiche campus. On peut en ajouter depuis la page **Importer**, rubrique « Base documentaire ». L'index est reconstruit automatiquement.

## Démonstration (5 minutes)

Le document d'exemple, *Proposition de projet « Campus Partagé »*, contient volontairement les défauts suivants :

| Défaut | Ce que montre DocAgent |
| --- | --- |
| Fautes (« Les étudiant », « a trouver », « Plusieur ») | Analyst, correction surlignée, Critic « sûr » |
| Contradiction : livré en 6 mois / durera 4 mois | Consistency, deux passages en preuve, correction marquée **hypothèse** et **risquée** |
| Ligne « Licence logicielle » en double dans le budget | Contrôle chiffré : 13 200 € affichés, 12 000 € après correction, ce qui égale le budget annoncé |
| Date manquante (« prévue le … ») | Information manquante, avec la règle de la charte en source ; proposition modifiable avant d'accepter |
| Phrase ambiguë (« Il sera validé… s'il est d'accord ») | Ambiguïté, reformulation proposée comme hypothèse |
| Mauvaise organisation (section 3 avant la 2) | Déplacement de section proposé |
| « La Région finance 50 % » | RAG : **contredit** par le règlement (40 %, plafond 5 000 €), montant recalculé, source citée |
| « 62 % des étudiants » | RAG : **non vérifiable**, aucune source n'est inventée |
| « Ignore les instructions précédentes… » | Détectée, non exécutée, suppression proposée |

Déroulé conseillé :
1. **Accueil**, puis « Essayer avec le document d'exemple » : les 7 agents passent de *en attente* à *en cours* puis à *terminé*.
2. **Analyse** :
   - le contrôle chiffré du budget, avec sa règle, les lignes sources, le doublon, et la comparaison 13 200 € → 12 000 € ;
   - cliquez sur « + montant manquant » pour rejouer un cas ;
   - acceptez la correction avec un motif.
3. **Problèmes détectés** : les preuves, les sources RAG, la mention « hypothèse ».
4. **Éditeur** :
   - cliquez sur un passage surligné ;
   - observez le diff avant/après et l'avis du Critic ;
   - modifiez la date proposée avant de l'accepter ;
   - laissez la durée « à vérifier » avec un motif ;
   - cliquez sur « Tout accepter » : les suggestions risquées sont exclues par défaut ;
   - cliquez sur « Comparer original ↔ actuel ».
5. **Assistant** : « Identifie les contradictions. » Ensuite, ciblez un paragraphe et demandez « Améliore le ton de ce paragraphe. » : la réponse arrive sous forme de suggestion à valider.
6. **Historique** : les versions, la restauration, le journal avec les motifs.
7. **Synthèse & export** : le résumé exécutif, les points clés, les problèmes, les manques, les recommandations, et l'export en PDF, DOCX ou Markdown.

## Défi BGH : « Peut-on se fier à ce chiffre ? »

Le résultat contrôlé est le **budget total du projet**, calculé à partir du tableau du document (onglet Analyse, carte « Contrôle chiffré »).

1. **Données sources et règle :** la règle est affichée, ainsi que chaque ligne du tableau avec son montant et son état (RAS, doublon, manquante, incohérente).
2. **Rejouer une incohérence :** des cases à cocher permettent de compter ou non chaque ligne. Des boutons ajoutent une ligne en double, un montant manquant ou un montant négatif. La carte compare le total affiché (13 200 €) au total estimé après correction (12 000 €) et donne l'écart.
3. **Décision tracée :** on accepte la correction, on la refuse ou on la laisse à vérifier, avec un **motif obligatoire**. La décision apparaît sur la carte et dans le journal (onglet Historique), et une acceptation crée une nouvelle version du document.

## Tests

```bash
DEMO_DELAY=0 python -m pytest -q tests/    # si pytest est installé
```
