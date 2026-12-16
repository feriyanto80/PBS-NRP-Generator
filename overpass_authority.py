"""PBS NRP v1.0.22.10: editable PBS-first Overpass endpoint authority.

The self-hosted route is a configurable *candidate*. We cannot verify the
actual endpoint path or production availability from the source repository.
Only HTTP(S) interpreter URLs are accepted. Public instances remain backups,
and local PBF mode is separate and never calls this module.
"""
from urllib.parse import urlsplit,urlunsplit

PBS_PRIMARY_DEFAULT="https://osm.pbsgroup.id/api/interpreter"
PUBLIC_BACKUPS=(
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass-api.de/api/interpreter",
)


def normalize_endpoint(value):
    raw=str(value or "").strip()
    if not raw:
        raise ValueError("URL Overpass utama PBS masih kosong")
    if "://" not in raw:
        raw="https://"+raw
    parsed=urlsplit(raw)
    if parsed.scheme!="https" or not parsed.hostname:
        raise ValueError("Gunakan URL HTTPS interpreter Overpass yang valid")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("URL Overpass tidak boleh berisi user/password/fragment")
    if parsed.query:
        raise ValueError("Gunakan endpoint interpreter tanpa query parameter")
    path=parsed.path.rstrip("/")
    if not path or path=="/api":
        path=(path+"/interpreter") if path=="/api" else "/api/interpreter"
    return urlunsplit(("https",parsed.netloc,path,"",""))


def build_endpoints(primary=PBS_PRIMARY_DEFAULT,backups_enabled=True,
                    backup_endpoints=PUBLIC_BACKUPS):
    primary=normalize_endpoint(primary)
    result=[primary]
    if backups_enabled:
        for url in backup_endpoints:
            parsed=normalize_endpoint(url)
            if parsed not in result:
                result.append(parsed)
    return tuple(result)
