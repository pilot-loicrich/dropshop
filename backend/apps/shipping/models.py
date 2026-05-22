from django.db import models


class ShippingRate(models.Model):
    """Grille tarifaire de livraison par zone géographique."""
    country_code = models.CharField(max_length=2)
    carrier = models.CharField(max_length=100)
    min_days = models.PositiveIntegerField()
    max_days = models.PositiveIntegerField()
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = [('country_code', 'carrier')]
        ordering = ['country_code']

    def __str__(self):
        return f"{self.carrier} → {self.country_code} ({self.min_days}-{self.max_days}j)"
