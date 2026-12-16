import os

from django.contrib.auth import get_user_model

# Credentials come from .env (DJANGO_SUPERUSER_USERNAME / _EMAIL / _PASSWORD) - never hardcode them.
# Run with:  python manage.py shell < core/create_superuser.py
User = get_user_model()

username = os.getenv("DJANGO_SUPERUSER_USERNAME")
email = os.getenv("DJANGO_SUPERUSER_EMAIL", "")
password = os.getenv("DJANGO_SUPERUSER_PASSWORD")

if not username or not password:
    print("Set DJANGO_SUPERUSER_USERNAME and DJANGO_SUPERUSER_PASSWORD in your .env first.")
elif not User.objects.filter(username=username).exists():
    user = User(username=username, email=email, is_staff=True, is_superuser=True)
    user.set_password(password)
    user.save()
    print("Superuser created successfully!")
else:
    print("Superuser already exists.")
