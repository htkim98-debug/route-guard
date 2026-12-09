#!/usr/bin/env python3
"""Find every place on the Australia map that belongs to a bus company, whatever it is tagged as.

Many bus depots are on the map but not tagged as depots: a car park named "Hillsbus Rouse Hill", a
building with operator=CDC NSW, a site named "Busways Blacktown". The tag filter in the workflow misses
them, so this scans all named objects and writes the ids of those that name a bus company, for
`osmium getid` to cut out.

Usage: python3 -I scripts/find_depot_ids.py <australia.osm.pbf> <ids.txt>
"""
import re, sys

import osmium

FIRM = re.compile(r"\b(cdc|comfortdelgro|hillsbus|busways|transdev|keolis|transit systems|forest coach|interline|"
                  r"punchbowl bus|u-go|state transit|kinetic|skybus|ventura|dysons|surfside|sunbus|path transit|"
                  r"swan transit|torrens transit|southlink|metro tasmania|redline|tassielink|action buses|"
                  r"transport canberra|red bus|premier motor|newcastle transport|busabout|bus depot|bus garage|"
                  r"coach depot|buslines?|bus lines|coachlines|transit australia)\b", re.I)
# stops, stations, routes and roads that carry a bus company's name are not depots
NOT_PLACE = ("highway", "public_transport", "route", "railway", "shop", "bus")


def main(src, out):
    ids, seen = [], 0
    fp = osmium.FileProcessor(src).with_filter(osmium.filter.KeyFilter("name", "operator", "brand", "owner"))
    for o in fp:
        seen += 1
        t = o.tags
        text = " ".join(t.get(k, "") for k in ("name", "operator", "brand", "owner"))
        if not FIRM.search(text): continue
        if any(k in t for k in NOT_PLACE) or t.get("type") in ("route", "route_master"): continue
        if t.get("amenity") in ("bus_station", "fuel", "restaurant", "cafe"): continue
        ids.append(o.type_str() + str(o.id))
    with open(out, "w") as f: f.write("\n".join(ids) + "\n")
    print(f"{len(ids)} places named for a bus company, of {seen} named objects")


if __name__ == "__main__":
    main(*sys.argv[1:])
