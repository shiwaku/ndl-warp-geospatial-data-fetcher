"""shp / dbf の自前パーサ。

**なぜ pyogrio ではなく自前なのか。** 相手はアーカイブから掘り出した2000年代前半の
ファイルで、そもそも壊れていることがある。GDAL 系は「開けない」で終わるが、
この道具が知りたいのは「何がどう壊れているか」のほうだ。ヘッダだけ読めば判ることを
知るのに、重い依存とディスクへの書き出しを要求したくない、という理由もある。

依存は標準ライブラリだけ。これで次のことまで判る。

  * シェープタイプ（ポイントかポリゴンか）と件数、全体の外接矩形
  * dbf のフィールド定義と件数、削除フラグの立ったレコード
  * 属性の文字コード（cp932 / euc-jp / utf-8）
  * shp と dbf で件数が食い違っていないか

読み書きの完全な実装ではない。**素性を確定させるのに必要な範囲だけ**を扱う。
実際に地物を変換するのは Layer4 の仕事で、そちらは pyogrio に任せてよい。

仕様: ESRI Shapefile Technical Description (1998) / dBASE III+ ファイル構造。
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass, field

from .encoding import detect as detect_text_encoding
from .errors import WarpError

SHP_FILE_CODE = 9994
SHP_HEADER_SIZE = 100
DBF_TERMINATOR = 0x0D

# シェープタイプ。Z / M 付きは同じ幾何の別表現。
SHAPE_TYPES: dict[int, str] = {
    0: "Null",
    1: "Point", 3: "PolyLine", 5: "Polygon", 8: "MultiPoint",
    11: "PointZ", 13: "PolyLineZ", 15: "PolygonZ", 18: "MultiPointZ",
    21: "PointM", 23: "PolyLineM", 25: "PolygonM", 28: "MultiPointM",
    31: "MultiPatch",
}
POINT_TYPES = frozenset({1, 11, 21})


class ShapefileError(WarpError):
    """shp / dbf として読めない。"""


# -- shp -----------------------------------------------------------------------


@dataclass(frozen=True)
class ShpHeader:
    shape_type: int
    bbox: tuple[float, float, float, float]
    """(min_x, min_y, max_x, max_y)。**アーカイブ相手ではここが最初の手がかり**で、
    経緯度なのか平面直角座標なのかは、まずこの値のレンジで見当がつく。"""

    file_length: int
    """ヘッダが申告するバイト長。実際の長さと食い違えば途中で切れている。"""

    version: int = 1000
    z_range: tuple[float, float] = (0.0, 0.0)
    m_range: tuple[float, float] = (0.0, 0.0)

    @property
    def type_label(self) -> str:
        return SHAPE_TYPES.get(self.shape_type, f"未知({self.shape_type})")

    @property
    def is_point(self) -> bool:
        return self.shape_type in POINT_TYPES


def read_shp_header(data: bytes) -> ShpHeader:
    """shp のヘッダ100バイトを読む。

    >>> read_shp_header(_EXAMPLE_SHP).type_label
    'Point'
    """
    if len(data) < SHP_HEADER_SIZE:
        raise ShapefileError(f"shp が短すぎる（{len(data)} バイト）")
    file_code = struct.unpack(">i", data[0:4])[0]
    if file_code != SHP_FILE_CODE:
        raise ShapefileError(f"ファイルコードが {file_code}（{SHP_FILE_CODE} のはず）")

    file_length = struct.unpack(">i", data[24:28])[0] * 2   # 16bitワード単位で入っている
    version, shape_type = struct.unpack("<ii", data[28:36])
    min_x, min_y, max_x, max_y = struct.unpack("<4d", data[36:68])
    z_min, z_max, m_min, m_max = struct.unpack("<4d", data[68:100])
    return ShpHeader(
        shape_type=shape_type,
        bbox=(min_x, min_y, max_x, max_y),
        file_length=file_length,
        version=version,
        z_range=(z_min, z_max),
        m_range=(m_min, m_max),
    )


def iter_records(data: bytes) -> Iterator[tuple[int, int, bytes]]:
    """(レコード番号, シェープタイプ, 中身) を順に返す。

    レコード長はレコードヘッダが持っているので、幾何の種類を問わず数えられる。
    途中で壊れていたらそこで止める（例外にしない）。件数が合わないことは
    上位が ``count_records`` と dbf の件数を突き合わせて気づく。
    """
    offset = SHP_HEADER_SIZE
    total = len(data)
    while offset + 8 <= total:
        number, words = struct.unpack(">ii", data[offset : offset + 8])
        length = words * 2
        if length <= 0 or offset + 8 + length > total:
            return
        content = data[offset + 8 : offset + 8 + length]
        shape_type = struct.unpack("<i", content[0:4])[0] if len(content) >= 4 else 0
        yield number, shape_type, content
        offset += 8 + length


def count_records(data: bytes) -> int:
    return sum(1 for _ in iter_records(data))


def iter_points(data: bytes) -> Iterator[tuple[float, float]]:
    """点シェープファイルの座標を順に返す。点以外は何も返さない。"""
    for _number, shape_type, content in iter_records(data):
        if shape_type in POINT_TYPES and len(content) >= 20:
            yield struct.unpack("<2d", content[4:20])


# -- 幾何の読み出し ------------------------------------------------------------
#
# Layer4（変換）のための読み出し。**素性判定には要らない**が、
# ここまで読めるなら変換にも自前で足りる。
#
# シェープタイプの Z / M 付きは、基本の幾何に配列が後ろへ足されているだけ。
# 基本形に落として扱う。

BASE_SHAPE_TYPE = {
    1: 1, 11: 1, 21: 1,          # Point
    3: 3, 13: 3, 23: 3,          # PolyLine
    5: 5, 15: 5, 25: 5,          # Polygon
    8: 8, 18: 8, 28: 8,          # MultiPoint
}
SHAPE_HAS_Z = frozenset({11, 13, 15, 18})


def _unpack_points(content: bytes, offset: int, count: int) -> list[list[float]]:
    values = struct.unpack_from(f"<{count * 2}d", content, offset)
    return [[values[i], values[i + 1]] for i in range(0, count * 2, 2)]


def _ring_is_clockwise(ring: list[list[float]]) -> bool:
    """符号付き面積で外輪（時計回り）か穴（反時計回り）かを見る。

    シェープファイルの約束は「外輪は時計回り、穴は反時計回り」。
    GeoJSON（RFC 7946）はその逆を求めるので、書き出す側で反転する。
    """
    total = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:], strict=False):
        total += (x2 - x1) * (y2 + y1)
    return total > 0


def read_geometry(shape_type: int, content: bytes, *, include_z: bool = False) -> dict | None:
    """1レコードの幾何を GeoJSON の形で返す。Null や未対応なら None。

    **途中で切れたレコードは例外にせず None を返す。** アーカイブから掘り出した
    ファイルは平気で壊れているので、1件のために全体を落としたくない。
    """
    base = BASE_SHAPE_TYPE.get(shape_type)
    if base is None:
        return None                       # Null（0）と MultiPatch（31）はここ
    want_z = include_z and shape_type in SHAPE_HAS_Z

    try:
        if base == 1:
            x, y = struct.unpack_from("<2d", content, 4)
            point = [x, y, struct.unpack_from("<d", content, 20)[0]] if want_z else [x, y]
            return {"type": "Point", "coordinates": point}

        if base == 8:
            count = struct.unpack_from("<i", content, 36)[0]
            points = _unpack_points(content, 40, count)
            if want_z:
                zs = struct.unpack_from(f"<{count}d", content, 40 + count * 16 + 16)
                points = [[*p, z] for p, z in zip(points, zs, strict=True)]
            return {"type": "MultiPoint", "coordinates": points}

        n_parts, n_points = struct.unpack_from("<2i", content, 36)
        starts = list(struct.unpack_from(f"<{n_parts}i", content, 44))
        points_at = 44 + n_parts * 4
        points = _unpack_points(content, points_at, n_points)
        if want_z:
            zs = struct.unpack_from(f"<{n_points}d", content, points_at + n_points * 16 + 16)
            points = [[*p, z] for p, z in zip(points, zs, strict=True)]
    except struct.error:
        return None

    bounds = [*starts, n_points]
    parts = [points[bounds[i] : bounds[i + 1]] for i in range(n_parts)]
    parts = [part for part in parts if part]
    if not parts:
        return None

    if base == 3:
        if len(parts) == 1:
            return {"type": "LineString", "coordinates": parts[0]}
        return {"type": "MultiLineString", "coordinates": parts}

    # ポリゴン。時計回りの輪が外輪、反時計回りが穴。GeoJSON は逆向きを求めるので反転する。
    polygons: list[list[list[list[float]]]] = []
    for ring in parts:
        reversed_ring = ring[::-1]
        if _ring_is_clockwise(ring) or not polygons:
            polygons.append([reversed_ring])
        else:
            polygons[-1].append(reversed_ring)
    if len(polygons) == 1:
        return {"type": "Polygon", "coordinates": polygons[0]}
    return {"type": "MultiPolygon", "coordinates": polygons}


def iter_geometries(data: bytes, *, include_z: bool = False) -> Iterator[dict | None]:
    """レコード順に幾何を返す。読めなかったレコードは None（**飛ばさない**）。

    飛ばすと属性との対応がずれる。ずれた対応は後から直せない。
    """
    for _number, shape_type, content in iter_records(data):
        yield read_geometry(shape_type, content, include_z=include_z)


# -- dbf -----------------------------------------------------------------------


@dataclass(frozen=True)
class DbfField:
    name: str
    type: str
    length: int
    decimals: int = 0

    @property
    def is_numeric(self) -> bool:
        return self.type in ("N", "F", "B", "O")


@dataclass(frozen=True)
class DbfTable:
    fields: tuple[DbfField, ...]
    n_records: int
    """ヘッダが申告する件数。"""

    record_length: int
    header_length: int
    encoding: str
    encoding_reason: str = ""
    language_driver: int = 0
    data: bytes = field(default=b"", repr=False)

    @property
    def field_names(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.fields)

    def rows(self, limit: int | None = None, *, include_deleted: bool = False) -> Iterator[dict]:
        """レコードを辞書で返す。値は文字列のまま（**原本を解釈で歪めない**）。

        数値への変換は呼び出し側の判断でやること。この年代のデータでは
        数値列に空欄・全角空白・``*`` などが平気で混ざっている。
        """
        offset = self.header_length
        size = self.record_length
        yielded = 0
        for _ in range(self.n_records):
            if offset + size > len(self.data):
                return
            record = self.data[offset : offset + size]
            offset += size
            deleted = record[0:1] == b"*"
            if deleted and not include_deleted:
                continue
            row: dict[str, str] = {}
            pos = 1
            for f in self.fields:
                raw = record[pos : pos + f.length]
                pos += f.length
                row[f.name] = raw.decode(self.encoding, "replace").strip()
            if deleted:
                row["_deleted"] = "1"
            yield row
            yielded += 1
            if limit is not None and yielded >= limit:
                return

    def column(self, name: str, limit: int | None = None) -> list[str]:
        return [row.get(name, "") for row in self.rows(limit)]


def read_dbf(data: bytes, encoding: str | None = None) -> DbfTable:
    """dbf のヘッダとフィールド定義を読む。

    ``encoding`` を渡さなければ中身から推定する（`.cpg` があるなら
    そちらを優先して呼び出し側から渡すこと）。
    """
    if len(data) < 32:
        raise ShapefileError(f"dbf が短すぎる（{len(data)} バイト）")
    n_records, header_length, record_length = struct.unpack("<IHH", data[4:12])
    language_driver = data[29]
    if header_length < 33 or header_length > len(data):
        raise ShapefileError(f"dbf のヘッダ長が不正（{header_length}）")

    fields: list[DbfField] = []
    for offset in range(32, header_length - 1, 32):
        if offset >= len(data) or data[offset] == DBF_TERMINATOR:
            break
        descriptor = data[offset : offset + 32]
        if len(descriptor) < 32:
            break
        name = descriptor[0:11].split(b"\x00")[0].decode("ascii", "replace").strip()
        fields.append(DbfField(
            name=name,
            type=descriptor[11:12].decode("ascii", "replace"),
            length=descriptor[16],
            decimals=descriptor[17],
        ))
    if not fields:
        raise ShapefileError("dbf にフィールド定義が無い")

    if encoding is None:
        encoding, reason = detect_encoding(data, fields, header_length, record_length, n_records)
    else:
        reason = "呼び出し側の指定"

    return DbfTable(
        fields=tuple(fields),
        n_records=n_records,
        record_length=record_length,
        header_length=header_length,
        encoding=encoding,
        encoding_reason=reason,
        language_driver=language_driver,
        data=data,
    )


# -- 文字コードの判定 ----------------------------------------------------------

# dbf ヘッダ29バイト目の言語ドライバID。当てになるとは限らないが手がかりにはなる。
LANGUAGE_DRIVERS = {0x4D: "cp932", 0x7A: "cp932", 0x13: "cp932"}


def _sample_bytes(
    data: bytes, header_length: int, record_length: int, n_records: int, limit: int = 200
) -> bytes:
    chunks: list[bytes] = []
    for i in range(min(n_records, limit)):
        start = header_length + i * record_length
        if start + record_length > len(data):
            break
        chunks.append(data[start : start + record_length])
    return b"".join(chunks)


def detect_encoding(
    data: bytes,
    fields: list[DbfField],
    header_length: int,
    record_length: int,
    n_records: int,
) -> tuple[str, str]:
    """dbf の属性値から文字コードを推定する。戻り値は (codec, 理由)。

    判定そのものは `encoding` モジュールに任せ、ここは「どこを標本にするか」
    （フィールド定義ではなくレコード本体）だけを決める。
    """
    sample = _sample_bytes(data, header_length, record_length, n_records)
    codec, reason = detect_text_encoding(sample)
    if codec == "ascii" and reason == "内容がすべてASCII":
        return codec, "属性がすべてASCII"
    return codec, reason


# doctest 用の最小の shp（ヘッダのみ・ポイント型）。
_EXAMPLE_SHP = (
    struct.pack(">i", SHP_FILE_CODE) + b"\x00" * 20 + struct.pack(">i", 50)
    + struct.pack("<ii", 1000, 1) + struct.pack("<4d", 139.0, 35.0, 140.0, 36.0)
    + b"\x00" * 32
)
