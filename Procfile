release: python manage.py migrate --noinput
web: daphne sac_base.asgi:application --port $PORT --bind 0.0.0.0
