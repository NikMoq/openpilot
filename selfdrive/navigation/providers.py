"""Routes and addresses for navd.

openpilot 1.0 asks Mapbox through comma's API. This fork has no comma account: with an own key (`diagctl nav token`,
a private file: params end up in the logs) Mapbox is asked directly, without one or when it fails - the free OSRM service.
Addresses are found by Photon, then Nominatim (both OpenStreetMap). Every answer becomes the Mapbox step format.
"""
import re

import requests

from openpilot.sunnypilot.diag.config import atomic_write, diag_root, private_dir
from openpilot.common.swaglog import cloudlog

MAPBOX_URL = "https://api.mapbox.com/directions/v5/mapbox/driving-traffic/"
OSRM_URL = "https://router.project-osrm.org/route/v1/driving/"
PHOTON_URL = "https://photon.komoot.io/api/"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
HEADERS = {"User-Agent": "openpilot-navd/1.0"}  # nothing about the device or its owner
TIMEOUT = 10
BANNER_DISTANCE = 1000  # m before the maneuver

RU = {
  'uturn': 'Развернитесь', 'sharp right': 'Резко направо', 'right': 'Направо', 'slight right': 'Правее',
  'straight': 'Прямо', 'slight left': 'Левее', 'left': 'Налево', 'sharp left': 'Резко налево',
  'roundabout': 'Круговое движение', 'exit': 'съезд', 'arrive': 'Вы на месте',
}
EN = {
  'uturn': 'Make a U-turn', 'sharp right': 'Sharp right', 'right': 'Turn right', 'slight right': 'Keep right',
  'straight': 'Straight', 'slight left': 'Keep left', 'left': 'Turn left', 'sharp left': 'Sharp left',
  'roundabout': 'Roundabout', 'exit': 'exit', 'arrive': 'You have arrived',
}

TRANSLIT = (('shch', 'щ'), ('sch', 'щ'), ('yo', 'ё'), ('zh', 'ж'), ('kh', 'х'), ('ts', 'ц'), ('ch', 'ч'), ('sh', 'ш'),
            ('yu', 'ю'), ('ya', 'я'), ('iy', 'ий'), ('yy', 'ый'), ('a', 'а'), ('b', 'б'), ('c', 'к'), ('d', 'д'), ('e', 'е'),
            ('f', 'ф'), ('g', 'г'), ('h', 'х'), ('i', 'и'), ('j', 'й'), ('k', 'к'), ('l', 'л'), ('m', 'м'), ('n', 'н'), ('o', 'о'),
            ('p', 'п'), ('q', 'к'), ('r', 'р'), ('s', 'с'), ('t', 'т'), ('u', 'у'), ('v', 'в'), ('w', 'в'), ('x', 'кс'), ('y', 'ы'),
            ('z', 'з'), ("'", 'ь'))


def token_path(root=None):
  return private_dir(root or diag_root()) / "mapbox_token"


def read_token(root=None) -> str | None:
  try:
    return token_path(root).read_text(encoding="utf-8").strip() or None
  except OSError:
    return None


def save_token(token: str | None, root=None) -> None:
  if token:
    atomic_write(token_path(root), token.strip().encode())
  else:
    token_path(root).unlink(missing_ok=True)


def _get_json(url: str, params: dict) -> dict | list:
  """The errors name no URL: it holds the key and the coordinates."""
  try:
    response = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
  except requests.exceptions.RequestException as e:
    raise OSError(type(e).__name__) from None
  if response.status_code != 200:
    raise OSError(f"HTTP {response.status_code}")
  try:
    return response.json()
  except ValueError:
    raise OSError("bad answer") from None


def _pair(point) -> str:
  return f"{point[0]:.6f},{point[1]:.6f}"


def mapbox_route(start, destination, bearing, lang: str, token: str) -> list[dict]:
  params = {'access_token': token, 'geometries': 'geojson', 'overview': 'full', 'steps': 'true',
            'banner_instructions': 'true', 'alternatives': 'false', 'language': lang}
  if bearing is not None:
    params['bearings'] = f"{bearing % 360:.0f},90;"
  routes = _get_json(MAPBOX_URL + f"{_pair(start)};{_pair(destination)}", params).get('routes')
  return routes[0]['legs'][0]['steps'] if routes else []


def maneuver_text(maneuver: dict, lang: str) -> str:
  words = RU if lang == 'ru' else EN
  kind = maneuver.get('type', '')
  if kind == 'arrive':
    return words['arrive']
  if kind in ('roundabout', 'rotary'):
    text = words['roundabout']
    return f"{text}, {words['exit']} {maneuver['exit']}" if maneuver.get('exit') else text
  return words.get(maneuver.get('modifier') or 'straight', words['straight'])


def osrm_steps(steps: list[dict], lang: str) -> list[dict]:
  """OSRM describes the maneuver at the start of a step, Mapbox banners the one at its end."""
  converted = []
  for step, following in zip(steps, [*steps[1:], None], strict=True):
    banners = []
    if following is not None:
      maneuver = following['maneuver']
      banner = {'distanceAlongGeometry': min(step['distance'], BANNER_DISTANCE) + 1,
                'primary': {'text': maneuver_text(maneuver, lang), 'type': maneuver.get('type', ''),
                            'modifier': maneuver.get('modifier', '')}}
      if following.get('name'):
        banner['secondary'] = {'text': following['name']}
      banners.append(banner)
    converted.append({'geometry': step['geometry'], 'distance': step['distance'], 'duration': step['duration'],
                      'bannerInstructions': banners})
  return converted


def osrm_route(start, destination, bearing, lang: str) -> list[dict]:
  params = {'geometries': 'geojson', 'overview': 'false', 'steps': 'true', 'alternatives': 'false'}
  if bearing is not None:
    params['bearings'] = f"{bearing % 360:.0f},90;"
  routes = _get_json(OSRM_URL + f"{_pair(start)};{_pair(destination)}", params).get('routes')
  return osrm_steps(routes[0]['legs'][0]['steps'], lang) if routes else []


def get_route(start, destination, bearing, lang: str, token: str | None) -> list[dict]:
  """Steps of the best route in the Mapbox format, [] when there is none. Raises OSError when nobody answers."""
  if token:
    try:
      if steps := mapbox_route(start, destination, bearing, lang, token):
        return steps
    except (OSError, KeyError, IndexError, TypeError, AttributeError) as e:
      cloudlog.warning(f"navd: Mapbox failed ({type(e).__name__}: {e}), asking OSRM")
  try:
    return osrm_route(start, destination, bearing, lang)
  except (KeyError, IndexError, TypeError, AttributeError) as e:
    raise OSError(f"bad OSRM answer: {type(e).__name__}") from None


def parse_coordinates(query: str) -> tuple[float, float] | None:
  """'55.7558, 37.6173' (latitude, longitude) -> (longitude, latitude)."""
  match = re.fullmatch(r"\s*(-?\d{1,2}\.\d+)\s*[,; ]\s*(-?\d{1,3}\.\d+)\s*", query)
  if match is None:
    return None
  latitude, longitude = map(float, match.groups())
  return (longitude, latitude) if abs(latitude) <= 90 and abs(longitude) <= 180 else None


def to_cyrillic(text: str) -> str:
  """The on-screen keyboard has Latin letters only."""
  text = text.lower()
  for latin, cyrillic in TRANSLIT:
    text = text.replace(latin, cyrillic)
  return text


def _photon(query: str, near) -> dict | None:
  params = {'q': query, 'limit': 1}
  if near is not None:
    params |= {'lon': round(near[0], 2), 'lat': round(near[1], 2)}
  features = _get_json(PHOTON_URL, params).get('features')
  if not features:
    return None
  longitude, latitude = features[0]['geometry']['coordinates']
  p = features[0].get('properties', {})
  name = ', '.join(dict.fromkeys(v for v in (p.get('city'), p.get('street'), p.get('housenumber'), p.get('name')) if v))
  return {'latitude': float(latitude), 'longitude': float(longitude), 'name': name or query}


def _nominatim(query: str, near) -> dict | None:
  found = _get_json(NOMINATIM_URL, {'q': query, 'format': 'jsonv2', 'limit': 1})
  if not found:
    return None
  return {'latitude': float(found[0]['lat']), 'longitude': float(found[0]['lon']), 'name': found[0].get('display_name', query)}


def find_address(query: str, near=None) -> dict | None:
  """{'latitude', 'longitude', 'name'} of an address or 'latitude, longitude', None when it is not found.
  Raises OSError when nobody answers."""
  if (point := parse_coordinates(query)) is not None:
    return {'latitude': point[1], 'longitude': point[0], 'name': query.strip()}
  queries = [query]
  if re.search('[a-zA-Z]', query):
    queries.insert(0, to_cyrillic(query))
  error, answered = None, False
  for text in queries:
    for service in (_photon, _nominatim):
      try:
        if place := service(text, near):
          return place
        answered = True
      except (OSError, KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
        error = e
  if not answered:
    raise OSError(f"address search failed: {error}")
  return None
