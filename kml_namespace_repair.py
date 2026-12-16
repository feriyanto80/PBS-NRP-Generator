"""Lossless KML XML namespace repair for field KMZ inputs.

Some field-exported KMLs contain attributes or elements such as gx:Track,
atom:link, xsi:type or arbitrary vendor prefixes without an in-scope
xmlns declaration. ElementTree refuses the entire document with
"unbound prefix: line ..., column ...". Repair *only* undeclared prefix
bindings on the root element. This preserves EVERY feature, coordinate,
folder, ExtendedData entry and existing namespace; it never drops invalid
nodes or discards a tail of the source. No changes are made to the .kmz.

Unknown vendor prefixes are bound to a deterministic, private placeholder
URI. We do not infer their semantic meaning. The app consumes KML local
tag names and original feature geometry exactly as it did for valid KML.
"""
import re
from xml.etree import ElementTree as ET

KNOWN_NAMESPACES={
    "gx":"http://www.google.com/kml/ext/2.2",
    "atom":"http://www.w3.org/2005/Atom",
    "xsi":"http://www.w3.org/2001/XMLSchema-instance",
    "xlink":"http://www.w3.org/1999/xlink",
    "xal":"urn:oasis:names:tc:ciq:xsdschema:xAL:2.0",
    "gml":"http://www.opengis.net/gml",
    "kml":"http://www.opengis.net/kml/2.2",
}
MAX_REPAIR_PREFIXES=24
PREFIX_NAME=rb"[A-Za-z_][A-Za-z0-9_.-]*"
TAG_PREFIX=re.compile(rb"<\s*/?\s*("+PREFIX_NAME+rb"):("+PREFIX_NAME+rb")(?=[\s/>])")
ATTR_PREFIX=re.compile(rb"(?<![\w:.-])("+PREFIX_NAME+rb"):("+PREFIX_NAME+rb")\s*=")
ROOT_NAME=re.compile(rb"<("+PREFIX_NAME+rb"(?::"+PREFIX_NAME+rb")?)(?=[\s/>])")


def _root_opening(data):
    """Find the XML root start tag while ignoring processing instructions,
    comments, DTD and CDATA in its preamble.
    """
    at=0
    while True:
        start=data.find(b"<",at)
        if start<0:
            raise ValueError("KML tidak mempunyai elemen XML akar")
        if data.startswith(b"<!--",start):
            end=data.find(b"-->",start+4)
            if end<0:
                raise ValueError("Komentar XML KML tidak ditutup")
            at=end+3
            continue
        if data.startswith(b"<?",start):
            end=data.find(b"?>",start+2)
            if end<0:
                raise ValueError("Deklarasi XML KML tidak ditutup")
            at=end+2
            continue
        if data.startswith(b"<!",start):
            # Do not rewrite doctypes or entities in an unexpected preamble.
            raise ValueError("Deklarasi <! ...> tidak didukung untuk perbaikan KML")
        match=ROOT_NAME.match(data,start)
        if match is None:
            raise ValueError("Elemen akar KML tidak dikenali")
        # Scan for the closing > outside quotes; a quoted > is valid.
        quote=None
        pos=match.end()
        while pos<len(data):
            byte=data[pos]
            if quote is not None:
                if byte==quote:
                    quote=None
            elif byte in (34,39):
                quote=byte
            elif byte==62:
                return start,pos
            pos+=1
        raise ValueError("Tag akar KML tidak ditutup")


def _error_location(data,position):
    line,column=position
    if line<1 or column<0:
        return 0
    pos=0
    for _ in range(line-1):
        end=data.find(b"\n",pos)
        if end<0:
            return len(data)
        pos=end+1
    return min(len(data),pos+column)


def _missing_prefix(data,position,previous):
    position=_error_location(data,position)
    # Expat reports line/column at the OPENING of the offending element
    # even when the bad prefix belongs to an attribute.
    begin=data.rfind(b"<",max(0,position-16384),position+1)
    if begin<0:
        begin=position
    # Only inspect an opening tag, not text/CDATA outside markup.
    if data.startswith((b"<!--",b"<![CDATA[",b"<?"),begin):
        return None
    end=data.find(b">",begin)
    if end<0 or end-begin>16384:
        return None
    fragment=data[begin:end+1]
    candidates=[]
    match=TAG_PREFIX.search(fragment)
    if match:
        candidates.append(match.group(1))
    candidates.extend(m.group(1) for m in ATTR_PREFIX.finditer(fragment))
    root_start,root_end=_root_opening(data)
    root_opening=data[root_start:root_end+1]
    for candidate in candidates:
        try:
            prefix=candidate.decode("ascii")
        except UnicodeError:
            continue
        if prefix in previous or prefix.lower() in ("xml","xmlns"):
            continue
        declaration=rb"\\bxmlns:"+re.escape(candidate)+rb"\\s*="
        # A prefix already declared on the root or on this tag is not
        # responsible for an Expat unbound-prefix error. Other prefixes
        # in the same opening tag may be the actual offender.
        if re.search(declaration,root_opening) or re.search(declaration,fragment):
            continue
        return prefix
    return None


def parse_kml_xml(source,repair_report=None):
    """Strict parse first; repair only 'unbound prefix' parse errors.

    Optional repair_report receives a tuple of repaired names. No KML data
    other than root xmlns bindings is rewritten; no silent generic XML recover.
    Raises ValueError on unrecoverable or malformed source.
    """
    if not isinstance(source,(bytes,bytearray)):
        raise TypeError("Sumber XML KML harus berupa bytes")
    raw=bytes(source)
    try:
        return ET.fromstring(raw)
    except ET.ParseError as first:
        if "unbound prefix" not in str(first).lower():
            raise ValueError(f"XML KML tidak valid: {first}") from first

    try:
        _,root_end=_root_opening(raw)
    except ValueError as exc:
        raise ValueError(f"XML KML tidak valid: {exc}") from exc
    fixed=raw
    added=[]
    for _ in range(MAX_REPAIR_PREFIXES):
        try:
            tree=ET.fromstring(fixed)
            if repair_report and added:
                repair_report(tuple(added))
            return tree
        except ET.ParseError as exc:
            if "unbound prefix" not in str(exc).lower():
                raise ValueError(
                    "XML KML tetap tidak valid setelah perbaikan namespace "
                    f"{', '.join(added)}: {exc}") from exc
            prefix=_missing_prefix(fixed,exc.position,added)
            if prefix is None:
                raise ValueError(
                    f"XML KML menggunakan prefix tidak terikat pada "
                    f"baris {exc.position[0]}, kolom {exc.position[1]}. "
                    "Prefix tidak dapat diperbaiki secara aman.") from exc
            # Never replace an existing namespace declaration.
            root_start,root_end=_root_opening(fixed)
            opening=fixed[root_start:root_end+1]
            if re.search(rb"\bxmlns:"+re.escape(prefix.encode())+rb"\s*=",opening):
                raise ValueError(
                    f"Namespace {prefix} sudah dideklarasikan tetapi XML "
                    "tetap gagal. File tidak diubah.") from exc
            uri=KNOWN_NAMESPACES.get(
                prefix.lower(),
                "urn:pbs-nrp:unbound-prefix:"+prefix)
            declaration=(
                ' xmlns:'+prefix+'="'+uri+'"').encode("ascii")
            insertion=root_end-(1 if fixed[root_end-1:root_end]==b"/" else 0)
            fixed=fixed[:insertion]+declaration+fixed[insertion:]
            added.append(prefix)
    raise ValueError(
        f"XML KML memiliki lebih dari {MAX_REPAIR_PREFIXES} "
        "namespace tidak dideklarasikan. Tidak ada data yang dihapus.")
