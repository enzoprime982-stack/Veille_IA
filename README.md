# Veille du matin

Chaque matin, ce dépôt lit une trentaine de flux d'actualité, demande à Gemini de choisir et d'expliquer 5 sujets (2 monde, 2 pour toi, 1 hors de ta bulle), met le tout en page et t'envoie le rapport sur Telegram.

Tout tourne sur les serveurs de GitHub : ton ordinateur peut rester éteint.

**Coût : 0 €.** GitHub Actions est gratuit et illimité pour un dépôt public, la clé Gemini d'AI Studio a un quota gratuit largement suffisant (2 requêtes par jour), et Telegram est gratuit.

Un aperçu du rendu est dans `exemple/rapport-exemple.html` (contenu fictif).

## Comment ça marche

1. `veille.py` lit les flux listés dans `config/sources.txt` (articles des 36 dernières heures).
2. Gemini choisit les sujets avec `prompts/1-selection.md`, en tenant compte de `config/interets.md` et des sujets déjà envoyés les jours précédents.
3. Le script récupère le texte des articles retenus, puis Gemini rédige avec `prompts/2-redaction.md`.
4. Le script met en page (`config/style.css`) : le modèle ne produit que le texte, jamais le HTML, donc la mise en page ne peut plus se casser. Les liens viennent des flux, pas du modèle : aucun lien inventé.
5. Telegram t'envoie un message avec le sommaire, puis le rapport complet en fichier.

## Installation (environ 15 minutes)

### 1. Créer ta clé Gemini

1. Va sur https://aistudio.google.com et connecte-toi avec un compte Google.
2. Clique sur **Get API key**, puis **Create API key**.
3. Copie la clé et garde-la de côté.

### 2. Créer ton bot Telegram

1. Dans Telegram, ouvre une conversation avec **@BotFather** et envoie `/newbot`.
2. Choisis un nom (par exemple « Ma veille ») puis un identifiant qui finit par `bot`.
3. BotFather te donne un **jeton** (une longue suite du type `123456:ABC-...`). Copie-le.
4. Ouvre la conversation avec ton nouveau bot et envoie-lui `/start`. Sans ce message, il n'a pas le droit de t'écrire.
5. Ouvre une conversation avec **@userinfobot** et envoie-lui n'importe quoi : il te répond avec ton **Id** (un nombre). C'est ton identifiant de chat.

### 3. Mettre le code sur GitHub

1. Crée un compte sur https://github.com si tu n'en as pas.
2. Clique sur **New repository**, donne-lui un nom (par exemple `veille`), choisis **Public**, puis **Create repository**.
   Public, c'est ce qui rend les minutes illimitées. Tes clés restent secrètes (étape 4) et les rapports ne sont pas publiés ; seuls le code, ta liste d'intérêts et les titres des sujets envoyés sont visibles.
3. Sur la page du dépôt, clique sur **uploading an existing file** et glisse tous les fichiers et dossiers du kit, puis **Commit changes**.
4. Vérifie que le dossier `.github/workflows` est bien présent. Sur Mac et Windows, les dossiers qui commencent par un point sont souvent masqués et ne partent pas. S'il manque : **Add file > Create new file**, tape le nom `.github/workflows/veille.yml`, colle le contenu du fichier `veille.yml` du kit, puis **Commit changes**.

### 4. Ajouter tes clés en secret

Dans le dépôt : **Settings > Secrets and variables > Actions > New repository secret**. Crée ces trois secrets :

| Nom | Valeur |
|---|---|
| `GEMINI_API_KEY` | ta clé Gemini |
| `TELEGRAM_BOT_TOKEN` | le jeton donné par BotFather |
| `TELEGRAM_CHAT_ID` | ton Id donné par @userinfobot |

### 5. Lancer un premier essai

Onglet **Actions** > **Veille du matin** > **Run workflow**. Deux à cinq minutes plus tard, la veille arrive sur Telegram.

Ensuite, elle part toute seule chaque matin vers 6h (7h l'été).

## Lire le rapport sur ton téléphone

Touche le fichier `veille-AAAA-MM-JJ.html` dans Telegram. Sur Android, choisis ton navigateur. Sur iPhone, utilise **Ouvrir dans…** puis Safari pour avoir les polices et le mode sombre. Le rapport suit le thème clair ou sombre de ton téléphone, et chaque sujet se déplie pour creuser. Pour un PDF : menu du navigateur > Imprimer > Enregistrer en PDF (les sections repliées s'ouvrent toutes seules).

## Personnaliser

- **Tes centres d'intérêt** : modifie `config/interets.md` directement sur GitHub (icône crayon). Mets en premier ce qui compte le plus.
- **Tes sources** : `config/sources.txt`, une ligne par flux. Pour désactiver un flux, mets `#` au début de la ligne.
- **L'heure d'envoi** : ligne `cron` de `.github/workflows/veille.yml`. Elle est en heure UTC : `12 5 * * *` veut dire 5h12 UTC.
- **Le ton, les longueurs, la structure** : les deux fichiers de `prompts/`.
- **Le modèle** : par défaut le script essaie `gemini-2.5-flash`, puis des modèles plus légers si le premier est saturé. Pour changer l'ordre, crée une variable (pas un secret) `GEMINI_MODELS` dans **Settings > Secrets and variables > Actions > Variables**, par exemple `gemini-2.5-flash,gemini-flash-lite-latest`.

## Si quelque chose ne marche pas

Quand la génération échoue, le bot t'envoie un message avec la raison. Le détail complet est dans l'onglet **Actions**, en cliquant sur l'exécution en rouge.

| Ce que tu vois | Ce qu'il faut faire |
|---|---|
| Rien n'arrive, et l'exécution est en rouge avec « Telegram … 403 » ou « chat not found » | Envoie `/start` à ton bot, puis vérifie `TELEGRAM_CHAT_ID`. |
| « GEMINI_API_KEY manquante » | Le secret est absent ou mal nommé (respecte les majuscules). |
| « HTTP 429 » | Quota gratuit atteint ou serveurs saturés. Relance plus tard, ou change l'ordre des modèles avec `GEMINI_MODELS`. |
| « HTTP 404 » sur un modèle | Google a retiré ce modèle. Indique un modèle actuel dans `GEMINI_MODELS` (liste sur https://ai.google.dev/gemini-api/docs/models). |
| « Seulement N article(s) récupéré(s) » | Plusieurs flux sont en panne ou ont changé d'adresse. Le journal liste ceux qui ont échoué ; remplace-les dans `sources.txt`. |
| L'étape « Enregistrer l'historique » échoue | **Settings > Actions > General > Workflow permissions** : coche **Read and write permissions**. |
| La veille arrive avec beaucoup de retard | GitHub retarde parfois les tâches planifiées, surtout sur les dépôts récents. Pour une heure précise, un service gratuit comme cron-job.org peut déclencher le workflow à la place (voir la documentation GitHub sur `workflow_dispatch`). |

Si le dépôt n'a aucune activité pendant 60 jours, GitHub met les tâches planifiées en pause. Ici, l'historique est enregistré chaque jour, ce qui compte comme une activité : ça ne devrait pas arriver.

## Tester sans rien envoyer

Sur un ordinateur avec Python 3.11 ou plus :

```
python veille.py --demo exemple/donnees-exemple.json   # met en page l'exemple, sans API
python veille.py --sans-envoi                           # vraie veille, sans Telegram (clé Gemini requise)
```

Le rapport est écrit dans le dossier `sortie/`.
