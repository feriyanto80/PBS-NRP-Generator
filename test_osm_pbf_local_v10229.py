"""v1.0.22.9 offline PBF test with a real binary OSM .pbf fixture.

Uses the very same osmium wheel bundled with Windows. No network calls,
no original customer PBF or proprietary project data in public repository.
"""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import osmium

from osm_pbf_local import (extract_osm_pbf,source_identity,snapshot_path,
                            _validate_bbox)


BB=(113.199,-7.841,113.203,-7.838)


def make_binary_pbf(path):
    nodes=[
        (1,113.197,-7.8398),(2,113.205,-7.8398), # road crosses BB, no endpoints inside
        (3,113.200,-7.8400),(4,113.2005,-7.8400),
        (5,113.2005,-7.8395),(6,113.200,-7.8395),
        (7,114.000,-8.000),(8,114.001,-8.000)
    ]
    with osmium.SimpleWriter(str(path)) as writer:
        for i,lon,lat in nodes:
            writer.add_node(osmium.osm.mutable.Node(
                id=i,version=1,location=(lon,lat)))
        writer.add_way(osmium.osm.mutable.Way(
            id=101,version=1,nodes=[1,2],
            tags={"highway":"residential","name":"Test street"}))
        writer.add_way(osmium.osm.mutable.Way(
            id=102,version=1,nodes=[3,4,5,6,3],
            tags={"building":"yes"}))
        writer.add_way(osmium.osm.mutable.Way(
            id=103,version=1,nodes=[7,8],
            tags={"highway":"primary"}))


class OfflineRealPBFTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.pbf=self.root/"indonesia-latest.osm.pbf"
        self.cache=self.root/"cache"
        make_binary_pbf(self.pbf)

    def test_extract_road_crossing_boundary_and_one_building(self):
        events=[]
        result=extract_osm_pbf(self.pbf,BB,cache_dir=str(self.cache),
                                progress=events.append)
        self.assertEqual(result["pbf_cache"],"BUILT")
        self.assertEqual(len(result["roads"]),1)
        self.assertEqual(len(result["buildings"]),1)
        self.assertEqual(result["partial"],False)
        road=result["roads"][0]
        self.assertAlmostEqual(road[0][0],BB[0],places=4)
        self.assertAlmostEqual(road[-1][0],BB[2],places=4)
        self.assertTrue(any("ekstraksi selesai" in msg for msg in events))
        self.assertTrue(Path(snapshot_path(self.pbf,BB,str(self.cache))).is_file())

    def test_cache_hit_has_no_pbf_read_or_http_access(self):
        first=extract_osm_pbf(self.pbf,BB,cache_dir=str(self.cache))
        with patch("osm_pbf_local._clip_way",side_effect=AssertionError(
                "PBF must not be scanned on cache hit")):
            import urllib.request
            with patch.object(urllib.request,"urlopen",side_effect=AssertionError(
                    "Overpass must never be called in PBF mode")):
                second=extract_osm_pbf(self.pbf,BB,cache_dir=str(self.cache))
        self.assertEqual(second["pbf_cache"],"HIT")
        self.assertEqual(second["roads"],first["roads"])
        self.assertEqual(second["buildings"],first["buildings"])

    def test_cache_invalidates_on_new_source_pbf(self):
        first=extract_osm_pbf(self.pbf,BB,cache_dir=str(self.cache))
        old=Path(snapshot_path(self.pbf,BB,str(self.cache)))
        stat=self.pbf.stat()
        os.utime(self.pbf,ns=(stat.st_atime_ns,stat.st_mtime_ns+5000000000))
        new=Path(snapshot_path(self.pbf,BB,str(self.cache)))
        self.assertNotEqual(old,new)
        second=extract_osm_pbf(self.pbf,BB,cache_dir=str(self.cache))
        self.assertEqual(second["pbf_cache"],"BUILT")
        self.assertTrue(new.exists())

    def test_roads_only_result_preserves_full_snapshot(self):
        first=extract_osm_pbf(self.pbf,BB,cache_dir=str(self.cache),
                               roads_only=True)
        self.assertEqual(len(first["roads"]),1)
        self.assertEqual(first["buildings"],[])
        second=extract_osm_pbf(self.pbf,BB,cache_dir=str(self.cache))
        self.assertEqual(second["pbf_cache"],"HIT")
        self.assertEqual(len(second["buildings"]),1)

    def test_invalid_source_file_fails_clearly(self):
        with self.assertRaises(FileNotFoundError):
            source_identity(self.root/"unavailable.osm.pbf")
        with self.assertRaisesRegex(ValueError,"terlalu luas"):
            _validate_bbox((107.,-7.,110.,-6.))
        with self.assertRaisesRegex(ValueError,"Koordinat"):
            _validate_bbox((111,-7,110,-6))


if __name__=="__main__":
    unittest.main()
