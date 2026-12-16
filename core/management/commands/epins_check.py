"""
Find out exactly what ePins answers, without buying anything.

    python manage.py epins_check

For each base URL it sends a deliberately INVALID data request (plan 0, dummy phone) and an invalid airtime
request (amount 0), so nothing can be delivered or charged, and prints the HTTP status and raw reply.
A healthy account answers with JSON containing a "code" (e.g. 105/107/108/303); 103 = wrong key,
304 = API access not enabled; an empty HTTP 500 means that URL is not a working endpoint.
Add --base https://... to try another base URL.
"""
import json

import requests
from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Probe the ePins API (no purchase is made) and print the raw responses."

    def add_arguments(self, parser):
        parser.add_argument("--base", action="append", help="Extra base URL to try (repeatable).")

    def show(self, label, resp):
        body = (resp.text or "")[:400].replace("\n", " ")
        self.stdout.write(f"  {label}: HTTP {resp.status_code} | {body or '<empty body>'}")

    def handle(self, *args, **opts):
        key = getattr(settings, "VTU_API_KEY", "")
        configured = getattr(settings, "VTU_BASE_URL", "").rstrip("/")
        bases = [configured, "https://api.epins.com.ng/sandbox", "https://api.epins.com.ng/v3/autho"] + (opts["base"] or [])
        seen = []
        for b in bases:
            b = b.rstrip("/")
            if b and b not in seen:
                seen.append(b)
        self.stdout.write(f"Key loaded: {'yes (%d chars)' % len(key) if key else 'NO - VTU_API_KEY is empty'}")
        self.stdout.write(f"Configured base URL: {configured}")
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        try:
            self.show("GET https://api.epins.com.ng/core", requests.get("https://api.epins.com.ng/core", headers=headers, timeout=20))
        except requests.RequestException as exc:
            self.stdout.write(f"  core lookup failed: {exc}")
        for b in seen:
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{b}"))
            probes = [
                ("data    ", f"{b}/data/", {"networkId": "01", "MobileNumber": "08000000000", "DataPlan": 0, "ref": "CHECK-DATA-0001"}),
                ("airtime ", f"{b}/airtime/", {"network": "mtn", "phone": "08000000000", "amount": 0, "ref": "CHECK-AIRTIME-0001"}),
            ]
            for label, url, payload in probes:
                try:
                    self.show(label + url.replace(b, ""), requests.post(url, json=payload, headers=headers, timeout=20))
                except requests.RequestException as exc:
                    self.stdout.write(f"  {label}: request failed: {exc}")
