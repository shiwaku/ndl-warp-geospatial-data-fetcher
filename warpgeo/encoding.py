"""日本語テキストの文字コード判定。

2000年代前半の日本の官公庁が配布したデータは **cp932 が既定**で、たまに euc-jp、
まれに utf-8 が混ざる。宣言はどこにも無いことが多い。dbf の属性も、CSV も、
readme.txt も同じ問題を抱えるので、判定はここに一本化する。

判定を誤ると「文字化けした住所」が静かに下流へ流れる。**必ず理由を添えて返し**、
呼び出し側が「推定にすぎない」と分かるようにする。
"""

from __future__ import annotations

# 試す順。utf-8 は最も厳しく誤検出しにくいので先に置く。
# cp932 と euc-jp は「どちらでも例外なく読めてしまう」ことがあるので、
# 読めた中身の見た目（かな漢字の多さ）で選ぶ。
CANDIDATE_ENCODINGS: tuple[str, ...] = ("utf-8", "cp932", "euc_jp")

_CPG_ALIASES = {
    "utf-8": "utf-8", "utf8": "utf-8", "65001": "utf-8",
    "sjis": "cp932", "shift_jis": "cp932", "shift-jis": "cp932", "shiftjis": "cp932",
    "cp932": "cp932", "932": "cp932", "ms932": "cp932", "windows-31j": "cp932",
    "eucjp": "euc_jp", "euc-jp": "euc_jp", "euc_jp": "euc_jp", "20932": "euc_jp",
    "latin1": "latin-1", "iso-8859-1": "latin-1", "ascii": "ascii",
    "utf-16": "utf-16", "utf16": "utf-16",
}


def codec_from_cpg(text: str) -> str | None:
    """`.cpg` の中身を Python の codec 名に直す。読めなければ None。

    `.cpg` があるならそれが最優先。推定より宣言を信じる。

    >>> codec_from_cpg("SJIS")
    'cp932'
    """
    key = text.strip().lower().replace(" ", "")
    return _CPG_ALIASES.get(key)


def japanese_score(text: str) -> int:
    """それらしい日本語なら高く、化けていれば低くなる素朴な指標。

    cp932 と euc-jp はどちらでも例外なく読めることがあり、
    そのとき差が出るのは「読めた文字がかな漢字か、意味のない記号か」だけ。
    """
    score = 0
    for ch in text:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF or 0x4E00 <= code <= 0x9FFF:   # かな・漢字
            score += 2
        elif 0xFF01 <= code <= 0xFF60:                             # 全角英数記号
            score += 1
        elif ch.isascii():
            score += 0
        else:
            score -= 3                                             # それ以外は化け
    return score


def detect(sample: bytes) -> tuple[str, str]:
    """バイト列の文字コードを推定する。戻り値は (codec, 理由)。

    判定できない場合でも何かは返す（読めないと素性判定が止まる）が、
    **理由を必ず添える**。理由が「推定」なら下流は鵜呑みにしないこと。

    >>> detect("東京都".encode("cp932"))[0]
    'cp932'
    >>> detect(b"tokyo")
    ('ascii', '内容がすべてASCII')
    """
    if not sample:
        return "ascii", "中身が空"
    if sample.isascii():
        return "ascii", "内容がすべてASCII"

    scored: list[tuple[int, int, str]] = []
    for rank, codec in enumerate(CANDIDATE_ENCODINGS):
        try:
            text = sample.decode(codec)
        except (UnicodeDecodeError, LookupError):
            continue
        # 同点なら CANDIDATE_ENCODINGS の順（utf-8 優先）で決める。
        scored.append((japanese_score(text), -rank, codec))

    if not scored:
        return "cp932", "どの候補でも読めない（cp932 として置換読みする）"

    scored.sort(reverse=True)
    best_score, _, best = scored[0]
    if len(scored) == 1:
        return best, f"{best} でのみ読める"
    if best_score <= 0:
        return best, f"どの候補も日本語らしくない（最良は {best}）"
    return best, f"{best} が最も日本語らしい（候補 {len(scored)} 件）"


def decode(data: bytes, encoding: str | None = None) -> tuple[str, str, str]:
    """テキストとして読む。戻り値は (本文, codec, 理由)。"""
    if encoding is None:
        encoding, reason = detect(data[:64 * 1024])
    else:
        reason = "呼び出し側の指定"
    return data.decode(encoding, "replace"), encoding, reason
