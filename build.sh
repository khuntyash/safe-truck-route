#!/usr/bin/env bash
# Render build script: build the React app, install Python packages,
# and collect static files so WhiteNoise can serve them.
set -o errexit

cd frontend
npm ci
npm run build
cd ..

pip install -r requirements.txt

cd backend
python manage.py collectstatic --no-input
python manage.py migrate --no-input
