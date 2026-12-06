"""スプレッドシート・設定・日時まわりの共通処理。"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

import gspread

ROOT = Path(__file__).resolve().parent.parent
JST = dt.timezone(dt.timedelta(hours=9))

POSTS_SHEET = "投稿"
SETTINGS_SHEET = "設定"

# 枠 → 投稿時刻（GitHub Actions の cron と合わせる）
SLOTS = {"朝": "08:00", "昼": "12:30", "夜": "20:30"}
EXTRA_SLOTS = {"追加午前": "10:00", "追加夕方": "17:00"}
POST_SLOTS = {**SLOTS, **EXTRA_SLOTS}  # 自動生成は通常の3枠のまま
SLOT_TARGETS = {"朝": "働きたい人", "昼": "オーナー候補", "夜": "本音・共感"}

# シートの列の並び（プログラムはこの順番で読み書きする。シートで列を動かしたらここも合わせる）
COLUMNS = [
    "ID", "日付", "枠", "ターゲット", "テーマ", "本文", "コメント",
    "画像タイプ", "画像見出し", "画像本文", "画像注記", "写真ファイル",
    "画像URL", "プレビュー", "承認", "状態", "投稿日時", "投稿URL", "エラー", "表情",
    "コメントURL", "投稿ID", "コメントID",
]
# 本文（つかみ）のあとに付ける自分のコメント（メインの中身）は、「コメント」列にこの行で区切って書く
REPLY_SEP = "---"

# 設定シートの初期値（キー, 値, 説明）
SETTINGS_DEFAULTS = [
    ("立場", "どこでもMUSEEに加盟した店舗オーナーで、ミュゼのファン（個人の視点で発信）", "AIに伝えるアカウントの立場。本部公式と誤解されない書き方にする"),
    ("表示名", "", "画像の下に入れる名前（例：どこでもミュゼ〇〇店）"),
    ("必須表記", "#PR", "毎回の本文末尾に自動で付ける表記。紹介報酬を受ける場合は広告であることの明示が必要"),
    ("オーナー向け誘導先", "LINE公式アカウント（プロフィールのリンクから友だち追加）", "FC説明会・資料請求のURL、または「プロフィールのリンクから」など"),
    ("求人の誘導先", "LINE公式アカウント（プロフィールのリンクから友だち追加）", "求人ページのURL、またはLINE公式アカウントなど"),
    ("求人条件", "", "勤務地・雇用形態・給与など。空欄ならAIは条件を書かない"),
    ("追加の指示", "", "口調や避けたい話題など、AIへの追加指示"),
    ("access_token", "", "Threadsの長期アクセストークン（setup_token.py が書き込む）"),
    ("user_id", "", "ThreadsのユーザーID（setup_token.py が書き込む）"),
    ("username", "", "Threadsのユーザー名（setup_token.py が書き込む）"),
    ("token_updated", "", "トークンを最後に更新した日時"),
]


def col(name: str) -> int:
    """列名 → 0始まりの列番号。"""
    return COLUMNS.index(name)


def col_letter(name: str) -> str:
    return chr(ord("A") + col(name))


def now_jst() -> dt.datetime:
    return dt.datetime.now(JST)


def open_sheet() -> gspread.Spreadsheet:
    info = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
    if info:
        gc = gspread.service_account_from_dict(json.loads(info))
    else:
        path = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", str(ROOT / "service_account.json"))
        gc = gspread.service_account(filename=path)
    return gc.open_by_key(os.environ["SHEET_ID"])


def read_settings(sh: gspread.Spreadsheet) -> dict[str, str]:
    rows = sh.worksheet(SETTINGS_SHEET).get_all_values()
    return {r[0].strip(): (r[1].strip() if len(r) > 1 else "") for r in rows[1:] if r and r[0].strip()}


def write_setting(sh: gspread.Spreadsheet, key: str, value: str) -> None:
    ws = sh.worksheet(SETTINGS_SHEET)
    keys = ws.col_values(1)
    if key in keys:
        ws.update_cell(keys.index(key) + 1, 2, value)
    else:
        ws.append_row([key, value, ""], value_input_option="RAW")


def next_post_row(ws: gspread.Worksheet) -> int:
    """ID列（A列）の最後のデータの次の行番号。チェックボックスだけの行は数えない。"""
    return len(ws.col_values(1)) + 1


def format_post_rows(sh: gspread.Spreadsheet, ws: gspread.Worksheet, first: int, last: int) -> None:
    """投稿行（first〜last 行目）に、承認チェックボックス・行の高さ・本文の折り返しを付ける。

    チェックボックスを空行にまで付けると、その行が「使用中」とみなされて
    追記位置がずれるので、データのある行にだけ付ける。
    """
    if last < first:
        return
    rows = {"sheetId": ws.id, "startRowIndex": first - 1, "endRowIndex": last}
    sh.batch_update({"requests": [
        {"setDataValidation": {
            "range": {**rows, "startColumnIndex": col("承認"), "endColumnIndex": col("承認") + 1},
            "rule": {"condition": {"type": "BOOLEAN"}, "showCustomUi": True}}},
        {"updateDimensionProperties": {
            "range": {"sheetId": ws.id, "dimension": "ROWS", "startIndex": first - 1, "endIndex": last},
            "properties": {"pixelSize": 200}, "fields": "pixelSize"}},
        {"repeatCell": {
            "range": {**rows, "startColumnIndex": col("本文"), "endColumnIndex": col("本文") + 1},
            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
            "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}},
        {"repeatCell": {
            "range": {**rows, "startColumnIndex": col("コメント"), "endColumnIndex": col("コメント") + 1},
            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
            "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}},
    ]})


def split_replies(text: str) -> list[str]:
    """「コメント」列を、--- の行で区切ったコメントのリストにする。"""
    parts, cur = [], []
    for line in text.splitlines():
        if line.strip() == REPLY_SEP:
            parts.append("\n".join(cur))
            cur = []
        else:
            cur.append(line)
    parts.append("\n".join(cur))
    return [p.strip() for p in parts if p.strip()]


def join_replies(replies: list[str]) -> str:
    return f"\n{REPLY_SEP}\n".join(r.strip() for r in replies)


def read_knowledge() -> str:
    return (ROOT / "knowledge.md").read_text(encoding="utf-8")


def ensure_disclosure(text: str, disclosure: str) -> str:
    """必須表記が本文に無ければ末尾に付ける。"""
    text = text.rstrip()
    if disclosure and disclosure not in text:
        text = f"{text}\n\n{disclosure}"
    return text
