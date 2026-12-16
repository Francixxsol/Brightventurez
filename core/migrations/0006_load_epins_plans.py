"""Load the 66 ePins data plans into PriceTable automatically when you run `python manage.py migrate`.

Same rules as `python manage.py seed_epins_plans`: matched by network + type + ePins code, existing plans are
never overwritten or deleted, the earlier seeded plans are switched off. Skipped while running the test suite.
"""
import sys

from django.db import migrations


def load_plans(apps, schema_editor):
    if "test" in sys.argv:
        return
    from core.management.commands.seed_epins_plans import LEGACY, LEGACY_PLACEHOLDERS, NETWORK_IDS, PLANS, plan_name

    PriceTable = apps.get_model("core", "PriceTable")
    handled = set()
    for network, ptype, label, duration, code, cost, price in PLANS:
        fields = {"plan_name": plan_name(ptype, label), "network_id": NETWORK_IDS[network], "duration": duration,
                  "vtu_cost": cost, "my_price": price}
        row = PriceTable.objects.filter(network=network, plan_type=ptype, plan_code=code).first()
        if row is None:
            PriceTable.objects.create(network=network, plan_type=ptype, plan_code=code, active=True, **fields)
            continue
        handled.add(row.pk)
        if (row.network, row.plan_type, row.plan_name) in LEGACY:
            for k, v in fields.items():
                setattr(row, k, v)
            row.active = True
            row.save()
    for network, ptype, name in LEGACY:
        for row in PriceTable.objects.filter(network=network, plan_type=ptype, plan_name=name, active=True):
            if row.pk not in handled:
                row.active = False
                row.save(update_fields=["active"])
    for network, ptype, name in LEGACY_PLACEHOLDERS:
        PriceTable.objects.filter(network=network, plan_type=ptype, plan_name=name, plan_code=0, active=False).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0005_userprofile")]
    operations = [migrations.RunPython(load_plans, migrations.RunPython.noop)]
