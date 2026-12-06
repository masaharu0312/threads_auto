"""翌週分（1日3投稿×7日）の下書きを Claude で作り、画像付きでシートに追加する。

    python src/generate.py                  # 次の月曜から7日分
    python src/generate.py --start 2026-11-02 --days 3
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys

import anthropic

from common import (ROOT, COLUMNS, col_letter, join_replies, format_post_rows, next_post_row, POSTS_SHEET, SLOT_TARGETS, SLOTS, col, ensure_disclosure,
                    now_jst, open_sheet, read_knowledge, read_settings, write_setting)
from images import ensure_image, image_url, push_images
from render import EMOTIONS
from threads import ThreadsError, refresh_token

MODEL = "claude-opus-5-5"
WEEKDAYS = "月火水木金土日"

# 日ごとに回すテーマのヒント（同じ話題が続かないようにする）
THEME_HINTS = {
    "朝": ["未経験から始められる研修", "ディプロマ（認定施術者）", "すり減らない働き方（ALL WOMEN SHINE）",
           "TO WORK IS TO GIVE と仲間", "お客様の「キレイになれた」に立ち会う喜び", "日本語タッチパネルの専用機で安心",
           "ノルマや高額契約の勧誘が生じにくい都度払い", "月2回のオンライン座学で学び続けられる"],
    "昼": ["都度払い・前受金なしの仕組み", "1ベッドから既存店舗に導入", "460万人会員へのアプリ告知",
           "研修は本部が設計・運営", "契約から開業まで45日（目安）", "美容業界未経験でも参入できる",
           "オーナーの声", "よくある質問", "新規事業・第2の収益源として", "個人サロンからのステージアップ"],
    "夜": ["歓喜共感", "ALL WOMEN SHINE", "GIVE → GIVE → GIVE", "ミュゼトラック",
           "SHINE（AI×IDOL）", "24年の歩み", "あなたの街にミュゼを", "脱毛の先にある前向きな変化"],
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
                    "image_kind": {"type": "string", "enum": ["message", "number", "qa", "voice"]},
                    "image_headline": {"type": "string"},
                    "image_body": {"type": "string"},
                    "image_note": {"type": "string"},
                    "mascot_emotion": {"type": "string", "enum": list(EMOTIONS)},
                },
                "required": ["slot", "theme", "text", "replies", "image_kind",
                             "image_headline", "image_body", "image_note", "mascot_emotion"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["posts"],
    "additionalProperties": False,
}

FORMAT_RULES = """\
# 出力ルール
- 1日3投稿。slot は「朝」「昼」「夜」を1つずつ。
  - 朝：ミュゼで働きたい人（未経験者・美容職からの転職者）向け。加盟店オーナー・ミュゼのファンとして「一緒に働く仲間」に語りかける。最後のコメントで設定の「求人の誘導先」へ自然に誘導する。
  - 昼：どこでもMUSEEのオーナーになりたい人（サロン経営者・新規事業を考える法人・独立希望者）向け。先に加盟した一人として、良い点と注意点を客観的に伝える。最後のコメントで設定の「オーナー向け誘導先」へ誘導する。
  - 夜：ミュゼのファンでもある加盟店オーナーの本音・ひとりごと。ミュゼの考え方や話題への個人的な所感で共感を集める。売り込みはしない。
- 1投稿は「本文（つかみ）＋自分のコメント3つ」を1本のスレッドにつなげる形にする。メインの中身はコメントに書く。
- text：本文（つかみ）。130字以内。答えや結論は書かず「続きが気になる」ところで止める（「加盟して分かった〇〇が3つあります」「正直に言うと…」など）。
  1行目で手を止めさせ、最後の行は「続きはコメント欄に⤵」のようにコメントへ誘導する。
- replies：本文の続きになる自分のコメントを3つ（多くても4つ）。それぞれ200字以内。
  1つ目で本文の答えをはっきり出し、2つ目で理由や具体的な所感、3つ目で注意点や締めの一言と誘導（朝・昼のみ）。
  最後以外のコメントは末尾に「⤵」を付けて続きへつなぐ。①②の箇条書きや短い段落で読みやすく。
- 本文・コメントとも、短い段落と改行で読みやすく。絵文字は⤵以外0〜2個。ハッシュタグは書かない（Threadsは1投稿1つまでで、必須表記の #PR などに使うため）。必須表記はプログラムが本文の末尾に付けるので書かない。
- image_kind：message（見出し＋説明）／number（大きな数字＋説明）／qa（質問と答え）／voice（オーナーの声の引用）から内容に合うものを選ぶ。3投稿で同じ種類が続きすぎないようにする。
- image_headline：画像の見出し。message は2行まで・1行9字以内で、行の区切りに必ず \\n を入れる（例：「キレイ」を\\n一緒に喜ぶ仕事。）。助詞だけが次の行に残る区切り方はしない。number は数字と単位だけ（例：460万人）、qa は30字以内の質問文、voice は50字以内の引用文。
- image_body：画像の説明文。message・qa は60字以内、number は30字以内。voice の場合は「〇〇店オーナー」。
- image_note：画像下部の注記（No.1表記の出典、「個人の事例です」など）。不要なら空文字。
- mascot_emotion：画像の右下に出るマスコット「とあるん」（オーナーの分身）の表情。投稿を読んだときのオーナーの気持ちに合うものを選ぶ。
  にっこり（うれしい・好き）／ワクワク（期待・誘い）／びっくり（驚き・意外な事実）／うるうる（感動・共感）／まじめ（本音・注意点）／考え中（問いかけ・Q&A）。3投稿で同じ表情が続かないようにする。
"""


def build_system(settings: dict[str, str]) -> str:
    profile = "\n".join(f"- {k}：{settings.get(k) or '（未設定）'}" for k in
                        ["立場", "表示名", "オーナー向け誘導先", "求人の誘導先", "求人条件", "追加の指示"])
    return (
        "あなたは、どこでもMUSEEに加盟した店舗オーナーであり、ミュゼのファンでもある本人として、Threadsに投稿を書きます。"
        "加盟した一人の客観的な視点と個人的な所感で、ミュゼで働く仲間と、一緒にやるオーナー仲間を増やすことが目的です。\n"
        "以下のナレッジに書かれた事実と投稿ルールだけを使ってください。\n\n"
        f"{read_knowledge()}\n\n"
        f"# アカウント設定\n{profile}\n\n{FORMAT_RULES}\n{read_voice_examples()}"
    )


def read_voice_examples() -> str:
    """オーナー本人が確認した過去の投稿を、語り口の見本として渡す。"""
    path = ROOT / "voice_examples.json"
    if not path.exists():
        return ""
    examples = "\n\n".join(f"【{p['slot']}】\n{p['text']}" for p in json.loads(path.read_text(encoding="utf-8")))
    return ("\n# 語り口の見本（オーナー本人が「自分の実感と合っている」と確認した投稿）\n"
            "語り口・所感の入れ方・温度感はこの見本に合わせる。ただし同じ文章やテーマの焼き直しはしない。\n"
            "（見本は1本の長文だが、出力は出力ルールのとおり「本文（つかみ）＋コメント」に分ける）\n\n"
            f"{examples}\n")


def generate_day(client: anthropic.Anthropic, system: str, day: dt.date, recent: list[str]) -> list[dict]:
    hints = "\n".join(
        f"- {slot}（{SLOT_TARGETS[slot]}）：テーマのヒント「{THEME_HINTS[slot][day.toordinal() % len(THEME_HINTS[slot])]}」"
        for slot in SLOTS
    )
    recent_text = "\n".join(f"- {r}" for r in recent[-30:]) or "（なし）"
    prompt = (
        f"{day.isoformat()}（{WEEKDAYS[day.weekday()]}）の3投稿を作ってください。\n"
        f"{hints}\n\n最近の投稿（テーマや書き出しが重ならないようにする）：\n{recent_text}"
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
        if sorted(p["slot"] for p in posts) == sorted(SLOTS) and all(p.get("replies") for p in posts):
            return sorted(posts, key=lambda p: list(SLOTS).index(p["slot"]))
    raise RuntimeError(f"{day}: 3枠そろった投稿を生成できませんでした")


def next_monday(today: dt.date) -> dt.date:
    return today + dt.timedelta(days=(7 - today.weekday()) % 7 or 7)


SPLIT_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}, "replies": {"type": "array", "items": {"type": "string"}}},
    "required": ["text", "replies"],
    "additionalProperties": False,
}


def split_existing(client: anthropic.Anthropic, system: str, slot: str, theme: str, body: str) -> dict:
    """承認済みの長文の下書きを、内容を変えずに「本文（つかみ）＋コメント」に分け直す。"""
    prompt = (
        f"次の{slot}の投稿（テーマ：{theme}）は、オーナー本人が内容を確認済みの1本の長文です。\n"
        "出力ルールの「本文（つかみ）＋コメント3つ」の形に分け直してください。\n"
        "言っている内容・事実・所感・誘導先は変えず、新しい事実や数字を足さないこと。語り口もそのまま保つこと。\n"
        "必須表記（#PR など）は書かないこと。\n\n"
        f"{body}"
    )
    for _ in range(2):
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=8000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            output_config={"format": {"type": "json_schema", "schema": SPLIT_SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason == "refusal":
            raise RuntimeError(f"{theme}: 分け直しが拒否されました")
        out = json.loads("".join(b.text for b in response.content if b.type == "text"))
        if out["text"].strip() and out["replies"]:
            return out
    raise RuntimeError(f"{theme}: 分け直しに失敗しました")


def convert_existing(sh, ws, settings: dict[str, str], skip_hours: float) -> None:
    """まだ投稿していない・コメントが空の下書きを、新しい形（つかみ＋コメント）に入れ替える。承認はそのまま残す。"""
    client = anthropic.Anthropic()
    system = build_system(settings)
    disclosure = settings.get("必須表記", "")
    values = ws.get_all_values()
    width = max(len(values[0]), len(COLUMNS))
    limit = now_jst() + dt.timedelta(hours=skip_hours)
    done = 0
    for i, r in enumerate(values[1:], 2):
        r = r + [""] * (width - len(r))
        if not r[0] or r[col("状態")] == "投稿済み" or r[col("投稿ID")] or r[col("コメント")].strip():
            continue
        try:
            day = dt.date.fromisoformat(r[col("日付")])
            hh, mm = map(int, SLOTS[r[col("枠")]].split(":"))
        except (ValueError, KeyError):
            continue
        if dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=limit.tzinfo) <= limit:
            print(f"{r[0]}: 予定が近いので今回は分け直さない")
            continue
        body = r[col("本文")].replace(disclosure, "").strip() if disclosure else r[col("本文")]
        out = split_existing(client, system, r[col("枠")], r[col("テーマ")], body)
        ws.batch_update([
            {"range": f"{col_letter('本文')}{i}", "values": [[ensure_disclosure(out["text"], disclosure)]]},
            {"range": f"{col_letter('コメント')}{i}", "values": [[join_replies(out["replies"])]]},
        ], value_input_option="RAW")
        format_post_rows(sh, ws, i, i)
        done += 1
        print(f"{r[0]}: つかみ＋コメント{len(out['replies'])}つに分け直しました")
    print(f"{done}件を分け直しました")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", help="開始日 YYYY-MM-DD（省略時は次の月曜）")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--from-json", help="Claude を呼ばず、このJSONの投稿をそのままシートに入れる")
    parser.add_argument("--convert-existing", action="store_true",
                        help="まだ投稿していない長文の下書きを、つかみ＋コメントの形に分け直す（新しい下書きは作らない）")
    parser.add_argument("--skip-hours", type=float, default=3,
                        help="--convert-existing で、この時間以内に投稿予定の行は分け直さない")
    args = parser.parse_args()

    start = dt.date.fromisoformat(args.start) if args.start else next_monday(now_jst().date())
    sh = open_sheet()
    settings = read_settings(sh)
    ws = sh.worksheet(POSTS_SHEET)
    if args.convert_existing:
        convert_existing(sh, ws, settings, args.skip_hours)
        return
    values = ws.get_all_values()[1:]
    existing = {r[col("ID")] for r in values if r}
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
    display_name = settings.get("表示名", "")
    disclosure = settings.get("必須表記", "")

    rows, paths = [], []
    for i in range(args.days):
        day = start + dt.timedelta(days=i)
        if all(f"{day.isoformat()}-{s}" in existing for s in SLOTS):
            print(f"{day}: 作成済みのためスキップ")
            continue
        if args.from_json:
            day_posts = prepared.get(day.isoformat(), [])
        else:
            day_posts = generate_day(client, system, day, recent)
        for p in day_posts:
            post_id = f"{day.isoformat()}-{p['slot']}"
            if post_id in existing:
                continue
            path = ensure_image(p["slot"], p["image_kind"], p["image_headline"],
                                p["image_body"], p["image_note"], "", display_name, p.get("mascot_emotion", ""))
            paths.append(path)
            url = image_url(path)
            row = [""] * len(COLUMNS)
            row[col("ID")] = post_id
            row[col("日付")] = day.isoformat()
            row[col("枠")] = p["slot"]
            row[col("ターゲット")] = SLOT_TARGETS[p["slot"]]
            row[col("テーマ")] = p["theme"]
            row[col("本文")] = ensure_disclosure(p["text"], disclosure)
            row[col("コメント")] = join_replies(p.get("replies", []))
            row[col("画像タイプ")] = p["image_kind"]
            row[col("画像見出し")] = p["image_headline"]
            row[col("画像本文")] = p["image_body"]
            row[col("画像注記")] = p["image_note"]
            row[col("表情")] = p.get("mascot_emotion", "")
            row[col("画像URL")] = url
            row[col("プレビュー")] = f'=IMAGE("{url}")'
            # 新規下書きは承認済み。既存行は上書きせず、手動で外したチェックを維持する。
            row[col("承認")] = "TRUE"
            row[col("状態")] = "下書き"
            rows.append(row)
            recent.append(f"{p['theme']}：{p['text'][:40]}")
        print(f"{day}: {len(day_posts)}投稿を追加")

    if rows:
        push_images(paths, f"下書き画像を追加（{start.isoformat()}〜）")
        # append_rows はチェックボックスだけの空行も「使用中」とみなして追記位置がずれるので、
        # ID列の最後のデータの次に明示的に書き込む
        start_row = next_post_row(ws)
        end_row = start_row + len(rows) - 1
        if end_row > ws.row_count:
            ws.add_rows(end_row - ws.row_count)
        ws.update(values=rows, range_name=f"A{start_row}", value_input_option="USER_ENTERED")
        format_post_rows(sh, ws, start_row, end_row)
    print(f"{len(rows)}件をシートに追加しました")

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
