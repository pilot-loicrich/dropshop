from django.conf import settings
from django.views.decorators.cache import cache_page
from django.views.generic import TemplateView


class RobotsTxtView(TemplateView):
    """
    Génère robots.txt dynamiquement.
    Mis en cache 1 heure côté Django + Nginx (voir nginx.conf).
    """
    template_name = 'seo/robots.txt'
    content_type  = 'text/plain'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['sitemap_url'] = f"{settings.SITE_URL.rstrip('/')}/sitemap.xml"
        context['site_url']    = settings.SITE_URL.rstrip('/')
        return context
