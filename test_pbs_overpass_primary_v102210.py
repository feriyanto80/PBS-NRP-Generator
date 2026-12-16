"""v1.0.22.10 PBS Primary Overpass: real HTTP contract mocked offline.

No external network needed. Regression proves PRIMARY first, failover after
HTTP 429/503 or invalid JSON, persistent tile cache authority, and recovery.
"""
import io
import json
import tempfile
import unittest
import urllib.error

import osm_acquisition as osm
import osm_road_recovery as roads
from overpass_gateway import (
    DEFAULT_PRIMARY,PUBLIC_BACKUPS,OverpassHealth,get_endpoints,
    validate_endpoint,endpoint_label,
)

BB=(107.10,-6.10,107.104,-6.096)
PRIMARY="https://osm.pbsgroup.id/api/interpreter"
BACKUP="https://overpass.private.coffee/api/interpreter"
ENDPOINTS=(PRIMARY,BACKUP)
WAY={"type":"way","id":777,"tags":{"highway":"residential"},
     "geometry":[{"lon":107.100,"lat":-6.100},
                 {"lon":107.103,"lat":-6.097}]}
HOUSE={"type":"way","id":779,"tags":{"building":"yes"},
       "geometry":[{"lon":107.100,"lat":-6.100},
                   {"lon":107.101,"lat":-6.098}]}


class Response:
    def __init__(self,body):
        self.content=io.BytesIO(json.dumps(body).encode("utf-8"))
    def __enter__(self):return self.content
    def __exit__(self,*args):pass


class PBSPrimaryTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.folder=t.name
        self.messages=[]
        self.calls=[]

    def request(self,request,timeout=45):
        self.calls.append(request.full_url)
        return Response({"elements":[WAY,HOUSE]})

    def test_pbs_is_first_and_backup_endpoints_follow(self):
        self.assertEqual(osm.ENDPOINTS[0],DEFAULT_PRIMARY)
        self.assertEqual(roads.ENDPOINTS[0],DEFAULT_PRIMARY)
        self.assertEqual(get_endpoints()[0],PRIMARY)
        self.assertTrue(len(PUBLIC_BACKUPS)>=2)
        self.assertEqual(endpoint_label(PRIMARY,PRIMARY),"PBS PRIMARY")
        self.assertIn("BACKUP",endpoint_label(BACKUP,PRIMARY))

    def test_custom_url_validation_and_backup_dedup(self):
        eps=get_endpoints(PRIMARY+"/",(PRIMARY,BACKUP,BACKUP))
        self.assertEqual(eps,ENDPOINTS)
        for bad in ("http://osm.pbsgroup.id/api/interpreter",
                    "https://user:pw@osm.pbsgroup.id/api/interpreter",
                    "https://osm.pbsgroup.id/",
                    "https://osm.pbsgroup.id/api/interpreter?token=abc",
                    ""):
            with self.assertRaises(ValueError):
                validate_endpoint(bad)

    def test_pbs_primary_success_does_not_touch_public_backups(self):
        result=osm.fetch_osm(BB,cache_dir=self.folder,
                         opener=self.request,endpoints=ENDPOINTS,
                         progress=self.messages.append,sleep=lambda t:None)
        self.assertEqual(self.calls,[PRIMARY])
        self.assertEqual(result["source_mode"],"PBS_PRIMARY")
        self.assertEqual(result["endpoints_used"],[PRIMARY])
        self.assertEqual(len(result["roads"]),1)
        self.assertEqual(len(result["buildings"]),1)
        self.assertTrue(any("PBS PRIMARY READY" in m for m in self.messages))

    def test_primary_down_backup_and_cache_first_next_run(self):
        def fallback(req,timeout=45):
            self.calls.append(req.full_url)
            if req.full_url==PRIMARY:
                raise urllib.error.HTTPError(PRIMARY,503,"Unavailable",{},None)
            return Response({"elements":[WAY,HOUSE]})
        args={"cache_dir":self.folder,"opener":fallback,
              "endpoints":ENDPOINTS,"progress":self.messages.append,
              "sleep":lambda t:None}
        first=osm.fetch_osm(BB,**args)
        self.assertEqual(self.calls,[PRIMARY,BACKUP])
        self.assertEqual(first["source_mode"],"BACKUP_ACTIVE")
        self.assertTrue(any("PBS PRIMARY FAILED" in m for m in self.messages))
        self.assertTrue(any("BACKUP" in m and "READY" in m for m in self.messages))
        second=osm.fetch_osm(BB,**args)
        self.assertEqual(self.calls,[PRIMARY,BACKUP])
        self.assertEqual(second["source_mode"],"CACHE_ONLY")
        self.assertEqual(second["cached_tiles"],1)
        self.assertTrue(any("CACHE HIT" in m for m in self.messages))

    def test_invalid_primary_payload_causes_fallback(self):
        def handler(req,timeout=45):
            self.calls.append(req.full_url)
            return Response({"not_elements":[]}) if req.full_url==PRIMARY else Response({"elements":[WAY]})
        got=osm.fetch_osm(BB,cache_dir=self.folder,opener=handler,
                          endpoints=ENDPOINTS,sleep=lambda t:None)
        self.assertEqual(self.calls,[PRIMARY,BACKUP])
        self.assertEqual(got["source_mode"],"BACKUP_ACTIVE")

    def test_http429_cools_primary_across_tiles(self):
        bounds=(107.10,-6.10,107.125,-6.096)  # 2 tiles
        def handler(req,timeout=45):
            self.calls.append(req.full_url)
            if req.full_url==PRIMARY:
                raise urllib.error.HTTPError(PRIMARY,429,"rate limited",{},None)
            return Response({"elements":[WAY]})
        got=osm.fetch_osm(bounds,cache_dir=self.folder,opener=handler,
                          endpoints=ENDPOINTS,sleep=lambda t:None)
        self.assertEqual(len([x for x in self.calls if x==PRIMARY]),1)
        self.assertEqual(len([x for x in self.calls if x==BACKUP]),2)
        self.assertEqual(got["source_mode"],"BACKUP_ACTIVE")
        self.assertEqual(got["successful_tiles"],2)

    def test_next_uncached_job_rechecks_pbs_after_failure(self):
        def offline(req,timeout=45):
            if req.full_url==PRIMARY:
                raise urllib.error.HTTPError(PRIMARY,429,"rate limit",{},None)
            return Response({"elements":[WAY]})
        osm.fetch_osm(BB,cache_dir=self.folder,opener=offline,
                      endpoints=ENDPOINTS,sleep=lambda t:None)
        self.calls.clear()
        new_bbox=(107.2,-6.2,107.204,-6.196)
        osm.fetch_osm(new_bbox,cache_dir=self.folder,opener=self.request,
                      endpoints=ENDPOINTS,sleep=lambda t:None)
        self.assertEqual(self.calls,[PRIMARY])

    def test_roads_only_uses_same_pbs_first_fallback(self):
        def handler(req,timeout=36):
            self.calls.append(req.full_url)
            if req.full_url==PRIMARY:
                raise urllib.error.HTTPError(PRIMARY,503,"Failed",{},None)
            return Response({"elements":[WAY]})
        args={"cache_dir":self.folder,"opener":handler,
              "endpoints":ENDPOINTS,"progress":self.messages.append,
              "sleep":lambda t:None,"clock":lambda:1000}
        first=roads.fetch_roads_only(BB,**args)
        self.assertEqual(self.calls,[PRIMARY,BACKUP])
        self.assertEqual(first["source_mode"],"BACKUP_ACTIVE")
        self.assertEqual(first["status"],"READY")
        second=roads.fetch_roads_only(BB,**args)
        self.assertEqual(self.calls,[PRIMARY,BACKUP])
        self.assertEqual(second["source_mode"],"CACHE_ONLY")
        self.assertEqual(second["cached_tiles"],1)

    def test_valid_empty_primary_result_is_not_a_server_failure(self):
        result=roads.fetch_roads_only(BB,cache_dir=self.folder,
                            opener=lambda req,timeout=36:(
                                self.calls.append(req.full_url) or Response({"elements":[]})),
                            endpoints=ENDPOINTS,sleep=lambda t:None,
                            clock=lambda:1000)
        self.assertEqual(result["status"],"COMPLETE_EMPTY")
        self.assertEqual(self.calls,[PRIMARY])

    def test_breaker_skips_rate_limited_primary_then_recovers_on_cooldown(self):
        clock=[100]
        h=OverpassHealth(ENDPOINTS,clock=lambda:clock[0],cooldown=30)
        h.start(PRIMARY)
        h.failure(PRIMARY,urllib.error.HTTPError(PRIMARY,429,"429",{},None))
        self.assertEqual(h.available(),[BACKUP])
        clock[0]=131
        self.assertEqual(h.available(),[PRIMARY,BACKUP])


if __name__=="__main__":
    unittest.main()
