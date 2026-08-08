"""warpgeo のコマンドライン。

段階実行を既定にしている。`discover` は候補を出すだけで取得はしない。
アーカイブ相手の作業は「候補を人が見て絞る」工程が必ず入るため、
一括実行を主にすると使えない道具になる。
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import logging
import os
import shutil
import sys
from pathlib import Path

from .client import DEFAULT_RATE, WarpClient, default_user_agent
from .convert import FORMATS as CONVERT_FORMATS
from .convert import POSITION_PROPERTY, ConvertError, ConvertOptions, convert
from .discover import discover
from .errors import WarpError
from .fetch import fetch_raw
from .formats import FORMATS
from .identify import Dataset, IdentifyResult, Options, identify
from .meta import PROJECT_URL, __version__
from .probe import DEFAULT_LIMIT as PROBE_LIMIT
from .probe import all_same_size, notes_for, probe_captures, recommend, sample
from .resolve import CaptureResolver
from .search import DEFAULT_TARGETS, search_iter
from .store import RawStore
from .timemap import TimeMap, get_timemap
from .urls import parse_target

log = logging.getLogger("warpgeo")

NOTICE = f"""\
─────────────────────────────────────────────────────────────
warpgeo は国立国会図書館 WARP にアクセスします。

  * WARP は「大規模・継続的なリクエストはIPブロックの対象」と案内しています。
    継続的に利用する場合は WARP へ事前に連絡してください。
    https://warp.ndl.go.jp/info/WARP_help.html
  * 既定のアクセス間隔は {DEFAULT_RATE:.1f} 秒（直列）です。短くするのは自己責任で。
  * 取得したコンテンツの著作権は元の権利者に帰属します。
    利用条件は取得物ごとに利用者が確認してください。

この案内は作業ディレクトリごとに1回だけ表示します（WARPGEO_NO_NOTICE=1 で抑止）。
─────────────────────────────────────────────────────────────"""


def show_notice_once(work: Path) -> None:
    if os.environ.get("WARPGEO_NO_NOTICE"):
        return
    marker = work / ".warpgeo-notice"
    if marker.exists():
        return
    print(NOTICE, file=sys.stderr)
    work.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"warpgeo {__version__}\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="warpgeo",
        description="国立国会図書館 WARP から地理空間データを取得する",
        epilog=PROJECT_URL,
    )
    parser.add_argument("--version", action="version", version=f"warpgeo {__version__}")
    parser.add_argument("--work", type=Path, default=Path("work"),
                        help="作業ディレクトリ（既定: work）")
    parser.add_argument("--rate", type=float, default=DEFAULT_RATE,
                        help=f"リクエスト間隔の秒数（既定: {DEFAULT_RATE}）")
    parser.add_argument("--user-agent", default=None, help=f"既定: {default_user_agent()}")
    parser.add_argument("-v", "--verbose", action="count", default=0)
    parser.add_argument("-q", "--quiet", action="store_true")

    sub = parser.add_subparsers(dest="command", required=True)

    p_tm = sub.add_parser("timemap", help="収集日時の一覧を表示する")
    p_tm.add_argument("url")
    # TimeMap は日時しか返さない。「どの回が充実しているか」は実測しないと判らない。
    p_tm.add_argument("--sizes", action="store_true",
                      help="収集回ごとの大きさを HEAD で実測して比べる（リクエストを消費する）")
    p_tm.add_argument("--limit", type=int, default=PROBE_LIMIT,
                      help=f"--sizes で測る収集回の数（既定: {PROBE_LIMIT}。時系列に散らして選ぶ）")
    p_tm.add_argument("--all", action="store_true",
                      help="--sizes で全ての収集回を測る（回数が多いと時間もリクエストもかかる）")
    p_tm.add_argument("--json", action="store_true")

    p_se = sub.add_parser("search", help="WARP を全文検索して候補を探す（取得はしない）")
    p_se.add_argument("keyword")
    p_se.add_argument("--limit", type=int, default=20, help="取得する件数の上限（既定: 20）")
    p_se.add_argument("--target", choices=["internet", "inlibrary", "both"], default="both",
                      help="internet=インターネット公開 / inlibrary=館内限定（既定: both）")
    p_se.add_argument("--sort", choices=["latest", "oldest", "url"], help="既定は適合度順")
    p_se.add_argument("--geo-only", action="store_true", help="地理空間データらしいものだけ表示")
    p_se.add_argument("--json", action="store_true")
    p_se.add_argument("-o", "--output", type=Path, help="manifest.jsonl の出力先")

    p_dc = sub.add_parser(
        "discover", help="アーカイブされたページを辿って候補URLを集める（取得はしない）")
    p_dc.add_argument("url")
    p_dc.add_argument("--at", metavar="TS", help="収集日時（14桁。省略時は最新）")
    p_dc.add_argument("--depth", type=int, default=1, help="リンクを辿る深さ（既定: 1）")
    p_dc.add_argument("--scope", help="この接頭辞に一致するURLのみ対象（既定: 起点のディレクトリ）")
    p_dc.add_argument("--max-pages", type=int, default=50, help="巡回するHTMLの上限（既定: 50）")
    p_dc.add_argument("--min-score", type=int, default=1,
                      help="候補と見なすスコアの下限（既定: 1）")
    p_dc.add_argument("-o", "--output", type=Path, help="manifest.jsonl の出力先")

    p_fe = sub.add_parser("fetch", help="生データを取得する")
    p_fe.add_argument("urls", nargs="*", help="原URL または WARP URL")
    p_fe.add_argument("--manifest", type=Path, help="discover が出した manifest.jsonl から取得する")
    # 一覧ページを辿った収集回と、実体を取る収集回は別に選ぶ必要がある（1.2 / 2章）。
    # manifest の timestamp は一覧ページ側の収集回なので、--at はそれも上書きする。
    # 上書きしないと「指定したのに黙って無視される」という最悪の挙動になる。
    p_fe.add_argument(
        "--at", metavar="TS",
        help="収集日時（14桁。manifest の収集回も上書きする。省略時は manifest の値／最新）")
    # 実データでは「一覧に47都道府県と地域別8本が混在し、欲しいのは後者だけ」
    # のように候補を絞る工程が必ず入る。ここが無いと利用者が自分で
    # manifest を書き換える羽目になり、道具として穴になる。
    p_fe.add_argument("--include", metavar="GLOB", action="append",
                      help="ファイル名がこのパターンに一致するものだけ取る（複数指定可）")
    p_fe.add_argument("--exclude", metavar="GLOB", action="append",
                      help="ファイル名がこのパターンに一致するものを除く（複数指定可）")
    # discover が出した候補はそのまま全部取るのが既定。実データでは
    # リンクテキストが «関東» のような地名だけでスコア1に留まることが普通にあり、
    # ここを2にすると manifest がまるごと空振りする。
    p_fe.add_argument("--min-score", type=int, default=1,
                      help="manifest 使用時のスコア下限（既定: 1）")
    p_fe.add_argument("-o", "--output", type=Path, help="元のファイル名でコピーする先")
    p_fe.add_argument("--force", action="store_true", help="キャッシュを無視して取り直す")
    p_fe.add_argument("--dry-run", action="store_true", help="何を取りに行くか出すだけ")

    p_id = sub.add_parser("identify", help="取得したデータを開いて中身の素性を判定する")
    p_id.add_argument("paths", nargs="*", type=Path,
                      help="判定するファイル（省略時は work/index.jsonl の取得物すべて）")
    p_id.add_argument("--max-rows", type=int, default=Options().max_rows,
                      help=f"属性を読む行数の上限（既定: {Options().max_rows:,}）")
    p_id.add_argument("--json", action="store_true")
    p_id.add_argument("-o", "--output", type=Path,
                      help="結果の出力先（既定: 取得物を対象にしたときだけ work/identify.jsonl）")
    p_id.add_argument("--no-save", action="store_true", help="ファイルに書かない")

    p_cv = sub.add_parser("convert", help="取得したデータを現代の形式に変換する")
    p_cv.add_argument("paths", nargs="*", type=Path,
                      help="変換するファイル（省略時は work/index.jsonl の取得物すべて）")
    p_cv.add_argument("--to", choices=CONVERT_FORMATS, default="geojson",
                      help="出力形式（既定: geojson。fgb と parquet は [convert] が要る）")
    p_cv.add_argument("-o", "--output", type=Path, default=Path("out"),
                      help="出力先ディレクトリ（既定: out）")
    p_cv.add_argument("--crs", default="EPSG:4326", help="出力の座標系（既定: EPSG:4326）")
    p_cv.add_argument("--assume-crs", metavar="EPSG",
                      help="入力の座標系を利用者の責任で指定する（判定が「不明」のときの唯一の道）")
    p_cv.add_argument("--numeric", action="store_true",
                      help="数値型の列を数値に直す（既定は原本のまま文字列）")
    p_cv.add_argument("--include-z", action="store_true", help="Z値があれば3次元で出す")
    p_cv.add_argument("--no-position-quality", action="store_true",
                      help=f"補助列 {POSITION_PROPERTY} を付けない")
    p_cv.add_argument("--pretty", action="store_true", help="GeoJSON を1地物1行で書く")
    p_cv.add_argument("--max-rows", type=int, default=Options().max_rows,
                      help=f"属性を読む行数の上限（既定: {Options().max_rows:,}）")

    sub.add_parser("formats", help="対応形式の一覧を表示する")
    return parser


# -- 各コマンド ----------------------------------------------------------------


def cmd_timemap(args: argparse.Namespace, client: WarpClient) -> int:
    target = parse_target(args.url)
    timemap = get_timemap(client, target.original_url)

    if args.sizes:
        return _timemap_with_sizes(args, client, timemap)

    if args.json:
        print(json.dumps(
            {
                "original_url": timemap.original_url,
                "count": len(timemap),
                "mementos": [
                    {"timestamp": m.timestamp, "datetime": m.datetime.isoformat(), "url": m.url}
                    for m in timemap
                ],
            },
            ensure_ascii=False, indent=2,
        ))
        return 0

    print(f"{timemap.original_url}\n収集回: {len(timemap)}")
    for memento in timemap:
        print(f"  {memento.timestamp}  {memento.datetime:%Y-%m-%d %H:%M:%S} UTC")
    if len(timemap) > 1:
        print(
            f"\n収集回が {len(timemap)} 回ある。どれを使うかは中身を見ないと決められない。"
            "\n  warpgeo timemap <URL> --sizes    ← 大きさを実測して比べる",
            file=sys.stderr,
        )
    return 0


def _timemap_with_sizes(args: argparse.Namespace, client: WarpClient, timemap: TimeMap) -> int:
    """収集回ごとの大きさを実測して並べる。

    リクエストを消費するので、何回投げることになるかを先に告げる。
    """
    limit = None if args.all else args.limit
    picked = sample(timemap.mementos, limit)
    if not args.json:
        print(
            f"{len(picked)} 回を実測する（閲覧用HTML + HEAD で最大 {len(picked) * 2} リクエスト）",
            file=sys.stderr,
        )

    probes = probe_captures(client, timemap, limit=limit)
    best = recommend(probes)

    if args.json:
        print(json.dumps(
            {
                "original_url": timemap.original_url,
                "count": len(timemap),
                "probed": [p.to_dict() for p in probes],
                "recommended": best.timestamp if best else None,
            },
            ensure_ascii=False, indent=2,
        ))
        return 0

    print(f"{timemap.original_url}\n収集回: {len(timemap)}（うち {len(probes)} 回を実測）\n")
    for probe in probes:
        size = f"{probe.size:>12,} bytes" if probe.size else f"{'—':>18}"
        mark = " ★ 推奨" if best and probe.timestamp == best.timestamp else ""
        print(f"  {probe.timestamp}  {probe.memento.datetime:%Y-%m-%d}  {size}{mark}")
        for note in notes_for(probe, probes):
            print(f"      {note}")

    # 表を出し切ってから講評する。パイプに流したときに順序が崩れないように。
    sys.stdout.flush()

    if best is None:
        print("\n使えそうな収集回が見つからなかった。--all で全回を測るか、URL を見直すこと。",
              file=sys.stderr)
        return 1

    if all_same_size(probes):
        # 一度置かれたきり更新されていないファイルでは、これが普通に起きる。
        # ここで「最大サイズの回」と言うのは正確でない。
        reason = ("実測した回はすべて同じ大きさ。"
                  "どれを選んでも中身は同じ見込み（最も古い回を挙げた）")
    else:
        reason = "最大サイズの回（同点なら最も古い回）"

    print(f"\n推奨 --at {best.timestamp}"
          f"\n  {reason}。"
          "\n  **サイズは代用の指標にすぎない。** 中身が正しいかは identify で確かめること。",
          file=sys.stderr)
    return 0


def cmd_search(args: argparse.Namespace, client: WarpClient) -> int:
    targets = DEFAULT_TARGETS if args.target == "both" else (args.target,)
    result = search_iter(
        client, args.keyword, limit=args.limit, targets=targets, sort=args.sort
    )
    # --geo-only は「データファイルらしいもの」に絞る。
    # 手がかり語だけで拾われた解説ページ（形式が判らないもの）は落とす。
    hits = (
        [h for h in result.hits if h.format_key and h.score >= 2]
        if args.geo_only
        else result.hits
    )

    if args.json:
        print(json.dumps(
            {"keyword": result.keyword, "total": result.total,
             "hits": [h.to_dict() for h in hits]},
            ensure_ascii=False, indent=2,
        ))
    else:
        for hit in hits:
            label = hit.format_key or "-"
            print(f"  [{hit.score}] {label:<10} {hit.title}")
            print(f"      {hit.original_url}")
            if hit.timestamps:
                print(f"      収集 {len(hit.timestamps)}回: {' '.join(hit.timestamps[:5])}"
                      f"{' …' if len(hit.timestamps) > 5 else ''}   {hit.site}")

    print(
        f"\n全 {result.total:,} 件中 {len(result.hits)} 件を取得"
        f"{f'（うちデータファイルらしきもの {len(hits)} 件）' if args.geo_only else ''}\n"
        "※ 表示される収集日時は JST。生データURLを自分で組まないこと（fetch が正しく解決する）",
        file=sys.stderr,
    )

    # WARP の全文検索が索引しているのは本文テキスト。zip や shp は中身が
    # テキストでないため、検索には基本的に出てこない。出てくるのは配布ページのほう。
    if args.geo_only and not hits and result.hits:
        print(
            "\nWARP の全文検索が拾うのは本文テキストのあるページで、zip や shp 自体は"
            "まず出てこない。\n見つかった配布ページを起点に discover を回すのが本筋:\n"
            f"    warpgeo discover {result.hits[0].original_url} --depth 1",
            file=sys.stderr,
        )

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8") as fh:
            for hit in hits:
                fh.write(json.dumps(hit.to_dict(), ensure_ascii=False) + "\n")
        print(f"manifest: {args.output}", file=sys.stderr)
    return 0


def cmd_discover(args: argparse.Namespace, client: WarpClient) -> int:
    result = discover(
        client,
        args.url,
        args.at,
        depth=args.depth,
        scope=args.scope,
        max_pages=args.max_pages,
        min_score=args.min_score,
        resolver=CaptureResolver(client),
    )

    for candidate in result.candidates:
        label = candidate.format_key or "?"
        print(f"  [{candidate.score}] {label:<10} {candidate.url}")
        if candidate.link_text:
            print(f"      «{candidate.link_text}»")

    print(
        f"\n巡回 {len(result.pages_visited)} ページ / 失敗 {len(result.pages_failed)} / "
        f"候補 {len(result.candidates)} 件（収集日時 {result.timestamp}）",
        file=sys.stderr,
    )

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8") as fh:
            for candidate in result.candidates:
                fh.write(json.dumps(candidate.to_dict(), ensure_ascii=False) + "\n")
        print(f"manifest: {args.output}", file=sys.stderr)
    return 0


def _urls_from_manifest(path: Path, min_score: int) -> tuple[list[tuple[str, str | None]], int]:
    """manifest を読む。戻り値は (候補, スコアで落とした件数)。"""
    out: list[tuple[str, str | None]] = []
    dropped = 0
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            entry = json.loads(line)
            if entry.get("score", 0) < min_score:
                dropped += 1
                continue
            out.append((entry["url"], entry.get("timestamp")))
    return out, dropped


def _filename_of(url: str) -> str:
    return url.split("?", 1)[0].split("#", 1)[0].rsplit("/", 1)[-1]


def _apply_filters(
    targets: list[tuple[str, str | None]],
    include: list[str] | None,
    exclude: list[str] | None,
) -> tuple[list[tuple[str, str | None]], int]:
    """ファイル名の glob で候補を絞る。戻り値は (残った候補, 除いた件数)。"""
    if not include and not exclude:
        return targets, 0
    kept: list[tuple[str, str | None]] = []
    for url, timestamp in targets:
        name = _filename_of(url)
        if include and not any(fnmatch.fnmatch(name, pat) for pat in include):
            continue
        if exclude and any(fnmatch.fnmatch(name, pat) for pat in exclude):
            continue
        kept.append((url, timestamp))
    return kept, len(targets) - len(kept)


def cmd_fetch(args: argparse.Namespace, client: WarpClient) -> int:
    targets: list[tuple[str, str | None]] = [(u, args.at) for u in args.urls]
    dropped_by_score = 0
    if args.manifest:
        from_manifest, dropped_by_score = _urls_from_manifest(args.manifest, args.min_score)
        # --at は manifest の収集回より優先する。一覧ページを辿った収集回で
        # 実体まで取ってしまう事故が、この道具で一番起きやすい間違いなので。
        if args.at:
            from_manifest = [(url, args.at) for url, _ in from_manifest]
        targets += from_manifest

    targets, dropped_by_filter = _apply_filters(targets, args.include, args.exclude)

    # 落としたものは必ず告げる。黙って減らすと「元々無かった」と読み違える。
    if dropped_by_score:
        print(f"スコア {args.min_score} 未満で除外: {dropped_by_score} 件", file=sys.stderr)
    if dropped_by_filter:
        print(f"--include/--exclude で除外: {dropped_by_filter} 件", file=sys.stderr)

    if not targets:
        if dropped_by_score or dropped_by_filter:
            print("絞り込みの結果、取得するものが残らなかった。"
                  "--min-score や --include/--exclude を見直すこと。", file=sys.stderr)
        else:
            print("取得するURLが無い。URL を指定するか --manifest を渡すこと。", file=sys.stderr)
        return 2

    if args.dry_run:
        for url, timestamp in targets:
            print(f"  {url}  @{timestamp or '最新'}")
        print(f"\n{len(targets)} 件（--dry-run のため取得していない）", file=sys.stderr)
        return 0

    store = RawStore(args.work)
    resolver = CaptureResolver(client)
    ok = failed = cached = 0

    for url, timestamp in targets:
        try:
            result = fetch_raw(
                client, url, timestamp, store=store, resolver=resolver, force=args.force
            )
        except WarpError as exc:
            print(f"  失敗 {url}\n        {exc}", file=sys.stderr)
            failed += 1
            continue

        record = result.record
        mark = "キャッシュ" if result.from_cache else "取得"
        print(f"  {mark} {record.filename}  {record.size:,} bytes  "
              f"[{record.sniffed_format or '不明'}]  @{record.timestamp}")
        ok += 1
        cached += int(result.from_cache)

        if args.output:
            args.output.mkdir(parents=True, exist_ok=True)
            dest = args.output / record.filename
            if dest.exists() and dest.stat().st_size != record.size:
                dest = args.output / f"{record.timestamp}_{record.filename}"
            shutil.copyfile(store.path_for(record), dest)

    print(
        f"\n成功 {ok}（うちキャッシュ {cached}） / 失敗 {failed}\n"
        f"保管先: {store.raw_dir}\n来歴: {store.index_path}\n"
        f"コレクションID解決の節約: {resolver.requests_saved} リクエスト",
        file=sys.stderr,
    )
    return 0 if failed == 0 else 1


MAX_NOTES_SHOWN = 8


def _print_dataset(dataset: Dataset) -> None:
    head = f"  {dataset.name}  [{dataset.label}]"
    if dataset.geometry:
        head += f" {dataset.geometry}"
    if dataset.n_features is not None:
        head += f"  {dataset.n_features:,} 件"
    if dataset.encoding:
        head += f"  {dataset.encoding}"
    print(head)

    if dataset.bbox:
        min_x, min_y, max_x, max_y = dataset.bbox
        print(f"      範囲 {min_x:.5f},{min_y:.5f} - {max_x:.5f},{max_y:.5f}")

    if (crs := dataset.crs) is not None:
        epsg = f"EPSG:{crs.epsg}" if crs.epsg else "EPSG 不明"
        print(f"      測地系 {crs.datum}（{crs.source}）/ {epsg} / 測地系変換 {crs.datum_shift}")
        if crs.warning:
            # ここを読み飛ばすと二重変換が起きる。目立たせる。
            print(f"      ⚠ {crs.warning}")

    if (quality := dataset.quality) is not None:
        print(f"      座標品質 一意 {quality.unique:,} / 同一地点 {quality.site:,} / "
              f"代表点の疑い {quality.fallback:,}（{quality.fallback_ratio:.1%}）"
              f"{'  ※標本' if quality.sampled else ''}")

    # 列の欠陥は数十列に及ぶことがある。画面では要点だけ出し、全部は jsonl に残す。
    for note in dataset.notes[:MAX_NOTES_SHOWN]:
        print(f"      注意 {note.column}: {note.detail}")
    if len(dataset.notes) > MAX_NOTES_SHOWN:
        print(f"      注意 ほか {len(dataset.notes) - MAX_NOTES_SHOWN} 列（全部は --json で）")
    for caveat in dataset.caveats:
        print(f"      註 {caveat}")
    for problem in dataset.problems:
        print(f"      問題 {problem}")


def _print_result(result: IdentifyResult) -> None:
    print(f"{result.source}")
    for dataset in result.datasets:
        _print_dataset(dataset)
    for other in result.others:
        print(f"  （{other.path}  {other.label}  {other.size:,} bytes）")
    for failure in result.failures:
        print(f"  展開できない {failure.path}: {failure.reason}", file=sys.stderr)
    if result.truncated:
        print("  ※ 上限に当たって打ち切った。件数は最小値として読むこと", file=sys.stderr)
    if not result.datasets:
        print("  地理空間データとして読めるものは無かった")


def _data_targets(args: argparse.Namespace) -> list[tuple[bytes, str, dict | None]]:
    """(バイト列, 表示名, 来歴) の一覧を作る。来歴は取得物のときだけ付く。"""
    if args.paths:
        return [(path.read_bytes(), path.name, None) for path in args.paths]

    store = RawStore(args.work)
    targets: list[tuple[bytes, str, dict | None]] = []
    for record in store:
        if not store.exists(record):
            print(f"  実体が無い {record.filename}（{record.sha256[:12]}）", file=sys.stderr)
            continue
        provenance = {
            "original_url": record.original_url,
            "timestamp": record.timestamp,
            "memento_datetime": record.memento_datetime,
            "warp_collection_id": record.warp_collection_id,
            "warp_raw_url": record.warp_raw_url,
            "sha256": record.sha256,
        }
        targets.append((store.read(record), record.filename, provenance))
    return targets


def cmd_identify(args: argparse.Namespace, client: WarpClient | None) -> int:
    targets = _data_targets(args)
    if not targets:
        print("判定するものが無い。ファイルを指定するか、先に fetch すること。", file=sys.stderr)
        return 2

    options = Options(max_rows=args.max_rows)
    payloads: list[dict] = []
    n_datasets = n_failures = 0

    for data, name, provenance in targets:
        result = identify(data, name, options=options)
        n_datasets += len(result.datasets)
        n_failures += len(result.failures)

        payload = result.to_dict()
        # アーカイブ由来のデータは出典が命。判定結果にも来歴をそのまま持たせる。
        if provenance is not None:
            payload["provenance"] = provenance
        payloads.append(payload)

        if not args.json:
            _print_result(result)

    if args.json:
        print(json.dumps(payloads, ensure_ascii=False, indent=2))

    output = args.output
    if output is None and not args.paths and not args.no_save:
        output = args.work / "identify.jsonl"
    if output is not None and not args.no_save:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", encoding="utf-8") as fh:
            for payload in payloads:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
        print(f"判定結果: {output}", file=sys.stderr)

    sys.stdout.flush()
    print(f"\n対象 {len(targets)} / データセット {n_datasets} / 展開できず {n_failures}",
          file=sys.stderr)
    return 0 if n_failures == 0 else 1


def parse_epsg(text: str | None) -> int | None:
    """`EPSG:4326` / `epsg:4326` / `4326` を受ける。"""
    if text is None:
        return None
    cleaned = text.strip().upper().removeprefix("EPSG:").strip()
    if not cleaned.isdigit():
        raise WarpError(f"座標系の指定«{text}»を解釈できない（EPSG:4326 のように書くこと）")
    return int(cleaned)


def cmd_convert(args: argparse.Namespace, client: WarpClient | None) -> int:
    targets = _data_targets(args)
    if not targets:
        print("変換するものが無い。ファイルを指定するか、先に fetch すること。", file=sys.stderr)
        return 2

    options = ConvertOptions(
        target_epsg=parse_epsg(args.crs) or 4326,
        assume_crs=parse_epsg(args.assume_crs),
        numeric=args.numeric,
        include_z=args.include_z,
        position_quality=not args.no_position_quality,
        pretty=args.pretty,
        identify=Options(max_rows=args.max_rows),
    )

    written = refused = 0
    for data, name, provenance in targets:
        try:
            outcome = convert(
                data, name, args.output, to=args.to, options=options, provenance=provenance
            )
        except ConvertError as exc:
            print(f"  失敗 {name}: {exc}", file=sys.stderr)
            refused += 1
            continue

        print(name)
        for result in outcome.results:
            arrow = "→" if result.plan.transform else "→（座標は変換なし）"
            print(f"  {result.path}  {result.n_features:,} 地物  "
                  f"EPSG:{result.plan.source_epsg} {arrow} EPSG:{result.plan.target_epsg}")
            print(f"      根拠 {result.plan.reason}")
            for caveat in result.caveats:
                print(f"      註 {caveat}")
            if result.provenance_path is not None:
                print(f"      来歴 {result.provenance_path}")
            written += 1

        # 断ったものは必ず出す。出力に無いことを「元々無かった」と読ませない。
        for dataset_name, reason in outcome.refused:
            print(f"  断った {dataset_name}: {reason}", file=sys.stderr)
            refused += 1
        for dataset_name, reason in outcome.skipped:
            print(f"  対象外 {dataset_name}: {reason}", file=sys.stderr)

    sys.stdout.flush()
    print(f"\n書き出し {written} / 断った {refused}\n出力先: {args.output}", file=sys.stderr)
    return 0 if refused == 0 else 1


def cmd_formats(args: argparse.Namespace, client: WarpClient) -> int:
    print(f"{'key':<12} {'種別':<10} 拡張子")
    for fmt in FORMATS:
        print(f"{fmt.key:<12} {fmt.kind:<10} {' '.join(fmt.extensions)}")
        if fmt.note:
            print(f"{'':<23} — {fmt.note}")
    return 0


COMMANDS = {
    "timemap": cmd_timemap,
    "search": cmd_search,
    "discover": cmd_discover,
    "fetch": cmd_fetch,
    "identify": cmd_identify,
    "convert": cmd_convert,
    "formats": cmd_formats,
}

# WARP にアクセスしないコマンド。クライアントも案内も要らない。
OFFLINE_COMMANDS = frozenset({"formats", "identify", "convert"})


def build_client(args: argparse.Namespace) -> WarpClient:
    """WARP クライアントを組む。

    ここを関数にしてあるのは、CLI の出力そのものを WARP に繋がずに試せるようにするため。
    テストは記録済み応答を返すクライアントに差し替える。
    """
    return WarpClient(rate=args.rate, user_agent=args.user_agent)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    level = logging.WARNING
    if args.verbose == 1:
        level = logging.INFO
    elif args.verbose >= 2:
        level = logging.DEBUG
    if args.quiet:
        level = logging.ERROR
    logging.basicConfig(level=level, format="%(levelname)s %(message)s")

    if args.command in OFFLINE_COMMANDS:
        try:
            return COMMANDS[args.command](args, None)  # type: ignore[arg-type]
        except WarpError as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 1

    show_notice_once(args.work)
    try:
        with build_client(args) as client:
            return COMMANDS[args.command](args, client)
    except WarpError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n中断した", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
