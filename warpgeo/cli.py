"""warpgeo のコマンドライン。

段階実行を既定にしている。`discover` は候補を出すだけで取得はしない。
アーカイブ相手の作業は「候補を人が見て絞る」工程が必ず入るため、
一括実行を主にすると使えない道具になる。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path

from .client import DEFAULT_RATE, WarpClient, default_user_agent
from .discover import discover
from .errors import WarpError
from .fetch import fetch_raw
from .formats import FORMATS
from .meta import PROJECT_URL, __version__
from .resolve import CaptureResolver
from .search import DEFAULT_TARGETS, search_iter
from .store import RawStore
from .timemap import get_timemap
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
    p_fe.add_argument("--at", metavar="TS", help="収集日時（14桁。省略時は最新）")
    # discover が出した候補はそのまま全部取るのが既定。実データでは
    # リンクテキストが «関東» のような地名だけでスコア1に留まることが普通にあり、
    # ここを2にすると manifest がまるごと空振りする。
    p_fe.add_argument("--min-score", type=int, default=1,
                      help="manifest 使用時のスコア下限（既定: 1）")
    p_fe.add_argument("-o", "--output", type=Path, help="元のファイル名でコピーする先")
    p_fe.add_argument("--force", action="store_true", help="キャッシュを無視して取り直す")
    p_fe.add_argument("--dry-run", action="store_true", help="何を取りに行くか出すだけ")

    sub.add_parser("formats", help="対応形式の一覧を表示する")
    return parser


# -- 各コマンド ----------------------------------------------------------------


def cmd_timemap(args: argparse.Namespace, client: WarpClient) -> int:
    target = parse_target(args.url)
    timemap = get_timemap(client, target.original_url)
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


def _urls_from_manifest(path: Path, min_score: int) -> list[tuple[str, str | None]]:
    out: list[tuple[str, str | None]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            entry = json.loads(line)
            if entry.get("score", 0) < min_score:
                continue
            out.append((entry["url"], entry.get("timestamp")))
    return out


def cmd_fetch(args: argparse.Namespace, client: WarpClient) -> int:
    targets: list[tuple[str, str | None]] = [(u, args.at) for u in args.urls]
    if args.manifest:
        targets += _urls_from_manifest(args.manifest, args.min_score)
    if not targets:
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
    "formats": cmd_formats,
}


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

    if args.command == "formats":
        return cmd_formats(args, None)  # type: ignore[arg-type]

    show_notice_once(args.work)
    try:
        with WarpClient(rate=args.rate, user_agent=args.user_agent) as client:
            return COMMANDS[args.command](args, client)
    except WarpError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n中断した", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
