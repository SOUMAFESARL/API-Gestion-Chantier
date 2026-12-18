---
name: environnement-local
description: >-
  Démarrage de la plateforme CCD Digital en environnement local (Docker Compose, serveurs backend
  et frontend) et identifiants de connexion locaux (vrai compte entreprise hors démo avec
  abonnement Promoteur actif 1 an, compte démo peuplé et super-admin). À charger dès qu'une
  session doit lancer la plateforme en local ou préparer un compte local avec abonnement max.
---

# Environnement local, Docker et comptes de test

Ce guide s'applique **uniquement au poste local (`DEBUG=True`)**. Les comptes décrits ici
n'existent jamais en production.

## 1. Démarrer l'infrastructure avec Docker

Les services locaux (`db` PostgreSQL 16 sur `5432`, `redis` sur `6379`, `mailpit` sur `1025` /
`8025`) sont définis dans `docker-compose.yml` à la racine de `API-Gestion-Chantier` :

```powershell
docker compose up -d
```

- **Règle impérative si Docker ne répond pas :** Si `docker compose up -d` échoue parce que
  Docker Desktop / le démon Docker n'est pas démarré (`error during connect`, pipe absent,
  daemon not running), **arrêter immédiatement et demander à l'utilisateur d'ouvrir Docker
  Desktop** avant de retenter. Ne pas contourner ni diagnostiquer en boucle.

## 2. Identifiants de connexion locaux (hors production)

### Compte entreprise réel local (hors démo) — Plan maximal `PROMOTEUR` actif 1 an (365 jours)

Compte client local réel (distinct de `demo` / `beta`) avec abonnement `PROMOTEUR` actif pour 1 an
(projets illimités, 100 utilisateurs, 20 Go stockage, IA activée, tous les modules ouverts) :

| Champ | Valeur locale |
|---|---|
| Page de connexion | `/connexion` |
| Entreprise | `SOUMAFE BTP` (`slug: soumafe-btp`, statut `ACTIF`) |
| Email | `dg@soumafe-btp.local` |
| Mot de passe | `SoumafeLocal2026!` |
| Rôle | Directeur Général propriétaire (`DG`, `is_owner=True`) |
| Abonnement | `PROMOTEUR` (`ACTIF`, 365 jours / 1 an) |

Commande idempotente pour le créer ou réinitialiser en base locale (`DEBUG=True` obligatoire) :

```powershell
.\.venv\Scripts\python.exe manage.py creer_compte_local_dev
```

*(Après `monter_base` sur une base vierge, lancer ensuite `creer_compte_local_dev`.)*

### Autres comptes locaux utiles

| Usage | Email | Mot de passe | Remarque |
|---|---|---|---|
| Entreprise démo déjà peuplée (chantiers, stocks, rapports) | `admin@demo.ci` | `Demo1234!` | Via `monter_base --demo demo beta` |
| Back-office Super Admin (`/admin/connexion`) | `test.superviseur@ccd-digital.ci` | `Demo1234!` | Via `completer_donnees_locales` |

## 3. Lancer le backend et le frontend

```powershell
# Backend Django (API-Gestion-Chantier)
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000

# Frontend Next.js (Application-Gestion-Chantier)
npm run dev
```

- **Vigilance port `8000` :** Un autre projet local (`LOGISTIC--V`) occupe parfois le port `8000`.
  Si `/api/v1/auth/token/` renvoie un 404 HTML sans en-têtes CORS, libérer le port `8000` ou
  isoler la vérification sur un port libre (ex. `runserver 127.0.0.1:8010` + variable de session
  `$env:NEXT_PUBLIC_API_URL="http://127.0.0.1:8010"` côté frontend, sans toucher `.env.local`).
- Interface emails locale (Mailpit sous Docker) : `http://localhost:8025`.
