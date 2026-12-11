"""PBS NRP v1.0.22.9: LOCAL .osm.pbf as offline OSM road/building authority.

Only a pre-existing user-selected PBF is read. There are NO network requests.
A disk-backed PyOsmium node-location index bounds RAM consumption while
scanning a country-wide extract; completed area snapshots are cached by
exact source file identity and project bbox. The original PBF is never edited.
"""
import hashlib
import gc
import math
import multiprocessing
import queue
import shutil
import time
import os
import tempfile
from pathlib import Path

from osm_acquisition import _read_cache, _write_cache

CACHE_FORMAT=1
MAX_FEATURES=250000
MAX_BBOX_SPAN=0.70


def _validate_bbox(bb):
    if len(bb)!=4 or not all(math.isfinite(float(v)) for v in bb):
        raise ValueError("Batas area proyek tidak valid")
    w,s,e,n=tuple(map(float,bb))
    if not (-180<=w<e<=180 and -90<=s<n<=90):
        raise ValueError("Koordinat area KMZ tidak valid")
    if (e-w)>MAX_BBOX_SPAN or (n-s)>MAX_BBOX_SPAN:
        raise ValueError("Area terlalu luas untuk ekstraksi lokal. Gunakan KMZ per wilayah.")
    return w,s,e,n


def source_identity(path):
    """Source fingerprint invalidates cached geometry when PBF changes."""
    selected=Path(path).expanduser().resolve()
    if not selected.is_file() or selected.suffix.lower()!=".pbf":
        raise FileNotFoundError(
            "Pilih file .osm.pbf yang sudah disimpan di laptop (bukan URL).")
    if selected.stat().st_size<128:
        raise ValueError("File PBF kosong/tidak valid")
    stat=selected.stat()
    return {"file":str(selected),"bytes":stat.st_size,"mtime_ns":stat.st_mtime_ns}


def snapshot_path(path,bb,cache_dir):
    identity=source_identity(path)
    coords=_validate_bbox(bb)
    signature={"file":os.path.normcase(identity["file"]),
               "bytes":identity["bytes"],"mtime_ns":identity["mtime_ns"],
               "bbox":[round(x,7) for x in coords],"version":CACHE_FORMAT}
    raw=repr(sorted(signature.items())).encode("utf-8")
    digest=hashlib.sha256(raw).hexdigest()[:28]
    return os.path.join(cache_dir,"pbf_area_"+digest+".json")


def _geometry_parts(geom,allowed):
    if geom.is_empty:
        return
    if geom.geom_type in allowed:
        yield geom
    elif hasattr(geom,"geoms"):
        for part in geom.geoms:
            yield from _geometry_parts(part,allowed)


def _clip_way(points,area,is_building):
    """Clip linear and polygon ways to project bounding box, never invent data."""
    from shapely.geometry import LineString,Polygon
    if len(points)<(3 if is_building else 2):
        return []
    minx=min(p[0] for p in points)
    maxx=max(p[0] for p in points)
    miny=min(p[1] for p in points)
    maxy=max(p[1] for p in points)
    w,s,e,n=area.bounds
    if maxx<w or minx>e or maxy<s or miny>n:
        return []
    try:
        shape=Polygon(points) if is_building else LineString(points)
        if not shape.is_valid and is_building:
            shape=shape.buffer(0)
        clipped=shape.intersection(area)
        if is_building:
            return [[(float(x),float(y)) for x,y in part.exterior.coords]
                    for part in _geometry_parts(clipped,{"Polygon"})
                    if part.area>1e-13 and len(part.exterior.coords)>=4]
        return [[(float(x),float(y)) for x,y in part.coords]
                for part in _geometry_parts(clipped,{"LineString","LinearRing"})
                if len(part.coords)>=2 and part.length>1e-11]
    except (ValueError,TypeError):
        return []


def extract_osm_pbf(path,bbox,cache_dir=None,progress=None,roads_only=False,
                    _worker=False,_node_dir=None):
    """Read user-local Indonesia .osm.pbf, clip to KMZ, cache source+area snapshot.

    Does not use Overpass or download anything. A repeat with an unchanged
    PBF and bbox reads the completed JSON snapshot and returns immediately.

    For national PBF the FIRST extraction scans the source and builds a
    temporary on-disk node index. Cached repeated projects skip this scan.
    """
    identity=source_identity(path)
    bbox=_validate_bbox(bbox)
    folder=(cache_dir or os.path.join(os.path.expanduser("~"),
                                    ".pbs_nrp","osm_pbf_cache"))
    os.makedirs(folder,exist_ok=True)
    progress=progress or (lambda message:None)
    destination=snapshot_path(path,bbox,folder)
    cached=_read_cache(destination)
    if (cached is not None and cached.get("cache_format")==CACHE_FORMAT
            and cached.get("source_identity")==identity and
            cached.get("bbox")==list(bbox)):
        features=cached["features"]
        roads=[x["points"] for x in features if x.get("category")=="roads"]
        buildings=[x["points"] for x in features if x.get("category")=="buildings"]
        progress(f"OSM PBF: CACHE HIT · {len(roads):,} jalan, "
                 f"{len(buildings):,} bangunan · tidak membaca PBF ulang")
        return {"roads":roads,"buildings":[] if roads_only else buildings,
                "source":"OpenStreetMap PBF lokal (cache)",
                "bbox":bbox,"partial":False,"failed_tiles":0,
                "successful_tiles":1,"total_tiles":1,"warnings":[],
                "pbf_cache":"HIT","pbf_source":identity["file"],
                "pbf_scanned_ways":cached.get("scanned_ways",0)}

    if not _worker:
        # Run native PyOsmium in its own process. This is mandatory on
        # Windows: a sparse_file_array can retain its OS handle even after
        # Python GC. The child process exits to release the mapping before
        # the parent removes its potentially huge temporary node index.
        return _extract_isolated(identity["file"],bbox,folder,progress,
                                 roads_only=roads_only)
    try:
        import osmium
    except ImportError as exc:
        raise RuntimeError(
            "Modul osmium tidak ada di build aplikasi. Gunakan paket EXE "
            "Windows yang menyertakan parser PBF.") from exc
    from shapely.geometry import box
    area=box(*bbox)
    results={}
    scan_count=[0]
    skipped_missing=[0]
    progress("OSM PBF: memindai berkas lokal dan membangun indeks node di disk")

    class BBoxHandler(osmium.SimpleHandler):
        def way(self,way):
            tags=way.tags
            highway=tags.get("highway")
            building=tags.get("building")
            if not highway and not building:
                return
            scan_count[0]+=1
            if scan_count[0]%35000==0:
                progress(f"OSM PBF: {scan_count[0]:,} way jalan/bangunan diperiksa; "
                         f"{len(results):,} geometri area disimpan")
            kinds=[]
            if highway and highway not in ("proposed","construction"):
                kinds.append("roads")
            if building and building!="no":
                kinds.append("buildings")
            if not kinds:
                return
            pts=[]
            for ref in way.nodes:
                loc=ref.location
                if not loc.valid():
                    skipped_missing[0]+=1
                    return
                pts.append((float(loc.lon),float(loc.lat)))
            for kind in kinds:
                # Include ways crossing bbox even when neither endpoint
                # falls inside it. Shapely clips actual source geometry.
                for partidx,ring in enumerate(_clip_way(pts,area,kind=="buildings")):
                    results[(kind,int(way.id),partidx)]={"category":kind,
                        "key":f"{kind}:{way.id}:{partidx}","points":ring}
                    if len(results)>MAX_FEATURES:
                        raise ValueError(
                            "Terlalu banyak fitur OSM dalam bbox. "
                            "Kecilkan area proyek agar CAD tetap responsif.")

    if not _node_dir or not os.path.isdir(_node_dir):
        raise RuntimeError("Folder indeks PBF sementara tidak tersedia")
    node_index=str(Path(_node_dir)/"nodes.cache")
    handler=BBoxHandler()
    try:
        handler.apply_file(identity["file"],locations=True,
                           idx="sparse_file_array,"+node_index)
    except Exception as exc:
        raise RuntimeError(
            "Pembacaan PBF lokal gagal. Periksa file PBF, izin tulis "
            "cache, dan ruang disk: "+str(exc)[:220]) from exc
    finally:
        del handler
        gc.collect()

    features=list(results.values())
    roads=sum(x["category"]=="roads" for x in features)
    buildings=len(features)-roads
    progress(f"OSM PBF: ekstraksi selesai · {roads:,} jalan, "
             f"{buildings:,} footprint, {scan_count[0]:,} ways diperiksa")
    _write_cache(destination,{"features":features,"bbox":list(bbox),
                "source_identity":identity,"cache_format":CACHE_FORMAT,
                "scanned_ways":scan_count[0],
                "skipped_missing_nodes":skipped_missing[0]})
    return {"roads":[x["points"] for x in features
                     if x["category"]=="roads"],
            "buildings":[] if roads_only else
                        [x["points"] for x in features if x["category"]=="buildings"],
            "source":"OpenStreetMap PBF lokal",
            "bbox":bbox,"partial":False,"failed_tiles":0,
            "successful_tiles":1,"total_tiles":1,"warnings":[],
            "pbf_cache":"BUILT","pbf_source":identity["file"],
            "pbf_scanned_ways":scan_count[0],
            "pbf_skipped_invalid_ways":skipped_missing[0]}


def _scan_child(path,bbox,folder,node_dir,events):
    """Separate interpreter exits after writing JSON to release Windows mmap."""
    try:
        extract_osm_pbf(path,bbox,cache_dir=folder,
                        progress=lambda msg:events.put(("progress",msg)),
                        _worker=True,_node_dir=node_dir)
        events.put(("done",""))
    except BaseException as exc:
        events.put(("error",f"{type(exc).__name__}: {str(exc)[:500]}"))


def _extract_isolated(path,bbox,folder,progress,roads_only=False):
    """Run heavy native PBF parsing in child; no Tk calls or HTTP requests."""
    ctx=multiprocessing.get_context("spawn")
    node_dir=tempfile.mkdtemp(prefix="nrp_pbf_nodes_",dir=folder)
    events=ctx.Queue()
    child=ctx.Process(target=_scan_child,
                      args=(path,bbox,folder,node_dir,events),
                      name="NRP-PBF-Offline-Extractor",daemon=True)
    status=None
    try:
        child.start()
        while True:
            try:
                event=events.get(timeout=.35)
            except queue.Empty:
                if not child.is_alive():
                    break
                continue
            kind,msg=event
            if kind=="progress":
                progress(msg)
            elif kind in ("done","error"):
                status=(kind,msg)
                break
        # Child wrote and atomically finalized cached result before DONE.
        child.join(timeout=8)
        if child.is_alive():
            # Only kill our PRIVATE parser process, never the GUI.
            # Snapshot is already complete, and file handle is released.
            child.terminate()
            child.join(timeout=5)
        if status is None or status[0]=="error":
            reason=status[1] if status else f"worker exit={child.exitcode}"
            raise RuntimeError("Ekstraksi PBF lokal gagal: "+reason)
        # Read the newly created snapshot. Never scan the PBF a second time.
        output=extract_osm_pbf(path,bbox,cache_dir=folder,
                               progress=lambda message:None,roads_only=roads_only,
                               _worker=True,_node_dir=node_dir)
        if output.get("pbf_cache")!="HIT":
            raise RuntimeError("Snapshot PBF tidak tersedia setelah worker selesai")
        output["pbf_cache"]="BUILT"
        output["source"]="OpenStreetMap PBF lokal (offline)"
        progress(f"OSM PBF: ekstraksi selesai · {len(output['roads']):,} jalan, "
                 f"{len(output['buildings']):,} bangunan · cache disimpan")
        return output
    finally:
        if child.is_alive():
            child.terminate()
            child.join(timeout=5)
        events.close()
        events.join_thread()
        # Index is closed when child process exits. Bound repeated cleanup
        # attempts against antivirus scanning the file on Windows.
        for attempt in range(4):
            try:
                shutil.rmtree(node_dir)
                break
            except FileNotFoundError:
                break
            except PermissionError:
                time.sleep(.20*(attempt+1))
