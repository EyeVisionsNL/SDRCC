"""Retrospective AIS movement-pattern / map-context observations.

A separate, conservative alert layer, not a navigation or collision-warning
system. No prediction, chart depths, inferred intent, or receiver actions.
"""
import math
from core import local_ai_hazard_map as geom
from core.local_ai_reception import utc

RULE_TITLES = {
    "ais_persistent_turn":"AIS persistent circular movement",
    "ais_erratic_course":"AIS repeated sharp course changes",
    "ais_land_track":"AIS movement over mapped land use",
    "ais_structure_contact":"AIS possible fixed-structure contact pattern",
    "ais_vessel_contact":"AIS possible vessel-contact pattern",
}
RULES=tuple(RULE_TITLES)
ADVICE = {
    "ais_persistent_turn":"Review the received track and replay. Repeated coherent circles can have many causes; AIS cannot diagnose a rudder or steering fault.",
    "ais_erratic_course":"Review repeated alternating reported course changes and received positions; no steering failure or intent is inferred.",
    "ais_land_track":"Review actual AIS position reports and map coverage. Road transport, AIS positioning errors or incomplete mapping may explain the observation.",
    "ais_structure_contact":"Review the retained approach and stop near the explicitly mapped object or shoreline. AIS and free map geometry cannot establish contact, grounding, gate state or safety.",
    "ais_vessel_contact":"Review both retained tracks and the time-matched approach and stop evidence. AIS cannot establish an actual collision or exclude one.",
}
WINDOW=600
FRESH=60
LIMIT=3
MAP_AREA_WORK=200000
MAP_STRUCTURE_WORK=200000


class WorkBudget:
    def __init__(self,limit):
        self.remaining=limit
        self.limited=False

    def spend(self,cost):
        if cost>self.remaining:
            self.limited=True
            return False
        self.remaining-=cost
        return True


def delta(a,b):
    return (b-a+180)%360-180


def distance(a,b):
    return geom.dist((0,0),geom.xy(b[3:5],*a[3:5]))


def bearing(a,b):
    x,y=geom.xy(b[3:5],*a[3:5])
    return math.degrees(math.atan2(x,y))%360


def sane_leg(a,b, moving=True):
    dt=b[0]-a[0]
    if not 15<=dt<=150 or abs(a[3])>80 or abs(b[3])>80 or abs(a[4]-b[4])>1:
        return False
    d=distance(a,b)
    implied=d*3600/(1852*dt)
    if implied>2*max(a[1],b[1])+2:
        return False
    if not moving:
        return True
    if (a[2] is None or b[2] is None or min(a[1],b[1])<3
            or d<20 or implied<.3*min(a[1],b[1])):
        return False
    course=bearing(a,b)
    return min(abs(delta(a[2],course)),abs(delta(b[2],course)))<=55


def evidence(ident,first,last,detail):
    return {"mmsi":ident,"name":last[5] or None,
            "first_report_utc":utc(int(first[0])),"confirm_report_utc":utc(int(last[0])),
            "measurement":detail[:200]}


def coherent_loop(points):
    """One observed near return with coherent COG and plausible ground legs."""
    if len(points)<6 or points[-1][0]-points[0][0]<240:
        return None
    turns=[delta(a[2],b[2]) for a,b in zip(points,points[1:])]
    total=sum(turns)
    absolute=sum(abs(t) for t in turns)
    if abs(total)<290 or not absolute or abs(total)/absolute<.82 or max(map(abs,turns))>120:
        return None
    travel=sum(distance(a,b) for a,b in zip(points,points[1:]))
    if travel<300 or distance(points[0],points[-1])>.35*travel:
        return None
    return total,travel


def circular(points):
    # At least two separately supported near returns in one continuous
    # observation history. An approved single loop never exempts this check.
    if len(points)<11:
        return None
    if points[-1][0]-points[0][0]<480:
        return None
    valid=[sane_leg(a,b) for a,b in zip(points,points[1:])]
    start=len(points)-1
    while start>0 and valid[start-1]:
        start-=1
    segment=points[start:]
    if len(segment)<11 or sum(abs(delta(a[2],b[2])) for a,b in zip(segment,segment[1:]))<600:
        return None
    for i in range(len(segment)-10):
        for split in range(i+5,len(segment)-5):
            first=coherent_loop(segment[i:split+1])
            second=coherent_loop(segment[split:])
            if (first and second and first[0]*second[0]>0
                    and abs(first[0]+second[0])>=600 and segment[-1][0]-segment[i][0]>=480):
                return segment[i],segment[-1],f"Two coherent near-return tracks; cumulative COG turn {abs(first[0]+second[0]):.0f} deg over {(segment[-1][0]-segment[i][0])/60:.1f} min; sampled path {(first[1]+second[1])/1000:.2f} km"
    return None


def erratic(points):
    points=[p for p in points if points[-1][0]-p[0]<=WINDOW]
    if len(points)<6:
        return None
    start=len(points)-1
    while start>0 and min(points[start-1][1],points[start][1])>=6 and sane_leg(points[start-1],points[start]):
        start-=1
    segment=points[start:]
    if len(segment)<6 or segment[-1][0]-segment[0][0]<240:
        return None
    # A single sharp turn or two normal opposing river bends is insufficient.
    sharp=[delta(a[2],b[2]) for a,b in zip(segment,segment[1:]) if abs(delta(a[2],b[2]))>=85]
    consecutive=[]
    for turn in sharp:
        if consecutive and consecutive[-1]*turn>0:
            consecutive=[]
        consecutive.append(turn)
        if len(consecutive)>=5:
            return segment[0],segment[-1],f"{len(consecutive)} alternating sharp COG changes (>=85 deg); SOG >=6 kn; ground tracks corroborate changes over {(segment[-1][0]-segment[0][0])/60:.1f} min"
    return None


def area_class(index,point,budget=None):
    land=False
    water=False
    rows=index.near(point,65)
    cost=sum(len(r["points"]) for r in rows)
    # Evaluate all overlapping explicit features or none; never miss a
    # mapped-water veto just because the CPU budget has been exhausted.
    if len(rows)>64 or cost>6000:
        if budget:
            budget.limited=True
        return None
    if budget and not budget.spend(cost+len(rows)+1):
        return None
    for row in rows:
        vertices=geom.local_vertices(row,point)
        gap=geom.nearest(vertices)[0]
        within=geom.inside((0,0),vertices)
        if row["kind"]=="Mapped water" and (within or gap<=30):
            water=True
        elif row["kind"]=="Mapped land use" and within and gap>=60:
            land=True
    # Known water always vetoes mapped land context. Missing water is
    # never used as positive evidence of land.
    return "water" if water else "land" if land else None


def mapped_waterway_turn(a,b,c,areas,structures=None,budget=None,geography=None):
    """Retrospective geographic context, not a route or navigation prediction.

    Compare the *received* approach and departure with complete mapped
    water rings. An explicitly mapped turning point/basin can corroborate
    an aligned turn up to 180 degrees. Otherwise the ordinary 90–145 degree
    turn needs a nearby corroborated bank/quay. Neither an unverified
    polygon edge nor open water is enough. Neither the sampled chord nor the extension is
    claimed to be a received vessel position or a safe route.
    """
    if (not areas or not all(len(p)>7 and p[2] is not None and 3<=p[1]<=12
                            and p[7]==a[7] and p[7]!="amphibious" for p in (a,b,c))
            or abs(delta(a[2],b[2]))<90
            or not sane_leg(a,b) or not sane_leg(b,c)
            or abs(delta(b[2],c[2]))>30):
        return None
    turning=geography.near(b,{"Turning point","Turning basin"}) if geography else None
    # The wider angle is available only at a positive mapped turning feature.
    if abs(delta(a[2],b[2]))>145 and not turning:
        return None
    incoming,outgoing=bearing(a,b),bearing(b,c)
    if abs(delta(a[2],incoming))>30 or abs(delta(c[2],outgoing))>30:
        return None
    da,dc=distance(a,b),distance(b,c)
    if not (60<=da<=600 and 60<=dc<=600):
        return None
    budget=budget if budget is not None else WorkBudget(MAP_AREA_WORK)
    try:
        # Project only a bounded local geometry comparison in metres. The
        # hypothetical straight line is not a predicted or observed track.
        rows=areas.near(b,max(220,da,dc)+20)
        if not rows or len(rows)>64 or sum(len(r["points"]) for r in rows)>6000:
            return None
        water=[geom.local_vertices(r,b) for r in rows if r["kind"]=="Mapped water" and r["ring"]]
        land=[geom.local_vertices(r,b) for r in rows if r["kind"]=="Mapped land use" and r["ring"]]
        if not water:
            return None
        total=sum(map(len,water+land))
        start=geom.xy(a[3:5],*b[3:5])
        end=geom.xy(c[3:5],*b[3:5])
        def samples(end,d):
            n=math.ceil(d/20)
            return [(end[0]*i/n,end[1]*i/n) for i in range(n+1)]
        legs=samples(start,da)+samples(end,dc)
        # Charge a conservative full polygon scan for every test, including
        # boundary distances. Exhaustion means unknown, never normal.
        if not budget.spend(total*(2*len(legs)+40)):
            return None
        def in_water(p):
            return any(geom.inside(p,r) for r in water)
        def well_inside_water(p):
            return any(geom.inside(p,r) and geom.nearest(r,p)[0]>=5 for r in water)
        if not all(well_inside_water(p) for p in legs):
            return None
        if turning:
            return f"aligned observed legs in mapped water; near mapped {turning['kind'].lower()} ({turning['distance_m']} m)"
        angle=math.radians(incoming)
        probes=[(metres,(metres*math.sin(angle),metres*math.cos(angle))) for metres in range(20,201,20)]
        edge=next((i for i,(_,p) in enumerate(probes) if not in_water(p)),None)
        if edge is None or not 1<=edge<=7:
            return None
        # Disallow a transient gap between nearby mapped water features.
        beyond=probes[edge:edge+3]
        if len(beyond)<3 or any(in_water(p) for _,p in beyond):
            return None
        if any(geom.inside(p,r) and geom.nearest(r,p)[0]>=10 for _,p in beyond for r in land):
            return "aligned observed legs in mapped water; nearby bank corroborated by mapped land"
        if structures:
            # At the detected edge, an explicit mapped quay can corroborate
            # the water boundary even when the land-use layer is incomplete.
            edge_m=probes[edge][0]-10
            edge_point=(edge_m*math.sin(angle),edge_m*math.cos(angle))
            quays=[r for r in structures.near(b,220) if r["kind"]=="Quay"]
            cost=sum(len(r["points"]) for r in quays)
            if len(quays)>64 or cost>6000 or not budget.spend(2*cost+1):
                return None
            if any(geom.nearest(geom.local_vertices(r,b),edge_point)[0]<=25 for r in quays):
                return "aligned observed legs in mapped water; nearby water edge corroborated by mapped quay"
    except (OSError,ValueError,TypeError,KeyError,OverflowError):
        return None
    return None


def amphibious_context(points,index,budget=None):
    """Positive geometry only; unknown/partial coverage is not land."""
    if not index or not points or not all(len(p)>7 and p[7]=="amphibious" for p in points):
        return None
    try:
        classes=[area_class(index,p,budget) for p in points]
    except (OSError,ValueError,TypeError,KeyError,OverflowError):
        # Geometry faults must not interrupt motion or course monitoring.
        return None
    if all(c=="land" for c in classes):
        return "amphibious_land"
    if all(c in ("land","water") for c in classes) and classes[0]!=classes[-1]:
        return "amphibious_transition"
    return None


def amphibious_detail(context):
    return ("amphibious vehicle; mapped land movement" if context=="amphibious_land"
            else "amphibious vehicle; observed mapped land/water transition")


def land_track(points,index,budget=None):
    if not index or len(points)<3:
        return None,False,[]
    segment=points[-3:]
    if (segment[-1][0]-segment[0][0]<90 or not all(sane_leg(a,b) for a,b in zip(segment,segment[1:]))):
        return None,False,[]
    classes=[area_class(index,p,budget) for p in segment]
    comparable=all(c is not None for c in classes)
    if classes==["land"]*3 and distance(segment[0],segment[-1])>=150:
        return (segment[0],segment[-1],
                f"3 distinct moving AIS positions inside mapped land-use areas; displacement {distance(segment[0],segment[-1]):.0f} m over {(segment[-1][0]-segment[0][0]):.0f} s; transport or data error possible"),True,classes
    return None,comparable,classes


def stop_sequences(points,now):
    """Two corroborated moving reports, abrupt drop, three stable low reports."""
    if len(points)<5:
        return None
    for i in range(len(points)-5,-1,-1):
        a,b,c,d,e=points[i:i+5]
        if now-e[0]>WINDOW:
            break
        if not (min(a[1],b[1])>=6 and max(c[1],d[1],e[1])<=.8
                and 15<=c[0]-b[0]<=90 and e[0]-c[0]>=90
                and 15<=d[0]-c[0]<=150 and 15<=e[0]-d[0]<=150
                and sane_leg(a,b) and sane_leg(b,c,False)
                and 20<=distance(b,c)<=650
                and abs(delta(b[2],bearing(b,c)))<=40
                and max(distance(c,d),distance(c,e),distance(d,e))<=40):
            continue
        return a,b,c,d,e
    return None


def approach_to_object(row,sequence):
    _,b,c,d,e=sequence
    # The normal is derived from the *mapped* segment. Never use a bridge
    # deck or a lock centreline as a physical obstacle.
    # For long quay/lock boundaries, identify the actual segment nearest
    # the stopped position first. Compare the approach to that same segment,
    # not an unrelated portion of the boundary nearest the earlier report.
    if row["kind"]!="Bridge pier":
        vertices=geom.local_vertices(row,c)
        if len(vertices)<2:
            return None
        index=min(range(len(vertices)-1),key=lambda i:
                  geom.dist((0,0),geom.closest((0,0),vertices[i],vertices[i+1])))
        row=dict(row,points=row["points"][index:index+2],ring=False)
    v=geom.local_vertices(row,b)
    _,near,(p,q)=geom.nearest(v)
    toward=math.degrees(math.atan2(*near))%360
    if geom.dist((0,0),near)<20 or abs(delta(b[2],toward))>40:
        return None
    if row["kind"]!="Bridge pier":
        if geom.dist(p,q)<5:
            return None
        tangent=math.degrees(math.atan2(q[0]-p[0],q[1]-p[1]))%360
        angle=abs(delta(b[2],tangent))
        if not 60<=angle<=120:
            return None  # alongside travel and ordinary parallel berthing
    gaps=[geom.object_gap(row,x) for x in (b,c,d,e)]
    # Only use a hull footprint when all four offsets AND true heading
    # are available consistently; otherwise use antenna positions throughout.
    if any(geom.hull(x,x) is None for x in (b,c,d,e)):
        gaps=[geom.object_gap(row,x[:8]) for x in (b,c,d,e)]
        source="AIS position"
    else:
        source="approx. AIS hull"
    if gaps[0]-gaps[1]<40 or max(gaps[1:])>15:
        return None
    return gaps,source


def structure(sequence,maps,geography,budget=None):
    _,b,c,d,e=sequence
    structures=maps.get("structures")
    areas=maps.get("areas")
    candidates=structures.near(c,500) if structures else []
    # Density guard: ambiguous local geometry is insufficient, not safe.
    cost=sum(len(r["points"]) for r in candidates)*20
    if len(candidates)>64 or cost>60000:
        if budget:
            budget.limited=True
        return None,False
    if budget and not budget.spend(cost+1):
        return None,False
    for row in candidates:
        # A quay or lock boundary is also a normal destination. Require a
        # stronger abrupt incoming speed pattern than for a mapped pier.
        if row["kind"]!="Bridge pier" and (b[1]<8 or c[0]-b[0]>75):
            continue
        if row["kind"]=="Quay" and geography and b[7] in ("passenger","ferry","watertaxi"):
            nearby=geography.near(c)
            if nearby and nearby["kind"] in ("Ferry terminal","Berth") and nearby["distance_m"]<=75 and b[1]<10:
                continue
        found=approach_to_object(row,sequence)
        if found:
            gaps,source=found
            return (b,e,f"Possible contact near mapped {row['kind'].lower()}; SOG {b[1]:.1f} -> {c[1]:.1f} kn; {source} separation {gaps[0]:.0f} -> {gaps[1]:.0f} m; stable stopped reports"),True
    # Water-edge stop needs actual mapped water, a measured approach, no
    # nearby mapped berth/terminal/quay/lock context and strong deceleration.
    # This cannot detect underwater grounding; never call a stop proof of it.
    if areas and b[1]>=8 and not (geography and geography.near(c)):
        if not any(row["kind"] in ("Quay","Lock boundary","Lock gate") and
                   geom.object_gap(row,c[:8])<=100 for row in candidates):
            shoreline_rows=areas.near(c,100)
            shoreline_cost=20*sum(len(r["points"]) for r in shoreline_rows if r["kind"]=="Mapped water")
            if len(shoreline_rows)>64 or shoreline_cost>60000 or budget and not budget.spend(shoreline_cost+1):
                if budget:
                    budget.limited=True
                return None,False
            for row in shoreline_rows:
                if row["kind"]!="Mapped water":
                    continue
                vb=geom.local_vertices(row,b)
                vc=geom.local_vertices(row,c)
                if not geom.inside((0,0),vb) or not geom.inside((0,0),vc):
                    continue
                found=approach_to_object(row,sequence)
                if found:
                    gaps,source=found
                    return (b,e,f"Possible shoreline stop; SOG {b[1]:.1f} -> {c[1]:.1f} kn; {source} edge separation {gaps[0]:.0f} -> {gaps[1]:.0f} m; no bathymetry or contact confirmation"),True
    return None,bool(candidates or (areas and area_class(areas,c,budget)))


def pair_contact(left,right):
    _,b,c,d,e=left
    _,f,g,h,j=right
    if (abs(b[0]-f[0])>30 or abs(c[0]-g[0])>30 or abs(e[0]-j[0])>30
            or abs(delta(b[2],f[2]))<45):
        return None
    initial=distance(b,f)
    if not 80<=initial<=1200:
        return None
    # Require consistent use of direct AIS hull offsets; no illustrative
    # geometry, no assumed default length, no future projected CPA.
    hulls=all(geom.hull(p,p) is not None for p in (b,c,e,f,g,j))
    if hulls:
        before=geom.pair_gap(b,f)
        at=geom.pair_gap(c,g)
        after=geom.pair_gap(e,j)
        source="approx. AIS hull"
        limit=10
    else:
        before,at,after=initial,distance(c,g),distance(e,j)
        source="AIS position"
        limit=20
    if before-at<60 or max(at,after)>limit:
        return None
    return f"Two converging, time-matched AIS tracks; both SOG >=6 -> <=0.8 kn; {source} separation {before:.0f} -> {at:.0f} m; both followed by stable stopped reports"


def checks(previous,history,observations,now,maps=None,geography=None):
    """Only received histories and new distinct samples; bounded and local."""
    maps=maps or {}
    hits={r:{} for r in RULES}
    eligible={r:0 for r in RULES}
    informational={r:{} for r in RULES}
    stops={}
    moving_tracks=0
    known_area=0
    area_budget=WorkBudget(MAP_AREA_WORK)
    structure_budget=WorkBudget(MAP_STRUCTURE_WORK)
    def add(rule,ident,match):
        first,last,detail=match
        hits[rule][ident]=evidence(ident,first,last,detail)
    def add_info(rule,ident,match,context):
        first,last,detail=match
        informational[rule][ident]=dict(evidence(ident,first,last,
            detail+"; "+amphibious_detail(context)),classification=context,
            service_type="Amphibious vehicle")
    def add_turn(rule,ident,match,points):
        segment=[p for p in points if match[0][0]<=p[0]<=match[1][0]]
        context=amphibious_context(segment,maps.get("areas"),area_budget)
        # Repeated/circular patterns remain warnings if any water or
        # unknown geometry is involved, unlike isolated road manoeuvres.
        if context=="amphibious_land":
            add_info(rule,ident,match,context)
        else:
            add(rule,ident,match)
    order=sorted((observations or {}).items())
    if order:
        # Rotate the first examined identity between minute observations,
        # so a capped geometry budget cannot permanently favour the same
        # MMSIs. Motion-only checks still consider every advancing vessel.
        offset=int(now//60)%len(order)
        order=order[offset:]+order[:offset]
    for ident,point in order:
        points=history.get(ident,[])
        if (len(point)<8 or not points or points[-1][0]!=point[0]
                or not 0<=now-point[0]<=FRESH):
            continue
        old=previous.get(ident,[])
        advanced=not old or point[0]-old[-1][0]>=15
        # A previous contiguous stop remains evidence for another currently
        # advancing vessel, but duplicate reports cannot open a new pair.
        stop=stop_sequences(points,now)
        if stop:
            stops[ident]=(stop,advanced)
        if not advanced:
            continue
        valid_legs=[sane_leg(a,b) for a,b in zip(points,points[1:])]
        if stop or len(points)>=5 and sum(valid_legs[-4:])>=3:
            moving_tracks+=1
        continuous=len(points)-1
        while continuous>0 and valid_legs[continuous-1]:
            continuous-=1
        if len(points)-continuous>=11 and points[-1][0]-points[continuous][0]>=480:
            eligible["ais_persistent_turn"]+=1
            if (match:=circular(points)):
                add_turn("ais_persistent_turn",ident,match,points)
        if len(points)>=6 and all(valid_legs[-5:]):
            eligible["ais_erratic_course"]+=1
            if (match:=erratic(points)):
                add_turn("ais_erratic_course",ident,match,points)
        if maps.get("areas"):
            match,comparable,classes=land_track(points,maps["areas"],area_budget)
            eligible["ais_land_track"]+=int(comparable)
            is_amphibious=len(points)>=3 and all(len(p)>7 and p[7]=="amphibious" for p in points[-3:])
            if match:
                if is_amphibious:
                    add_info("ais_land_track",ident,match,"amphibious_land")
                else:
                    add("ais_land_track",ident,match)
            elif (is_amphibious and comparable and classes[0]!=classes[-1]
                    and distance(points[-3],points[-1])>=150):
                add_info("ais_land_track",ident,(points[-3],points[-1],
                    "3 distinct moving AIS reports; mapped land/water transition"),"amphibious_transition")
        if maps and stop:
            match,comparable=structure(stop,maps,geography,structure_budget)
            eligible["ais_structure_contact"]+=int(comparable)
            if match:
                add("ais_structure_contact",ident,match)
        elif maps and len(points)>=5:
            geo=maps.get("structures")
            areas=maps.get("areas")
            if (geo and geo.near(point,300)) or (areas and area_class(areas,point,structure_budget)):
                known_area+=1
    eligible["ais_structure_contact"]+=known_area
    # Index recent actual first stopped positions. Nearby candidates only,
    # never compare all vessels in the station across all histories.
    grid={}
    for ident,(seq,_) in stops.items():
        p=seq[2]
        key=(math.floor(p[0]/60),math.floor(p[3]*100),math.floor(p[4]*100))
        grid.setdefault(key,[]).append(ident)
    if moving_tracks>=2:
        eligible["ais_vessel_contact"]=moving_tracks
    found=set()
    for ident,(seq,advanced) in stops.items():
        p=seq[2]
        if abs(p[3])>80 or abs(p[4])>179.5:
            continue
        t,y,x=math.floor(p[0]/60),math.floor(p[3]*100),math.floor(p[4]*100)
        width=math.ceil(1/(1.11*math.cos(math.radians(p[3]))))+1
        peers=set()
        for dt in (-1,0,1):
            for dy in (-1,0,1):
                for dx in range(-width,width+1):
                    peers.update(grid.get((t+dt,y+dy,x+dx),()))
        if len(peers)>64:
            continue
        for other in sorted(peers):
            if other==ident:
                continue
            pair=tuple(sorted((ident,other)))
            if pair in found:
                continue
            found.add(pair)
            other_seq,other_advanced=stops[other]
            if not (advanced or other_advanced):
                continue
            if detail:=pair_contact(seq,other_seq):
                add("ais_vessel_contact",ident,(seq[1],seq[-1],detail))
                add("ais_vessel_contact",other,(other_seq[1],other_seq[-1],detail))
    details={
        "ais_persistent_turn":"two separately corroborated coherent near-return turns",
        "ais_erratic_course":"repeated alternating course changes",
        "ais_land_track":"repeated moving positions over explicitly mapped land use",
        "ais_structure_contact":"approach and abrupt stop close to mapped structure or shoreline",
        "ais_vessel_contact":"time-matched converging vessel tracks followed by abrupt stable stops",
    }
    output={}
    for rule in RULES:
        count=len(hits[rule])
        if count:
            observation=details[rule]
            if rule=="ais_structure_contact":
                kinds=[kind for kind in ("bridge pier","quay","lock boundary","lock gate","shoreline")
                       if any(kind in row["measurement"].lower() for row in hits[rule].values())]
                if kinds:
                    observation+=" ("+", ".join(kinds)+")"
            output[rule]={"state":"bad","detail":f"{count} vessel(s): {observation}. Advisory observations only; cause, contact, grounding and safety not verified.",
                          "confirmed_count":count,"comparable_count":max(count,eligible[rule]),
                          "local_vessels":list(hits[rule].values())[:LIMIT],"local_vessels_omitted":max(0,count-LIMIT)}
        elif (rule=="ais_land_track" and area_budget.limited or
              rule=="ais_structure_contact" and structure_budget.limited):
            output[rule]={"state":"hold","detail":"Geometry work limit reached; remaining reports were not assessed. No safety conclusion."}
        elif eligible[rule]:
            output[rule]={"state":"ok","detail":f"No matching {details[rule]} in comparable received observations. Limited coverage; not a safety assessment.",
                          "comparable_count":eligible[rule]}
        else:
            missing=(rule=="ais_land_track" and not maps.get("areas") or
                     rule=="ais_structure_contact" and not maps)
            output[rule]={"state":"unknown","detail":"Mapped geometry unavailable or paused; no reliable assessment" if missing else
                          "Waiting for sufficient distinct fresh reports and applicable map/traffic context"}
        info=list(informational[rule].values())
        if info:
            output[rule]["manoeuvre_examples"]=info[:LIMIT]
            output[rule]["manoeuvre_counts"]={kind:sum(e["classification"]==kind for e in info)
                for kind in ("amphibious_land","amphibious_transition")}
            output[rule]["detail"]+=f" {len(info)} amphibious vehicle context observation(s), information only; not verified safe."
    return output
