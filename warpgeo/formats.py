"""地理空間データ形式のレジストリ。

**この道具の汎用性はここに集約されている。** 発見（discover）も素性判定（identify）も
この1つの表を見る。新しい形式に対応したければ `FORMATS` に1行足すだけで、
両方に効く。取得層（client / fetch）は形式を一切知らない。

2000年代前半の日本の官公庁サイトが相手なので、現代のGIS形式だけ見ていると取りこぼす:

  * `.lzh` — 当時の日本では zip より普通だった
  * 自己解凍 `.exe` — 中身は lzh か zip
  * `.sima`（SIMA）、`.sfc`/`.sfz`（SXF）、`.dm`（数値地図デジタルマッピング）— 測量・国土地理院系
  * `.mif`/`.mid`（MapInfo）、`.dxf`（CAD）— GIS以前からの流通形式
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

VECTOR = "vector"
RASTER = "raster"
TABULAR = "tabular"
CONTAINER = "container"
DOCUMENT = "document"


@dataclass(frozen=True)
class GeoFormat:
    key: str
    label: str
    kind: str
    extensions: tuple[str, ...] = ()
    magic: tuple[bytes, ...] = ()
    magic_offset: int = 0
    note: str = ""


FORMATS: tuple[GeoFormat, ...] = (
    # -- ベクタ --------------------------------------------------------------
    GeoFormat("shapefile", "Shapefile", VECTOR, (".shp",), (b"\x00\x00\x27\x0a",),
              note="ファイルコード 9994（ビッグエンディアン）"),
    # dbf の先頭1バイトは 0x03/0x05/0x30 等だが、1バイトでは何にでも当たってしまう
    # （0x30 は ASCII の "0"）。マジックでの判定はせず、拡張子とヘッダ検証に委ねる。
    GeoFormat("dbf", "dBASE 属性テーブル", TABULAR, (".dbf",)),
    GeoFormat("prj", "投影法定義", VECTOR, (".prj",)),
    GeoFormat("shx", "Shapefile インデックス", VECTOR, (".shx",)),
    GeoFormat("kml", "KML", VECTOR, (".kml",)),
    # KMZ の中身は zip。マジックだけでは zip と区別できないので拡張子で判る場合のみ。
    GeoFormat("kmz", "KMZ", CONTAINER, (".kmz",)),
    GeoFormat("gml", "GML", VECTOR, (".gml", ".xml")),
    GeoFormat("geojson", "GeoJSON", VECTOR, (".geojson",)),
    GeoFormat("gpx", "GPX", VECTOR, (".gpx",)),
    GeoFormat("dxf", "AutoCAD DXF", VECTOR, (".dxf",)),
    GeoFormat("dwg", "AutoCAD DWG", VECTOR, (".dwg",), (b"AC10",)),
    GeoFormat("mapinfo", "MapInfo MIF/TAB", VECTOR, (".mif", ".mid", ".tab")),
    GeoFormat("sxf", "SXF（測量CAD）", VECTOR, (".sfc", ".sfz", ".p21")),
    GeoFormat("sima", "SIMA（測量データ）", VECTOR, (".sim", ".sima")),
    GeoFormat("dm", "数値地図デジタルマッピング", VECTOR, (".dm",)),
    # SQLite ヘッダは GeoPackage も MBTiles も同じ。GeoPackage は
    # オフセット68の application_id ("GPKG") で区別できるが、MBTiles にはそれが無い。
    GeoFormat("gpkg", "GeoPackage", VECTOR, (".gpkg",), (b"GPKG",), magic_offset=68),
    GeoFormat("fgb", "FlatGeobuf", VECTOR, (".fgb",), (b"\x66\x67\x62\x03\x66\x67\x62",)),
    GeoFormat("geoparquet", "GeoParquet", VECTOR, (".parquet",), (b"PAR1",)),
    # -- ラスタ・タイル ------------------------------------------------------
    GeoFormat("geotiff", "GeoTIFF", RASTER, (".tif", ".tiff"), (b"II*\x00", b"MM\x00*")),
    GeoFormat("jpeg2000", "JPEG 2000", RASTER, (".jp2", ".j2k")),
    GeoFormat("ecw", "ECW", RASTER, (".ecw",)),
    GeoFormat("worldfile", "ワールドファイル", RASTER, (".tfw", ".jgw", ".pgw")),
    GeoFormat("mbtiles", "MBTiles", RASTER, (".mbtiles",), (b"SQLite format 3\x00",)),
    GeoFormat("pmtiles", "PMTiles", RASTER, (".pmtiles",), (b"PMTiles",)),
    # -- 表形式（座標列を持ちうる）------------------------------------------
    GeoFormat("csv", "CSV/TSV", TABULAR, (".csv", ".tsv", ".txt")),
    # .xlsx は zip なのでマジックは OLE 形式（.xls）のみ。
    GeoFormat("excel", "Excel", TABULAR, (".xls", ".xlsx"), (b"\xd0\xcf\x11\xe0",)),
    # -- コンテナ ------------------------------------------------------------
    GeoFormat("zip", "ZIP", CONTAINER, (".zip",), (b"PK\x03\x04", b"PK\x05\x06")),
    GeoFormat("lzh", "LZH", CONTAINER, (".lzh", ".lha"), (b"-lh", b"-lz"), magic_offset=2,
              note="2000年代の日本の官公庁配布物では zip より一般的だった"),
    GeoFormat("gzip", "gzip", CONTAINER, (".gz", ".tgz"), (b"\x1f\x8b",)),
    # tar の署名はオフセット257。単体で配布されることは稀だが .tar.gz の中身がこれ。
    GeoFormat("tar", "tar", CONTAINER, (".tar",), (b"ustar",), magic_offset=257),
    GeoFormat("sevenzip", "7z", CONTAINER, (".7z",), (b"7z\xbc\xaf\x27\x1c",)),
    GeoFormat("cab", "CAB", CONTAINER, (".cab",), (b"MSCF",)),
    GeoFormat("sfx", "自己解凍書庫", CONTAINER, (".exe",), (b"MZ",),
              note="中身は lzh か zip。展開して初めて中身が分かる"),
    # -- 文書 ----------------------------------------------------------------
    # 地理空間データではないが、素性判定で「PDFだった」と言えるほうが親切。
    # 種別 document は候補スコアに加算しない（PDFを拾い始めるとキリがない）。
    GeoFormat("pdf", "PDF", DOCUMENT, (".pdf",), (b"%PDF",),
              note="位置図・仕様書として地理空間データに付随することが多い"),
)

BY_KEY: dict[str, GeoFormat] = {f.key: f for f in FORMATS}

# 拡張子 → 形式。先に定義したものを優先（.zip は zip、.xlsx は excel）。
BY_EXTENSION: dict[str, GeoFormat] = {}
for _f in FORMATS:
    for _ext in _f.extensions:
        BY_EXTENSION.setdefault(_ext, _f)

# コンテナや汎用拡張子は、それ単体では地理空間データの証拠にならない。
# リンクテキストなど別の手がかりと合わせて判断する。
AMBIGUOUS_EXTENSIONS = frozenset(
    {".zip", ".lzh", ".lha", ".exe", ".gz", ".tgz", ".tar", ".7z", ".cab",
     ".csv", ".tsv", ".txt", ".xml", ".xls", ".xlsx", ".tif", ".tiff"}
)

# リンクテキストやURLに現れる、地理空間データを示す手がかり。
TEXT_HINTS: tuple[str, ...] = (
    "シェープ", "シェイプ", "shape", "shp", "gis", "geojson", "kml",
    "地理情報", "地理空間", "空間データ", "地図", "図郭", "メッシュ",
    "緯度", "経度", "座標", "測地", "位置情報", "ポリゴン", "ポイント",
    "数値地図", "基盤地図", "国土数値情報", "境界データ", "arcview", "mapinfo",
)
_HINT_RE = re.compile("|".join(re.escape(h) for h in TEXT_HINTS), re.IGNORECASE)


@dataclass(frozen=True)
class Classification:
    """URL（＋リンクテキスト）から見た「地理空間データらしさ」。"""

    format: GeoFormat | None
    score: int
    reasons: tuple[str, ...] = field(default=())

    def __bool__(self) -> bool:
        return self.score > 0


def extension_of(url: str) -> str:
    path = url.split("?", 1)[0].split("#", 1)[0]
    name = path.rsplit("/", 1)[-1].lower()
    if "." not in name:
        return ""
    return "." + name.rsplit(".", 1)[-1]


def classify_url(url: str, link_text: str = "") -> Classification:
    """URL とリンクテキストから、取得候補にすべきか判定する。

    スコアの意味は「確からしさ」ではなく「拾うべき優先度」。
    アーカイブ相手では取りこぼしのほうが痛いので、迷ったら拾う側に倒している。

    >>> bool(classify_url("http://x.jp/data/kantou.zip", "関東地方のシェープファイル"))
    True
    >>> bool(classify_url("http://x.jp/index.html", "トップページ"))
    False
    """
    ext = extension_of(url)
    fmt = BY_EXTENSION.get(ext)
    reasons: list[str] = []
    score = 0

    if fmt and fmt.kind == DOCUMENT:
        # 文書は拡張子だけでは候補にしない。手がかりがあれば下で拾われる。
        reasons.append(f"{fmt.label} は文書なので拡張子だけでは候補にしない")
    elif fmt and ext not in AMBIGUOUS_EXTENSIONS:
        score += 3
        reasons.append(f"拡張子 {ext} は {fmt.label}")
    elif fmt:
        score += 1
        reasons.append(f"拡張子 {ext}（{fmt.label}）だけでは断定できない")

    haystack = f"{link_text} {url}"
    if hit := _HINT_RE.search(haystack):
        score += 2
        reasons.append(f"手がかり «{hit.group(0)}»")

    return Classification(format=fmt, score=score, reasons=tuple(reasons))


def sniff_bytes(data: bytes) -> GeoFormat | None:
    """マジックバイトから形式を判定する。拡張子が嘘をついている場合の最後の砦。"""
    for fmt in FORMATS:
        for magic in fmt.magic:
            start = fmt.magic_offset
            if data[start : start + len(magic)] == magic:
                return fmt
    return None
