"""素性判定（Layer 3）。

**ここが単なるダウンローダとの差。** 取得したバイト列を開き、中身を見て素性を確定させる。

この層が守っている原則は2つ。

1. **判らないことを判ったことにしない。** 特に測地系。日本の経緯度データは
   日本測地系（Tokyo）でも JGD2000 でも同じレンジに収まるので、**座標値からは
   区別できない**。根拠が無ければ「不明」と記録し、変換は下流に禁じる。
   先行事例では、変換済みのデータを未変換とみなして再変換したところ
   北483m・西334mの系統ズレが出た。
2. **原本の欠陥は直さず、印を付けて残す。** 空欄が 0 で埋められた数値列、
   同一座標に積み上がった市区町村代表点。直すのは利用者の判断であって、
   この層の仕事は「そうなっている」と言うことだけ。

出力は `Dataset` の集まり。1つの zip から複数のデータセットが出ることも、
1つも出ないこと（中身が PDF だけ、など）もある。
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field

from . import encoding as enc
from .archive import NEST, Failure, Limits, Member, unpack
from .formats import BY_EXTENSION, DOCUMENT, RASTER, TABULAR, VECTOR, sniff_bytes
from .shapefile import DbfTable, ShapefileError, count_records, iter_points, read_dbf
from .shapefile import read_shp_header as _read_shp_header

log = logging.getLogger("warpgeo")

# 日本の範囲。経緯度かどうかの見当を付けるのに使う（与那国島〜南鳥島／沖ノ鳥島〜択捉島）。
JAPAN_LON = (122.0, 154.0)
JAPAN_LAT = (20.0, 46.0)

# 平面直角座標系（日本）の目安。原点からの距離で、東西は狭く南北は広い。
PLANE_EASTING = 200_000.0
PLANE_NORTHING = 700_000.0

UNKNOWN = "不明"

# 「測地系変換済み」を示す属性列。先行事例の `S_TKY2JGD` の一般化。
# **この列があること自体が、変換が既に行われた証拠**になる。
DATUM_FLAG_RE = re.compile(r"TKY2JGD|TOKYO2JGD|JGD2000|JGD_?20\d\d|世界測地|測地系", re.IGNORECASE)

# 住所・地名を持つ列。同一座標に別の地名が積み上がっていれば代表点への
# フォールバックだと判る。
LABEL_COLUMN_RE = re.compile(
    r"^(ADR|ADDR|ADDRESS|PREF|KEN|CITY|SHIKUCHOSON|SICHO|GUN|AZA|OAZA|CHOME|"
    r"NAME|MEISHO|BASHO|LOC(ATION)?|住所|所在地|都道府県|市区町村|市町村|町名|大字|名称|地点名)$",
    re.IGNORECASE,
)

LAT_COLUMN_RE = re.compile(r"^(緯度|北緯|LAT|LATITUDE|LATI|IDO|Y)$", re.IGNORECASE)
LON_COLUMN_RE = re.compile(r"^(経度|東経|LON|LNG|LONG|LONGITUDE|KEIDO|X)$", re.IGNORECASE)

# shp 本体に付随するファイル群。これらは1つのデータセットとしてまとめる。
SHAPEFILE_SIDECARS = frozenset(
    {".shp", ".shx", ".dbf", ".prj", ".cpg", ".sbn", ".sbx", ".qix", ".atx",
     ".aih", ".ain", ".fbn", ".fbx", ".ixs", ".mxs"}
)


@dataclass(frozen=True)
class Options:
    """判定の作業量の上限。アーカイブ相手なので青天井にしない。"""

    max_rows: int = 200_000
    """属性を読む行数の上限。超えたら標本として扱い、その旨を記録する。"""

    zero_fill_threshold: float = 0.5
    """数値列の何割が 0 なら「0埋めの疑い」と言うか。"""

    unpack_limits: Limits = field(default_factory=Limits)


DEFAULT_OPTIONS = Options()


# -- 座標参照系 ----------------------------------------------------------------


@dataclass(frozen=True)
class CrsInfo:
    """座標参照系についての判定。**判らなければ「不明」と言う。**"""

    kind: str
    """"geographic"（経緯度）/ "projected"（投影座標）/ "unknown"。"""

    datum: str
    """"JGD2000" / "JGD2011" / "Tokyo" / "WGS84" / "不明"。"""

    epsg: int | None
    source: str
    """判定の出どころ。"prj" / "変換済みフラグ列" / "座標値のレンジ" / "不明"。"""

    datum_shift: str
    """EPSG:4326 にするために測地系変換が要るか。"不要" / "必要" / "不明のため禁止"。"""

    may_convert: bool
    """下流（Layer4）が自動変換してよいか。**不明なら False。**"""

    evidence: tuple[str, ...] = ()
    warning: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


CRS_UNKNOWN_WARNING = (
    "測地系を確定できない。日本の経緯度は日本測地系（Tokyo）でも JGD2000 でも"
    "同じレンジに収まるため、座標値からは区別できない。"
    "未変換と決めつけて変換すると、変換済みのデータでは北483m・西334mの系統ズレが出る。"
)

_DATUM_PATTERNS: tuple[tuple[str, str, int | None], ...] = (
    (r"JGD_?2011|Japanese_Geodetic_Datum_2011", "JGD2011", 6668),
    (r"JGD_?2000|Japanese_Geodetic_Datum_2000", "JGD2000", 4612),
    (r"WGS_?1984|WGS_?84", "WGS84", 4326),
    (r"\bTokyo\b|日本測地系", "Tokyo", 4301),
)


def parse_prj(text: str) -> tuple[str, int | None, str, tuple[str, ...]]:
    """`.prj` の WKT から (測地系, EPSG, 種別, 根拠) を取り出す。

    完全な WKT パーサではない。**測地系の名前と EPSG コードだけ**を拾う。
    それ以上は Layer4 が pyproj に渡せばよい。

    >>> parse_prj('GEOGCS["JGD2000",DATUM["Japanese_Geodetic_Datum_2000"]]')[0:2]
    ('JGD2000', 4612)
    """
    evidence: list[str] = []
    kind = "projected" if "PROJCS[" in text.upper() else (
        "geographic" if "GEOGCS[" in text.upper() else "unknown")

    datum = UNKNOWN
    epsg: int | None = None
    for pattern, name, code in _DATUM_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            datum, epsg = name, code
            evidence.append(f"prj の測地系が {name}")
            break

    # 末尾の AUTHORITY が CRS 全体のコード。投影座標系ならこちらが本命。
    codes = re.findall(r'AUTHORITY\s*\[\s*"EPSG"\s*,\s*"(\d+)"\s*\]', text, re.IGNORECASE)
    if codes:
        declared = int(codes[-1])
        evidence.append(f"prj の EPSG:{declared}")
        if kind == "projected" or epsg is None:
            epsg = declared
    return datum, epsg, kind, tuple(evidence)


def infer_kind_from_bbox(bbox: tuple[float, float, float, float]) -> tuple[str, str]:
    """座標値のレンジから座標系の種別を見当付ける。戻り値は (種別, 根拠)。"""
    min_x, min_y, max_x, max_y = bbox
    if abs(min_x) <= 180 and abs(max_x) <= 180 and abs(min_y) <= 90 and abs(max_y) <= 90:
        inside = (
            JAPAN_LON[0] <= min_x and max_x <= JAPAN_LON[1]
            and JAPAN_LAT[0] <= min_y and max_y <= JAPAN_LAT[1]
        )
        return "geographic", "経緯度のレンジ（日本の範囲内）" if inside else "経緯度のレンジ"
    if (abs(min_x) <= PLANE_EASTING and abs(max_x) <= PLANE_EASTING
            and abs(min_y) <= PLANE_NORTHING and abs(max_y) <= PLANE_NORTHING):
        return "projected", "平面直角座標系のレンジ（系番号は座標値からは判らない）"
    return "unknown", f"見覚えのないレンジ（{min_x:.1f}..{max_x:.1f}, {min_y:.1f}..{max_y:.1f}）"


def determine_crs(
    bbox: tuple[float, float, float, float] | None,
    *,
    prj_text: str | None = None,
    field_names: tuple[str, ...] = (),
    declared_epsg: int | None = None,
    declared_source: str = "",
) -> CrsInfo:
    """集めた手がかりから座標参照系を決める。**決まらなければ「不明」を返す。**"""
    evidence: list[str] = []
    kind, datum, epsg, source = "unknown", UNKNOWN, None, UNKNOWN

    if bbox is not None:
        kind, reason = infer_kind_from_bbox(bbox)
        evidence.append(reason)
        source = "座標値のレンジ"

    if declared_epsg is not None:
        epsg = declared_epsg
        source = declared_source or "宣言"
        evidence.append(f"{source}が EPSG:{declared_epsg}")
        for _pattern, name, code in _DATUM_PATTERNS:
            if code == declared_epsg:
                datum = name
                break

    if prj_text:
        prj_datum, prj_epsg, prj_kind, prj_evidence = parse_prj(prj_text)
        evidence.extend(prj_evidence)
        if prj_kind != "unknown":
            kind = prj_kind
        if prj_datum != UNKNOWN:
            datum, source = prj_datum, "prj"
        if prj_epsg is not None:
            epsg = prj_epsg

    # 変換済みフラグ列。prj が無くても「既に変換されている」と言い切れる数少ない根拠。
    flags = tuple(n for n in field_names if DATUM_FLAG_RE.search(n))
    if flags and datum == UNKNOWN:
        datum, source = "JGD2000", "変換済みフラグ列"
        epsg = epsg or 4612
        evidence.append(f"測地系変換済みフラグ列 {'/'.join(flags)} がある")

    if datum == UNKNOWN:
        return CrsInfo(
            kind=kind, datum=UNKNOWN, epsg=epsg, source=source,
            datum_shift="不明のため禁止", may_convert=False,
            evidence=tuple(evidence), warning=CRS_UNKNOWN_WARNING,
        )

    shift = "必要" if datum == "Tokyo" else "不要"
    warning = ""
    if flags:
        warning = (
            f"{'/'.join(flags)} が示すとおり測地系変換は済んでいる。"
            "**二重変換の禁止** — 日本測地系とみなして再変換すると北483m・西334mずれる。"
        )
    return CrsInfo(
        kind=kind, datum=datum, epsg=epsg, source=source,
        datum_shift=shift, may_convert=True,
        evidence=tuple(evidence), warning=warning,
    )


# -- 座標の品質 ----------------------------------------------------------------


@dataclass(frozen=True)
class CoordinateQuality:
    """同一座標の重なりから見た座標の質。

    アーカイブ由来の古い点データでは、実測位置が無い行に市区町村の代表点を
    入れてあることが珍しくない。**実位置と代表点は見分けが付かないまま配布される**ので、
    ここで印を付ける。
    """

    n: int
    unique: int
    """その座標を持つ行が1件だけ。"""

    site: int
    """複数行が同じ座標だが、地名も同じ。同一施設の複数井戸などがありうる。"""

    fallback: int
    """複数行が同じ座標なのに地名が違う。**少なくとも一部は実位置ではない。**"""

    label_columns: tuple[str, ...]
    largest_cluster: int
    sampled: bool = False

    @property
    def fallback_ratio(self) -> float:
        return self.fallback / self.n if self.n else 0.0

    def to_dict(self) -> dict:
        return {**asdict(self), "fallback_ratio": round(self.fallback_ratio, 4)}


POSITION_UNIQUE = "unique"
POSITION_SITE = "site"
POSITION_FALLBACK = "fallback"


@dataclass(frozen=True)
class PositionAssessment:
    """1行ごとの座標の質。変換層はこの `labels` をそのまま補助列にする。"""

    labels: tuple[str, ...]
    label_columns: tuple[str, ...]
    largest_cluster: int


def assess_positions(
    points: list[tuple[float, float]], rows: list[dict], field_names: tuple[str, ...]
) -> PositionAssessment:
    """各行に `unique / site / fallback` を付ける。

    地名の列が1つも無ければ「地名が違う」と言えないので、重なりは全部 `site` になる。
    その場合 `label_columns` が空になるので、下流はそれを見て判断すること。
    """
    label_columns = tuple(n for n in field_names if LABEL_COLUMN_RE.match(n))
    pairs = list(zip(points, rows, strict=False))
    clusters: dict[tuple[float, float], list[dict]] = defaultdict(list)
    for point, row in pairs:
        clusters[point].append(row)

    verdicts: dict[tuple[float, float], str] = {}
    largest = 0
    for point, members in clusters.items():
        largest = max(largest, len(members))
        if len(members) == 1:
            verdicts[point] = POSITION_UNIQUE
            continue
        distinct = {tuple(row.get(name, "") for name in label_columns) for row in members}
        verdicts[point] = (
            POSITION_FALLBACK if label_columns and len(distinct) > 1 else POSITION_SITE
        )

    return PositionAssessment(
        labels=tuple(verdicts[point] for point, _ in pairs),
        label_columns=label_columns,
        largest_cluster=largest,
    )


def coordinate_quality(
    points: list[tuple[float, float]],
    rows: list[dict],
    field_names: tuple[str, ...],
    *,
    sampled: bool = False,
) -> CoordinateQuality:
    """座標と属性から `unique / site / fallback` を数える。

    数え方の実体は `assess_positions`。**1行ごとの判定を先に出し、それを数える**ので、
    変換層が付ける補助列と、ここで報告する件数は必ず一致する。
    """
    assessment = assess_positions(points, rows, field_names)
    counts = Counter(assessment.labels)
    return CoordinateQuality(
        n=len(assessment.labels),
        unique=counts[POSITION_UNIQUE],
        site=counts[POSITION_SITE],
        fallback=counts[POSITION_FALLBACK],
        label_columns=assessment.label_columns,
        largest_cluster=assessment.largest_cluster,
        sampled=sampled,
    )


# -- 列の欠陥 ------------------------------------------------------------------


@dataclass(frozen=True)
class ColumnNote:
    """原本の欠陥。**直さず、印を付けて残す。**"""

    column: str
    kind: str
    ratio: float
    detail: str

    def to_dict(self) -> dict:
        return {**asdict(self), "ratio": round(self.ratio, 4)}


_NUMBER_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def _pct(ratio: float) -> str:
    """割合を人が読む形に。**「ほぼ全部」を「全部」と言わない。**

    丸めて 100% と出すと、例外が数件あることが見えなくなる。
    ここで潰れる数件が、後から効いてくる。
    """
    if ratio >= 1.0:
        return "100%"
    return f"{ratio:.1%}" if ratio < 0.999 else ">99.9%"


def column_notes(
    rows: list[dict], table: DbfTable, *, threshold: float = 0.5
) -> tuple[ColumnNote, ...]:
    """数値列の 0 埋めと、数値列への非数値の混入を数える。

    2000年代のデータでは空欄が 0 で埋められていることが多く、**真の 0 と区別できない**。
    平均を取れば当然おかしくなる。ここで割合を示しておく。
    """
    if not rows:
        return ()
    notes: list[ColumnNote] = []
    total = len(rows)
    for f in table.fields:
        values = [row.get(f.name, "").strip() for row in rows]
        blanks = sum(1 for v in values if not v)
        if not f.is_numeric:
            if blanks / total >= threshold:
                notes.append(ColumnNote(f.name, "blank", blanks / total,
                                        f"{_pct(blanks / total)} が空欄"))
            continue

        zeros = sum(1 for v in values if v and _NUMBER_RE.match(v) and float(v) == 0.0)
        others = [v for v in values if v and not _NUMBER_RE.match(v)]
        if zeros / total >= threshold:
            notes.append(ColumnNote(
                f.name, "zero-filled", zeros / total,
                f"数値列の {_pct(zeros / total)} が 0。"
                "空欄が 0 で埋められていれば真の 0 と区別できない",
            ))
        if others:
            sample = "、".join(sorted({v for v in others})[:3])
            notes.append(ColumnNote(
                f.name, "mixed", len(others) / total,
                f"数値列に数値でない値が {_pct(len(others) / total)} 混ざる（例: {sample}）",
            ))
    return tuple(notes)


# -- データセット --------------------------------------------------------------


@dataclass(frozen=True)
class Dataset:
    """素性が確定した（あるいは確定しなかった）1件のデータ。"""

    name: str
    format: str
    label: str
    kind: str
    paths: tuple[str, ...]
    n_features: int | None = None
    geometry: str = ""
    bbox: tuple[float, float, float, float] | None = None
    encoding: str = ""
    encoding_reason: str = ""
    fields: tuple[str, ...] = ()
    crs: CrsInfo | None = None
    quality: CoordinateQuality | None = None
    notes: tuple[ColumnNote, ...] = ()
    caveats: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()
    """**原本またはアーカイブの壊れ方。** 空でないなら、そのまま使ってはいけない。"""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "format": self.format,
            "label": self.label,
            "kind": self.kind,
            "paths": list(self.paths),
            "n_features": self.n_features,
            "geometry": self.geometry,
            "bbox": list(self.bbox) if self.bbox else None,
            "encoding": self.encoding,
            "encoding_reason": self.encoding_reason,
            "fields": list(self.fields),
            "crs": self.crs.to_dict() if self.crs else None,
            "quality": self.quality.to_dict() if self.quality else None,
            "notes": [n.to_dict() for n in self.notes],
            "caveats": list(self.caveats),
            "problems": list(self.problems),
        }


@dataclass(frozen=True)
class FileInfo:
    """データセットにならなかったファイル（説明書き・PDF・正体不明のもの）。"""

    path: str
    format: str
    label: str
    size: int

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class IdentifyResult:
    source: str
    datasets: tuple[Dataset, ...]
    others: tuple[FileInfo, ...] = ()
    failures: tuple[Failure, ...] = ()
    truncated: bool = False

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "datasets": [d.to_dict() for d in self.datasets],
            "others": [o.to_dict() for o in self.others],
            "failures": [{"path": f.path, "reason": f.reason} for f in self.failures],
            "truncated": self.truncated,
        }


# -- 入口 ----------------------------------------------------------------------


def identify(
    data: bytes, name: str = "", *, options: Options = DEFAULT_OPTIONS
) -> IdentifyResult:
    """バイト列を展開して素性を判定する。

    容れ物なら中を開き、素のファイルならそれ自身を見る。
    展開できなかったものは `failures` に残る（**黙って消さない**）。
    """
    return analyze(data, name, options=options)[0]


def analyze(
    data: bytes, name: str = "", *, options: Options = DEFAULT_OPTIONS
) -> tuple[IdentifyResult, list[tuple[Dataset, dict[str, Member]]]]:
    """`identify` に加えて、各データセットの素になったメンバも返す。

    変換層（Layer4）は判定結果だけでなく**元のバイト列**が要る。
    そこで判定をやり直させないための入口。
    """
    unpacked = unpack(data, name, limits=options.unpack_limits)
    pairs, others = _build(list(unpacked.members), options)
    result = IdentifyResult(
        source=name or "input",
        datasets=tuple(dataset for dataset, _ in pairs),
        others=tuple(others),
        failures=unpacked.failures,
        truncated=unpacked.truncated,
    )
    return result, pairs


def _dirname(path: str) -> str:
    index = max(path.rfind("/"), path.rfind(NEST))
    return path[: index + 1]


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name else name


def _build(
    members: list[Member], options: Options
) -> tuple[list[tuple[Dataset, dict[str, Member]]], list[FileInfo]]:
    groups: dict[tuple[str, str], list[Member]] = defaultdict(list)
    for member in members:
        groups[(_dirname(member.path), _stem(member.name).lower())].append(member)

    pairs: list[tuple[Dataset, dict[str, Member]]] = []
    others: list[FileInfo] = []
    for members_in_group in groups.values():
        by_suffix = {m.suffix: m for m in members_in_group}
        if ".shp" in by_suffix:
            pairs.append((_identify_shapefile(by_suffix, options), by_suffix))
            leftovers = [m for m in members_in_group if m.suffix not in SHAPEFILE_SIDECARS]
        else:
            leftovers = list(members_in_group)

        for member in leftovers:
            dataset = _identify_single(member, options)
            if dataset is not None:
                pairs.append((dataset, {member.suffix: member}))
            else:
                others.append(_file_info(member))

    pairs.sort(key=lambda pair: pair[0].name)
    others.sort(key=lambda o: o.path)
    return pairs, others


def _file_info(member: Member) -> FileInfo:
    fmt = sniff_bytes(member.data) or BY_EXTENSION.get(member.suffix)
    return FileInfo(
        path=member.path,
        format=fmt.key if fmt else UNKNOWN,
        label=fmt.label if fmt else "正体不明",
        size=member.size,
    )


# -- シェープファイル ----------------------------------------------------------


def _identify_shapefile(by_suffix: dict[str, Member], options: Options) -> Dataset:
    shp = by_suffix[".shp"]
    name = _stem(shp.name)
    paths = tuple(sorted(m.path for m in by_suffix.values()))
    caveats = tuple(dict.fromkeys(c for m in by_suffix.values() for c in m.caveats))
    problems: list[str] = []

    try:
        header = _read_shp_header(shp.data)
    except ShapefileError as exc:
        return Dataset(
            name=name, format="shapefile", label="Shapefile", kind=VECTOR, paths=paths,
            caveats=caveats, problems=[str(exc)],
        )

    if header.file_length != len(shp.data):
        problems.append(
            f"shp のヘッダは {header.file_length:,} バイトと言っているが実体は "
            f"{len(shp.data):,} バイト（途中で切れている疑い）"
        )
    n_shapes = count_records(shp.data)

    # .cpg があれば推定より宣言を優先する。
    declared_encoding = None
    if (cpg := by_suffix.get(".cpg")) is not None:
        text, _, _ = enc.decode(cpg.data)
        declared_encoding = enc.codec_from_cpg(text)
        if declared_encoding is None:
            problems.append(f"cpg の中身«{text.strip()[:20]}»を解釈できない")

    table: DbfTable | None = None
    rows: list[dict] = []
    sampled = False
    if (dbf := by_suffix.get(".dbf")) is not None:
        try:
            table = read_dbf(dbf.data, declared_encoding)
        except ShapefileError as exc:
            problems.append(f"dbf を読めない: {exc}")
        else:
            sampled = table.n_records > options.max_rows
            rows = list(table.rows(limit=options.max_rows))
            if table.n_records != n_shapes:
                problems.append(
                    f"座標 {n_shapes:,} 件に対して属性 {table.n_records:,} 件（一致しない）"
                )
    else:
        problems.append("dbf が無い（属性なしのシェープファイル）")

    field_names = table.field_names if table else ()
    prj_text = None
    if (prj := by_suffix.get(".prj")) is not None:
        prj_text, _, _ = enc.decode(prj.data)
    else:
        caveats = (*caveats, "prj が無い（座標系の宣言が原本に無い）")

    crs = determine_crs(header.bbox, prj_text=prj_text, field_names=field_names)

    quality = None
    if header.is_point and rows:
        points = list(iter_points(shp.data))[: len(rows)]
        quality = coordinate_quality(points, rows, field_names, sampled=sampled)

    return Dataset(
        name=name,
        format="shapefile",
        label="Shapefile",
        kind=VECTOR,
        paths=paths,
        n_features=n_shapes,
        geometry=header.type_label,
        bbox=header.bbox,
        encoding=table.encoding if table else "",
        encoding_reason=table.encoding_reason if table else "",
        fields=field_names,
        crs=crs,
        quality=quality,
        notes=column_notes(rows, table, threshold=options.zero_fill_threshold)
        if table else (),
        caveats=caveats,
        problems=tuple(problems),
    )


# -- 単独のファイル ------------------------------------------------------------


def _identify_single(member: Member, options: Options) -> Dataset | None:
    """1ファイルで完結する形式を判定する。データセットでなければ None。"""
    fmt = BY_EXTENSION.get(member.suffix) or sniff_bytes(member.data)
    if fmt is None or fmt.kind == DOCUMENT:
        return None

    if fmt.key == "geojson" or (fmt.key in ("csv", "gml") and member.suffix == ".json"):
        return _identify_geojson(member)
    if fmt.key in ("kml", "gml"):
        return _identify_xml(member, fmt.key)
    if fmt.key == "csv":
        return _identify_csv(member, options)
    if fmt.kind in (VECTOR, RASTER, TABULAR):
        # 中身までは読めないが、形式が判っているなら「ある」と言う。
        return Dataset(
            name=member.name, format=fmt.key, label=fmt.label, kind=fmt.kind,
            paths=(member.path,), caveats=member.caveats,
            problems=("中身の判定は未対応（形式のみ）",),
        )
    return None


def _walk_coords(node: object, out: list[tuple[float, float]]) -> None:
    if isinstance(node, list):
        if (len(node) >= 2 and all(isinstance(v, int | float) for v in node[:2])):
            out.append((float(node[0]), float(node[1])))
            return
        for item in node:
            _walk_coords(item, out)
    elif isinstance(node, dict):
        for key in ("coordinates", "geometry", "geometries", "features"):
            if key in node:
                _walk_coords(node[key], out)


def _bbox_of(points: list[tuple[float, float]]) -> tuple[float, float, float, float] | None:
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _identify_geojson(member: Member) -> Dataset:
    text, codec, reason = enc.decode(member.data)
    try:
        doc = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        return Dataset(
            name=member.name, format="geojson", label="GeoJSON", kind=VECTOR,
            paths=(member.path,), encoding=codec, encoding_reason=reason,
            caveats=member.caveats, problems=(f"JSON として読めない: {exc}",),
        )

    features = doc.get("features") if isinstance(doc, dict) else None
    points: list[tuple[float, float]] = []
    _walk_coords(doc, points)
    keys: list[str] = []
    if isinstance(features, list):
        for feature in features[:100]:
            props = feature.get("properties") if isinstance(feature, dict) else None
            if isinstance(props, dict):
                keys.extend(k for k in props if k not in keys)

    # GeoJSON は仕様上 WGS84。宣言があるのでレンジ推定より強い根拠になる。
    crs = determine_crs(_bbox_of(points), declared_epsg=4326,
                        declared_source="GeoJSON 仕様（RFC 7946）")
    return Dataset(
        name=member.name, format="geojson", label="GeoJSON", kind=VECTOR,
        paths=(member.path,),
        n_features=len(features) if isinstance(features, list) else None,
        geometry=str(doc.get("type", "")) if isinstance(doc, dict) else "",
        bbox=_bbox_of(points), encoding=codec, encoding_reason=reason,
        fields=tuple(keys), crs=crs, caveats=member.caveats,
    )


_ROOT_RE = re.compile(r"<\s*([A-Za-z_][\w.-]*)(?:\s|>|/)", re.MULTILINE)
_SRS_RE = re.compile(r'srsName\s*=\s*"([^"]+)"', re.IGNORECASE)
_EPSG_RE = re.compile(r"EPSG(?:::|:|/)(\d+)", re.IGNORECASE)


def _identify_xml(member: Member, key: str) -> Dataset:
    text, codec, reason = enc.decode(member.data)
    body = text.lstrip()
    roots = [m.group(1) for m in _ROOT_RE.finditer(body[:4096]) if not m.group(1).startswith("?")]
    root = roots[0] if roots else ""
    label = "KML" if key == "kml" else "GML"

    if key == "kml":
        n_features = body.count("<Placemark")
        # KML は仕様上 WGS84 固定。
        crs = determine_crs(None, declared_epsg=4326, declared_source="KML 仕様")
    else:
        n_features = len(re.findall(r"<\w+:?featureMember", body))
        declared = None
        if (srs := _SRS_RE.search(body)) and (code := _EPSG_RE.search(srs.group(1))):
            declared = int(code.group(1))
        crs = determine_crs(None, declared_epsg=declared,
                            declared_source="GML の srsName" if declared else "")

    return Dataset(
        name=member.name, format=key, label=label, kind=VECTOR, paths=(member.path,),
        n_features=n_features or None, geometry=root,
        encoding=codec, encoding_reason=reason, crs=crs, caveats=member.caveats,
    )


def _sniff_delimiter(sample: str) -> str | None:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
    except csv.Error:
        counts = Counter({d: sample.count(d) for d in ",\t;|"})
        delimiter, count = counts.most_common(1)[0]
        return delimiter if count else None


def _identify_csv(member: Member, options: Options) -> Dataset | None:
    text, codec, reason = enc.decode(member.data)
    head = "\n".join(text.splitlines()[:50])
    delimiter = _sniff_delimiter(head)
    if delimiter is None:
        return None                       # 区切りが無い。表ではなく説明書きの類。

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        return None
    header = [h.strip().lstrip("﻿") for h in header]

    lat = next((h for h in header if LAT_COLUMN_RE.match(h)), None)
    lon = next((h for h in header if LON_COLUMN_RE.match(h)), None)
    points: list[tuple[float, float]] = []
    n_rows = 0
    if lat and lon:
        i_lat, i_lon = header.index(lat), header.index(lon)
        for row in reader:
            n_rows += 1
            if n_rows > options.max_rows:
                break
            try:
                points.append((float(row[i_lon]), float(row[i_lat])))
            except (ValueError, IndexError):
                continue
    else:
        n_rows = sum(1 for _ in reader)

    problems = () if (lat and lon) else ("緯度経度らしい列が見つからない",)
    bbox = _bbox_of(points)
    return Dataset(
        name=member.name, format="csv", label="CSV/TSV", kind=TABULAR,
        paths=(member.path,), n_features=n_rows,
        geometry="Point" if points else "",
        bbox=bbox, encoding=codec, encoding_reason=reason, fields=tuple(header),
        crs=determine_crs(bbox, field_names=tuple(header)) if bbox else None,
        caveats=member.caveats, problems=problems,
    )
