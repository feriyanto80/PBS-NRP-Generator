"""PBS NRP v1.0.22.11: lossless KML namespace repair regression.

Synthetic Sembung/Peterongan-shaped fixtures only; no private input KMZ
is included in this repository. Both the network parser and the footprint
audit must accept the same documents with missing namespace declarations.
"""
import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from kml_namespace_repair import parse_kml_xml
from kml_support import parse_kml_bytes,read_source
from footprint_classify import audit_main_kml
from drafter_annotations import prepare_points


KML_BROKEN=b'''<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"
     xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<Document>
 <name>TEST Sembung v3</name>
 <Folder><name>ODP</name>
  <Placemark xsi:type="device" vendor:equipment="true"><name>ODP_W2_001_L1</name>
   <gx:drawOrder>3</gx:drawOrder>
   <atom:link href="https://example.invalid/ref"/>
   <Point><coordinates>112.001,-7.001,0</coordinates></Point>
  </Placemark>
 </Folder>
 <Folder><name>FEEDER</name>
  <Placemark><name>FEEDER 96C</name>
   <LineString><coordinates>112.000,-7.000,0 112.005,-7.005,0</coordinates></LineString>
  </Placemark>
 </Folder>
 <Folder><name>BUILDINGS</name>
  <Placemark><name>Bangunan Rumah 01</name>
   <Polygon><outerBoundaryIs><LinearRing><coordinates>
    112.001,-7.001 112.002,-7.001 112.002,-7.002 112.001,-7.002 112.001,-7.001
   </coordinates></LinearRing></outerBoundaryIs></Polygon>
  </Placemark>
 </Folder>
</Document></kml>'''

KML_PETERONGAN=b'''<?xml version="1.0"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
 <Folder><name>99.AUDIT_DESIGN</name><Folder><name>HC</name>
  <Placemark><name>RC_0000001</name>
   <ExtendedData><vendor:confidence>0.92</vendor:confidence></ExtendedData>
   <Point><coordinates>112.102,-7.102,0</coordinates></Point>
  </Placemark>
  <Placemark><name>RC_0000011</name>
   <Point gx:altitudeMode="relativeToGround">
    <coordinates>112.103,-7.103,0</coordinates>
   </Point>
  </Placemark>
 </Folder><Folder><name>Pole</name>
  <Placemark><name>T40-00001</name><Point><coordinates>112.104,-7.104</coordinates></Point></Placemark>
 </Folder></Folder>
 <Folder><name>ODC</name>
  <Placemark><name>ODC 001</name><Point><coordinates>112.105,-7.105</coordinates></Point></Placemark>
 </Folder>
</Document></kml>'''


class KMLNamespaceRecoveryTests(unittest.TestCase):
    def test_valid_kml_unmodified_and_no_report(self):
        good=b'<kml><Document><Placemark><name>ODP 01</name><Point><coordinates>112,-7</coordinates></Point></Placemark></Document></kml>'
        events=[]
        root=parse_kml_xml(good,events.append)
        self.assertEqual(len(list(root.iter("Placemark"))),1)
        self.assertEqual(events,[])

    def test_repair_multiple_undeclared_prefixes_preserves_network(self):
        events=[]
        root=parse_kml_xml(KML_BROKEN,events.append)
        self.assertEqual(set(events[0]),{"gx","atom","vendor"})
        points=list(root.iter("{http://www.opengis.net/kml/2.2}Point"))
        self.assertEqual(len(points),1)
        lines,devices=parse_kml_bytes(KML_BROKEN)
        self.assertEqual(len(lines),1)
        self.assertEqual(len(devices),1)
        self.assertEqual(devices[0][1],(112.001,-7.001))
        self.assertEqual(lines[0][2],[(112.,-7.),(112.005,-7.005)])

    def test_kmz_import_and_building_audit_share_namespace_fix(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"Sembung Rev 3.kmz"
            with zipfile.ZipFile(path,"w") as z:
                z.writestr("doc.kml",KML_BROKEN)
            before=hashlib.sha256(path.read_bytes()).hexdigest()
            lines,points=read_source(path)
            data=audit_main_kml(path,bbox=(111.99,-7.01,112.01,-6.99))
            self.assertEqual(len(lines),1)
            self.assertEqual(len(points),1)
            self.assertEqual(data["raw_polygons"],1)
            self.assertEqual(len(data["polygons"]),1)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),before)

    def test_peterongan_numeric_hc_and_legitimate_device_survive(self):
        lines,points=parse_kml_bytes(KML_PETERONGAN)
        prepared=prepare_points(points)
        self.assertEqual(len(lines),0)
        self.assertEqual(len(points),3)
        self.assertEqual([x[3] for x in prepared if x[2]=="HP"],["001","011"])
        self.assertEqual(len([x for x in prepared if x[2]=="ODC"]),1)
        self.assertNotIn("T40-00001",[str(p[0]) for p in points])

    def test_error_at_line_531569_not_truncated(self):
        # Mirrors the reported 531569 line-number without publishing KMZ.
        data=(b'<?xml version="1.0"?><kml><Document>\n'
              + b'\n'*531568
              + b'<Placemark><name>ODP 09</name><Point gx:altitudeMode="clampToGround">'
                b'<coordinates>112.1,-7.2</coordinates></Point></Placemark>'
              + b'</Document></kml>')
        with self.assertRaisesRegex(ET.ParseError,"unbound prefix"):
            ET.fromstring(data)
        lines,points=parse_kml_bytes(data)
        self.assertEqual(lines,[])
        self.assertEqual(len(points),1)
        self.assertEqual(points[0][1],(112.1,-7.2))

    def test_bound_attribute_before_unbound_attribute(self):
        data=(b'<kml xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
              b'<Placemark xsi:type="device" custom:flag="yes">'
              b'<name>ODP 05</name><Point><coordinates>112,-7</coordinates>'
              b'</Point></Placemark></kml>')
        self.assertEqual(len(parse_kml_bytes(data)[1]),1)

    def test_preserve_arbitrary_undeclared_vendor_tag(self):
        data=b'<kml><Document><vnd:Tag>opaque</vnd:Tag></Document></kml>'
        root=parse_kml_xml(data)
        self.assertTrue(any(el.tag=="{urn:pbs-nrp:unbound-prefix:vnd}Tag"
                            for el in root.iter()))

    def test_other_malformed_xml_is_still_rejected(self):
        for invalid in (b"<kml><Placemark></kml>",
                        b"<kml>",
                        b"<kml><gx:Tag></kml>"):
            with self.assertRaises(ValueError):
                parse_kml_xml(invalid)

if __name__=="__main__":
    unittest.main()
