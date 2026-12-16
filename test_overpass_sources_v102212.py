"""v1.0.22.12: PBS/public/PBF source routing and API key isolation."""
import io
import json
import tempfile
import unittest

from overpass_gateway import (
    DEFAULT_PRIMARY, PUBLIC_BACKUPS, select_endpoints, validate_api_key,
    request_headers, OverpassHealth
)
from osm_acquisition import fetch_osm
from osm_road_recovery import fetch_roads_only

BB=(107.100,-6.100,107.102,-6.098)
WAY={"type":"way","id":87,"tags":{"highway":"residential"},
     "geometry":[{"lon":107.100,"lat":-6.100},
                 {"lon":107.102,"lat":-6.098}]}

class Response:
    def __init__(self,value):
        self.value=io.BytesIO(json.dumps(value).encode("utf8"))
    def __enter__(self):return self.value
    def __exit__(self,*args):pass

class SourceRoutingTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache=temp.name
        self.requests=[]
    def opener(self,request,timeout=45):
        self.requests.append(request)
        return Response({"elements":[WAY]})
    def test_default_and_independent_online(self):
        self.assertEqual(select_endpoints()[0],DEFAULT_PRIMARY)
        self.assertEqual(select_endpoints("pbs")[1:],PUBLIC_BACKUPS)
        self.assertEqual(select_endpoints("online"),PUBLIC_BACKUPS)
        self.assertEqual(select_endpoints("pbf"),())
        self.assertTrue(all("pbsgroup.id" not in x for x in select_endpoints("online")))
    def test_invalid_mode_rejected(self):
        with self.assertRaises(ValueError):select_endpoints("invalid")
    def test_pbs_key_added_only_to_primary(self):
        self.assertNotIn("X-API-Key",request_headers(DEFAULT_PRIMARY,DEFAULT_PRIMARY,None))
        self.assertEqual(request_headers(DEFAULT_PRIMARY,DEFAULT_PRIMARY,"abc123")["X-API-Key"],"abc123")
        self.assertNotIn("X-API-Key",request_headers(PUBLIC_BACKUPS[0],DEFAULT_PRIMARY,"abc123"))
        with self.assertRaises(ValueError):
            request_headers(PUBLIC_BACKUPS[0],PUBLIC_BACKUPS[0],"abc123")
        for invalid in ("", " abc xyz", "abc\\r\\nInjected: 1", "ñ"):
            with self.assertRaises(ValueError):validate_api_key(invalid)
    def test_combined_pbs_with_key_and_cache_first(self):
        result=fetch_osm(BB,cache_dir=self.cache,opener=self.opener,
                         endpoints=select_endpoints("pbs"),api_key="sample",
                         sleep=lambda _x:None)
        self.assertEqual(result["source_mode"],"PBS_PRIMARY")
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.requests[0].get_header("X-api-key"),"sample")
        again=fetch_osm(BB,cache_dir=self.cache,opener=self.opener,
                        endpoints=select_endpoints("pbs"),api_key="sample",
                        sleep=lambda _x:None)
        self.assertEqual(again["source_mode"],"CACHE_ONLY")
        self.assertEqual(len(self.requests),1)
    def test_online_does_not_contact_pbs(self):
        result=fetch_osm(BB,cache_dir=self.cache,opener=self.opener,
                         endpoints=select_endpoints("online"),
                         sleep=lambda _x:None)
        self.assertEqual(result["source_mode"],"OVERPASS_ONLINE")
        self.assertEqual(self.requests[0].full_url,PUBLIC_BACKUPS[0])
        self.assertNotIn("X-api-key",dict(self.requests[0].header_items()))
    def test_road_recovery_key_isolation(self):
        result=fetch_roads_only(BB,cache_dir=self.cache,opener=self.opener,
                                endpoints=select_endpoints("pbs"),
                                api_key="road-secret",sleep=lambda _x:None)
        self.assertEqual(result["status"],"READY")
        self.assertGreaterEqual(len(self.requests),1)
        self.assertEqual(self.requests[0].get_header("X-api-key"),"road-secret")
        self.assertEqual(result["primary_endpoint"],DEFAULT_PRIMARY)
    def test_public_provider_label(self):
        health=OverpassHealth(select_endpoints("online"))
        self.assertEqual(health.label(PUBLIC_BACKUPS[0]),"OVERPASS ONLINE")
        health.success(PUBLIC_BACKUPS[0])
        self.assertEqual(health.mode(),"OVERPASS_ONLINE")

if __name__=="__main__":
    unittest.main()
