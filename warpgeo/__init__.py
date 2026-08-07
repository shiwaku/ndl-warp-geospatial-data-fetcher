"""warpgeo — 国立国会図書館 WARP から地理空間データを取得するための道具。

WARP（インターネット資料収集保存事業）にしか現存しない地理空間データを、
発見 → 取得 → 素性判定 → 変換 まで一貫して扱う。

現在実装済みなのは Layer1（discover）・Layer2（fetch）・Layer3（identify）。
詳細は DESIGN.md を参照。
"""

from .archive import ArchiveError, Member, Unpacked, restore_name, unpack
from .client import WarpClient
from .discover import Candidate, discover
from .errors import (
    CollectionIdNotFoundError,
    NotArchivedError,
    WarpError,
    WarpHTTPError,
    WrapperResponseError,
)
from .fetch import FetchResult, fetch_raw
from .formats import GeoFormat, classify_url, sniff_bytes
from .identify import (
    CoordinateQuality,
    CrsInfo,
    Dataset,
    IdentifyResult,
    Options,
    determine_crs,
    identify,
)
from .meta import PROJECT_URL, __version__
from .resolve import Capture, CaptureResolver, extract_collection_id
from .search import SearchHit, SearchResult, search, search_iter
from .shapefile import DbfTable, ShapefileError, ShpHeader, read_dbf, read_shp_header
from .store import RawStore
from .timemap import Memento, TimeMap, get_timemap, parse_link_format

__all__ = [
    "__version__",
    "PROJECT_URL",
    "WarpClient",
    "WarpError",
    "WarpHTTPError",
    "NotArchivedError",
    "WrapperResponseError",
    "CollectionIdNotFoundError",
    "TimeMap",
    "Memento",
    "get_timemap",
    "parse_link_format",
    "fetch_raw",
    "FetchResult",
    "RawStore",
    "Capture",
    "CaptureResolver",
    "extract_collection_id",
    "GeoFormat",
    "classify_url",
    "sniff_bytes",
    "Candidate",
    "discover",
    "search",
    "search_iter",
    "SearchHit",
    "SearchResult",
    "unpack",
    "restore_name",
    "Member",
    "Unpacked",
    "ArchiveError",
    "ShpHeader",
    "DbfTable",
    "ShapefileError",
    "read_shp_header",
    "read_dbf",
    "identify",
    "determine_crs",
    "IdentifyResult",
    "Dataset",
    "CrsInfo",
    "CoordinateQuality",
    "Options",
]
