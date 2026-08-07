"""現代形式への変換（Layer 4）。

Layer3 が確定させた素性を入力に、GeoJSON / FlatGeobuf / GeoParquet を書き出す。

この層が守っている原則は3つ。

1. **二重変換の禁止を仕組みで担保する。** 測地系変換をしてよいかどうかは
   Layer3 の `crs.may_convert` が決める。変換層はそれを覆せない。
   覆せるのは利用者が `assume_crs` を明示したときだけで、そのときは
   「利用者の指定による」と成果物に記録する。
   先行事例では、変換済みのデータを再変換して北483m・西334mずれた。
2. **原本の欠陥は直さない。** 属性は dbf に入っていた文字列のまま出す。
   `0.00` を数値の 0 に直せば、空欄由来の 0 と真の 0 の区別が永久に付かなくなる。
   数値にしたい人は `numeric=True` を明示して選ぶ。
3. **来歴を成果物に埋め込む。** アーカイブ由来のデータは出典が命。
   GeoJSON には `warpgeo` メンバとして直接、それ以外の形式では
   併置する `.provenance.json` として必ず添える。

GeoJSON は依存無しで書ける。FlatGeobuf / GeoParquet と測地系変換だけは
`pip install 'warpgeo[convert]'` が要る（**無ければ理由を添えて断る**）。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .archive import Member
from .errors import WarpError
from .identify import (
    DEFAULT_OPTIONS,
    Dataset,
    Options,
    analyze,
    assess_positions,
)
from .meta import PROJECT_URL, __version__
from .shapefile import iter_geometries, read_dbf, read_shp_header

log = logging.getLogger("warpgeo")

GEOJSON = "geojson"
FGB = "fgb"
PARQUET = "parquet"
FORMATS: tuple[str, ...] = (GEOJSON, FGB, PARQUET)

SUFFIXES = {GEOJSON: ".geojson", FGB: ".fgb", PARQUET: ".parquet"}

# 変換の素にできる形式。KML / GML は素性判定まで（本文の完全な解析はしていない）。
CONVERTIBLE = frozenset({"shapefile", "csv", "geojson"})

# 導出した補助列。原本には無い。**接頭辞で原本の列と区別できるようにする。**
POSITION_PROPERTY = "_position_quality"

WGS84 = 4326

# JGD2000 / JGD2011 / WGS84 は実用上ほぼ一致する（差はセンチ〜デシメートル級で、
# EPSG の登録上も両者を結ぶのは無変換）。ここを「変換」として扱うと、
# **座標が1ミリも動かないのに pyproj を必須にしてしまう**ので、
# 同一視して註を残すだけにする。ずれるのは測地系が本当に違う場合（Tokyo）だけ。
EQUIVALENT_TO_WGS84 = frozenset({4326, 4612, 6668})


class ConvertError(WarpError):
    """変換できなかった。"""


class ConvertRefused(ConvertError):
    """**変換してよいと言い切れないので断った。**

    握り潰して既定で変換すると、ずれたデータが黙って世に出る。
    断る側に倒し、利用者が根拠を持って上書きできる道だけ残す。
    """


@dataclass(frozen=True)
class ConvertOptions:
    target_epsg: int = WGS84
    assume_crs: int | None = None
    """Layer3 が「不明」と言ったときに、利用者が責任を持って指定する EPSG。"""

    numeric: bool = False
    """数値型の列を数値に直す。**既定は False**（0埋めと真の0が混ざるため）。"""

    include_z: bool = False
    position_quality: bool = True
    """座標の質（unique / site / fallback）を補助列として付ける。"""

    pretty: bool = False
    identify: Options = field(default_factory=lambda: DEFAULT_OPTIONS)


DEFAULT_CONVERT_OPTIONS = ConvertOptions()


@dataclass(frozen=True)
class CrsPlan:
    """どの座標系から、どこへ、なぜ変換するのか。"""

    source_epsg: int
    target_epsg: int
    transform: bool
    reason: str
    caveats: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "source_epsg": self.source_epsg,
            "target_epsg": self.target_epsg,
            "transformed": self.transform,
            "reason": self.reason,
            "caveats": list(self.caveats),
        }


@dataclass(frozen=True)
class ConvertResult:
    path: Path
    format: str
    dataset: Dataset
    n_features: int
    plan: CrsPlan
    provenance_path: Path | None = None
    caveats: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConvertOutcome:
    """変換の結果。**断ったものと対象外のものを必ず持ち帰る。**

    変換できた分だけを返すと、「出力に無い＝元々無かった」と読めてしまう。
    何を出さなかったのか、なぜ出さなかったのかまで含めて1件の結果にする。
    """

    source: str
    results: tuple[ConvertResult, ...] = ()
    refused: tuple[tuple[str, str], ...] = ()
    """(データセット名, 断った理由)。"""

    skipped: tuple[tuple[str, str], ...] = ()
    """(データセット名, 変換の対象外である理由)。"""

    def __iter__(self):
        return iter(self.results)

    def __len__(self) -> int:
        return len(self.results)


# -- 座標系の決定 --------------------------------------------------------------


def plan_crs(dataset: Dataset, options: ConvertOptions) -> CrsPlan:
    """変換してよいかを決める。**判らないものは断る。**"""
    crs = dataset.crs
    target = options.target_epsg
    caveats: list[str] = []

    if options.assume_crs is not None:
        source = options.assume_crs
        caveats.append(
            f"座標系 EPSG:{source} は**利用者の指定**であり、原本の宣言ではない"
        )
        if crs is not None and crs.epsg is not None and crs.epsg != source:
            caveats.append(
                f"判定は EPSG:{crs.epsg}（{crs.source}）だったが、指定で上書きされている"
            )
        reason = "利用者の指定（--assume-crs）"
    elif crs is None:
        raise ConvertRefused(
            f"«{dataset.name}» は座標系が判定できていないので変換しない。"
            "根拠があるなら --assume-crs EPSG:xxxx で明示すること"
        )
    elif not crs.may_convert:
        raise ConvertRefused(
            f"«{dataset.name}» の測地系は「{crs.datum}」。{crs.warning}\n"
            "根拠があるなら --assume-crs EPSG:4301（日本測地系）や "
            "--assume-crs EPSG:4612（JGD2000）のように明示すること"
        )
    else:
        source = crs.epsg or WGS84
        reason = f"{crs.datum}（{crs.source}）"
        if crs.warning:
            caveats.append(crs.warning)

    transform = source != target
    if transform and {source, target} <= EQUIVALENT_TO_WGS84:
        transform = False
        caveats.append(
            f"EPSG:{source} と EPSG:{target} の差は実用上無視できるため座標は変換していない"
            f"（EPSG:{target} として宣言し直しただけ）"
        )
    if transform:
        _require_pyproj(source, target)
    return CrsPlan(source, target, transform, reason, tuple(caveats))


def _require_pyproj(source: int, target: int):
    try:
        from pyproj import Transformer
    except ImportError as exc:
        raise ConvertRefused(
            f"EPSG:{source} から EPSG:{target} への変換には pyproj が要る。"
            "`pip install 'warpgeo[convert]'`。"
            "変換せずに出したいなら --crs EPSG:%d を指定すること" % source
        ) from exc
    return Transformer.from_crs(f"EPSG:{source}", f"EPSG:{target}", always_xy=True)


def _transform_geometry(geometry: dict, transformer) -> dict:
    def walk(node):
        if isinstance(node[0], int | float):
            x, y = transformer.transform(node[0], node[1])
            return [x, y, *node[2:]]
        return [walk(item) for item in node]

    return {**geometry, "coordinates": walk(geometry["coordinates"])}


# -- 属性 ----------------------------------------------------------------------

_NUMBER_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def _coerce(value: str) -> object:
    """**明示的に選ばれたときだけ**呼ばれる数値化。空欄は None にする。"""
    if not value:
        return None
    if _NUMBER_RE.match(value):
        return float(value) if ("." in value or "e" in value.lower()) else int(value)
    return value


# -- 地物の組み立て ------------------------------------------------------------


def _shapefile_features(
    members: dict[str, Member], dataset: Dataset, options: ConvertOptions
) -> Iterator[dict]:
    shp = members[".shp"].data
    rows: list[dict] = []
    labels: tuple[str, ...] = ()

    if (dbf := members.get(".dbf")) is not None:
        table = read_dbf(dbf.data, dataset.encoding or None)
        rows = list(table.rows(limit=options.identify.max_rows))
        if options.position_quality and read_shp_header(shp).is_point:
            from .shapefile import iter_points

            points = list(iter_points(shp))[: len(rows)]
            labels = assess_positions(points, rows, table.field_names).labels

    for index, geometry in enumerate(iter_geometries(shp, include_z=options.include_z)):
        row = rows[index] if index < len(rows) else {}
        properties = {k: (_coerce(v) if options.numeric else v) for k, v in row.items()}
        if index < len(labels):
            properties[POSITION_PROPERTY] = labels[index]
        yield {"type": "Feature", "geometry": geometry, "properties": properties}


def _csv_features(
    members: dict[str, Member], dataset: Dataset, options: ConvertOptions
) -> Iterator[dict]:
    import csv
    import io

    from . import encoding as enc
    from .identify import LAT_COLUMN_RE, LON_COLUMN_RE, _sniff_delimiter

    member = next(iter(members.values()))
    text, _, _ = enc.decode(member.data, dataset.encoding or None)
    delimiter = _sniff_delimiter("\n".join(text.splitlines()[:50])) or ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    header = reader.fieldnames or []
    lat = next((h for h in header if LAT_COLUMN_RE.match(h.strip())), None)
    lon = next((h for h in header if LON_COLUMN_RE.match(h.strip())), None)
    if not (lat and lon):
        raise ConvertError(f"«{dataset.name}» に緯度経度の列が無いので幾何を作れない")

    for row in reader:
        try:
            coordinates = [float(row[lon]), float(row[lat])]
        except (TypeError, ValueError):
            geometry = None                      # 座標が読めない行も**落とさない**
        else:
            geometry = {"type": "Point", "coordinates": coordinates}
        properties = {k: (_coerce(v or "") if options.numeric else v) for k, v in row.items()}
        yield {"type": "Feature", "geometry": geometry, "properties": properties}


def _geojson_features(
    members: dict[str, Member], dataset: Dataset, options: ConvertOptions
) -> Iterator[dict]:
    member = next(iter(members.values()))
    doc = json.loads(member.data.decode(dataset.encoding or "utf-8", "replace"))
    features = doc.get("features") if isinstance(doc, dict) else None
    yield from (features or [])


_BUILDERS = {
    "shapefile": _shapefile_features,
    "csv": _csv_features,
    "geojson": _geojson_features,
}


# -- 書き出し ------------------------------------------------------------------


def _provenance_block(
    dataset: Dataset, plan: CrsPlan, provenance: dict | None, caveats: tuple[str, ...]
) -> dict:
    block = {
        "tool": f"warpgeo {__version__}",
        "tool_url": PROJECT_URL,
        "dataset": dataset.name,
        "source_format": dataset.label,
        "crs": plan.to_dict(),
        "identified_crs": dataset.crs.to_dict() if dataset.crs else None,
        "encoding": dataset.encoding,
        "caveats": list(caveats),
        "column_notes": [n.to_dict() for n in dataset.notes],
        "coordinate_quality": dataset.quality.to_dict() if dataset.quality else None,
        "problems": list(dataset.problems),
    }
    if provenance is not None:
        block["warp"] = provenance
    return block


def _write_geojson(
    path: Path, features: Iterator[dict], block: dict, *, pretty: bool
) -> int:
    """依存無しで、地物を1件ずつ流し込む。全部メモリに載せない。"""
    count = 0
    indent = "  " if pretty else ""
    separator = ",\n" if pretty else ","
    with path.open("w", encoding="utf-8") as fh:
        fh.write('{"type": "FeatureCollection",\n')
        # RFC 7946 は未知のメンバを無視すると定める。来歴はここに置いて data と一緒に運ぶ。
        fh.write('"warpgeo": ' + json.dumps(block, ensure_ascii=False) + ",\n")
        fh.write('"features": [')
        for feature in features:
            fh.write(("\n" + indent if pretty else "") if count == 0 else separator + indent)
            fh.write(json.dumps(feature, ensure_ascii=False))
            count += 1
        fh.write("\n]}\n" if count else "]}\n")
    return count


def _write_via_geopandas(path: Path, fmt: str, features: list[dict], epsg: int) -> int:
    try:
        import geopandas as gpd
    except ImportError as exc:
        raise ConvertRefused(
            f"{fmt} で書き出すには geopandas が要る。`pip install 'warpgeo[convert]'`。"
            "依存を増やしたくなければ --to geojson を使うこと"
        ) from exc

    frame = gpd.GeoDataFrame.from_features(features, crs=f"EPSG:{epsg}")
    if fmt == FGB:
        frame.to_file(path, driver="FlatGeobuf")
    else:
        frame.to_parquet(path)
    return len(frame)


_SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _output_path(out_dir: Path, dataset: Dataset, fmt: str) -> Path:
    stem = _SAFE_NAME_RE.sub("_", dataset.name).strip() or "dataset"
    return out_dir / f"{stem}{SUFFIXES[fmt]}"


# -- 入口 ----------------------------------------------------------------------


def convert(
    data: bytes,
    name: str,
    out_dir: Path | str,
    *,
    to: str = GEOJSON,
    options: ConvertOptions = DEFAULT_CONVERT_OPTIONS,
    provenance: dict | None = None,
) -> ConvertOutcome:
    """バイト列を展開・判定して、変換できるデータセットを書き出す。

    変換してよいか判断できないデータセットは**書き出さずに `refused` へ入れる**。
    例外にして全体を止めるのでも、黙って飛ばすのでもない。
    飛ばすと「変換された分だけ」が成果物になり、何が落ちたのか後から判らなくなる。
    """
    if to not in FORMATS:
        raise ConvertError(f"知らない出力形式: {to}（{'/'.join(FORMATS)} のいずれか）")

    out_dir = Path(out_dir)
    _, pairs = analyze(data, name, options=options.identify)
    results: list[ConvertResult] = []
    refused: list[tuple[str, str]] = []
    skipped: list[tuple[str, str]] = []

    for dataset, members in pairs:
        if dataset.format not in CONVERTIBLE:
            skipped.append((dataset.name, f"{dataset.label} からの変換は未対応"))
            continue

        try:
            plan = plan_crs(dataset, options)
        except ConvertRefused as exc:
            refused.append((dataset.name, str(exc)))
            continue
        caveats = (*dataset.caveats, *plan.caveats)
        if dataset.problems:
            caveats = (*caveats, *(f"原本の問題: {p}" for p in dataset.problems))
        if options.position_quality and dataset.quality is not None:
            caveats = (
                *caveats,
                f"補助列 {POSITION_PROPERTY} は本ツールの導出であり原本には無い"
                f"（代表点の疑い {dataset.quality.fallback_ratio:.1%}）",
            )
        if not options.numeric:
            caveats = (*caveats, "属性は原本のまま文字列で出している（数値化していない）")
        if to == FGB:
            # 気づきにくい副作用。原本のレコード順を頼りにしている利用者が必ずいる。
            caveats = (
                *caveats,
                "FlatGeobuf は空間索引の順に並ぶため原本のレコード順序は保たれない",
            )

        features = _BUILDERS[dataset.format](members, dataset, options)
        if plan.transform:
            transformer = _require_pyproj(plan.source_epsg, plan.target_epsg)
            features = (
                {**f, "geometry": _transform_geometry(f["geometry"], transformer)}
                if f.get("geometry") else f
                for f in features
            )

        out_dir.mkdir(parents=True, exist_ok=True)
        path = _output_path(out_dir, dataset, to)
        block = _provenance_block(dataset, plan, provenance, caveats)

        try:
            if to == GEOJSON:
                count = _write_geojson(path, features, block, pretty=options.pretty)
                provenance_path = None
            else:
                count = _write_via_geopandas(path, to, list(features), plan.target_epsg)
                provenance_path = path.with_suffix(path.suffix + ".provenance.json")
                provenance_path.write_text(
                    json.dumps(block, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
        except ConvertError as exc:
            refused.append((dataset.name, str(exc)))
            continue

        results.append(ConvertResult(
            path=path, format=to, dataset=dataset, n_features=count,
            plan=plan, provenance_path=provenance_path, caveats=caveats,
        ))
    return ConvertOutcome(
        source=name or "input",
        results=tuple(results),
        refused=tuple(refused),
        skipped=tuple(skipped),
    )
