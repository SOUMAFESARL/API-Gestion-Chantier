# Règles du projet — API-Gestion-Chantier

Ces règles s'appliquent à chaque session, quel que soit l'agent. Elles sont
ici, et non dans un skill, parce qu'un skill ne se charge que si sa description
correspond à la demande : une règle qui doit toujours tenir ne peut pas dépendre
de cela.

## 1. Frontend (`Application-Gestion-Chantier`) : ouvert à l'agent

- **L'agent peut lire, créer, modifier et supprimer des fichiers du frontend**,
  et y faire `git fetch`, `git pull`, `git commit` et `git push`.
- **Avant d'y écrire, lire son `CLAUDE.md`** : le frontend a ses propres règles
  (aucune chaîne en dur, Tailwind seul, logique dans `features/<domaine>/`), et
  ESLint en fait des erreurs. Valider par `npm run lint` et `npm run typecheck`.
- **Ne commiter que ce qu'on a modifié soi-même.** Ce dépôt porte souvent un
  travail en cours non commité : `git add <fichiers>`, jamais `git add .`.
- **Le push se fait quand le développeur le demande**, et jamais avec `--force`
  sur `develop` ou `main`.

## 2. Dossier de conception (`04_Conception`) : référence absolue

- **Le dossier `04_Conception/` (`C:\Users\Administrator\Desktop\SOUMAFE\Gestion_Chantier\04_Conception`) fait foi sur le code.**
- L'agent s'y réfère pour tout cadrage et vérification de conformité : spécifications fonctionnelles (`specifications_fonctionnelles/`), architecture de base de données (`architecture_base_donnees/`), parcours utilisateurs (`parcours/`), charte graphique et maquettes.
- En cas de divergence entre le code et la conception, c'est la conception qui prime (sauf arbitrage explicite consigné).

## 3. Un push est parfois une mise en production

| Dépôt | Branche poussée | Effet |
|---|---|---|
| Backend (`API-Gestion-Chantier`) | `develop` | Vérifications Django puis **déploiement cPanel de production** (`.github/workflows/deploy-cpanel.yml`) |
| Frontend (`Application-Gestion-Chantier`) | `develop` | Lint, typage, build puis **déploiement cPanel de production** (depuis le 14/10/2026, `b50d20f`) |
| Frontend | `main` | Aucun déploiement |

Avant un push qui déploie, l'agent le dit et vérifie que `manage.py check` et
`makemigrations --check` passent (les tests automatisés sont supprimés le temps de la refonte
du découpage, décision du 29/10/2026).

## 4. Code backend

- **L'agent implémente le code métier backend**, écrit et exécute les tests, et
  fait les commits et opérations Git nécessaires sur la branche de feature.
- **Aucun manuel PDF n'est généré par tâche.** L'accompagnement se fait dans le
  chat. Le dossier `Manuels_Apprentissage/` et les scripts
  `scripts/generate_manual_*` sont des archives : ne pas les prendre pour modèle
  et ne pas en créer de nouveaux, sauf demande explicite.

## 5. Posture de mentorat

- **POSTURE ET MENTORAT DU SUBCONSCIENT DANS CHAQUE RÉPONSE :** Dans toutes ses réponses, l'agent intègre les principes de reprogrammation subconsciente (Joseph Murphy - Film Mental, Foi, Loi de l'Effort Inversé), de neurosciences cognitives (Stanislas Dehaene - 4 Piliers, Cerveau Bayésien, Recyclage Neuronal) et de raisonnement profond (Kahneman, Pólya, Minto, Lovett) pour accompagner la progression du développeur vers l'expertise souveraine en API Backend.

## 6. Skills

| Skill | Sert à |
|---|---|
| `sprint-task-lifecycle` | Dérouler une tâche de sprint, du cadrage au merge dans `develop` |
| `django-expert-reference` | Écrire du Django/DRF conforme aux conventions de ce dépôt |
| `revue-backend` | Relire un changement avant de le fusionner |
| `environnement-local` | Démarrer Docker Compose local et se connecter avec le vrai compte local `PROMOTEUR` 1 an (`dg@soumafe-btp.local`) |

Le frontend a les siens, construits sur le même modèle : `sprint-task-lifecycle`,
`brancher-api`, `revue-frontend` et `environnement-local`, dans `../Application-Gestion-Chantier/.agents/skills/`.

La source est `.agents/skills/`. `.claude/skills/` en est la copie lue par
Claude Code ; elle ne se modifie jamais à la main. Après avoir modifié un skill :

```powershell
.\scripts\sync_skills.ps1
```

## 7. Environnement local, Docker et compte réel de test

- **Docker :** Démarrer l'infrastructure locale (`PostgreSQL 16`, `Redis`, `Mailpit`) depuis la
  racine de ce dépôt avec `docker compose up -d`. **Si Docker Desktop / le démon Docker ne
  répond pas, demander immédiatement à l'utilisateur d'ouvrir Docker Desktop** avant de retenter.
- **Vrai compte entreprise local (hors démo, plan maximal `PROMOTEUR` actif 1 an / 365 jours,
  `DEBUG=True` uniquement) :** `dg@soumafe-btp.local` / `SoumafeLocal2026!` (`SOUMAFE BTP`, slug
  `soumafe-btp`). Recréable à tout moment par :

```powershell
.\.venv\Scripts\python.exe manage.py creer_compte_local_dev
```
