"""取得した生バイトの保管と来歴記録。

アーカイブ由来のデータは**出典が命**。原URL・収集日時・コレクションIDの3点が
揃っていれば第三者が再取得できる。全レコードにこれを持たせる。

保管は内容アドレス（sha256）方式。同じ中身を二度取らないための仕組みであり、
同時に「WARP に無駄なリクエストを投げない」という礼儀の実装でもある。

    {root}/raw/{sha256}.bin    生バイト
    {root}/index.jsonl         来歴（1行1レコード）
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class RawRecord:
    """1件の取得の来歴。DESIGN.md 4章の形。"""

    original_url: str
    timestamp: str
    memento_datetime: str
    warp_collection_id: str
    warp_raw_url: str
    sha256: str
    size: int
    content_type: str
    retrieved_at: str
    filename: str
    sniffed_format: str | None = None
    caveats: tuple[str, ...] = field(default=())

    @property
    def key(self) -> tuple[str, str]:
        return (self.original_url, self.timestamp)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict) -> RawRecord:
        known = {f for f in cls.__dataclass_fields__}
        payload = {k: v for k, v in data.items() if k in known}
        if isinstance(payload.get("caveats"), list):
            payload["caveats"] = tuple(payload["caveats"])
        return cls(**payload)


def filename_from_url(url: str) -> str:
    """原URL から素直なファイル名を作る。取れなければ `index.html`。"""
    path = urlsplit(url).path
    name = unquote(path.rsplit("/", 1)[-1])
    return name or "index.html"


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class RawStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.raw_dir = self.root / "raw"
        self.index_path = self.root / "index.jsonl"
        self._index: dict[tuple[str, str], RawRecord] = {}
        self._load()

    def _load(self) -> None:
        if not self.index_path.exists():
            return
        with self.index_path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = RawRecord.from_dict(json.loads(line))
                except (json.JSONDecodeError, TypeError):
                    continue
                self._index[record.key] = record  # 後勝ち

    # -- 参照 ------------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._index)

    def __iter__(self) -> Iterator[RawRecord]:
        return iter(self._index.values())

    def get(self, original_url: str, timestamp: str) -> RawRecord | None:
        return self._index.get((original_url, timestamp))

    def path_for(self, record_or_sha: RawRecord | str) -> Path:
        sha = record_or_sha.sha256 if isinstance(record_or_sha, RawRecord) else record_or_sha
        return self.raw_dir / f"{sha}.bin"

    def read(self, record: RawRecord) -> bytes:
        return self.path_for(record).read_bytes()

    def exists(self, record: RawRecord) -> bool:
        path = self.path_for(record)
        return path.exists() and path.stat().st_size == record.size

    # -- 追加 ------------------------------------------------------------------

    def put(
        self,
        data: bytes,
        *,
        original_url: str,
        timestamp: str,
        memento_datetime: str,
        collection_id: str,
        warp_raw_url: str,
        content_type: str = "",
        sniffed_format: str | None = None,
        caveats: tuple[str, ...] = (),
    ) -> RawRecord:
        sha = hashlib.sha256(data).hexdigest()
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        blob = self.raw_dir / f"{sha}.bin"
        if not blob.exists():
            blob.write_bytes(data)

        record = RawRecord(
            original_url=original_url,
            timestamp=timestamp,
            memento_datetime=memento_datetime,
            warp_collection_id=collection_id,
            warp_raw_url=warp_raw_url,
            sha256=sha,
            size=len(data),
            content_type=content_type,
            retrieved_at=utcnow_iso(),
            filename=filename_from_url(original_url),
            sniffed_format=sniffed_format,
            caveats=caveats,
        )
        self._append(record)
        return record

    def _append(self, record: RawRecord) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with self.index_path.open("a", encoding="utf-8") as fh:
            fh.write(record.to_json() + "\n")
        self._index[record.key] = record
