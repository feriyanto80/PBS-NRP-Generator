"""PBS/public Overpass source selection with optional PBS-only API key (v1.0.22.12).

All external requests remain in osm_acquisition and osm_road_recovery.
This module only validates endpoints and tracks run-local availability.
PBS remains first. A failed/limited primary is cooled down while public
backups are used. The next acquisition rechecks PBS automatically.
"""
import time
from urllib.parse import urlsplit

DEFAULT_PRIMARY="https://osm.pbsgroup.id/api/interpreter"
PUBLIC_BACKUPS=(
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
DEFAULT_ENDPOINTS=(DEFAULT_PRIMARY,)+PUBLIC_BACKUPS
COOLDOWN_SECONDS=120
COOLDOWN_HTTP={429,500,502,503,504}


def validate_endpoint(url):
    """Require a HTTPS Overpass interpreter endpoint, never credentials."""
    if not isinstance(url,str):
        raise ValueError("URL PBS Overpass harus berupa teks")
    value=url.strip().rstrip("/")
    if not value:
        raise ValueError("URL PBS Overpass belum diisi")
    parsed=urlsplit(value)
    if (parsed.scheme.lower()!="https" or not parsed.hostname
            or parsed.username or parsed.password or parsed.query
            or parsed.fragment or parsed.path.rstrip("/")!="/api/interpreter"):
        raise ValueError(
            "Gunakan URL HTTPS Overpass resmi, misalnya "
            "https://osm.pbsgroup.id/api/interpreter")
    return value


def get_endpoints(primary=None,backups=None):
    """Stable PBS-first ordering, dedupe endpoints, no implicit HTTP calls."""
    first=validate_endpoint(DEFAULT_PRIMARY if primary is None else primary)
    others=PUBLIC_BACKUPS if backups is None else tuple(backups)
    unique=[]
    keys=set()
    for endpoint in (first,)+tuple(others):
        valid=validate_endpoint(endpoint)
        key=valid.casefold()
        if key not in keys:
            unique.append(valid)
            keys.add(key)
    return tuple(unique)


def select_endpoints(mode="pbs",primary=DEFAULT_PRIMARY):
    """Source routing: PBS/default with failover, independent public, or PBF."""
    if mode=="pbs":
        return get_endpoints(primary)
    if mode=="online":
        return get_endpoints(PUBLIC_BACKUPS[0],PUBLIC_BACKUPS[1:])
    if mode=="pbf":
        return ()
    raise ValueError("Mode sumber OSM tidak dikenali")


def validate_api_key(value):
    """Protect HTTP headers; key must never appear in URL or progress logs."""
    if not isinstance(value,str):
        raise ValueError("API key PBS tidak valid")
    key=value.strip()
    if not key or len(key)>512 or any(ord(c)<33 or ord(c)>126 for c in key):
        raise ValueError("API key PBS harus 1-512 karakter ASCII tanpa spasi")
    return key


def endpoint_label(endpoint,primary):
    if endpoint.casefold()==primary.casefold():
        return ("PBS PRIMARY" if urlsplit(endpoint).hostname==
                urlsplit(DEFAULT_PRIMARY).hostname else "OVERPASS ONLINE")
    return "BACKUP "+(urlsplit(endpoint).hostname or "Overpass")


def request_headers(endpoint,primary,api_key=None):
    """A key can only go to the PBS hostname, never a public endpoint."""
    headers={"User-Agent":"PBS-NRP-Generator/1.0.22.12 (+OpenStreetMap)",
             "Accept":"application/json"}
    if api_key is not None:
        if urlsplit(primary).hostname!=urlsplit(DEFAULT_PRIMARY).hostname:
            raise ValueError("API key PBS hanya boleh digunakan pada domain PBS")
        if endpoint.casefold()==primary.casefold():
            headers["X-API-Key"]=validate_api_key(api_key)
    return headers


class OverpassHealth:
    """Per-acquisition circuit breaker; never blacklist a provider permanently.

    A HTTP 429 immediately puts an endpoint on cooldown. Other errors need
    two failures in the same acquisition. Healthy backups retain configured
    priority rather than being sorted by random observed network latency.
    """
    def __init__(self,endpoints=None,clock=None,cooldown=COOLDOWN_SECONDS):
        self.endpoints=tuple(
            get_endpoints() if endpoints is None else
            get_endpoints(endpoints[0],endpoints[1:])
        )
        self.primary=self.endpoints[0]
        self.clock=clock or time.monotonic
        self.cooldown=float(cooldown)
        self.failures={e:0 for e in self.endpoints}
        self.blocked_until={e:0.0 for e in self.endpoints}
        self.attempts={e:0 for e in self.endpoints}
        self.successes={e:0 for e in self.endpoints}

    def available(self):
        now=self.clock()
        ready=[e for e in self.endpoints if now>=self.blocked_until[e]]
        # When ALL endpoints are rate-limited or unavailable, don't hot-loop
        # the same server. The tile is recorded as failed for next manual retry.
        return ready

    def label(self,endpoint):
        return endpoint_label(endpoint,self.primary)

    def start(self,endpoint):
        self.attempts[endpoint]+=1

    def success(self,endpoint):
        self.successes[endpoint]+=1
        self.failures[endpoint]=0
        self.blocked_until[endpoint]=0

    def failure(self,endpoint,exc):
        self.failures[endpoint]+=1
        status=getattr(exc,"code",None)
        if status==429 or self.failures[endpoint]>=2:
            self.blocked_until[endpoint]=self.clock()+self.cooldown
        return status

    def mode(self):
        if self.successes[self.primary]:
            pbs=urlsplit(self.primary).hostname==urlsplit(DEFAULT_PRIMARY).hostname
            if sum(self.successes.values())==self.successes[self.primary]:
                return "PBS_PRIMARY" if pbs else "OVERPASS_ONLINE"
            return "PBS_AND_BACKUP" if pbs else "ONLINE_AND_BACKUP"
        if sum(self.successes.values()):
            return "BACKUP_ACTIVE"
        return "FAILED"
