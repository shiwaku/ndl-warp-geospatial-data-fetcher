"""アーカイブの再帰展開（Layer 3 の前段）。

2000年代前半の日本の官公庁が配布した地理空間データは、素のファイルで置かれて
いることがまず無い。zip か lzh、ときには自己解凍 exe に包まれ、さらにその中で
zip が入れ子になっている。**中を開かないと素性は判らない。**

この層で押さえている落とし穴は3つ。

1. **zip 内のファイル名が cp932 のまま入っている。** 当時の Windows 製ツールは
   UTF-8 フラグを立てずに cp932 のバイト列をそのまま書き込んだ。Python の
   ``zipfile`` はそれを cp437 として解釈するので ``ﾊﾞ...`` のような文字列になる。
   ``name.encode("cp437").decode("cp932")`` で復元する。復元しないと
   「``.shp`` と ``.dbf`` が同じ名前である」ことすら判定できない。
2. **展開できないものを黙って落とさない。** lzh のように標準ライブラリで開けない
   形式は、失敗として理由付きで残す。無言で消えると「データが無かった」のか
   「開けなかった」のか後から区別できない。
3. **アーカイブ爆弾。** アーカイブ機関から取ってきた素性の知れないバイト列を
   開くので、件数・総バイト数・入れ子の深さに上限を置く。

展開結果はメモリ上に持つ。取得層（fetch）が既に全バイトをメモリに載せている以上
一貫しているし、上限があるので青天井にはならない。
"""

from __future__ import annotations

import gzip
import io
import logging
import lzma
import shutil
import subprocess
import tarfile
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .errors import WarpError
from .formats import CONTAINER, GeoFormat, sniff_bytes

log = logging.getLogger("warpgeo")

# 入れ子を表す区切り。"kantou.zip!関東.shp" のように読む。
NEST = "!"


class ArchiveError(WarpError):
    """アーカイブを開けなかった。"""


@dataclass(frozen=True)
class Limits:
    """展開の上限。素性の知れないアーカイブを開くので必ず要る。"""

    max_members: int = 5_000
    max_bytes: int = 512 * 1024 * 1024
    max_depth: int = 3


DEFAULT_LIMITS = Limits()


@dataclass(frozen=True)
class Member:
    """展開して得られた1ファイル。"""

    path: str
    """入れ子を含む表示用のパス（例: ``kantou.zip!関東.shp``）。復元後の名前を使う。"""

    data: bytes
    container: str
    """このファイルを取り出した容れ物の形式キー。素のファイルなら空文字。"""

    depth: int = 0
    raw_path: str = ""
    """復元前の名前。復元していなければ ``path`` と同じ。"""

    caveats: tuple[str, ...] = field(default=())

    @property
    def name(self) -> str:
        return self.path.replace(NEST, "/").rsplit("/", 1)[-1]

    @property
    def suffix(self) -> str:
        name = self.name.lower()
        return "." + name.rsplit(".", 1)[-1] if "." in name else ""

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class Failure:
    """展開できなかったもの。**黙って捨てないための記録。**"""

    path: str
    reason: str
    hint: str = ""


@dataclass(frozen=True)
class Unpacked:
    members: tuple[Member, ...]
    failures: tuple[Failure, ...] = field(default=())
    truncated: bool = False
    """上限に当たって打ち切った。件数を語るときは必ず添えること。"""

    def __iter__(self) -> Iterator[Member]:
        return iter(self.members)

    def __len__(self) -> int:
        return len(self.members)


# -- ファイル名の復元 ----------------------------------------------------------


def restore_name(raw: str, *, utf8_flag: bool = False) -> tuple[str, bool]:
    """zip ヘッダのファイル名を復元する。戻り値は (復元後, 復元したか)。

    UTF-8 フラグが立っていれば ``zipfile`` の解釈が正しいので触らない。
    立っていない場合、``zipfile`` は cp437 として解釈済みなので、
    バイト列に戻してから cp932 として読み直す。

    >>> restore_name("è╓ôî.shp")          # 実データ（kantou.zip）の中身
    ('関東.shp', True)
    >>> restore_name("kantou.shp")
    ('kantou.shp', False)
    """
    if utf8_flag or raw.isascii():
        return raw, False
    try:
        data = raw.encode("cp437")
    except UnicodeEncodeError:
        return raw, False
    # cp932 が本命。UTF-8 のバイト列をフラグ無しで書く実装もあるので次点で試す。
    for encoding in ("cp932", "utf-8"):
        try:
            restored = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if restored != raw:
            return restored, True
        return raw, False
    return raw, False


def safe_path(name: str) -> str:
    """アーカイブ内のパスを、書き出しても外に出ないパスに正規化する。

    展開自体はメモリ上で行うので実害は無いが、利用者が ``path`` を使って
    ファイルを書き出す場面が必ず来る。その時に効く。
    """
    parts = [p for p in PurePosixPath(name.replace("\\", "/")).parts
             if p not in ("", ".", "..", "/")]
    return "/".join(parts) or "unnamed"


# -- 容れ物ごとの展開 ----------------------------------------------------------


def _iter_zip(data: bytes) -> Iterator[tuple[str, str, bytes]]:
    """(復元後の名前, 復元前の名前, 中身) を返す。"""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name, _ = restore_name(info.filename, utf8_flag=bool(info.flag_bits & 0x800))
            yield safe_path(name), info.filename, zf.read(info)


def _iter_tar(data: bytes) -> Iterator[tuple[str, str, bytes]]:
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        for info in tf.getmembers():
            if not info.isfile():
                continue
            fh = tf.extractfile(info)
            if fh is None:
                continue
            # tar のファイル名に符号化の指定は無い。utf-8 で読めなければ cp932。
            name = info.name
            yield safe_path(name), name, fh.read()


def _iter_gzip(data: bytes, outer: str) -> Iterator[tuple[str, str, bytes]]:
    inner = gzip.decompress(data)
    name = outer.rsplit("/", 1)[-1].rsplit(NEST, 1)[-1]
    for suffix in (".gz", ".tgz"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)] + (".tar" if suffix == ".tgz" else "")
            break
    yield safe_path(name or "decompressed"), name, inner


def _iter_sevenzip(data: bytes) -> Iterator[tuple[str, str, bytes]]:
    try:
        import py7zr  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - 任意依存
        raise ArchiveError("7z を開くには py7zr が要る（pip install py7zr）") from exc
    with py7zr.SevenZipFile(io.BytesIO(data)) as zf:  # pragma: no cover - 任意依存
        for name, fh in zf.readall().items():
            yield safe_path(name), name, fh.read()


# lzh は標準ライブラリで開けない。当時の日本ではこれが主流だったので、
# 「非対応」で終わらせず外部の手段に順に逃がす。
LZH_EXTERNAL = ("lha", "lhasa", "7z", "7zz")


def _iter_lzh(data: bytes) -> Iterator[tuple[str, str, bytes]]:
    try:
        import lhafile  # type: ignore[import-not-found]
    except ImportError:
        pass
    else:  # pragma: no cover - 任意依存
        with _temp_file(data, ".lzh") as path:
            archive = lhafile.Lhafile(str(path))
            for info in archive.infolist():
                name, _ = restore_name(info.filename)
                yield safe_path(name), info.filename, archive.read(info.filename)
        return

    tool = next((t for t in LZH_EXTERNAL if shutil.which(t)), None)
    if tool is None:
        raise ArchiveError(
            "lzh を展開する手段が無い。"
            "`pip install lhafile` か、`lha`／`7z` をインストールすること"
        )
    yield from _iter_external(data, tool)  # pragma: no cover - 外部ツール依存


def _iter_external(data: bytes, tool: str) -> Iterator[tuple[str, str, bytes]]:  # pragma: no cover
    import tempfile

    with tempfile.TemporaryDirectory(prefix="warpgeo-lzh-") as tmp:
        root = PurePosixPath(tmp)
        src = f"{root}/archive.lzh"
        with open(src, "wb") as fh:
            fh.write(data)
        out = f"{root}/out"
        argv = ([tool, "x", src, f"-o{out}"] if tool.startswith("7z")
                else [tool, "xw=" + out, src])
        result = subprocess.run(argv, capture_output=True, timeout=120, check=False)
        if result.returncode != 0:
            raise ArchiveError(
                f"{tool} が lzh の展開に失敗した: "
                f"{result.stderr.decode('utf-8', 'replace').strip()[:200]}"
            )
        import os

        for dirpath, _dirs, files in os.walk(out):
            for filename in files:
                full = os.path.join(dirpath, filename)
                rel = os.path.relpath(full, out).replace(os.sep, "/")
                with open(full, "rb") as fh:
                    yield safe_path(rel), rel, fh.read()


def _temp_file(data: bytes, suffix: str):  # pragma: no cover - 任意依存
    import contextlib
    import os
    import tempfile

    @contextlib.contextmanager
    def _ctx():
        fd, path = tempfile.mkstemp(suffix=suffix, prefix="warpgeo-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            yield PurePosixPath(path)
        finally:
            os.unlink(path)

    return _ctx()


def _slice_sfx(data: bytes) -> tuple[str, bytes] | None:
    """自己解凍 exe から中身の書庫を切り出す。

    中身は zip か lzh。zip は末尾の中央ディレクトリを見るので ``zipfile`` が
    そのまま開けることが多いが、開けない場合に備えて署名を探して切り出す。
    """
    if (offset := data.find(b"PK\x03\x04")) >= 0:
        return "zip", data[offset:]
    for signature in (b"-lh", b"-lz"):
        offset = data.find(signature)
        # lzh のヘッダは 2バイト目から署名が始まる。手前2バイトを含めて切る。
        if offset >= 2:
            return "lzh", data[offset - 2 :]
    return None


_EXTRACTORS = {
    "zip": lambda data, outer: _iter_zip(data),
    "kmz": lambda data, outer: _iter_zip(data),
    "tar": lambda data, outer: _iter_tar(data),
    "gzip": _iter_gzip,
    "sevenzip": lambda data, outer: _iter_sevenzip(data),
    "lzh": lambda data, outer: _iter_lzh(data),
}


# -- 入口 ----------------------------------------------------------------------


def container_of(data: bytes, name: str = "") -> GeoFormat | None:
    """このバイト列が容れ物なら、その形式を返す。

    拡張子ではなく中身で判定する。アーカイブ相手では拡張子が当てにならない
    （``.zip`` という名前の lzh も、拡張子の無い zip も実在する）。
    """
    fmt = sniff_bytes(data)
    if fmt is not None and fmt.kind == CONTAINER:
        return fmt
    return None


def unpack(
    data: bytes,
    name: str = "",
    *,
    limits: Limits = DEFAULT_LIMITS,
) -> Unpacked:
    """バイト列を再帰的に展開する。容れ物でなければ、それ自身を1件返す。

    容れ物かどうかは中身（マジックバイト）で決める。展開できなかったものは
    ``failures`` に理由付きで残る。
    """
    root = safe_path(name) if name else "input"
    members: list[Member] = []
    failures: list[Failure] = []
    budget = _Budget(limits)
    _walk(data, root, "", 0, members, failures, budget)
    return Unpacked(tuple(members), tuple(failures), truncated=budget.truncated)


class _Budget:
    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self.members = 0
        self.total_bytes = 0
        self.truncated = False

    def take(self, size: int) -> bool:
        if self.members >= self.limits.max_members:
            self.truncated = True
            return False
        if self.total_bytes + size > self.limits.max_bytes:
            self.truncated = True
            return False
        self.members += 1
        self.total_bytes += size
        return True


def _walk(
    data: bytes,
    path: str,
    container: str,
    depth: int,
    members: list[Member],
    failures: list[Failure],
    budget: _Budget,
    *,
    caveats: tuple[str, ...] = (),
    raw_path: str = "",
) -> None:
    fmt = container_of(data)

    if fmt is None or depth >= budget.limits.max_depth:
        if fmt is not None:
            failures.append(Failure(path, f"入れ子が深すぎる（上限 {budget.limits.max_depth}）"))
            return
        if not budget.take(len(data)):
            return
        members.append(Member(path, data, container, depth, raw_path or path, caveats))
        return

    key, payload, extra = fmt.key, data, caveats
    if key == "sfx":
        sliced = _slice_sfx(data)
        if sliced is None:
            failures.append(Failure(path, "自己解凍 exe の中に zip も lzh も見つからない"))
            return
        key, payload = sliced
        extra = (*extra, "自己解凍 exe から切り出した")

    extractor = _EXTRACTORS.get(key)
    if extractor is None:
        failures.append(Failure(path, f"{fmt.label} を展開する手段が無い"))
        return

    try:
        entries = list(extractor(payload, path))
    except ArchiveError as exc:
        failures.append(Failure(path, str(exc), hint=fmt.label))
        return
    except (zipfile.BadZipFile, tarfile.TarError, gzip.BadGzipFile, lzma.LZMAError,
            EOFError, OSError, ValueError) as exc:
        failures.append(Failure(path, f"{fmt.label} として開けない: {exc}"))
        return

    if not entries:
        failures.append(Failure(path, f"{fmt.label} だが中身が空"))
        return

    for inner_path, inner_raw, inner_data in entries:
        _walk(
            inner_data,
            f"{path}{NEST}{inner_path}",
            key,
            depth + 1,
            members,
            failures,
            budget,
            caveats=extra,
            raw_path=inner_raw,
        )
        if budget.truncated and budget.members >= budget.limits.max_members:
            log.warning("展開を打ち切った: %s（上限 %d 件）", path, budget.limits.max_members)
            return
