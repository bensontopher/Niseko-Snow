# Niseko snow tracker

Daily snow and weather for the Niseko area from Japan Meteorological Agency stations at Kutchan (176 m) and Makkari (440 m).

Live page: https://bensontopher.github.io/Niseko-Snow/

A GitHub Actions job (`.github/workflows/update.yml`) runs `update.py` every morning at 09:47 Japan time, adds the newest JMA daily values to `data.json`, and republishes the page.

Data: Japan Meteorological Agency website (processed).
