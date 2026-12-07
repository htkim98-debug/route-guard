# Route Guard

Off-route voice and vibration alerts for bus drivers in Australia.

The driver picks a city once, enters a bus number, chooses the direction, and puts the phone in a pocket.
When the bus is more than 20 m from the route, the phone beeps, vibrates 5 times and says
"Warning. Off route…" in English. It works from any stop along the route.

## How it works

- `index.html` is the whole app (a web page; open it in Chrome on Android).
- NSW cities (Sydney, Newcastle, Central Coast, Wollongong) use official Transport for NSW timetable data,
  Victorian cities (Melbourne, Geelong, Ballarat, Bendigo) official Transport Victoria data, Queensland cities
  (Brisbane, Gold Coast, Sunshine Coast, Toowoomba, Cairns, Townsville) official Translink data, Western Australian cities (Perth, Mandurah, Bunbury, Busselton,
  Albany, Geraldton, Kalgoorlie) official Transperth / TransRegional data, South Australian cities (Adelaide,
  Murray Bridge, Victor Harbor, Mount Gambier, Whyalla, Port Augusta, Port Pirie, Port Lincoln) official Adelaide Metro data, and Canberra official Transport Canberra data
  (needs the free `ACT_API_KEY` repository secret; without it Canberra uses OpenStreetMap routes), and Tasmanian cities (Hobart, Launceston, Burnie)
  official Metro Tasmania data, and Darwin and Alice Springs official Northern Territory Government data.
  A GitHub Action downloads the bus GTFS feeds every day, `scripts/build_gtfs.py` turns them into one small
  file per bus number (`data/<state>/<city>/<bus>.json`), and the app plus data are published to GitHub Pages.
- Other cities use bus routes from OpenStreetMap (Overpass API) until their official feeds are added.

## Setup

1. Repository Settings → Secrets and variables → Actions → New repository secret:
   name `TFNSW_API_KEY`, value = your Transport for NSW Open Data API token.
2. Repository Settings → Pages → Build and deployment → Source: **GitHub Actions**.
3. Actions tab → "Build route data and publish app" → Run workflow.

The app is then at `https://<user>.github.io/route-guard/`.

## Limits

- iPhones cannot vibrate from a web page; use an Android phone.
- Keep the screen on and the page open while driving (the app has a touch lock for pocket use).

Route data: Transport for NSW (CC BY 4.0); © OpenStreetMap contributors.
