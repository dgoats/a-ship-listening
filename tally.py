#!/usr/bin/env python3
"""Counts the ships of other countries that pass under the Verrazzano Bridge.

GitHub runs this every few hours (.github/workflows/tally.yml). It keeps its results in
tally.json, on the branch named "tally", and the page at /?list shows them,
adding whatever has passed since. That page repeats the rules below: change both together.

Usage: tally.py path/to/tally.json
"""
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

SERVER = "https://ais.openwaters.io/v1"
HARBOR = "40.0,-74.5,41.0,-73.2"            # south, west, north, east
BRIDGE = (40.6040, -74.0543, 40.6094, -74.0363)   # west tower, then east tower
AMERICAN = {"US", "PR", "VI", "GU", "AS", "MP"}
CLEAR = 300             # metres past the bridge before a ship counts as having passed it
MARGIN = 500            # metres either side of the towers, as positions can be minutes apart
LONGEST_GAP = 2         # hours; across a longer silence a passage can't be told
FORGET_AFTER = 3        # days since a ship was last in the harbor
STILL = 500             # metres; a ship that has moved less than this needs no new look
OVERLAP = 3             # hours of track to read again, for a passage that was under way


def get(path):
    request = urllib.request.Request(SERVER + path, headers={"User-Agent": "ship-tally/1.0"})
    for wait in (5, 20, 60, None):
        try:
            with urllib.request.urlopen(request, timeout=40) as reply:
                return json.load(reply)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            if wait is None or error.code not in (429, 500, 502, 503, 504):
                raise
        except (urllib.error.URLError, TimeoutError):
            if wait is None:
                raise
        time.sleep(wait)


def parse(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def stamp(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_bridge(lat, lon):
    """Metres (north of the bridge, along it from the west tower), and the bridge's length."""
    south, west, north, east = BRIDGE
    across = 111120 * math.cos(math.radians(south))
    bx, by = (east - west) * across, (north - south) * 111120
    x, y = (lon - west) * across, (lat - south) * 111120
    length = math.hypot(bx, by)
    return (bx * y - by * x) / length, (bx * x + by * y) / length, length


def metres(a, b):
    east = (a[1] - b[1]) * math.cos(math.radians(a[0]))
    return math.hypot(a[0] - b[0], east) * 111120


def passages(fixes):
    """Finds each time a ship went under the bridge: [(time, direction)].

    fixes: [(time, lat, lon)], oldest first. A ship must get clear of the bridge on both
    sides, so one that swings at anchor beside it isn't counted.
    """
    found, side, crossing, before = [], None, None, None
    for moment, lat, lon in fixes:
        north, along, length = from_bridge(lat, lon)
        if before:
            then, north0, along0 = before
            if moment - then > timedelta(hours=LONGEST_GAP):
                side = crossing = None
            elif (north0 > 0) != (north > 0):
                share = north0 / (north0 - north)
                place = along0 + share * (along - along0)
                under = -MARGIN <= place <= length + MARGIN
                crossing = then + share * (moment - then) if under else None
                if not under:
                    side = None         # it went round by another channel
        if abs(north) > CLEAR:
            now = "north" if north > 0 else "south"
            if side and side != now and crossing:
                found.append((crossing, "arriving" if now == "north" else "departing"))
            side = now
        before = (moment, north, along)
    return found


def track(mmsi, since):
    reply = get(f"/vessels/{mmsi}/track?interval=1m&from={stamp(since)}")
    if not reply or not reply.get("geometry"):
        return []
    times = reply["properties"]["times"]
    points = reply["geometry"]["coordinates"]
    if reply["geometry"]["type"] == "MultiLineString":
        points = [point for line in points for point in line]
    return sorted((parse(t), p[1], p[0]) for t, p in zip(times, points))


def update(tally, now):
    ships = tally["ships"]
    waiting = {mmsi for mmsi, ship in ships.items()
               if parse(ship["checked"]) < parse(ship["seen"]) + timedelta(hours=OVERLAP)}
    for feature in get(f"/vessels?bbox={HARBOR}")["features"]:
        about = feature["properties"]
        flag = about.get("flag")
        if about.get("kind") != "vessel" or not flag or flag in AMERICAN:
            continue
        mmsi = str(about["mmsi"])
        lon, lat = feature["geometry"]["coordinates"][:2]
        ship = ships.setdefault(mmsi, {"checked": tally["updated"] or tally["since"]})
        if "at" in ship and metres(ship["at"], (lat, lon)) < STILL:
            waiting.discard(mmsi)
            ship["checked"] = stamp(now)
        else:
            waiting.add(mmsi)
        ship["flag"] = flag
        ship["name"] = (about.get("name") or ship.get("name") or "").strip()
        ship["seen"] = stamp(now)
        ship["now"] = [round(lat, 5), round(lon, 5)]

    def look(item):
        mmsi, ship = item
        since = max(parse(ship["checked"]) - timedelta(hours=OVERLAP), parse(tally["since"]))
        try:
            return mmsi, passages(track(mmsi, since))
        except (urllib.error.URLError, TimeoutError) as error:
            print(f"could not read the track of {ship['name']}: {error}")
            return mmsi, None           # try again from the same point next time

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(look, [(mmsi, ships[mmsi]) for mmsi in sorted(waiting)]))
    if results and all(found is None for _, found in results):
        sys.exit("no tracks could be read")

    for mmsi, found in results:
        if found is None:
            continue
        ship = ships[mmsi]
        ship["checked"] = stamp(now)
        ship["at"] = ship["now"]
        for moment, direction in found:
            known = any(p["mmsi"] == mmsi and p["direction"] == direction
                        and abs(parse(p["time"]) - moment) < timedelta(minutes=30)
                        for p in tally["passages"])
            if not known:
                tally["passages"].append({"time": stamp(moment), "name": ship["name"],
                                          "flag": ship["flag"], "direction": direction, "mmsi": mmsi})
                print(stamp(moment), direction, ship["name"], ship["flag"])
    tally["passages"].sort(key=lambda p: p["time"])
    tally["ships"] = {mmsi: ship for mmsi, ship in ships.items()
                      if now - parse(ship["seen"]) < timedelta(days=FORGET_AFTER)}
    tally["updated"] = stamp(now)


def main(path):
    now = datetime.now(timezone.utc)
    if os.path.exists(path):
        with open(path) as file:
            tally = json.load(file)
    else:
        tally = {"since": stamp(now), "updated": None, "passages": [], "ships": {}}
    update(tally, now)
    with open(path + ".new", "w") as file:
        json.dump(tally, file, indent=1, ensure_ascii=False)
    os.replace(path + ".new", path)
    print(len(tally["passages"]), "passages since", tally["since"])


if __name__ == "__main__":
    main(sys.argv[1])
