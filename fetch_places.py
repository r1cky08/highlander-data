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
   "p": [[name, cat_index, lat*1e5, lon*1e5, "1234 Main St", city_index, ethanol_free?, details?], ...]}
The 7th item is the ethanol-free octane grades ("87 91"), "yes", or "" when there is none (left off when
there are no details either). The 8th is an object of details shown on the place card, left off when empty:
  h opening hours (OSM syntax)  t phone  w website (domain)  f fuel types  v EV plugs  n EV network
  dt drive-through  r restrooms  c cuisine  pop population  e elevation in feet  s Wikipedia blurb  x "o" from Overture
Ethanol-free data (c) pure-gas.org, CC BY-NC 4.0.
Extra businesses, phones and websites: Overture Maps places (CDLA Permissive 2.0 / Apache 2.0 / CC0), no OSM data in it.
Blurbs: Wikipedia (CC BY-SA 4.0), from the place's OSM wikipedia or wikidata tag.

Only named places are kept. Street addresses are not indexed; the launcher hands
anything it can't find to Google Maps instead.

Usage: python3 tools/fetch_places.py [output_dir] [input.osm.pbf]
"""
import html, json, math, os, re, sys, time, urllib.parse, urllib.request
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
    'natural': {'peak', 'hot_spring'},
    'highway': {'trailhead'}, 'waterway': {'waterfall'},   # read only in the nodes pass below (164)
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
    'peak': 'Mountain peak', 'hot_spring': 'Hot spring', 'waterfall': 'Waterfall', 'trailhead': 'Trailhead', 'city': 'City', 'town': 'Town', 'village': 'Village', 'hamlet': 'Community',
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


# 164 (outdoors chips): worth listing even without a name; the list shows the category as the name
UNNAMED_OK = {'Campground', 'RV park', 'Trailhead', 'Viewpoint', 'Hot spring', 'Waterfall'}


def classify(tags):
    if tags.get('amenity') == 'fuel':   # a station with a store is still a gas station
        return 'Gas station'
    if tags.get('highway') == 'trailhead':   # often also amenity=parking: the trailhead is what matters
        return 'Trailhead'
    if tags.get('waterway') == 'waterfall':
        return 'Waterfall'
    for k in KEYS:
        v = tags.get(k)
        if v is None:
            continue
        allowed = KEEP.get(k)
        if allowed is None or v in allowed:
            return label(k, v)
    return None


# ---- details for the place card ----
SOCKETS = (('type1_combo', 'CCS'), ('nacs', 'NACS'), ('tesla_supercharger', 'Tesla'), ('chademo', 'CHAdeMO'),
           ('type1', 'J1772'), ('type2', 'Type 2'))


def fmt_phone(v):
    v = (v or '').split(';')[0].strip()
    d = re.sub(r'\D', '', v)
    if len(d) == 11 and d[0] == '1':
        d = d[1:]
    if len(d) == 10:
        return '(%s) %s-%s' % (d[:3], d[3:6], d[6:])
    return v[:20] if d else ''


def fmt_web(v):
    v = (v or '').split(';')[0].strip().lower()
    v = re.sub(r'^[a-z]+://', '', v)
    v = re.sub(r'^www\.', '', v)
    return v.split('/')[0].split('?')[0][:40]


def yes(v):
    return (v or '').lower() in ('yes', 'designated', 'customers')


def feet(v):
    m = re.match(r'^\s*(-?\d+(?:\.\d+)?)\s*(ft|\')?', v or '')
    if not m:
        return 0
    x = float(m.group(1))
    return int(round(x if m.group(2) else x * 3.28084))


def details(tags):
    d = {}
    oh = (tags.get('opening_hours') or '').strip()
    if oh and len(oh) <= 160:
        d['h'] = oh
    t = fmt_phone(tags.get('phone') or tags.get('contact:phone'))
    if t:
        d['t'] = t
    w = fmt_web(tags.get('website') or tags.get('contact:website') or tags.get('url'))
    if w and '.' in w:
        d['w'] = w
    if tags.get('amenity') == 'fuel':
        f = []
        if yes(tags.get('fuel:diesel')):
            f.append('Diesel')
        if yes(tags.get('fuel:e85')):
            f.append('E85')
        if yes(tags.get('fuel:lpg')) or yes(tags.get('fuel:propane')):
            f.append('Propane')
        if yes(tags.get('hgv')):
            f.append('Truck stop')
        if f:
            d['f'] = ' · '.join(f)
        if yes(tags.get('toilets')):
            d['r'] = 1
    if tags.get('amenity') == 'charging_station':
        v = []
        for k, lab in SOCKETS:
            n = (tags.get('socket:' + k) or '').strip()
            if n.isdigit() and int(n) > 0:
                v.append('%s ×%s' % (lab, n))
            elif yes(n):
                v.append(lab)
        if v:
            d['v'] = ' · '.join(v[:3])
        net = (tags.get('network') or tags.get('operator') or '').strip()
        if net:
            d['n'] = net[:30]
    if yes(tags.get('drive_through')):
        d['dt'] = 1
    cu = [c.strip().replace('_', ' ').title() for c in (tags.get('cuisine') or '').split(';') if c.strip()]
    if cu:
        d['c'] = ', '.join(cu[:3])[:40]
    pop = re.sub(r'[,\s]', '', tags.get('population') or '')
    if tags.get('place') and pop.isdigit() and int(pop) > 0:
        d['pop'] = int(pop)
    e = feet(tags.get('ele'))
    if e > 2000 and (tags.get('natural') or tags.get('place') or tags.get('tourism') in ('viewpoint', 'camp_site', 'caravan_site', 'picnic_site')
                     or tags.get('highway') == 'trailhead' or tags.get('waterway') == 'waterfall'):
        d['e'] = e
    return d


def set_e0(row, g):
    while len(row) < 7:
        row.append('')
    row[6] = g


def set_det(row, d):
    if not d:
        return
    while len(row) < 7:
        row.append('')
    if len(row) < 8:
        row.append({})
    for k, v in d.items():
        row[7].setdefault(k, v)


def trim_rows(rows):
    for r in rows:
        if len(r) > 7 and not r[7]:
            del r[7:]
        if len(r) == 7 and not r[6]:
            del r[6:]


# ---- Overture Maps places: businesses the OSM list is missing, and phones/websites for ones it has ----
CO = dict(west=-109.06, east=-102.04, south=36.99, north=41.01)   # Colorado is a rectangle
OV_CAT = {
    'restaurant': 'Restaurant', 'casual_eatery': 'Restaurant', 'fast_food_restaurant': 'Fast food', 'fast_food': 'Fast food',
    'pizza_restaurant': 'Restaurant', 'mexican_restaurant': 'Restaurant', 'chinese_restaurant': 'Restaurant',
    'cafe': 'Cafe', 'coffee_shop': 'Cafe', 'bakery': 'Bakery', 'bar': 'Bar', 'pub': 'Pub', 'brewery': 'Bar',
    'ice_cream_shop': 'Ice cream', 'gas_station': 'Gas station', 'fuel_station': 'Gas station',
    'grocery_store': 'Grocery store', 'supermarket': 'Grocery store', 'convenience_store': 'Convenience store',
    'pharmacy': 'Pharmacy', 'drugstore': 'Pharmacy', 'hotel': 'Hotel', 'motel': 'Motel', 'bed_and_breakfast': 'Guest house',
    'bank': 'Bank', 'credit_union': 'Bank', 'atm': 'ATM', 'auto_repair': 'Auto repair', 'automotive_repair': 'Auto repair',
    'auto_parts_store': 'Auto parts', 'car_dealer': 'Car dealer', 'tire_shop': 'Tire shop', 'car_wash': 'Car wash',
    'hardware_store': 'Hardware store', 'home_improvement_store': 'Hardware store', 'department_store': 'Department store',
    'discount_store': 'Discount store', 'clothing_store': 'Clothing store', 'shoe_store': 'Shoe store', 'pet_store': 'Pet store',
    'sporting_goods_store': 'Sporting goods', 'electronics_store': 'Electronics store', 'furniture_store': 'Furniture store',
    'liquor_store': 'Liquor store', 'cannabis_dispensary': 'Dispensary', 'florist': 'Florist', 'bookstore': 'Bookstore',
    'hair_salon': 'Hair salon', 'barber': 'Hair salon', 'beauty_salon': 'Beauty salon', 'nail_salon': 'Beauty salon',
    'laundromat': 'Laundromat', 'dry_cleaner': 'Dry cleaner', 'post_office': 'Post office', 'library': 'Library',
    'hospital': 'Hospital', 'clinic': 'Clinic', 'urgent_care': 'Clinic', 'medical_center': 'Clinic', 'doctor': 'Doctor',
    'dentist': 'Dentist', 'veterinarian': 'Vet', 'gym': 'Gym', 'fitness_center': 'Gym', 'movie_theater': 'Cinema',
    'museum': 'Museum', 'park': 'Park', 'campground': 'Campground', 'rv_park': 'RV park', 'golf_course': 'Golf course',
    'bowling_alley': 'Bowling', 'car_rental': 'Car rental', 'mobile_phone_store': 'Phone store', 'optometrist': 'Optician',
    'church': 'Church / place of worship', 'place_of_worship': 'Church / place of worship', 'school': 'School',
    'storage_facility': 'Storage', 'self_storage': 'Storage', 'jewelry_store': 'Jewelry store', 'gift_shop': 'Gift shop',
}


# Dec 16: Overture's basic_category / taxonomy labels changed in 2026 (the old categories property was removed in
# September), so many OV_CAT keys stopped matching and those businesses were dropped (no vets, dentists, banks...).
# Now: try basic_category, taxonomy primary and the hierarchy (most specific first) against OV_CAT, then keywords;
# anything still unmapped with confidence 0.8+ and a street address is kept under a readable label of its own label,
# so name search finds it.
OV_KEYWORDS = [
    ('veterin', 'Vet'), ('animal_hospital', 'Vet'), ('pet_hospital', 'Vet'), ('dentist', 'Dentist'), ('dental', 'Dentist'),
    ('orthodont', 'Dentist'), ('pharmac', 'Pharmacy'), ('drugstore', 'Pharmacy'), ('urgent_care', 'Clinic'),
    ('clinic', 'Clinic'), ('hospital', 'Hospital'), ('physician', 'Doctor'), ('doctor', 'Doctor'), ('chiropract', 'Doctor'),
    ('optometr', 'Optician'), ('eyewear', 'Optician'), ('credit_union', 'Bank'), ('bank', 'Bank'), ('atm', 'ATM'),
    ('grocery', 'Grocery store'), ('supermarket', 'Grocery store'), ('convenience', 'Convenience store'),
    ('gas_station', 'Gas station'), ('fuel', 'Gas station'), ('tire', 'Tire shop'), ('car_wash', 'Car wash'),
    ('auto_parts', 'Auto parts'), ('car_dealer', 'Car dealer'), ('auto_dealer', 'Car dealer'), ('auto_repair', 'Auto repair'),
    ('automotive_repair', 'Auto repair'), ('car_repair', 'Auto repair'), ('auto_body', 'Auto repair'), ('oil_change', 'Auto repair'),
    ('hair', 'Hair salon'), ('barber', 'Hair salon'), ('nail', 'Beauty salon'), ('beauty', 'Beauty salon'), ('spa', 'Beauty salon'),
    ('laundr', 'Laundromat'), ('dry_clean', 'Dry cleaner'), ('post_office', 'Post office'), ('library', 'Library'),
    ('pet_store', 'Pet store'), ('pet_supplies', 'Pet store'), ('hardware', 'Hardware store'), ('home_improvement', 'Hardware store'),
    ('liquor', 'Liquor store'), ('cannabis', 'Dispensary'), ('florist', 'Florist'), ('bookstore', 'Bookstore'), ('book_store', 'Bookstore'),
    ('pizza', 'Restaurant'), ('restaurant', 'Restaurant'), ('eatery', 'Restaurant'), ('fast_food', 'Fast food'),
    ('coffee', 'Cafe'), ('cafe', 'Cafe'), ('bakery', 'Bakery'), ('brewery', 'Bar'), ('bar', 'Bar'), ('pub', 'Pub'),
    ('hotel', 'Hotel'), ('motel', 'Motel'), ('inn', 'Hotel'), ('gym', 'Gym'), ('fitness', 'Gym'), ('storage', 'Storage'),
    ('church', 'Church / place of worship'), ('worship', 'Church / place of worship'), ('school', 'School'),
    ('cinema', 'Cinema'), ('movie_theater', 'Cinema'), ('museum', 'Museum'), ('park', 'Park'), ('campground', 'Campground'),
    ('rv_park', 'RV park'), ('golf', 'Golf course'), ('bowling', 'Bowling'), ('car_rental', 'Car rental'),
    ('mobile_phone', 'Phone store'), ('jewel', 'Jewelry store'), ('gift', 'Gift shop'), ('clothing', 'Clothing store'),
    ('shoe', 'Shoe store'), ('furniture', 'Furniture store'), ('electronics', 'Electronics store'), ('sporting', 'Sporting goods'),
    ('department_store', 'Department store'), ('discount', 'Discount store'),
]
# Usually home-based or not a place you drive to: not added when unmapped (still used to enrich OSM places)
OV_SKIP = ('contractor', 'plumb', 'electrician', 'landscap', 'roofing', 'real_estate', 'consult', 'home_service', 'cleaning_service',
           'event', 'structure', 'geography', 'residential', 'apartment', 'housing', 'mobile_home', 'photographer', 'web_design',
           'marketing', 'software', 'internet', 'online', 'delivery', 'mover', 'handyman', 'painter', 'carpet', 'pest_control',
           'locksmith', 'towing', 'transportation', 'bus_stop', 'taxi', 'land_feature', 'natural', 'street', 'road',
           'parking', 'utility', 'atv_trail')

# Unmapped labels worth keeping (the rest are mostly offices and suppliers; the unit's updater refuses lists over
# 20 MB unpacked, so the list has to stay lean: 205k places with every label came to 23.9 MB)
OWN_KEEP = {'Animal or pet service', 'Health care', 'Specialized health care', 'Government office', 'Medical service',
            'Outpatient care facility', 'Food and beverage store', 'Second hand store', 'Specialty store'}


def _ov_labels(o):
    """Overture category labels of one place, most specific first."""
    out = []
    for k in ('cat', 'tprim', 'ocat'):
        v = o.get(k)
        if v:
            out.append(str(v))
    h = o.get('thier')
    if isinstance(h, str):
        h = re.findall(r'[a-z0-9_]+', h)
    for v in reversed(list(h or [])):
        out.append(str(v))
    return [x.lower() for x in out if x and x.lower() not in ('none', 'null')]


def _kw_hit(kw, label):
    """Keyword on word boundaries ('_'): short words whole ('park' not 'parking', 'atm' not 'treatment'),
    longer ones as a word start ('veterin' finds 'veterinarian')."""
    tail = '' if len(kw) >= 6 else '(?:_|$)'
    return re.search(r'(?:^|_)' + re.escape(kw) + tail, label) is not None


def ov_category(o):
    """(category, how): how is 'map' (OV_CAT), 'kw' (keyword), 'own' (readable label) or None (dropped)."""
    labels = _ov_labels(o)
    for l in labels:
        if l in OV_CAT:
            return OV_CAT[l], 'map'
    for l in labels:
        if 'food_bank' in l or 'blood_bank' in l:
            continue
        for kw, cat in OV_KEYWORDS:
            if _kw_hit(kw, l):
                return cat, 'kw'
    if not labels:
        return None, None
    l = labels[0]
    if any(sk in x for x in labels for sk in OV_SKIP):
        return None, None
    return l.replace('_', ' ').strip().capitalize()[:40], 'own'


def overture_release():
    """Newest release folder in Overture's public S3 bucket (release/YYYY-MM-DD.N/), from the bucket listing."""
    url = 'https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com/?list-type=2&prefix=release/&delimiter=/'
    req = urllib.request.Request(url, headers={'User-Agent': 'highlander-launcher build'})
    xml = urllib.request.urlopen(req, timeout=60).read().decode('utf-8', 'replace')
    rels = re.findall(r'<Prefix>release/(\d{4}-\d{2}-\d{2}\.\d+)/</Prefix>', xml)
    if not rels:
        raise RuntimeError('no Overture releases listed')
    return max(rels)


def overture_query(theme_type, cols_want, where, cache):
    """Rows from one Overture theme inside Colorado, as dicts. Uses only the columns this release has."""
    import duckdb
    rel = overture_release()
    path = os.path.join(cache, 'overture-%s-%s-v2.json' % (theme_type.replace('/', '-').replace('=', ''), rel)) if cache else ''   # v2: taxonomy columns (Dec 16)
    if path and os.path.exists(path):
        print('overture %s %s: from cache' % (theme_type, rel))
        return json.load(open(path))
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2';")
    src = "read_parquet('s3://overturemaps-us-west-2/release/%s/%s/*', hive_partitioning=0)" % (rel, theme_type)
    have = {r[0] for r in con.execute('DESCRIBE SELECT * FROM %s' % src).fetchall()}
    sel = ['(bbox.xmin + bbox.xmax) / 2 AS lon', '(bbox.ymin + bbox.ymax) / 2 AS lat']
    for need, expr in cols_want:
        if need in have:
            sel.append(expr)
    q = 'SELECT %s FROM %s WHERE bbox.xmin > %f AND bbox.xmax < %f AND bbox.ymin > %f AND bbox.ymax < %f%s' % (
        ', '.join(sel), src, CO['west'], CO['east'], CO['south'], CO['north'], (' AND ' + where(have)) if where else '')
    t0 = time.time()
    cur = con.execute(q)
    names = [d[0] for d in cur.description]
    out = [dict(zip(names, r)) for r in cur.fetchall()]
    print('overture %s %s: %d rows in %.0f s' % (theme_type, rel, len(out), time.time() - t0))
    if path:
        os.makedirs(cache, exist_ok=True)
        json.dump(out, open(path, 'w'), default=str)
    return out


def add_overture(rows, cats, cities, idx, cache):
    try:
        ov = overture_query('theme=places/type=place', [
            ('names', 'names.primary AS name'), ('basic_category', 'basic_category AS cat'), ('confidence', 'confidence AS conf'),
            ('taxonomy', 'taxonomy.primary AS tprim'), ('taxonomy', 'taxonomy.hierarchy AS thier'), ('categories', 'categories.primary AS ocat'),
            ('phones', 'phones[1] AS phone'), ('websites', 'websites[1] AS web'), ('addresses', 'addresses[1].freeform AS addr'),
            ('addresses', 'addresses[1].locality AS city'), ('operating_status', 'operating_status AS status'),
        ], lambda have: 'confidence >= 0.6', cache)
    except Exception as e:
        print('::warning::Overture places not added: %s' % e)
        return
    grid = {}
    for r in rows:
        grid.setdefault((r[2] // 200, r[3] // 200), []).append(r)   # cells about 200 m

    def near(lat5, lon5):
        gy, gx = lat5 // 200, lon5 // 200
        for y in (gy - 1, gy, gy + 1):
            for x in (gx - 1, gx, gx + 1):
                for r in grid.get((y, x), ()):
                    yield r

    enriched = added = closed = 0
    seen, per_cat = set(), {}
    dropped, own, hows = {}, {}, {}
    for o in ov:
        name = (o.get('name') or '').strip()
        if not name or o.get('lat') is None:
            continue
        if str(o.get('status') or 'open').lower() not in ('open', 'none', ''):
            closed += 1
            continue
        lat5, lon5 = round(o['lat'] * 1e5), round(o['lon'] * 1e5)
        w = words(name)
        lname = loose_name(name)
        match = None
        for r in near(lat5, lon5):
            d = dist_m(o['lat'], o['lon'], r[2] / 1e5, r[3] / 1e5)
            if d <= 90 and ((w and w & words(r[0])) or loose_name(r[0]) == lname):
                match = r
                break
        det = {}
        if o.get('phone'):
            t = fmt_phone(o['phone'])
            if t:
                det['t'] = t
        if o.get('web'):
            wb = fmt_web(o['web'])
            if '.' in wb:
                det['w'] = wb
        if match is not None:
            if det:
                set_det(match, det)
                enriched += 1
            continue
        if (o.get('conf') or 0) < 0.8:
            continue
        cat, how = ov_category(o)
        lab = (_ov_labels(o) or ['(none)'])[0]
        if not cat:
            dropped[lab] = dropped.get(lab, 0) + 1
            continue
        if how == 'own':
            if cat not in OWN_KEEP or not str(o.get('addr') or '').strip()[:1].isdigit():   # a street number: a storefront
                dropped[lab] = dropped.get(lab, 0) + 1
                continue
            own[cat] = own.get(cat, 0) + 1
        hows[how] = hows.get(how, 0) + 1
        key = (lname, lat5 // 30, lon5 // 30)
        if key in seen:
            continue
        seen.add(key)
        det.pop('w', None)   # websites only on OSM places (size); the phone stays
        det['x'] = 'o'
        addr = re.sub(r',.*$', '', str(o.get('addr') or ''))[:60]
        addr = addr.title() if addr.isupper() else addr
        city = str(o.get('city') or '').strip()
        city = city.title() if city.isupper() else city
        row = [name[:80], idx(cats, cat), lat5, lon5, addr, idx(cities, city)]
        set_det(row, det)
        rows.append(row)
        grid.setdefault((lat5 // 200, lon5 // 200), []).append(row)
        per_cat[cat] = per_cat.get(cat, 0) + 1
        added += 1
    print('overture: %d places added, %d OSM places got a phone or website, %d closed skipped' % (added, enriched, closed))
    print('overture added by category:', sorted(per_cat.items(), key=lambda kv: -kv[1])[:30])
    print('overture added by how:', hows)
    print('overture own labels (top 40):', sorted(own.items(), key=lambda kv: -kv[1])[:40])
    print('overture dropped at 0.8+ (top 40):', sorted(dropped.items(), key=lambda kv: -kv[1])[:40])
    vet = [r for r in rows if 'veterinary hospital associates' in r[0].lower()]
    print('check: Veterinary Hospital Associates:', vet[:2] or 'missing')


def loose_name(n):
    return re.sub(r'[^a-z0-9]', '', n.lower().replace("'", '').replace('ck', 'k'))


# ---- Wikipedia blurbs for places with a wikipedia or wikidata tag ----
WIKI_UA = {'User-Agent': 'highlander-launcher/1.0 (personal car launcher build; github.com/r1cky08)'}


def wiki_get(url):
    for i in range(4):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=WIKI_UA), timeout=60))
        except Exception:
            time.sleep(2 + i * 3)
    return {}


def clean_blurb(t):
    t = re.sub(r'\s*\([^()]*(?:/|;|pronounc|listen|born|née)[^()]*\)', '', t or '')
    t = re.sub(r'\s+', ' ', t).strip()
    parts = re.split(r'(?<=[a-z0-9\)])\. (?=[A-Z])', t)
    out = parts[0].rstrip('.') + '.'
    if len(parts) > 1 and len(out) + len(parts[1]) < 230:
        out += ' ' + parts[1].rstrip('.') + '.'
    return out if len(out) <= 260 else out[:257].rsplit(' ', 1)[0] + '…'


def add_blurbs(refs, cache):
    """refs: list of (row, title or '', qid or ''). Adds details 's' to rows Wikipedia has a summary for."""
    if not refs:
        return
    cpath = os.path.join(cache, 'wiki.json') if cache else ''
    store = json.load(open(cpath)) if cpath and os.path.exists(cpath) else {'q': {}, 't': {}}
    try:
        qids = sorted({q for _, t, q in refs if q and not t and q not in store['q']})
        for i in range(0, len(qids), 50):
            j = wiki_get('https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&props=sitelinks&sitefilter=enwiki&ids=' + '|'.join(qids[i:i + 50]))
            for q in qids[i:i + 50]:
                store['q'][q] = (((j.get('entities') or {}).get(q) or {}).get('sitelinks') or {}).get('enwiki', {}).get('title', '')
            time.sleep(0.2)
        titles = sorted({(t or store['q'].get(q, '')) for _, t, q in refs} - {''} - set(store['t']))
        for i in range(0, len(titles), 20):
            batch = titles[i:i + 20]
            j = wiki_get('https://en.wikipedia.org/w/api.php?action=query&format=json&prop=extracts&exintro=1&explaintext=1&redirects=1&titles='
                         + urllib.parse.quote('|'.join(batch)))
            qy = j.get('query') or {}
            alias = {}
            for k in ('normalized', 'redirects'):
                for m in qy.get(k) or []:
                    alias[m['from']] = m['to']
            got = {p.get('title'): p.get('extract') or '' for p in (qy.get('pages') or {}).values()}
            for t in batch:
                x = t
                for _ in range(3):
                    x = alias.get(x, x)
                store['t'][t] = clean_blurb(got.get(x, '')) if got.get(x) else ''
            time.sleep(0.2)
    except Exception as e:
        print('::warning::Wikipedia blurbs incomplete: %s' % e)
    n = 0
    for row, t, q in refs:
        b = store['t'].get(t or store['q'].get(q, ''), '')
        if b and len(b) > 30:
            set_det(row, {'s': b})
            n += 1
    print('wikipedia blurbs: %d of %d tagged places' % (n, len(refs)))
    if cpath:
        os.makedirs(cache, exist_ok=True)
        json.dump(store, open(cpath, 'w'))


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
        set_e0(r, stations[si]['grades'])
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
                set_e0(near[0], x['e0'])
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
    unnamed_out = []   # 164: outdoors places kept without a name
    wiki = {}   # id(row) -> (row, title, qid)
    cache = os.environ.get('PLACES_CACHE', '')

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
        if not cat:
            return
        if not name:
            if cat not in UNNAMED_OK:
                return
            name = cat
            unnamed_out.append(1)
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
            set_e0(row, 'yes')
        set_det(row, details(tags))
        wp, qid = (tags.get('wikipedia') or '').strip(), (tags.get('wikidata') or '').strip()
        title = wp[3:].strip() if wp.lower().startswith('en:') else ''
        if (title or re.match(r'^Q\d+$', qid)) and id(row) not in wiki:
            wiki[id(row)] = (row, title, qid if re.match(r'^Q\d+$', qid) else '')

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

    # 164: trailheads (highway=trailhead) and waterfalls (waterway=waterfall) are mostly single points under keys the pass
    # above does not read (a key filter on highway or waterway would pass every road and stream), so a nodes-only pass.
    fp2 = (osmium.FileProcessor(pbf, osmium.osm.NODE)
           .with_filter(osmium.filter.TagFilter(('highway', 'trailhead'), ('waterway', 'waterfall'))))
    for obj in fp2:
        if obj.location.valid():
            add(dict(obj.tags), obj.location.lat, obj.location.lon)
    out_cats = {idx(cats, c) for c in ('Trailhead', 'Waterfall', 'Hot spring', 'Campground', 'Viewpoint')}
    print('outdoors: %d trailheads/waterfalls/hot springs/campgrounds/viewpoints, %d of them unnamed'
          % (sum(r[1] in out_cats for r in rows), len(unnamed_out)))

    stamp = osmium.io.Reader(pbf).header().get('osmosis_replication_timestamp', 'unknown')
    print('map data current as of %s' % stamp)
    gas = idx(cats, 'Gas station')
    print('gas stations on the map: %d (%d had no name)' % (sum(r[1] == gas for r in rows), len(unnamed)))
    add_ethanol_free(rows, cats, cities, idx)
    add_blurbs(list(wiki.values()), cache)
    add_overture(rows, cats, cities, idx, cache)
    add_extras(rows, cats, cities, idx, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'extra_places.json'))
    trim_rows(rows)
    rows.sort(key=lambda r: r[0].lower())
    nd = sum(len(r) > 7 for r in rows)
    print('places with card details: %d (hours %d, phone %d, blurbs %d)' % (nd, sum(len(r) > 7 and 'h' in r[7] for r in rows),
          sum(len(r) > 7 and 't' in r[7] for r in rows), sum(len(r) > 7 and 's' in r[7] for r in rows)))
    data = {'v': 1, 'date': stamp, 'built': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'cats': [c for c, _ in sorted(cats.items(), key=lambda kv: kv[1])],
            'cities': [c for c, _ in sorted(cities.items(), key=lambda kv: kv[1])], 'p': rows}
    with open(os.path.join(out_dir, 'places.json'), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
    print('places', len(rows), 'categories', len(cats), 'cities', len(cities))


if __name__ == '__main__':
    main()
