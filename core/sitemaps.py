from django.contrib.sitemaps import Sitemap
from django.urls import reverse


class PublicPagesSitemap(Sitemap):
    """Only public pages. Private pages (dashboard, wallet, vault...) are deliberately left out."""
    protocol = "https"
    changefreq = "weekly"

    PAGES = {   # url name -> priority
        "core:home": 1.0,
        "core:plans": 0.9,
        "core:services": 0.8,
        "core:about": 0.7,
        "core:contact": 0.6,
        "core:redeem_voucher": 0.7,
        "core:register": 0.6,
        "core:login": 0.5,
    }

    def items(self):
        return list(self.PAGES)

    def location(self, name):
        return reverse(name)

    def priority(self, name):
        return self.PAGES[name]
