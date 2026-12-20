# Fortnite Market Tracker

Suivi quotidien du marché des maps Fortnite, pour repérer les bonnes niches avant de lancer un projet.

Les données viennent de la **Fortnite Data API**, l'API publique et officielle d'Epic (sans compte ni clé) :
joueurs uniques, parties, temps de jeu, pic de joueurs simultanés, favoris, recommandations et rétention J1/J7.

## Comment ça marche

Chaque jour, GitHub Actions lance deux scripts :

1. **`fnmarket.collect`** : la collecte.
   - Elle construit le **catalogue** de toutes les îles, petit à petit les premiers jours, puis n'ajoute plus que les nouvelles.
   - Elle interroge les chiffres des 7 derniers jours :
     - des îles de référence (`config/seeds.txt`) ;
     - des îles **actives** (≥ 50 joueurs par jour), suivies chaque jour ;
     - des **nouvelles** îles, pour voir lesquelles percent ;
     - d'une **tranche du catalogue** qui change chaque jour, pour découvrir les îles actives qu'on ne connaît pas encore.
2. **`fnmarket.analyze`** : l'analyse. Elle écrit `reports/latest.md`, qui contient :
   - le top 25 des îles ;
   - les îles en forte hausse ;
   - les nouvelles îles qui percent ;
   - les **niches** (par mot-clé du titre et par tag), avec un score d'opportunité ;
   - l'évolution des mots-clés suivis (`config/watchlist.txt`).

Les données s'accumulent dans `data/` : un fichier parquet par jour. Les rapports sont dans `reports/`.

> **Les premiers jours, les données sont incomplètes.** Le catalogue se construit sur plusieurs jours, et une île
> n'est suivie qu'après avoir été repérée par le scan. Compte une à deux semaines pour avoir une vue fiable du marché.

## Installation

### 1. Vérifier l'API depuis ton Mac (2 minutes)

Ces scripts n'ont pas encore pu être testés contre la vraie API, seulement contre une imitation. Commence donc par vérifier le format des réponses :

```bash
cd fortnite-market
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m fnmarket.collect --probe
```

Le script affiche les réponses brutes de l'API (la liste des îles et les chiffres de PILLARS), puis une ligne
`Lignes extraites : [...]` qui doit contenir des chiffres. Si cette liste est vide ou s'il y a une erreur,
garde ce que le script affiche : il faudra adapter `fnmarket/api.py`.

### 2. Créer le dépôt GitHub

```bash
git init && git add . && git commit -m "Fortnite market tracker"
gh repo create fortnite-market --private --source . --push
```

(ou crée le dépôt sur github.com, puis `git remote add origin …` et `git push -u origin main`)

### 3. Lancer la première collecte

Sur github.com, ouvre le dépôt, puis l'onglet **Actions**. Clique sur **Collecte quotidienne du marché Fortnite** à gauche, puis sur **Run workflow**.
Ensuite, elle tourne toute seule chaque jour à 06:17 UTC.

Si l'étape « Enregistrer les données » échoue avec une erreur de permission, va dans **Settings > Actions > General > Workflow permissions**,
coche **Read and write permissions**, puis relance.

### Dépôt privé ou public ?

- **Privé** : GitHub offre 2 000 minutes gratuites par mois, d'où la limite de 55 minutes par jour dans le workflow.
- **Public** : les minutes sont illimitées. Tu peux passer `FNM_TIME_BUDGET_MIN` à `300` et `timeout-minutes` à `340`
  dans `.github/workflows/daily.yml`, ce qui permet de couvrir le marché beaucoup plus vite. Les données sont de toute façon publiques.

## Réglages

Tous les réglages sont dans `fnmarket/config.py`. Chacun peut être changé par une variable d'environnement dans le workflow :

| Variable | Défaut | Rôle |
|---|---|---|
| `FNM_TIME_BUDGET_MIN` | 55 | Durée max de la collecte |
| `FNM_SWEEP_SIZE` | 20000 | Îles du catalogue scannées par jour |
| `FNM_ACTIVE_MIN_PLAYERS` | 50 | Seuil pour qu'une île soit « active » et suivie chaque jour |
| `FNM_CONCURRENCY` | 8 | Requêtes simultanées (en pause automatique si l'API répond 429) |

Pour suivre un mot-clé, ajoute-le dans `config/watchlist.txt`. Pour suivre une île précise, ajoute son code dans `config/seeds.txt`.

## Analyse avec Claude

Le rapport `reports/latest.md` se lit tel quel. Pour aller plus loin, ouvre le dépôt dans Claude Code et demande par exemple :
« Lis reports/latest.md et les données de data/, et dis-moi quelles niches ont progressé cette semaine avec une bonne rétention et peu de concurrence. »
