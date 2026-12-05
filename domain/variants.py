"""Resolve balanced teaching evidence packs under budget and source permissions.

A connected station receives one online bundle per phase. A disconnected
station receives a printed paper page instead. The dough condition is unknown
until the bench opens, so the page carries two routes: both share the opening
excerpt, each has its own action excerpt, and each action has a closing excerpt
that follows it. Every route must fit the station minutes on its own, and the
whole page may hold at most five distinct excerpts.
"""
from itertools import product

from domain import manuals, parse, program, samples
from runtime.errors import BusinessError

CONDITIONS=("dry","wet")
PAPER_PAGE_LIMIT=5


def pack(conn,key):
    return parse.lookup(conn.execute("SELECT * FROM packs WHERE code=?",(key,)),"evidence pack")


def ranked_fragments(conn,station):
    score_default,scores=samples.scores(conn,station["craft"],station["start_at"])
    return conn.execute(
        "SELECT e.*,b.epoch,COALESCE(b.licence_until,'') licence_until FROM excerpts e "
        "JOIN booklets b ON b.code=e.booklet WHERE b.craft=? AND b.state='open' "
        "AND b.licence_until>=? AND e.min_level<=? ORDER BY e.code",
        (station["craft"],station["start_at"][:10],station["audience_level"]),
    ).fetchall(),score_default,scores


def choose(station, rows, default, probabilities):
    groups={kind:[] for kind in manuals.PARTS}
    for row in rows:
        # A closing excerpt only makes sense on the paper route that prints its action.
        if row["kind"]=="cleanup" and row["follows"] is not None:
            continue
        score=probabilities.get(row["code"],default)
        groups[row["kind"]].append((row,score))
    # Keep the shortest best-scoring excerpt at each minute length. This preserves the optimum feasible bundle.
    options=[]
    for kind in manuals.PARTS:
        explicit={}
        for row,score in sorted(groups[kind],key=lambda item:(-item[1],item[0]["code"])):
            explicit.setdefault(row["minutes"],(row,score))
        options.append(list(explicit.values()))
    fits=(pick for pick in product(*options) if sum(r["minutes"] for r,_ in pick)<=station["mins"])
    try:
        best=min(fits,key=lambda pick:(-sum(f for _,f in pick),sum(r["minutes"] for r,_ in pick),
                                       tuple(r["code"] for r,_ in pick)))
    except ValueError as error:
        raise BusinessError("No complete teaching pack fits the station time and current permissions") from error
    used=sum(row["minutes"] for row,_ in best)
    ordered=[(row,score,"primary") for row,score in best]
    for row,_ in best:
        alternate=[(r,p) for r,p in groups[row["kind"]]
                   if r["code"]!=row["code"] and used-row["minutes"]+r["minutes"]<=station["mins"]]
        if alternate:
            change,score=min(alternate,key=lambda item:(-item[1],item[0]["minutes"],item[0]["code"]))
            ordered.append((change,score,"alternate"))
    return used,ordered


def _closings(rows,action):
    return [row for row in rows if row["kind"]=="cleanup" and row["follows"]==action["code"]]


def choose_paper(station, rows, default, probabilities):
    """Return a shared opening plus a dry and wet action with a closing for each.

    The score of a page is the sum of the per-excerpt historical selection
    probabilities over its distinct excerpts, so the chosen page both reuses
    the opening (fewer lines for the presenter to learn) and leans on
    fragments the floor has actually selected before.
    """
    scores={row["code"]:probabilities.get(row["code"],default) for row in rows}
    setups=[row for row in rows if row["kind"]=="setup"]
    motions=[row for row in rows if row["kind"]=="motion"]
    cleanups=[row for row in rows if row["kind"]=="cleanup"]
    if not setups or len(motions)<2:
        raise BusinessError("No complete paper pack fits the station time and current permissions")
    best=None
    for opening in setups:
        for dry in motions:
            dry_ends=_closings(cleanups,dry)
            if not dry_ends:
                continue
            for wet in motions:
                if wet["code"]==dry["code"]:
                    continue
                wet_ends=_closings(cleanups,wet)
                if not wet_ends:
                    continue
                for dry_end in dry_ends:
                    for wet_end in wet_ends:
                        distinct={opening["code"],dry["code"],wet["code"],
                                  dry_end["code"],wet_end["code"]}
                        dry_total=opening["minutes"]+dry["minutes"]+dry_end["minutes"]
                        wet_total=opening["minutes"]+wet["minutes"]+wet_end["minutes"]
                        if len(distinct)>PAPER_PAGE_LIMIT:
                            continue
                        if dry_total>station["mins"] or wet_total>station["mins"]:
                            continue
                        gain=sum(scores[code] for code in distinct)
                        key=(-gain,len(distinct),dry_total+wet_total,tuple(sorted(distinct)))
                        if best is None or key<best[0]:
                            best=(key,opening,dry,dry_end,wet,wet_end,dry_total,wet_total)
    if best is None:
        raise BusinessError("Two complete paper routes do not fit the station minutes")
    _,opening,dry,dry_end,wet,wet_end,dry_total,wet_total=best
    routes={"dry":{"setup":opening["code"],"motion":dry["code"],"cleanup":dry_end["code"]},
            "wet":{"setup":opening["code"],"motion":wet["code"],"cleanup":wet_end["code"]}}
    ordered=[(row,scores[row["code"]],"primary") for row in (opening,dry,dry_end,wet,wet_end)]
    return max(dry_total,wet_total),ordered,routes


def issue(conn,body,_role):
    key=parse.code(body["code"],"evidence pack")
    event=program.station(conn,body["station"])
    if event["state"]!="booked":
        raise BusinessError("Only a booked demonstration may issue a new evidence pack")
    badge=program.qualified(conn,event)
    ranked=ranked_fragments(conn,event)
    routes=None
    if event["offline"]:
        duration,fragments,routes=choose_paper(event,*ranked)
        mode="paper"
    else:
        duration,fragments=choose(event,*ranked)
        mode="online"
    conn.execute("UPDATE packs SET state='superseded' WHERE station=? AND state='issued'", (event["station"],))
    conn.execute(
        "INSERT INTO packs(code,station,station_revision,badge_revision,min_total,pack_count,state,mode) "
        "VALUES(?,?,?,?,?,?,'issued',?)",
        (key,event["station"],event["revision"],badge["revision"],duration,len(fragments),mode),
    )
    conn.executemany("INSERT INTO candidates VALUES(?,?,?,?,?,?)",
                     [(key,index,row["code"],row["epoch"],score,status)
                      for index,(row,score,status) in enumerate(fragments,1)])
    if routes is not None:
        conn.executemany("INSERT INTO paper_routes VALUES(?,?,?,?)",
                         [(key,condition,phase,code)
                          for condition,route in routes.items()
                          for phase,code in route.items()])
    return inspect(conn,{"pack":key},"operator")


def paper_route(conn,record):
    """The signed route for a paper pack: the condition witnessed at the opening."""
    station=program.station(conn,record["station"])
    condition=station["condition"]
    if condition not in CONDITIONS:
        raise BusinessError("Paper pack requires the dough condition witnessed at opening")
    rows=conn.execute("SELECT phase,excerpt FROM paper_routes WHERE pack=? AND condition=?",
                      (record["code"],condition)).fetchall()
    if not rows:
        raise BusinessError("Paper pack has no printed route for this dough condition")
    return {row["phase"]:row["excerpt"] for row in rows}


def on_signed_route(conn,record,excerpt):
    if record["mode"]!="paper":
        return True
    return excerpt in paper_route(conn,record).values()


def usable(conn,record,excerpt):
    if record["state"]=="superseded":
        raise BusinessError("Evidence pack has been superseded")
    station=program.station(conn,record["station"])
    badge=program.qualified(conn,station)
    if station["state"]=="cancelled" or station["revision"] not in (
        record["station_revision"],record["station_revision"]+1,record["station_revision"]+2,
    ):
        raise BusinessError("Station is no longer eligible for the issued evidence")
    if badge["revision"]!=record["badge_revision"]:
        raise BusinessError("Presenter qualification was revised; issue fresh evidence")
    candidate=conn.execute("SELECT * FROM candidates WHERE pack=? AND excerpt=?",(record["code"],excerpt)).fetchone()
    if candidate is None:
        raise BusinessError("Excerpt was not issued in this pack")
    item=manuals.fragment(conn,excerpt)
    if item["epoch"]!=candidate["epoch"] or not manuals.current_for(
        item,station["craft"],station["start_at"][:10],station["audience_level"],
    ):
        raise BusinessError("Source permission or epoch revoked this excerpt")
    return station,item


def _printed(conn,record,code):
    try:
        fragment=usable(conn,record,code)[1]
    except BusinessError as error:
        return {"excerpt":code,"blocked":str(error)}
    return {"excerpt":code,"caption":fragment["caption"],"source":fragment["booklet"],
            "page":fragment["source_page"],"phase":fragment["kind"],"minutes":fragment["minutes"],
            "follows":fragment["follows"]}


def inspect(conn,body,_role):
    record=pack(conn,body["pack"])
    out=[]
    loaded=conn.execute("SELECT * FROM candidates WHERE pack=? ORDER BY position",(record["code"],)).fetchall()
    for item in loaded:
        try:
            _,fragment=usable(conn,record,item["excerpt"])
        except BusinessError as error:
            out.append({"excerpt":item["excerpt"],"position":item["position"],"blocked":str(error)})
        else:
            out.append({"excerpt":item["excerpt"],"caption":fragment["caption"],"source":fragment["booklet"],
                        "page":fragment["source_page"],"phase":fragment["kind"],"minutes":fragment["minutes"],
                        "position":item["position"],"variant":item["status"],"posterior":item["probability"],
                        "follows":fragment["follows"]})
    result={"pack":record,"fragments":out,"routes":None,"signed_condition":None}
    if record["mode"]=="paper":
        result["signed_condition"]=program.station(conn,record["station"])["condition"]
        routes={condition:{"setup":None,"motion":None,"cleanup":None,"minutes":0}
                for condition in CONDITIONS}
        for row in conn.execute(
            "SELECT r.condition,r.phase,r.excerpt,e.minutes FROM paper_routes r "
            "JOIN excerpts e ON e.code=r.excerpt WHERE r.pack=? ORDER BY r.condition,r.phase",
            (record["code"],),
        ):
            routes[row["condition"]][row["phase"]]=_printed(conn,record,row["excerpt"])
            routes[row["condition"]]["minutes"]+=row["minutes"]
        result["routes"]={"dry":routes["dry"],"wet":routes["wet"]}
    return result


def _selection(conn,record):
    return conn.execute(
        "SELECT s.excerpt FROM sightings s JOIN uses u ON u.sighting=s.id "
        "WHERE s.pack=? AND u.mark='selected' ORDER BY s.first_seen,s.excerpt", (record["code"],),
    ).fetchall()


def collect(conn,body,_role):
    record=pack(conn,body["pack"])
    station=program.station(conn,record["station"])
    if record["state"]!="issued" or station["state"]!="finished":
        raise BusinessError("Collection requires a completed floor demonstration")
    excerpts=[usable(conn,record,row["excerpt"])[1] for row in _selection(conn,record)]
    if record["mode"]=="paper":
        route=paper_route(conn,record)
        by_phase={row["kind"]:row for row in excerpts}
        if len(excerpts)!=len(manuals.PARTS) or set(by_phase)!=set(manuals.PARTS):
            raise BusinessError("Completed evidence requires one witnessed selection per phase")
        if any(by_phase[phase]["code"]!=code for phase,code in route.items()):
            raise BusinessError("Selection is not on the paper route signed at opening")
        if sum(row["minutes"] for row in excerpts)>station["mins"]:
            raise BusinessError("Witnessed selections exceed the teaching time")
        conn.execute("UPDATE packs SET state='collected' WHERE code=?",(record["code"],))
        return {"pack":pack(conn,record["code"]),"condition":station["condition"],"selected":[
            {"excerpt":by_phase[phase]["code"],"caption":by_phase[phase]["caption"],
             "phase":phase,"booklet":by_phase[phase]["booklet"],"page":by_phase[phase]["source_page"]}
            for phase in manuals.PARTS
        ]}
    expected=sorted(manuals.PARTS)
    if sorted(row["kind"] for row in excerpts)!=expected:
        raise BusinessError("Completed evidence requires one witnessed selection per phase")
    if sum(row["minutes"] for row in excerpts)>station["mins"]:
        raise BusinessError("Witnessed alternates exceed the teaching time")
    conn.execute("UPDATE packs SET state='collected' WHERE code=?",(record["code"],))
    return {"pack":pack(conn,record["code"]),"selected":[
        {"excerpt":row["code"],"caption":row["caption"],"phase":row["kind"],
         "booklet":row["booklet"],"page":row["source_page"]} for row in excerpts
    ]}
