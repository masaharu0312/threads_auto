"""翌週分（1日3投稿×7日）の下書きを Claude で作り、シートに追加する（文章のみ）。

    python event/src/generate.py                  # 次の月曜から7日分
    python event/src/generate.py --start 2026-11-02 --days 3
    python event/src/generate.py --from-json event/drafts/2026-12-14_week.json
    python event/src/generate.py --from-json event/drafts/2026-12-14_week.json --replace  # まだ出していない行を入れ直す
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys

import anthropic

from common import (COLUMNS, KINDS, LINK_KINDS, OFFERS, POSTS_SHEET, ROOT, SLOTS, col, format_post_rows,
                    join_replies, next_post_row, now_jst, open_sheet, read_knowledge, read_settings,
                    slot_kind, with_disclosure, write_setting)
from threads import ThreadsError, refresh_token

MODEL = "claude-opus-5-5"
WEEKDAYS = "月火水木金土日"

# 種類ごとに回すテーマのヒント（同じ話題が続かないようにする）
THEME_HINTS = {
    "認知": ["営業がつらい・断られるのがしんどい", "ビジネスの9割は集客で止まる", "良い商品なのに売れない理由",
             "SNSの発信疲れ", "交流会に参加しても仕事につながらない人の共通点", "お願いする営業と相談される立場の違い",
             "AI時代に残る仕事は場を作る人", "1対1の営業の限界", "無難な人は記憶に残らない",
             "話しすぎる営業が失敗する理由", "安売りの交流会が崩れる理由", "一人で仕事をする孤独"],
    "興味関心": ["商品より先に人を集める逆転の発想", "主催者というポジションの強さ", "最初は10〜20人でいい",
               "誰のための会かを一言で言う", "価格はフィルター", "当日の進行は4段階",
               "主催者の仕事の8割は心地よさづくり", "孤立している人を最優先でつなぐ", "5Mフレーム",
               "5分トークの型", "48時間以内のフォロー", "期限つきの二択で誘う", "商品ではなく未来を語る",
               "参加者がファンになり紹介者になる", "月1回では忘れられる（接触頻度）", "タイトルは対象＋ベネフィット",
               "まず既存の交流会に参加しまくる", "数字で振り返る（接触・LINE登録・相談・成約）", "楽しいから続く"],
    "検索": ["イベントフロント営業とは何か", "交流会を入口にした全体の流れ", "プラットフォームに頼らず自分のLINEに集める理由",
             "90日で形にする進め方", "交流会を主催すると営業の原則がほぼ全部入る"],
    "行動": ["最初の一歩は日時を決めて3人に声をかける", "1ヶ月以内に1回開く", "人が集まるか不安な人へ",
             "話すのが苦手でも主催はできる", "開催前に確認するチェック項目"],
}

POST_SCHEMA = {
    "type": "object",
    "properties": {
        "posts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "slot": {"type": "string", "enum": list(SLOTS)},
                    "theme": {"type": "string"},
                    "text": {"type": "string"},
                    "replies": {"type": "array", "items": {"type": "string"}},
                    "offer": {"type": "string", "enum": [*OFFERS, "なし"]},
                    "comment": {"type": "string"},
                },
                "required": ["slot", "theme", "text", "replies", "offer", "comment"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["posts"],
    "additionalProperties": False,
}

FORMAT_RULES = f"""\
# 出力ルール
- 1日3投稿。slot は「朝」「昼」「夜」を1つずつ。種類はプロンプトで枠ごとに指定する。
- 1投稿は「本文（つかみ）＋自分のコメント3つ」のスレッドにする。メインの中身はコメントに書く。
- text：本文。130字以内。答えは書かずに「続きが気になる」で止める（「〜が3つあります」「理由をコメント欄に」など）。
  最後の行は「コメント欄に⤵」のようにコメントへ誘導する。1行目で手を止めさせる（「交流会を1,000本主催して分かったこと」「営業がしんどい人へ」など）。
- replies：コメントを3つ（多くても4つ）。それぞれ200字以内。
  1つ目で本文の答えをはっきり出し、2つ目で理由や具体例、3つ目でやり方・締めの一言。
  最後以外のコメントは末尾に「⤵」を付けて続きへつなぐ。①②の箇条書きや短い段落で読みやすく。
- 本文・コメントとも絵文字は⤵以外0〜1個。ハッシュタグ・URLは書かない。広告表記はプログラムが付けるので書かない。
- 種類ごとの書き方
  - 認知：営業や集客で消耗している人が「あるある」と手を止める話。リンクも紹介もしない。offer は「なし」、comment は空文字。
  - 興味関心：「自分で場を作ればいいのか」と思わせる具体的なコツ（設計・当日の動き・フォロー）。リンクも紹介もしない。offer は「なし」、comment は空文字。
  - 検索：「イベントフロント営業」というやり方の全体像を知りたくさせる。最後のコメントの末尾を「続きは次のコメントに⤵」のように締める。offer は「LINE」。
  - 行動：最初の1回を開く前の「不安」「面倒」を先回りして消す。最後のコメントの末尾は検索と同じく次のコメントへ誘導する。offer は「LINE」。
- comment（検索・行動のみ）：repliesの後に付ける案内文。悩み→共感→解決の方向→LINEの案内→後押し、で3〜5文、200字以内。
  誘導先の名前は必ず「○○」と書く（プログラムが置き換える。例「○○で配っています」）。URLは書かない（プログラムが付ける）。
  アカウント設定の「特典」が未設定なら、特典・プレゼントには触れず「交流会の作り方をもう少し詳しく発信しています」程度にとどめる。
"""


def build_system(settings: dict[str, str]) -> str:
    profile = "\n".join(f"- {k}：{settings.get(k) or '（未設定）'}" for k in ["立場", "特典", "禁止表現", "追加の指示"])
    return (
        "あなたは、交流会・イベントを10年で1,000本以上主催してきた本人として、Threadsの「イベント営業」アカウントに投稿を書きます。"
        "営業や集客で消耗している個人事業主・営業職に、売り込まずに自分の「場」を作って選ばれるやり方を勧めることが目的です。\n"
        "以下のナレッジの投稿ルールを必ず守ってください。\n\n"
        f"{read_knowledge()}\n\n# アカウント設定\n{profile}\n\n{FORMAT_RULES}\n{read_voice_examples()}"
    )


def read_voice_examples() -> str:
    path = ROOT / "voice_examples.json"
    if not path.exists():
        return ""
    examples = "\n\n".join(
        f"【{p['kind']}】\n本文：{p['text']}\n" + "\n".join(f"コメント{i}：{c}" for i, c in enumerate(p.get("replies", []), 1))
        for p in json.loads(path.read_text(encoding="utf-8")))
    return ("\n# 語り口の見本\n語り口・温度感はこの見本に合わせる。ただし同じ文章やテーマの焼き直しはしない。\n\n"
            f"{examples}\n")


def day_kind(day: dt.date, slot: str, linkable: bool) -> str:
    """誘導先のリンクが未設定のあいだは、リンク付きの種類（検索・行動）を興味関心に置き換える。"""
    kind = slot_kind(day, slot)
    return kind if linkable or kind not in LINK_KINDS else "興味関心"


def generate_day(client: anthropic.Anthropic, system: str, day: dt.date, recent: list[str],
                 linkable: bool) -> list[dict]:
    lines = []
    for slot in SLOTS:
        kind = day_kind(day, slot, linkable)
        hints = THEME_HINTS[kind]
        # 昼と夜が同じ種類になっても、同じヒントにならないよう枠ごとにずらす
        n = day.toordinal() * len(SLOTS) + list(SLOTS).index(slot)
        lines.append(f"- {slot}：種類「{kind}」、テーマのヒント「{hints[n % len(hints)]}」")
    recent_text = "\n".join(f"- {r}" for r in recent[-30:]) or "（なし）"
    prompt = (
        f"{day.isoformat()}（{WEEKDAYS[day.weekday()]}）の3投稿を作ってください。\n"
        + "\n".join(lines)
        + f"\n\n最近の投稿（テーマや書き出しが重ならないようにする）：\n{recent_text}"
    )
    for _ in range(2):
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            output_config={"format": {"type": "json_schema", "schema": POST_SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason == "refusal":
            raise RuntimeError(f"{day}: 生成が拒否されました")
        text = "".join(b.text for b in response.content if b.type == "text")
        posts = json.loads(text)["posts"]
        if sorted(p["slot"] for p in posts) == sorted(SLOTS) and all(p["replies"] for p in posts):
            for p in posts:
                p["kind"] = day_kind(day, p["slot"], linkable)
            return sorted(posts, key=lambda p: list(SLOTS).index(p["slot"]))
    raise RuntimeError(f"{day}: 3枠そろった投稿を生成できませんでした")


def next_monday(today: dt.date) -> dt.date:
    return today + dt.timedelta(days=(7 - today.weekday()) % 7 or 7)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", help="開始日 YYYY-MM-DD（省略時は次の月曜）")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--from-json", help="Claude を呼ばず、このJSONの投稿をそのままシートに入れる")
    parser.add_argument("--replace", action="store_true",
                        help="同じIDの行があっても、まだ投稿していなければ上書きする（承認のチェックはそのまま）")
    args = parser.parse_args()

    start = dt.date.fromisoformat(args.start) if args.start else next_monday(now_jst().date())
    sh = open_sheet()
    settings = read_settings(sh)
    ws = sh.worksheet(POSTS_SHEET)
    values = ws.get_all_values()[1:]
    row_of = {r[0]: i + 2 for i, r in enumerate(values) if r and r[0]}
    # 上書きしてよい行（まだ本文を出していない行）。投稿ID列が無い古い見出しの行も、本文が出ていなければ対象
    replaceable = {r[0] for r in values if r and r[0] and not any(x.startswith("投稿済み") for x in r)
                   and not any(x.startswith("https://") for x in r)} if args.replace else set()
    existing = set(row_of) - replaceable
    recent = [f"{r[col('テーマ')]}：{r[col('本文')][:40]}" for r in values if len(r) > col("本文")]

    prepared: dict[str, list[dict]] = {}
    if args.from_json:
        for p in json.loads(open(args.from_json, encoding="utf-8").read()):
            prepared.setdefault(p["date"], []).append(p)
        start = min(dt.date.fromisoformat(d) for d in prepared)
        args.days = (max(dt.date.fromisoformat(d) for d in prepared) - start).days + 1
    else:
        client = anthropic.Anthropic()
        system = build_system(settings)
    disclosure = settings.get("必須表記", "")
    linkable = all(settings.get(k) for k in OFFERS["LINE"])

    rows, updates = [], []
    for i in range(args.days):
        day = start + dt.timedelta(days=i)
        if all(f"{day.isoformat()}-{s}" in existing for s in SLOTS):
            print(f"{day}: 作成済みのためスキップ")
            continue
        day_posts = prepared.get(day.isoformat(), []) if args.from_json else generate_day(client, system, day, recent, linkable)
        for p in day_posts:
            post_id = f"{day.isoformat()}-{p['slot']}"
            if post_id in existing:
                continue
            kind = p.get("kind") or slot_kind(day, p["slot"])
            assert kind in KINDS, f"{post_id}: 種類「{kind}」が不明です"
            offer = p.get("offer", "なし")
            linked = kind in LINK_KINDS and offer in OFFERS
            row = [""] * len(COLUMNS)
            row[col("ID")] = post_id
            row[col("日付")] = day.isoformat()
            row[col("枠")] = p["slot"]
            row[col("種類")] = kind
            row[col("テーマ")] = p["theme"]
            row[col("本文")] = with_disclosure(p["text"], kind, disclosure)
            row[col("コメント")] = join_replies(p.get("replies", []))
            row[col("紹介先")] = offer if linked else ""
            row[col("紹介文")] = p.get("comment", "") if linked else ""
            # 新しい下書きは承認済みで追加する（出したくないものだけ手動でチェックを外す）。
            # 上書きするときは、今の承認（手動で外したチェック）をそのまま残す。
            if post_id in row_of:
                prev = values[row_of[post_id] - 2]
                row[col("承認")] = prev[col("承認")] if len(prev) > col("承認") else "TRUE"
            else:
                row[col("承認")] = "TRUE"
            row[col("状態")] = "下書き"
            if post_id in row_of:
                updates.append((row_of[post_id], row))
            else:
                rows.append(row)
            recent.append(f"{p['theme']}：{p['text'][:40]}")
        print(f"{day}: {len(day_posts)}投稿を追加")

    if rows:
        start_row = next_post_row(ws)
        end_row = start_row + len(rows) - 1
        if end_row > ws.row_count:
            ws.add_rows(end_row - ws.row_count)
        ws.update(values=rows, range_name=f"A{start_row}", value_input_option="USER_ENTERED")
        format_post_rows(sh, ws, start_row, end_row)
    for row_no, row in updates:
        ws.update(values=[row], range_name=f"A{row_no}", value_input_option="USER_ENTERED")
    if updates:
        format_post_rows(sh, ws, min(n for n, _ in updates), max(n for n, _ in updates))
    print(f"{len(rows)}件をシートに追加、{len(updates)}件を上書きしました")

    # 長期トークンは60日で切れるので、毎週更新しておく
    token = settings.get("access_token")
    if token:
        try:
            new_token = refresh_token(token)
            write_setting(sh, "access_token", new_token)
            write_setting(sh, "token_updated", now_jst().strftime("%Y-%m-%d %H:%M"))
            print("Threadsトークンを更新しました")
        except ThreadsError as e:
            print(f"トークン更新に失敗: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
