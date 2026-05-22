"""
Schedules Celery Beat — référence lisible des planifications.

Ces constantes documentent les périodicités. Le registre effectif
est dans config/celery.py (app.conf.beat_schedule).
Avec DatabaseScheduler, toutes ces valeurs sont éditables depuis
l'Admin Django → Periodic Tasks sans redéploiement.

Résumé :
  ┌─────────────────────────────────┬──────────────┬──────────────────────────┐
  │ Tâche                           │ Fréquence    │ Queue                    │
  ├─────────────────────────────────┼──────────────┼──────────────────────────┤
  │ sync_full_catalog               │ toutes 6h    │ catalog_sync             │
  │ sync_all_stocks                 │ toutes 1h    │ stock_sync               │
  │ sync_pending_orders             │ toutes 15min │ order_sync               │
  │ refresh_cj_token                │ toutes 23h   │ default                  │
  └─────────────────────────────────┴──────────────┴──────────────────────────┘
"""

CATALOG_SYNC_EVERY_HOURS = 6
STOCK_SYNC_EVERY_MINUTES = 60
ORDER_SYNC_EVERY_MINUTES = 15
TOKEN_REFRESH_EVERY_HOURS = 23
