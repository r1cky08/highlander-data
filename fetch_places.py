#!/usr/bin/env python3
"""
Builds the offline place search index for Colorado from OpenStreetMap:
stores, restaurants, gas stations, parks, hospitals, hotels, towns and so on.

Source: Geofabrik's daily Colorado extract (the same file the street map uses)
  https://download.geofabrik.de/north-america/us/colorado.html
  Map data (c) OpenStreetMap contributors, available under the Open Database License.

Output: assets/places/places.json
  {"v": 1,
   "cats":   ["Gas station", "Grocery", ...],
   "cities": ["", "Pueblo", "Colorado Springs", ...],
   "p": [[name, cat_index, lat*1e5, lon*1e5, "1234 Main St", city_index, ethanol_free?], ...]}
The 7th item is only there for stations with ethanol-free gas: the octane grades ("87 91") or "yes".
Ethanol-free data (c) pure-gas.org, CC BY-NC 4.0.

Only named places are kept. Street addresses are not indexed; the launcher hands
anything it can't find to Google Maps instead.

Usage: python3 tools/fetch_places.py [output_dir] [input.osm.pbf]
"""
import html, json, math, os, re, sys, time, urllib.request
import xml.etree.ElementTree as ET

import osmium
from shapely import wkb

BBOX = dict(west=-109.3, east=-101.8, south=36.8, north=41.2)
PBF_URL = 'https://download.geofabrik.de/north-america/us/colorado-latest.osm.pbf'
KEYS = ('shop', 'amenity', 'tourism', 'leisure', 'office', 'healthcare', 'craft', 'place', 'aeroway', 'natural')

# Values worth searching for, per key. None = every value of that key.
KEEP = {
    'shop': None, 'craft': None, 'office': None, 'healthcare': None,
    'amenity': {'fuel', 'restaurant', 'fast_food', 'cafe', 'bar', 'pub', 'pharmacy', 'hospital', 'clinic', 'doctors',
                'dentist', 'veterinary', 'bank', 'post_office', 'library', 'school', 'college', 'university',
                'place_of_worship', 'police', 'fire_station', 'townhall', 'courthouse', 'cinema', 'theatre',
                'charging_station', 'car_wash', 'car_rental', 'ice_cream', 'community_centre', 'marketplace',
                'parking', 'bus_station', 'kindergarten', 'childcare', 'arts_centre', 'events_venue', 'nightclub',
                'food_court', 'biergarten', 'social_facility', 'recycling', 'animal_shelter', 'atm', 'casino'},
    'tourism': {'hotel', 'motel', 'hostel', 'guest_house', 'camp_site', 'caravan_site', 'museum', 'attraction',
                'viewpoint', 'zoo', 'theme_park', 'information', 'gallery', 'aquarium', 'picnic_site'},
    'leisure': {'park', 'golf_course', 'sports_centre', 'stadium', 'fitness_centre', 'swimming_pool', 'nature_reserve',
                'playground', 'pitch', 'ice_rink', 'water_park', 'marina', 'dog_park', 'bowling_alley', 'trampoline_park'},
    'place': {'city', 'town', 'village', 'hamlet', 'suburb', 'neighbourhood', 'locality'},
    'aeroway': {'aerodrome'},
    'natural': {'peak'},
}
LABEL = {
    'fuel': 'Gas station', 'fast_food': 'Fast food', 'supermarket': 'Grocery store', 'convenience': 'Convenience store',
    'doityourself': 'Hardware store', 'hardware': 'Hardware store', 'car_repair': 'Auto repair', 'car_parts': 'Auto parts',
    'place_of_worship': 'Church / place of worship', 'charging_station': 'EV charging', 'department_store': 'Department store',
    'mobile_phone': 'Phone store', 'hairdresser': 'Hair salon', 'beauty': 'Beauty salon', 'alcohol': 'Liquor store',
    'clothes': 'Clothing store', 'shoes': 'Shoe store', 'pet': 'Pet store', 'furniture': 'Furniture store',
    'electronics': 'Electronics store', 'sports': 'Sporting goods', 'outdoor': 'Outdoor gear', 'variety_store': 'Discount store',
    'gift': 'Gift shop', 'books': 'Bookstore', 'bakery': 'Bakery', 'butcher': 'Butcher', 'florist': 'Florist',
    'tyres': 'Tire shop', 'car': 'Car dealer', 'mall': 'Mall', 'optician': 'Optician', 'dry_cleaning': 'Dry cleaner',
    'laundry': 'Laundromat', 'cannabis': 'Dispensary', 'tobacco': 'Smoke shop', 'jewelry': 'Jewelry store',
    'doctors': 'Doctor', 'dentist': 'Dentist', 'veterinary': 'Vet', 'post_office': 'Post office', 'townhall': 'Town hall',
    'fire_station': 'Fire station', 'police': 'Police', 'car_wash': 'Car wash', 'car_rental': 'Car rental',
    'ice_cream': 'Ice cream', 'community_centre': 'Community center', 'bus_station': 'Bus station', 'atm': 'ATM',
    'guest_house': 'Guest house', 'camp_site': 'Campground', 'caravan_site': 'RV park', 'theme_park': 'Theme park',
    'picnic_site': 'Picnic area', 'golf_course': 'Golf course', 'sports_centre': 'Sports center',
    'fitness_centre': 'Gym', 'swimming_pool': 'Pool', 'nature_reserve': 'Nature reserve', 'ice_rink': 'Ice rink',
    'water_park': 'Water park', 'dog_park': 'Dog park', 'bowling_alley': 'Bowling', 'aerodrome': 'Airport',
    'peak': 'Mountain peak', 'city': 'City', 'town': 'Town', 'village': 'Village', 'hamlet': 'Community',
    'suburb': 'Neighborhood', 'neighbourhood': 'Neighborhood', 'locality': 'Place', 'arts_centre': 'Arts center',
    'events_venue': 'Event venue', 'food_court': 'Food court', 'social_facility': 'Social services',
    'animal_shelter': 'Animal shelter', 'trampoline_park': 'Trampoline park', 'estate_agent': 'Real estate office',
    'insurance': 'Insurance', 'government': 'Government office', 'lawyer': 'Lawyer', 'accountant': 'Accountant',
}


def label(key, value):
    if value in LABEL:
        return LABEL[value]
    if value in ('yes', ''):
        return {'shop': 'Store', 'office': 'Office', 'craft': 'Business', 'healthcare': 'Health care'}.get(key, key.title())
    return value.replace('_', ' ').replace(';', ', ').capitalize()


def classify(tags):
    if tags.get('amenity') == 'fuel':   # a station with a store is still a gas station
        return 'Gas station'
    for k in KEYS:
        v = tags.get(k)
        if v is None:
            continue
        allowed = KEEP.get(k)
        if allowed is None or v in allowed:
            return label(k, v)
    return None


def download(path):
    if os.path.exists(path):
        return
    print('downloading', PBF_URL)
    urllib.request.urlretrieve(PBF_URL, path + '.part')
    os.replace(path + '.part', path)


# Ethanol-free stations: pure-gas.org's list, licensed CC BY-NC 4.0 (personal, non-commercial use, with credit).
E0_URL = 'https://www.pure-gas.org/download/pure-gas.kml'


def dist_m(a_lat, a_lon, b_lat, b_lon):
    return math.hypot((a_lat - b_lat) * 111320, (a_lon - b_lon) * 111320 * math.cos(math.radians(a_lat)))


def words(name):
    skip = {'gas', 'station', 'the', 'and', 'stop', 'store', 'market', 'mart', 'fuel'}
    return {w for w in re.findall(r'[a-z]+', name.lower().replace("'", '')) if len(w) > 2 and w not in skip}


def parse_e0(data):
    """Colorado stations from the KML: dicts of name, lat, lon, addr, city, grades."""
    out = []
    for pm in ET.fromstring(data).iter():
        if not pm.tag.endswith('Placemark'):
            continue
        f = {c.tag.split('}')[-1]: (c.text or '') for c in pm.iter()}
        try:
            lon, lat = [float(x) for x in f['coordinates'].strip().split(',')[:2]]
        except (KeyError, ValueError):
            continue
        if not (BBOX['south'] <= lat <= BBOX['north'] and BBOX['west'] <= lon <= BBOX['east']):
            continue
        parts = [p.strip() for p in html.unescape(f.get('description', '')).split(';')]
        where = [p.strip() for p in parts[0].split(',')]
        if len(where) < 2 or where[-1] != 'CO':
            continue
        fuel = next((p for p in parts if p.lower().startswith('ethanol-free')), '')
        grades = re.search(r'((?:\s+\d{2,3})+)\s*$', fuel)
        out.append({'name': html.unescape(f.get('name', '')).strip()[:80], 'lat': lat, 'lon': lon,
                    'addr': ', '.join(where[:-2])[:60], 'city': where[-2],
                    'grades': ' '.join(grades.group(1).split()) if grades else 'yes'})
    return [s for s in out if s['name']]


def merge_e0(rows, stations, cats, cities, idx):
    """Mark the gas station each listed spot belongs to; add the ones the map doesn't have."""
    gas = idx(cats, 'Gas station')
    pumps = [r for r in rows if r[1] == gas]
    pairs = []
    for si, s in enumerate(stations):
        for r in pumps:
            d = dist_m(s['lat'], s['lon'], r[2] / 1e5, r[3] / 1e5)
            same = bool(words(s['name']) & words(r[0]))
            if d <= (600 if same else 120):   # the list's spots are often estimated from the street address
                pairs.append((not same, d, si, id(r), r))
    done_s, done_r = set(), set()
    for _, _, si, rid, r in sorted(pairs, key=lambda p: p[:3]):
        if si in done_s or rid in done_r:
            continue
        done_s.add(si)
        done_r.add(rid)
        r[6:] = [stations[si]['grades']]
    for si, s in enumerate(stations):
        if si not in done_s:
            rows.append([s['name'], gas, round(s['lat'] * 1e5), round(s['lon'] * 1e5), s['addr'], idx(cities, s['city']), s['grades']])
    return len(done_s), len(stations) - len(done_s)


def add_ethanol_free(rows, cats, cities, idx):
    try:
        req = urllib.request.Request(E0_URL, headers={'User-Agent': 'highlander-launcher build (personal use)'})
        stations = parse_e0(urllib.request.urlopen(req, timeout=90).read())
        matched, added = merge_e0(rows, stations, cats, cities, idx)
        print('ethanol-free: %d Colorado stations, %d matched, %d added' % (len(stations), matched, added))
    except Exception as e:   # the rest of the place list is still good without it
        print('::warning::ethanol-free list not added: %s' % e)


def add_extras(rows, cats, cities, idx, path):
    """Places the map is missing, listed by hand in extra_places.json. Skipped once the map has them."""
    with open(path, encoding='utf-8') as f:
        extras = json.load(f)
    added = 0
    for x in extras:
        cat = idx(cats, x['cat'])
        near = [r for r in rows if r[1] == cat and dist_m(x['lat'], x['lon'], r[2] / 1e5, r[3] / 1e5) <= 150
                and words(x['name']) & words(r[0])]
        if near:
            if x.get('e0'):
                near[0][6:] = [x['e0']]
            continue
        rows.append([x['name'], cat, round(x['lat'] * 1e5), round(x['lon'] * 1e5), x.get('addr', ''), idx(cities, x.get('city', ''))]
                    + ([x['e0']] if x.get('e0') else []))
        added += 1
    print('hand-added places: %d of %d (the rest are on the map)' % (added, len(extras)))


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else 'app/src/main/assets/places'
    pbf = sys.argv[2] if len(sys.argv) > 2 else '/tmp/colorado-latest.osm.pbf'
    download(pbf)
    os.makedirs(out_dir, exist_ok=True)
    fab = osmium.geom.WKBFactory()
    cats, cities, rows, seen, unnamed = {}, {'': 0}, [], {}, []

    def idx(table, value):
        if value not in table:
            table[value] = len(table)
        return table[value]

    def add(tags, lat, lon):
        if not (BBOX['south'] <= lat <= BBOX['north'] and BBOX['west'] <= lon <= BBOX['east']):
            return
        name = tags.get('name') or tags.get('brand')
        if not name and tags.get('amenity') == 'fuel':   # keep stations the map has without a name
            name = tags.get('operator') or 'Gas station'
            unnamed.append(1)
        cat = classify(tags)
        if not name or not cat:
            return
        name = name.strip()[:80]
        key = (name.lower(), round(lat, 3), round(lon, 3))   # same place mapped as a point and a building
        if key in seen:
            if tags.get('amenity') == 'fuel':
                seen[key][1] = idx(cats, cat)
            row = seen[key]
        else:
            row = None
        addr = ''
        if tags.get('addr:housenumber') and tags.get('addr:street'):
            addr = tags.get('addr:housenumber') + ' ' + tags.get('addr:street')
        city = (tags.get('addr:city') or '').strip()
        if row is None:
            row = seen[key] = [name, idx(cats, cat), round(lat * 1e5), round(lon * 1e5), addr[:60], idx(cities, city)]
            rows.append(row)
        if 'yes' in (tags.get('fuel:ethanol_free'), tags.get('fuel:e0')):
            row[6:] = ['yes']

    fp = (osmium.FileProcessor(pbf)
          .with_locations()
          .with_areas(osmium.filter.KeyFilter(*KEYS))
          .with_filter(osmium.filter.KeyFilter(*KEYS)))
    for obj in fp:
        tags = dict(obj.tags)
        if obj.is_node():
            if obj.location.valid():
                add(tags, obj.location.lat, obj.location.lon)
        elif obj.is_area():
            try:
                pt = wkb.loads(fab.create_multipolygon(obj), hex=True).representative_point()
            except Exception:
                continue
            add(tags, pt.y, pt.x)

    stamp = osmium.io.Reader(pbf).header().get('osmosis_replication_timestamp', 'unknown')
    print('map data current as of %s' % stamp)
    gas = idx(cats, 'Gas station')
    print('gas stations on the map: %d (%d had no name)' % (sum(r[1] == gas for r in rows), len(unnamed)))
    add_ethanol_free(rows, cats, cities, idx)
    add_extras(rows, cats, cities, idx, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'extra_places.json'))
    rows.sort(key=lambda r: r[0].lower())
    data = {'v': 1, 'date': stamp, 'built': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'cats': [c for c, _ in sorted(cats.items(), key=lambda kv: kv[1])],
            'cities': [c for c, _ in sorted(cities.items(), key=lambda kv: kv[1])], 'p': rows}
    with open(os.path.join(out_dir, 'places.json'), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
    print('places', len(rows), 'categories', len(cats), 'cities', len(cities))


if __name__ == '__main__':
    main()
