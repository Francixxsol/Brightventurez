"""
Load the ePins data plans (provider codes, your cost and your selling prices) into PriceTable.

These are the plans Buy Data, Buy Data Voucher, the public Plans page and voucher redemption all read,
so after running this everything shows the same plan, the same price and sends the same code.

Safe by design:
  * Plans are identified by network + plan type + ePins code, so re-running never creates duplicates.
  * Plans you already have are left exactly as you edited them (use --update to refresh them).
  * Plans from the earlier seed (older codes/prices) are switched OFF, not deleted, so vouchers that were
    already sold from them still redeem exactly the plan that was bought. Use --keep-old to skip this.
  * Only the two empty "Special N450" placeholder rows from the earlier seed (code 0, inactive) are removed.

Usage:
    python manage.py seed_epins_plans              # add missing plans, retire the older seeded ones
    python manage.py seed_epins_plans --dry-run    # show what would happen, change nothing
    python manage.py seed_epins_plans --update     # also refresh name/validity/cost/price of existing plans
    python manage.py seed_epins_plans --keep-old   # do not switch off the earlier seeded plans
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import PriceTable

NETWORK_IDS = {"MTN": 1, "GLO": 2, "9MOBILE": 3, "AIRTEL": 4}

# Shown at the end of the plan name so a voucher is never ambiguous (a "1GB" voucher is SME or Special or Corporate).
TYPE_TAGS = {"SME": "SME", "CG": "Corporate", "SPECIAL": "Special"}

VARIES = "Varies"   # validity was not given for these plans - edit it in the admin once known

# (network, plan_type, size/label, validity, ePins code, your cost, your selling price)
PLANS = [
    # ---------------- MTN ----------------
    ("MTN", "SPECIAL", "1GB", "1 day", 1681, 220, 250),
    ("MTN", "SPECIAL", "1GB", "7 days", 1631, 390, 420),
    ("MTN", "SPECIAL", "1GB", "30 days", 1672, 565, 600),
    ("MTN", "SPECIAL", "2GB", "7 days", 1679, 775, 820),
    ("MTN", "SPECIAL", "2GB", "30 days", 1643, 850, 900),
    ("MTN", "SPECIAL", "3GB", "1 day", 1675, 630, 670),
    ("MTN", "SPECIAL", "3GB", "7 days", 1680, 1180, 1220),
    ("MTN", "SPECIAL", "5.5GB", "2 days", 1677, 1470, 1500),
    ("MTN", "SPECIAL", "25GB", "30 days", 1645, 9000, 9100),

    ("MTN", "SME", "500MB", "7 days", 1685, 290, 330),
    ("MTN", "SME", "1GB", "1 day", 1678, 260, 290),
    ("MTN", "SME", "1GB", "7 days", 1670, 390, 425),
    ("MTN", "SME", "2GB", "1 day", 1674, 430, 490),
    ("MTN", "SME", "2GB", "7 days", 1684, 770, 810),
    ("MTN", "SME", "3GB", "7 days", 1683, 1100, 1150),
    ("MTN", "SME", "5GB", "14 days", 1682, 1200, 1275),

    ("MTN", "CG", "1.5GB", "2 days", 1538, 591, 641),
    ("MTN", "CG", "2GB", "30 days", 59, 850, 900),
    ("MTN", "CG", "3GB", "30 days", 1632, 1300, 1375),
    ("MTN", "CG", "3.2GB", "2 days", 1541, 980, 1030),
    ("MTN", "CG", "5GB", "30 days", 61, 1700, 1765),
    ("MTN", "CG", "5GB", "30 days", 1536, 2050, 2100),
    ("MTN", "CG", "20GB", "30 days", 1607, 7500, 7575),
    ("MTN", "CG", "75GB", "30 days", 1609, 18000, 18100),

    # ---------------- GLO ----------------
    ("GLO", "SPECIAL", "1GB", "3 days", 1546, 289, 329),
    ("GLO", "SPECIAL", "2GB", "30 days", 1547, 970, 1000),
    ("GLO", "SPECIAL", "3GB", "3 days", 1548, 874, 900),
    ("GLO", "SPECIAL", "5GB", "3 days", 1550, 1455, 1500),
    ("GLO", "SPECIAL", "6GB", VARIES, 1465, 1500, 1575),

    ("GLO", "SME", "200MB", "14 days", 93, 95, 145),
    ("GLO", "SME", "500MB", "30 days", 94, 215, 245),
    ("GLO", "SME", "750MB", "30 days", 429, 197, 237),
    ("GLO", "SME", "2GB Camp-Boost", VARIES, 1483, 500, 550),
    ("GLO", "SME", "4.2GB Camp-Boost", VARIES, 1484, 1000, 1050),
    ("GLO", "SME", "18GB", VARIES, 1458, 5000, 5075),

    ("GLO", "CG", "1GB", "30 days", 95, 430, 470),
    ("GLO", "CG", "2GB", "30 days", 96, 860, 895),
    ("GLO", "CG", "3GB", "30 days", 97, 1290, 1330),
    ("GLO", "CG", "5GB", "30 days", 98, 2150, 2200),
    ("GLO", "CG", "10GB", "30 days", 99, 4300, 4375),

    # ---------------- AIRTEL ----------------
    ("AIRTEL", "SPECIAL", "1GB Social", VARIES, 1518, 300, 330),
    ("AIRTEL", "SPECIAL", "1.5GB Social", VARIES, 1531, 500, 545),
    ("AIRTEL", "SPECIAL", "500MB", "30 days", 86, 425, 475),
    ("AIRTEL", "SPECIAL", "3GB", "30 days", 1494, 2000, 2055),

    ("AIRTEL", "SME", "250MB Night", VARIES, 1487, 50, 70),
    ("AIRTEL", "SME", "200MB Social", VARIES, 1488, 100, 145),
    ("AIRTEL", "SME", "6GB", "30 days", 1495, 3000, 3045),
    ("AIRTEL", "SME", "10GB", "30 days", 1496, 4000, 4045),

    ("AIRTEL", "CG", "2GB", "30 days", 1520, 1500, 1555),
    ("AIRTEL", "CG", "4GB", "30 days", 1505, 2500, 2555),
    ("AIRTEL", "CG", "8.5GB", "30 days", 1511, 3000, 3055),
    ("AIRTEL", "CG", "18GB", "30 days", 1515, 6000, 6065),
    ("AIRTEL", "CG", "35GB", "30 days", 1499, 10000, 10100),

    # ---------------- 9MOBILE ----------------
    ("9MOBILE", "SPECIAL", "1.5GB", VARIES, 412, 450, 500),
    ("9MOBILE", "SPECIAL", "650MB", "14 days", 843, 600, 645),
    ("9MOBILE", "SPECIAL", "2.4GB", "30 days", 830, 2000, 2055),
    ("9MOBILE", "SPECIAL", "5.1GB", "30 days", 829, 4000, 4067),

    ("9MOBILE", "SME", "1.6GB", "30 days", 103, 500, 545),
    ("9MOBILE", "SME", "2.3GB", "30 days", 105, 700, 745),
    ("9MOBILE", "SME", "3.3GB", "30 days", 107, 1000, 1065),
    ("9MOBILE", "SME", "10GB", "30 days", 112, 3050, 3100),

    ("9MOBILE", "CG", "1GB", "30 days", 122, 285, 350),
    ("9MOBILE", "CG", "2GB", "30 days", 124, 570, 610),
    ("9MOBILE", "CG", "3GB", "30 days", 126, 855, 900),
    ("9MOBILE", "CG", "5GB", "30 days", 125, 1425, 1480),
    ("9MOBILE", "CG", "10GB", "30 days", 128, 2850, 2900),
]

# Plans created by the earlier seed (older codes/prices). Identified by exact (network, type, name).
LEGACY = {
    ("MTN", "CG_LITE", "1GB (CG_LITE) - 30 Days"), ("MTN", "CG_LITE", "2 GB (CG_LITE) - 30 Days"),
    ("MTN", "CG_LITE", "3 GB (CG_LITE) - 30 Days"), ("MTN", "CG_LITE", "5GB (CG_LITE)"),
    ("MTN", "CG_LITE", "10 GB (CG_LITE) - 30 Days"),
    ("MTN", "SME", "1GB (SME) - 30days"), ("MTN", "SME", "500MB (SME) - 30days"), ("MTN", "SME", "2GB (SME) - 30days"),
    ("MTN", "SME", "3 GB (SME) - 30days"), ("MTN", "SME", "5GB (SME) - 30days"), ("MTN", "SME", "20GB (SME) - 7 days"),
    ("MTN", "GIFTING", "500MB (GIFTING) - 7days"), ("MTN", "GIFTING", "1GB (GIFTING) - 30days"),
    ("MTN", "GIFTING", "2GB (GIFTING) - 30days"), ("MTN", "GIFTING", "3GB (GIFTING) - 30days"),
    ("MTN", "GIFTING", "5GB (GIFTING) - 30days"),
    ("AIRTEL", "CG", "500MB (CG) - 30days"),
    ("GLO", "CG", "200MB (CG) - 14days"), ("GLO", "CG", "500MB (CG) - 30days"), ("GLO", "CG", "1GB (CG) - 30days"),
    ("GLO", "CG", "2GB (CG) - 30days"), ("GLO", "CG", "3GB (CG) - 30days"), ("GLO", "CG", "5GB (CG) - 30days"),
    ("GLO", "CG", "10GB (CG) - 30days"),
}
LEGACY_PLACEHOLDERS = {
    ("MTN", "SPECIAL", "500MB (Special) - 7days"),
    ("GLO", "SPECIAL", "1GB (Special) - 7days"),
}


def plan_name(plan_type, label):
    return f"{label} {TYPE_TAGS[plan_type]}"


def validate_plans():
    """Catch typos before anything is saved: a plan must sell for more than it costs, and codes can't repeat."""
    seen = set()
    for network, ptype, label, duration, code, cost, price in PLANS:
        if network not in NETWORK_IDS or ptype not in TYPE_TAGS:
            raise CommandError(f"Unknown network/type for {network} {ptype} {label}")
        if price <= cost:
            raise CommandError(f"{network} {label} ({code}): selling price N{price} must be higher than cost N{cost}")
        if (network, ptype, code) in seen:
            raise CommandError(f"Duplicate ePins code {code} for {network} {ptype}")
        seen.add((network, ptype, code))


class Command(BaseCommand):
    help = "Add the ePins data plans to PriceTable (adds and switches off old seeded plans; never deletes real plans)."

    def add_arguments(self, parser):
        parser.add_argument("--update", action="store_true", help="Refresh name/validity/cost/price of plans that already exist.")
        parser.add_argument("--dry-run", action="store_true", help="Show what would change without saving.")
        parser.add_argument("--keep-old", action="store_true", help="Do not switch off plans from the earlier seed.")

    @transaction.atomic
    def handle(self, *args, **opts):
        validate_plans()
        dry = opts["dry_run"]
        created = updated = unchanged = retired = removed = 0
        handled = set()

        for network, ptype, label, duration, code, cost, price in PLANS:
            fields = {
                "plan_name": plan_name(ptype, label),
                "network_id": NETWORK_IDS[network],
                "duration": duration,
                "vtu_cost": cost,
                "my_price": price,
            }
            row = PriceTable.objects.filter(network=network, plan_type=ptype, plan_code=code).first()
            if row is None:
                created += 1
                if not dry:
                    PriceTable.objects.create(network=network, plan_type=ptype, plan_code=code, active=True, **fields)
                continue
            handled.add(row.pk)
            owned_by_old_seed = (row.network, row.plan_type, row.plan_name) in LEGACY
            if opts["update"] or owned_by_old_seed:
                updated += 1
                if not dry:
                    for k, v in fields.items():
                        setattr(row, k, v)
                    if owned_by_old_seed:
                        row.active = True       # same code, now with the correct name/price
                    row.save()
            else:
                unchanged += 1

        if not opts["keep_old"]:
            for network, ptype, name in LEGACY:
                for row in PriceTable.objects.filter(network=network, plan_type=ptype, plan_name=name, active=True):
                    if row.pk in handled:
                        continue
                    retired += 1
                    if not dry:
                        row.active = False
                        row.save(update_fields=["active"])

        for network, ptype, name in LEGACY_PLACEHOLDERS:
            qs = PriceTable.objects.filter(network=network, plan_type=ptype, plan_name=name, plan_code=0, active=False)
            removed += qs.count()
            if not dry:
                qs.delete()

        prefix = "[dry run] " if dry else ""
        self.stdout.write(self.style.SUCCESS(
            f"{prefix}Plans added: {created} | updated: {updated} | unchanged: {unchanged} | "
            f"older seeded plans switched off: {retired} | empty placeholders removed: {removed}"))
        self.stdout.write(f"{prefix}Total plans in this list: {len(PLANS)}")
        self.stdout.write(self.style.WARNING(
            f"Plans with unknown validity are shown as '{VARIES}'. Edit them in the admin when you know the real validity."))
