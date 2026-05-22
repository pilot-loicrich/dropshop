# Guide de provisionnement AWS — Boutique Dropshipping

Toutes les étapes ci-dessous se réalisent via la Console AWS ou l'AWS CLI.  
Région cible : **eu-west-3 (Paris)**.

---

## Sommaire

1. [Prérequis](#1-prérequis)
2. [VPC & Réseau](#2-vpc--réseau)
3. [Amazon RDS — PostgreSQL 16](#3-amazon-rds--postgresql-16)
4. [Amazon ElastiCache — Redis 7](#4-amazon-elasticache--redis-7)
5. [Amazon S3 — Médias & Statiques](#5-amazon-s3--médias--statiques)
6. [Amazon CloudFront (optionnel)](#6-amazon-cloudfront-optionnel)
7. [Amazon ECR — Registres d'images Docker](#7-amazon-ecr--registres-dimages-docker)
8. [IAM — Rôles ECS](#8-iam--rôles-ecs)
9. [AWS Secrets Manager](#9-aws-secrets-manager)
10. [Amazon ECS Fargate — Cluster & Task Definitions](#10-amazon-ecs-fargate--cluster--task-definitions)
11. [Application Load Balancer & HTTPS](#11-application-load-balancer--https)
12. [Services ECS](#12-services-ecs)
13. [GitHub Secrets](#13-github-secrets)
14. [Smoke tests post-déploiement](#14-smoke-tests-post-déploiement)

---

## 1. Prérequis

| Outil | Version minimale |
|-------|-----------------|
| AWS CLI | 2.x |
| Docker Desktop | 24.x |
| Python | 3.12 |

```bash
aws configure
# AWS Access Key ID : <votre clé>
# AWS Secret Access Key : <votre secret>
# Default region name : eu-west-3
# Default output format : json
```

Vérification :

```bash
aws sts get-caller-identity
```

---

## 2. VPC & Réseau

### 2.1 Créer le VPC

Console → **VPC → Vos VPC → Créer un VPC**

| Paramètre | Valeur |
|-----------|--------|
| Nom | `dropshop-vpc` |
| Bloc CIDR IPv4 | `10.0.0.0/16` |
| Tenancy | Par défaut |

### 2.2 Sous-réseaux

Créez **4 sous-réseaux** (2 publics + 2 privés, une AZ chacun) :

| Nom | CIDR | AZ | Type |
|-----|------|----|------|
| `dropshop-public-1` | `10.0.1.0/24` | eu-west-3a | Public |
| `dropshop-public-2` | `10.0.2.0/24` | eu-west-3b | Public |
| `dropshop-private-1` | `10.0.11.0/24` | eu-west-3a | Privé |
| `dropshop-private-2` | `10.0.12.0/24` | eu-west-3b | Privé |

### 2.3 Internet Gateway & NAT Gateway

```text
VPC → Passerelles Internet → Créer et attacher à dropshop-vpc
VPC → Passerelles NAT → Créer dans dropshop-public-1 (EIP allouée automatiquement)
```

### 2.4 Tables de routage

- **Table publique** : route `0.0.0.0/0 → Internet Gateway` ; associer `dropshop-public-1/2`
- **Table privée** : route `0.0.0.0/0 → NAT Gateway` ; associer `dropshop-private-1/2`

### 2.5 Groupes de sécurité

| Nom | Entrant | Sortant |
|-----|---------|---------|
| `sg-alb` | 80 (0.0.0.0/0), 443 (0.0.0.0/0) | Tout |
| `sg-ecs` | 8000 depuis `sg-alb` | Tout |
| `sg-rds` | 5432 depuis `sg-ecs` | Aucun |
| `sg-redis` | 6379 depuis `sg-ecs` | Aucun |

---

## 3. Amazon RDS — PostgreSQL 16

Console → **RDS → Créer une base de données**

| Paramètre | Valeur |
|-----------|--------|
| Moteur | PostgreSQL 16 |
| Gabarit | Production (Multi-AZ recommandé) |
| Identifiant | `dropshop-db` |
| Nom d'utilisateur maître | `dropshipping_user` |
| Mot de passe | Générer (stocker dans Secrets Manager) |
| Classe | `db.t3.medium` (ajuster selon charge) |
| Stockage | 20 Go GP3, autoscaling activé |
| VPC | `dropshop-vpc` |
| Sous-réseaux | `dropshop-private-1`, `dropshop-private-2` |
| Groupe de sécurité | `sg-rds` |
| Accès public | Non |
| Sauvegarde automatique | 7 jours |
| Chiffrement | Activé (clé KMS AWS gérée) |

Après création, notez l'**endpoint** (`dropshop-db.xxxxxx.eu-west-3.rds.amazonaws.com`).

### 3.1 Créer la base de données initiale

```bash
# Depuis un bastion ou via aws rds-data (si Serverless v2)
psql -h <endpoint> -U dropshipping_user -c "CREATE DATABASE dropshipping_db;"
psql -h <endpoint> -U dropshipping_user -d dropshipping_db \
  -c "CREATE EXTENSION IF NOT EXISTS pg_trgm;"
psql -h <endpoint> -U dropshipping_user -d dropshipping_db \
  -c "CREATE EXTENSION IF NOT EXISTS unaccent;"
psql -h <endpoint> -U dropshipping_user -d dropshipping_db \
  -c "CREATE EXTENSION IF NOT EXISTS \"uuid-ossp\";"
```

> **Astuce** : utilisez un tunnel SSH via un bastion EC2 (`t3.nano`) dans `dropshop-public-1` si l'accès public RDS est désactivé.

---

## 4. Amazon ElastiCache — Redis 7

Console → **ElastiCache → Créer un cluster Redis**

| Paramètre | Valeur |
|-----------|--------|
| Mode | Cluster désactivé (Single-node suffit en démarrage) |
| Nom | `dropshop-redis` |
| Version Redis | 7.x |
| Type de nœud | `cache.t3.micro` |
| Réplicas | 0 (activer en prod si haute dispo requise) |
| VPC | `dropshop-vpc` |
| Sous-réseaux | `dropshop-private-1`, `dropshop-private-2` |
| Groupe de sécurité | `sg-redis` |
| Chiffrement au repos | Activé |
| Chiffrement en transit | Activé (TLS) |

Notez l'**endpoint primaire** (`dropshop-redis.xxxxx.cache.amazonaws.com:6379`).

---

## 5. Amazon S3 — Médias & Statiques

### 5.1 Créer le bucket

```bash
aws s3api create-bucket \
  --bucket dropshop-assets-prod \
  --region eu-west-3 \
  --create-bucket-configuration LocationConstraint=eu-west-3
```

### 5.2 Désactiver le blocage d'accès public (pour les fichiers publics)

Console → **S3 → dropshop-assets-prod → Autorisations → Bloquer l'accès public**  
Désactiver « Bloquer tout accès public » → Confirmer.

### 5.3 Politique du bucket

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "PublicReadGetObject",
      "Effect": "Allow",
      "Principal": "*",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::dropshop-assets-prod/*"
    }
  ]
}
```

Collez cette politique dans **Autorisations → Politique du bucket**.

### 5.4 Configuration CORS (pour le chargement depuis le navigateur)

```json
[
  {
    "AllowedHeaders": ["*"],
    "AllowedMethods": ["GET", "HEAD"],
    "AllowedOrigins": ["https://votre-domaine.com"],
    "ExposeHeaders": ["ETag"],
    "MaxAgeSeconds": 3600
  }
]
```

Console → **S3 → dropshop-assets-prod → Autorisations → CORS** → Coller le JSON.

---

## 6. Amazon CloudFront (optionnel)

Distribue les assets statiques/media depuis des PoP (points of presence) proches des utilisateurs.

Console → **CloudFront → Créer une distribution**

| Paramètre | Valeur |
|-----------|--------|
| Origine | `dropshop-assets-prod.s3.eu-west-3.amazonaws.com` |
| Protocol de viewer | Redirect HTTP to HTTPS |
| Cache policy | `CachingOptimized` |
| Compress objects | Yes |
| Nom alternatif (CNAME) | `cdn.votre-domaine.com` |
| Certificat SSL | ACM (voir §11) |

Copiez le **Domain Name** CloudFront (`dxxxx.cloudfront.net`) → valeur pour `AWS_CLOUDFRONT_DOMAIN` dans Secrets Manager.

---

## 7. Amazon ECR — Registres d'images Docker

Créez 3 dépôts :

```bash
for repo in dropshop-web dropshop-celery dropshop-nginx; do
  aws ecr create-repository \
    --repository-name "$repo" \
    --region eu-west-3 \
    --image-scanning-configuration scanOnPush=true \
    --encryption-configuration encryptionType=AES256
done
```

Notez l'**URI du registre** : `<account_id>.dkr.ecr.eu-west-3.amazonaws.com`

---

## 8. IAM — Rôles ECS

### 8.1 Rôle d'exécution (ecsTaskExecutionRole)

Permet à ECS de récupérer les images ECR et les secrets Secrets Manager.

```bash
# Créer le rôle
aws iam create-role \
  --role-name ecsTaskExecutionRole \
  --assume-role-policy-document '{
    "Version":"2012-10-17",
    "Statement":[{
      "Effect":"Allow",
      "Principal":{"Service":"ecs-tasks.amazonaws.com"},
      "Action":"sts:AssumeRole"
    }]
  }'

# Attacher la politique AWS gérée
aws iam attach-role-policy \
  --role-name ecsTaskExecutionRole \
  --policy-arn arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy

# Autoriser la lecture des secrets (ajouter inline)
aws iam put-role-policy \
  --role-name ecsTaskExecutionRole \
  --policy-name SecretsManagerRead \
  --policy-document '{
    "Version":"2012-10-17",
    "Statement":[{
      "Effect":"Allow",
      "Action":["secretsmanager:GetSecretValue","ssm:GetParameters"],
      "Resource":"arn:aws:secretsmanager:eu-west-3:<account_id>:secret:dropshop/*"
    }]
  }'
```

### 8.2 Rôle de tâche (dropshopTaskRole)

Permet aux conteneurs d'accéder à S3 en écriture.

```bash
aws iam create-role \
  --role-name dropshopTaskRole \
  --assume-role-policy-document '{
    "Version":"2012-10-17",
    "Statement":[{
      "Effect":"Allow",
      "Principal":{"Service":"ecs-tasks.amazonaws.com"},
      "Action":"sts:AssumeRole"
    }]
  }'

aws iam put-role-policy \
  --role-name dropshopTaskRole \
  --policy-name S3ReadWrite \
  --policy-document '{
    "Version":"2012-10-17",
    "Statement":[{
      "Effect":"Allow",
      "Action":["s3:GetObject","s3:PutObject","s3:DeleteObject","s3:ListBucket"],
      "Resource":[
        "arn:aws:s3:::dropshop-assets-prod",
        "arn:aws:s3:::dropshop-assets-prod/*"
      ]
    }]
  }'
```

### 8.3 Utilisateur CI/CD (GitHub Actions)

```bash
aws iam create-user --user-name github-actions-dropshop

aws iam attach-user-policy \
  --user-name github-actions-dropshop \
  --policy-arn arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryPowerUser

aws iam put-user-policy \
  --user-name github-actions-dropshop \
  --policy-name ECSDeployPolicy \
  --policy-document '{
    "Version":"2012-10-17",
    "Statement":[
      {
        "Effect":"Allow",
        "Action":["ecs:UpdateService","ecs:RunTask","ecs:DescribeTasks","ecs:DescribeServices"],
        "Resource":"*"
      },
      {
        "Effect":"Allow",
        "Action":"iam:PassRole",
        "Resource":[
          "arn:aws:iam::<account_id>:role/ecsTaskExecutionRole",
          "arn:aws:iam::<account_id>:role/dropshopTaskRole"
        ]
      }
    ]
  }'

# Créer les clés d'accès pour GitHub
aws iam create-access-key --user-name github-actions-dropshop
```

---

## 9. AWS Secrets Manager

Stockez toutes les variables sensibles sous le préfixe `dropshop/` :

```bash
aws secretsmanager create-secret \
  --name dropshop/production \
  --region eu-west-3 \
  --secret-string '{
    "SECRET_KEY":                  "générer-avec-python-secrets",
    "ALLOWED_HOSTS":               "votre-domaine.com,www.votre-domaine.com",
    "DATABASE_URL":                "postgresql://dropshipping_user:<pass>@<rds-endpoint>:5432/dropshipping_db",
    "REDIS_URL":                   "rediss://<elasticache-endpoint>:6379/0",
    "CELERY_BROKER_URL":           "rediss://<elasticache-endpoint>:6379/0",
    "CELERY_RESULT_BACKEND":       "rediss://<elasticache-endpoint>:6379/1",
    "AWS_ACCESS_KEY_ID":           "AKIA...",
    "AWS_SECRET_ACCESS_KEY":       "...",
    "AWS_STORAGE_BUCKET_NAME":     "dropshop-assets-prod",
    "AWS_S3_REGION_NAME":          "eu-west-3",
    "AWS_CLOUDFRONT_DOMAIN":       "dxxxx.cloudfront.net",
    "STRIPE_SECRET_KEY":           "sk_live_...",
    "STRIPE_WEBHOOK_SECRET":       "whsec_...",
    "PAYPAL_CLIENT_ID":            "...",
    "PAYPAL_CLIENT_SECRET":        "...",
    "PAYPAL_WEBHOOK_ID":           "...",
    "SENDGRID_API_KEY":            "SG....",
    "CJ_API_KEY":                  "...",
    "CJ_API_SECRET":               "...",
    "AFTERSHIP_API_KEY":           "...",
    "SENTRY_DSN":                  "https://xxx@sentry.io/xxx",
    "CORS_ALLOWED_ORIGINS":        "https://votre-domaine.com"
  }'
```

> Dans la Task Definition ECS, référencez chaque clé avec :
> ```json
> {"name": "SECRET_KEY", "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:SECRET_KEY::"}
> ```

---

## 10. Amazon ECS Fargate — Cluster & Task Definitions

### 10.1 Créer le cluster

```bash
aws ecs create-cluster \
  --cluster-name dropshop-cluster \
  --capacity-providers FARGATE FARGATE_SPOT \
  --region eu-west-3
```

### 10.2 Log Group CloudWatch

```bash
aws logs create-log-group \
  --log-group-name /ecs/dropshop \
  --region eu-west-3
```

### 10.3 Task Definition — Web (Django + Gunicorn)

Enregistrez le fichier `ecs/task-web.json` :

```json
{
  "family": "dropshop-web",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "512",
  "memory": "1024",
  "executionRoleArn": "arn:aws:iam::<account_id>:role/ecsTaskExecutionRole",
  "taskRoleArn":      "arn:aws:iam::<account_id>:role/dropshopTaskRole",
  "containerDefinitions": [
    {
      "name": "web",
      "image": "<account_id>.dkr.ecr.eu-west-3.amazonaws.com/dropshop-web:latest",
      "essential": true,
      "portMappings": [{"containerPort": 8000, "protocol": "tcp"}],
      "environment": [
        {"name": "DJANGO_SETTINGS_MODULE", "value": "config.settings.production"},
        {"name": "PORT", "value": "8000"}
      ],
      "secrets": [
        {"name": "SECRET_KEY",              "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:SECRET_KEY::"},
        {"name": "DATABASE_URL",            "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:DATABASE_URL::"},
        {"name": "REDIS_URL",               "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:REDIS_URL::"},
        {"name": "ALLOWED_HOSTS",           "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:ALLOWED_HOSTS::"},
        {"name": "AWS_STORAGE_BUCKET_NAME", "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:AWS_STORAGE_BUCKET_NAME::"},
        {"name": "AWS_S3_REGION_NAME",      "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:AWS_S3_REGION_NAME::"},
        {"name": "AWS_CLOUDFRONT_DOMAIN",   "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:AWS_CLOUDFRONT_DOMAIN::"},
        {"name": "STRIPE_SECRET_KEY",       "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:STRIPE_SECRET_KEY::"},
        {"name": "STRIPE_WEBHOOK_SECRET",   "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:STRIPE_WEBHOOK_SECRET::"},
        {"name": "PAYPAL_CLIENT_ID",        "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:PAYPAL_CLIENT_ID::"},
        {"name": "PAYPAL_CLIENT_SECRET",    "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:PAYPAL_CLIENT_SECRET::"},
        {"name": "PAYPAL_WEBHOOK_ID",       "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:PAYPAL_WEBHOOK_ID::"},
        {"name": "SENDGRID_API_KEY",        "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:SENDGRID_API_KEY::"},
        {"name": "CJ_API_KEY",              "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:CJ_API_KEY::"},
        {"name": "CJ_API_SECRET",           "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:CJ_API_SECRET::"},
        {"name": "SENTRY_DSN",              "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:SENTRY_DSN::"},
        {"name": "CORS_ALLOWED_ORIGINS",    "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:CORS_ALLOWED_ORIGINS::"}
      ],
      "healthCheck": {
        "command": ["CMD-SHELL", "curl -f http://localhost:8000/health/ || exit 1"],
        "interval": 30,
        "timeout": 5,
        "retries": 3,
        "startPeriod": 60
      },
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group":         "/ecs/dropshop",
          "awslogs-region":        "eu-west-3",
          "awslogs-stream-prefix": "web"
        }
      }
    }
  ]
}
```

```bash
aws ecs register-task-definition \
  --cli-input-json file://ecs/task-web.json \
  --region eu-west-3
```

### 10.4 Task Definition — Celery

Même image que web, CMD surchargée :

```json
{
  "family": "dropshop-celery",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "1024",
  "memory": "2048",
  "executionRoleArn": "arn:aws:iam::<account_id>:role/ecsTaskExecutionRole",
  "taskRoleArn":      "arn:aws:iam::<account_id>:role/dropshopTaskRole",
  "containerDefinitions": [
    {
      "name": "celery",
      "image": "<account_id>.dkr.ecr.eu-west-3.amazonaws.com/dropshop-celery:latest",
      "essential": true,
      "command": [
        "celery", "-A", "config.celery", "worker",
        "-Q", "default,catalog_sync,order_sync,stock_sync",
        "--loglevel=info", "--concurrency=4"
      ],
      "environment": [
        {"name": "DJANGO_SETTINGS_MODULE", "value": "config.settings.production"}
      ],
      "secrets": [
        {"name": "DATABASE_URL",   "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:DATABASE_URL::"},
        {"name": "REDIS_URL",      "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:REDIS_URL::"},
        {"name": "CELERY_BROKER_URL",     "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:CELERY_BROKER_URL::"},
        {"name": "CELERY_RESULT_BACKEND", "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:CELERY_RESULT_BACKEND::"},
        {"name": "CJ_API_KEY",     "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:CJ_API_KEY::"},
        {"name": "CJ_API_SECRET",  "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:CJ_API_SECRET::"},
        {"name": "SENTRY_DSN",     "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:SENTRY_DSN::"},
        {"name": "SENDGRID_API_KEY","valueFrom":"arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:SENDGRID_API_KEY::"}
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group":         "/ecs/dropshop",
          "awslogs-region":        "eu-west-3",
          "awslogs-stream-prefix": "celery"
        }
      }
    }
  ]
}
```

### 10.5 Task Definition — Migration (one-off)

```json
{
  "family": "dropshop-migrate",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "256",
  "memory": "512",
  "executionRoleArn": "arn:aws:iam::<account_id>:role/ecsTaskExecutionRole",
  "taskRoleArn":      "arn:aws:iam::<account_id>:role/dropshopTaskRole",
  "containerDefinitions": [
    {
      "name": "web",
      "image": "<account_id>.dkr.ecr.eu-west-3.amazonaws.com/dropshop-web:latest",
      "essential": true,
      "command": ["python", "manage.py", "migrate", "--noinput"],
      "environment": [
        {"name": "DJANGO_SETTINGS_MODULE", "value": "config.settings.production"}
      ],
      "secrets": [
        {"name": "DATABASE_URL", "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:DATABASE_URL::"},
        {"name": "SECRET_KEY",   "valueFrom": "arn:aws:secretsmanager:eu-west-3:<id>:secret:dropshop/production:SECRET_KEY::"}
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group":         "/ecs/dropshop",
          "awslogs-region":        "eu-west-3",
          "awslogs-stream-prefix": "migrate"
        }
      }
    }
  ]
}
```

---

## 11. Application Load Balancer & HTTPS

### 11.1 Certificat SSL — AWS Certificate Manager

```bash
aws acm request-certificate \
  --domain-name votre-domaine.com \
  --subject-alternative-names www.votre-domaine.com \
  --validation-method DNS \
  --region eu-west-3
```

Validez le certificat en ajoutant les enregistrements CNAME indiqués par ACM dans votre zone DNS.

### 11.2 Créer l'ALB

Console → **EC2 → Load Balancers → Créer un Application Load Balancer**

| Paramètre | Valeur |
|-----------|--------|
| Nom | `dropshop-alb` |
| Schéma | Accessible sur Internet |
| VPC | `dropshop-vpc` |
| Sous-réseaux | `dropshop-public-1`, `dropshop-public-2` |
| Groupes de sécurité | `sg-alb` |

### 11.3 Target Group

| Paramètre | Valeur |
|-----------|--------|
| Nom | `dropshop-tg` |
| Type | IP |
| Protocole | HTTP |
| Port | 8000 |
| Health check path | `/health/` |
| Seuil sain | 2 |
| Intervalle | 30s |

### 11.4 Listeners

| Port | Action |
|------|--------|
| 80 | Redirect → HTTPS:443 |
| 443 | Forward → `dropshop-tg` (cert ACM attaché) |

---

## 12. Services ECS

### 12.1 Service Web

Console → **ECS → dropshop-cluster → Créer un service**

| Paramètre | Valeur |
|-----------|--------|
| Type de lancement | FARGATE |
| Task Definition | `dropshop-web` (dernière révision) |
| Nom du service | `dropshop-web-service` |
| Nombre de tâches souhaitées | 2 |
| VPC | `dropshop-vpc` |
| Sous-réseaux | `dropshop-private-1`, `dropshop-private-2` |
| Groupe de sécurité | `sg-ecs` |
| IP publique | Désactivée |
| Load Balancer | `dropshop-alb` → `dropshop-tg` → port 8000 |
| Auto Scaling | Activé (min 2, max 6, CPU 60%) |

### 12.2 Service Celery

| Paramètre | Valeur |
|-----------|--------|
| Task Definition | `dropshop-celery` |
| Nom du service | `dropshop-celery-service` |
| Nombre de tâches souhaitées | 1 |
| Sous-réseaux | `dropshop-private-1`, `dropshop-private-2` |
| Groupe de sécurité | `sg-ecs` |
| Load Balancer | Aucun |

### 12.3 Service Celery Beat

Identique à Celery mais **1 seule tâche** (ne jamais scaler Beat > 1) :

```json
"command": ["celery", "-A", "config.celery", "beat",
            "--loglevel=info", "--scheduler", "django_celery_beat.schedulers.DatabaseScheduler"]
```

---

## 13. GitHub Secrets

Dans votre dépôt → **Settings → Secrets and variables → Actions → New repository secret** :

| Secret | Description |
|--------|-------------|
| `AWS_ACCESS_KEY_ID` | Clé d'accès de l'utilisateur `github-actions-dropshop` |
| `AWS_SECRET_ACCESS_KEY` | Secret de l'utilisateur CI/CD |
| `AWS_REGION` | `eu-west-3` |
| `ECR_REGISTRY` | `<account_id>.dkr.ecr.eu-west-3.amazonaws.com` |
| `ECR_REPO_WEB` | `dropshop-web` |
| `ECR_REPO_CELERY` | `dropshop-celery` |
| `ECR_REPO_NGINX` | `dropshop-nginx` |
| `ECS_CLUSTER` | `dropshop-cluster` |
| `ECS_SERVICE_WEB` | `dropshop-web-service` |
| `ECS_SERVICE_CELERY` | `dropshop-celery-service` |
| `ECS_TASK_MIGRATE` | `dropshop-migrate` |
| `ECS_SUBNET_IDS` | `subnet-aaa,subnet-bbb` (IDs des sous-réseaux privés) |
| `ECS_SG_ID` | `sg-xxxxxxxxxx` (ID de `sg-ecs`) |

---

## 14. Smoke tests post-déploiement

Après le premier déploiement réussi :

```bash
# 1. Health check
curl -I https://votre-domaine.com/health/

# 2. Page d'accueil (cache 5 min attendu)
curl -I https://votre-domaine.com/produits/

# 3. Sitemap
curl -I https://votre-domaine.com/sitemap.xml

# 4. Robots.txt
curl https://votre-domaine.com/robots.txt

# 5. Headers sécurité (HSTS, CSP, X-Frame-Options)
curl -I https://votre-domaine.com/ | grep -E "Strict-Transport|X-Frame|X-Content"

# 6. Vérifier les migrations ECS (CloudWatch Logs)
aws logs filter-log-events \
  --log-group-name /ecs/dropshop \
  --log-stream-name-prefix migrate \
  --region eu-west-3 \
  --query 'events[].message'
```

---

## Architecture résumée

```
Internet
   │
   ▼
[ALB — sg-alb]  (ports 80 → redirect HTTPS, 443 → forward)
   │
   ▼ HTTPS interne (port 8000)
[ECS Fargate Web × 2]  (sous-réseaux privés, sg-ecs)
   │
   ├─► [RDS PostgreSQL 16]   (sg-rds, sous-réseaux privés)
   ├─► [ElastiCache Redis 7]  (sg-redis, sous-réseaux privés)
   └─► [S3 + CloudFront]      (accès via rôle IAM, HTTPS)

[ECS Fargate Celery × 1]  ──► même RDS + Redis
[ECS Fargate Beat × 1]    ──► même RDS + Redis (scheduler)

Logs → CloudWatch Logs (/ecs/dropshop)
Erreurs → Sentry (SENTRY_DSN)
Assets → S3 → CloudFront → navigateur
```
