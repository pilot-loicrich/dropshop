import os
from celery import Celery
from celery.schedules import crontab

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.development')

app = Celery('dropshipping')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks(['workers'])

# ── Schedules par défaut ──────────────────────────────────────────────────────
# Le DatabaseScheduler de celery-beat peut écraser ces valeurs depuis l'Admin.
app.conf.beat_schedule = {

    # Sync complet du catalogue CJ toutes les 6 heures
    'sync-full-catalog': {
        'task': 'workers.sync_catalog.sync_full_catalog',
        'schedule': crontab(minute=0, hour='*/6'),
        'options': {'queue': 'catalog_sync'},
    },

    # Mise à jour des stocks toutes les heures (à la demie pour éviter la contention)
    'sync-all-stocks': {
        'task': 'workers.sync_stock.sync_all_stocks',
        'schedule': crontab(minute=30),
        'options': {'queue': 'stock_sync'},
    },

    # Soumission des commandes payées au fournisseur toutes les 15 min
    'sync-pending-orders': {
        'task': 'workers.sync_orders.sync_pending_orders',
        'schedule': crontab(minute='*/15'),
        'options': {'queue': 'order_sync'},
    },

    # Rafraîchissement préventif du token CJ (expire à 24h, on renouvelle à 23h)
    'refresh-cj-token': {
        'task': 'workers.sync_catalog.refresh_cj_token',
        'schedule': crontab(minute=0, hour='*/23'),
        'options': {'queue': 'default'},
    },
}
