"""Synthetic Japanese business memos with questions whose answers are known.

"dev" was used while tuning the first version and "test" was run once with it.
Each has one wording per kind of question, so a kind is right or wrong as a whole.
"dev2" and "test2" vary the wording within each kind. "dev2" mixes the wording of
the first two with more, for tuning the second version. "test2" shares no names,
memo wording or question wording with the others and is meant to be run once.
"""
from __future__ import annotations

import random
from datetime import date, timedelta

NAMES = {
    "dev": {
        "projects": ["在庫管理刷新", "受発注ポータル", "給与システム移行", "店舗アプリ改修", "倉庫自動化",
                     "顧客カルテ統合", "電子契約導入", "コールセンター更改"],
        "clients": ["青葉商事", "北斗物流", "みどり食品", "東雲電機", "白川製薬", "若松百貨店", "港南銀行", "日の出建設"],
        "people": ["佐藤", "鈴木", "高橋", "田中", "伊藤", "渡辺", "山本", "中村", "小林", "加藤", "吉田", "山田"],
        "cities": ["大阪", "名古屋", "福岡", "仙台", "札幌", "広島"]},
    "test": {
        "projects": ["配送ルート最適化", "会員基盤再構築", "図面検索サービス", "経費精算クラウド化", "予約サイト統合",
                     "検査工程デジタル化", "社内ヘルプデスク刷新", "売場分析ダッシュボード"],
        "clients": ["桜木運輸", "立花ホテル", "三崎工業", "富岳保険", "若葉学園", "常盤精機", "潮見水産", "朝霧書店"],
        "people": ["松本", "井上", "木村", "清水", "斎藤", "橋本", "森田", "石川", "前田", "藤井", "岡本", "長谷川"],
        "cities": ["京都", "神戸", "金沢", "新潟", "静岡", "熊本"]},
}

# {p} project, {c} client, {n} person, {v} value, {o} old value
MEMOS = {
    "dev": {
        "start": "{c}から受注した「{p}」のキックオフを実施。責任者は{n}さんに決まった。",
        "due": "「{p}」の納期は{v}で{c}と合意した。",
        "due_change": "{c}と協議し、「{p}」の納期を{o}から{v}に変更することが決まった。",
        "due_idea": "「{p}」の納期を{v}にする案が出たが、{c}の都合で見送りになった。",
        "budget": "「{p}」の予算は{v}で承認された。",
        "budget_change": "「{p}」の予算を見直し、{v}に改定した。部長承認済み。",
        "lead_change": "体制変更があり、「{p}」の責任者は今日から{n}さんが引き継ぐ。",
        "phone": "{n}さんの内線番号は{v}。",
        "base": "{n}さんは{v}オフィスの所属。",
        "base_change": "{n}さんが{v}オフィスへ異動した。",
        "bug": "「{p}」で不具合が発生。{v}。{n}さんが対応して復旧した。",
        "trip": "{n}さんが{v}へ出張。交通費は{a}円だった。"},
    "test": {
        "start": "「{p}」が正式スタート。発注元は{c}で、責任者を務めるのは{n}さん。",
        "due": "{c}との打ち合わせで「{p}」の納期が{v}に確定した。",
        "due_change": "「{p}」について{c}から要望があり、納期は{o}ではなく{v}になった。",
        "due_idea": "「{p}」の納期を{v}へずらせないか社内で話題になったが、結局しないことにした。",
        "budget": "稟議が通り、「{p}」の予算が{v}に決まった。",
        "budget_change": "追加要件を反映して「{p}」の予算を{v}へ変更。経理にも連絡した。",
        "lead_change": "「{p}」は責任者が交代し、後任は{n}さんになった。",
        "phone": "連絡先の更新: {n}さん、内線番号{v}。",
        "base": "座席表を確認。{n}さんの勤務地は{v}オフィス。",
        "base_change": "人事異動で{n}さんの勤務地が{v}オフィスに変わった。",
        "bug": "{v}との連絡あり。「{p}」の不具合として{n}さんが調査し、当日中に解消。",
        "trip": "出張精算: {n}さん、行き先は{v}、交通費{a}円。"},
}
QUESTIONS = {
    "dev": {
        "lookup": "「{p}」はどの会社から受注した案件ですか?", "current_due": "「{p}」の現在の納期はいつですか?",
        "current_budget": "「{p}」の予算は今いくらですか?", "history": "「{p}」の納期は最初いつでしたか?",
        "hop_phone": "「{p}」の現在の責任者の内線番号は何番ですか?",
        "hop_base": "「{p}」の現在の責任者はどのオフィスに所属していますか?",
        "count": "「{p}」で発生した不具合は全部で何件ですか?", "sum": "{n}さんの出張の交通費は合計でいくらですか?",
        "none_phone": "{n}さんの内線番号は何番ですか?", "none_budget": "「{p}」の予算はいくらですか?"},
    "test": {
        "lookup": "「{p}」の発注元はどこでしたっけ?", "current_due": "「{p}」の納期、最新だといつになっていますか?",
        "current_budget": "いまの「{p}」の予算額を教えてください。", "history": "「{p}」は当初いつ納める予定でしたか?",
        "hop_phone": "「{p}」のいまの責任者に電話したいのですが、内線は何番ですか?",
        "hop_base": "「{p}」をいま率いている責任者の勤務地はどこですか?",
        "count": "これまでに「{p}」で不具合は何回起きましたか?", "sum": "{n}さんが出張で使った交通費を全部足すといくらですか?",
        "none_phone": "{n}さんの内線を教えてください。", "none_budget": "「{p}」にはいくら予算が付いていますか?"},
}
NAMES["dev2"] = NAMES["dev"]
MEMOS["dev2"] = {k: (MEMOS["dev"][k], MEMOS["test"][k]) for k in MEMOS["dev"]}
_MORE = {
    "lookup": ("「{p}」を頼んできたのはどちらの会社ですか?", "「{p}」のお客様の社名を教えてください。"),
    "current_due": ("「{p}」はいつまでに納めればいいですか?", "「{p}」の締め切りは結局いつになりましたか?"),
    "current_budget": ("「{p}」に使える金額は現在いくらですか?", "見直し後の「{p}」の予算はいくらですか?"),
    "history": ("変更される前の「{p}」の納期を教えてください。", "「{p}」の元々の納期はいつでしたか?",
                "一番はじめに決めた「{p}」の納期は?"),
    "hop_phone": ("「{p}」を担当している責任者の内線番号を教えてください。", "「{p}」の責任者につながる内線は何番?"),
    "hop_base": ("「{p}」の責任者がいるオフィスはどこですか?", "「{p}」の今の責任者は、どの拠点で働いていますか?"),
    "count": ("「{p}」の不具合は何件ありましたか?", "「{p}」で不具合が出た回数を教えてください。"),
    "sum": ("{n}さんの出張交通費の総額を教えてください。", "{n}さんの交通費は全部でいくらになりますか?"),
    "none_phone": ("{n}さんに内線をかけたいのですが、何番ですか?",),
    "none_budget": ("「{p}」の予算額はいくらでしたか?",)}
QUESTIONS["dev2"] = {k: (QUESTIONS["dev"][k], QUESTIONS["test"][k], *more) for k, more in _MORE.items()}

NAMES["test2"] = {
    "projects": ["請求書自動照合", "工場見学予約サイト", "点検記録アプリ", "採用管理リニューアル", "車両位置モニター",
                 "多言語案内板", "契約更新リマインダー", "研修動画配信"],
    "clients": ["鳴門造船", "霧島乳業", "瀬戸内交通", "赤城電設", "能登観光", "武蔵野出版", "千曲農産", "長良繊維"],
    "people": ["遠藤", "青山", "坂本", "福田", "西村", "太田", "三浦", "藤原", "中川", "原田", "小野", "竹内"],
    "cities": ["横浜", "岡山", "高松", "長崎", "盛岡", "富山"]}
MEMOS["test2"] = {
    "start": ("{c}の依頼で「{p}」を始めることになり、{n}さんを責任者に任命した。",
              "「{p}」の受注が決定。依頼主は{c}。責任者には{n}さんが就く。"),
    "due": ("「{p}」の納期を{v}とすることで、{c}の了解を得た。", "{c}へ送った計画書に「{p}」の納期を{v}と記載し、承認された。"),
    "due_change": ("「{p}」の納期が{o}から{v}へ変わった。{c}の都合による。",
                   "{c}と再調整。{o}としていた「{p}」の納期は、{v}に改めた。"),
    "due_idea": ("「{p}」の納期を{v}に変えたいと相談したが、{c}に断られた。",
                 "「{p}」の納期を{v}とする案は、検討の結果、採用しなかった。"),
    "budget": ("「{p}」に{v}の予算が付いた。", "役員会で「{p}」の予算{v}が認められた。"),
    "budget_change": ("「{p}」の予算が{v}に増減調整された。以後はこの額で管理する。", "再見積もりの結果、「{p}」の予算は{v}になった。"),
    "lead_change": ("「{p}」の責任者を{n}さんに変更した。引き継ぎは完了。", "本日付で{n}さんが「{p}」の新しい責任者になった。"),
    "phone": ("{n}さんの席の内線は{v}番。", "内線表に追記。{v}は{n}さん。"),
    "base": ("{n}さんは{v}オフィスで勤務している。", "名簿によると、{n}さんは{v}オフィス勤務。"),
    "base_change": ("{n}さんが{v}オフィスに転勤になった。", "今日から{n}さんは{v}オフィスで働く。"),
    "bug": ("「{p}」の利用者から不具合の報告。{v}とのこと。{n}さんが直した。", "{n}さんが「{p}」の不具合を修正。症状は「{v}」。"),
    "trip": ("{n}さんが{v}出張から戻った。交通費は{a}円。", "{n}さんの{v}出張について、交通費{a}円を処理した。")}
QUESTIONS["test2"] = {
    "lookup": ("「{p}」はどこからの依頼ですか?", "「{p}」の依頼主を教えてください。", "「{p}」はどの会社の仕事ですか?"),
    "current_due": ("「{p}」はいつ納品することになっていますか?", "今のところ「{p}」の納期は何月何日ですか?",
                    "「{p}」の納期を確認したいです。いつですか?"),
    "current_budget": ("「{p}」の予算、直近の金額はいくらですか?", "「{p}」の予算は最終的にいくらになりましたか?",
                       "「{p}」には現時点でいくらの予算がありますか?"),
    "history": ("「{p}」の納期は、はじめは何月何日でしたか?", "初めに約束した「{p}」の納期はいつですか?",
                "延期や前倒しの前、「{p}」の納期はいつでしたか?", "「{p}」の納期、スタート時点ではいつの予定でしたか?"),
    "hop_phone": ("「{p}」の責任者と話したいです。内線番号は?", "いま「{p}」の責任者をしている人の内線は何番ですか?",
                  "「{p}」の責任者の内線番号が知りたいです。"),
    "hop_base": ("「{p}」の責任者の勤務先オフィスを教えてください。", "「{p}」の責任者に会いに行くなら、どのオフィスですか?",
                 "「{p}」の現責任者はどこのオフィスの人ですか?"),
    "count": ("「{p}」の不具合はこれまで何件報告されていますか?", "「{p}」では何回不具合がありましたか?",
              "「{p}」の不具合件数を教えてください。"),
    "sum": ("{n}さんの出張にかかった交通費の合計は?", "{n}さんは出張の交通費に全部でいくら使いましたか?",
            "{n}さんの出張交通費を合算するといくらですか?"),
    "none_phone": ("{n}さんの内線は何番でしょうか?", "{n}さんの内線番号が知りたいです。"),
    "none_budget": ("「{p}」の予算を教えてください。", "「{p}」の予算はいくらに決まりましたか?")}
BUGS = ["ログイン画面が表示されない", "帳票の金額がずれる", "夜間処理が途中で止まる", "検索結果が二重に出る",
        "通知メールが届かない", "画面の応答が極端に遅い", "CSVの文字が化ける", "一部の権限設定が反映されない"]
FILLER = ["{n}さんと昼食。駅前に新しくできた定食屋は混んでいたが、味は良かった。",
          "会議室の予約方法が変わるとの案内。来月から専用の画面で申し込む形になる。",
          "午後は資料作成。前回の説明会で使ったスライドを整理し、古い図を差し替えた。",
          "{n}さんから勉強会の誘い。テーマは議事録の書き方で、来週の夕方に開催予定。",
          "空調の点検で午前中は別フロアで作業。電源の数が足りず延長コードを借りた。",
          "「{p}」の定例会。大きな課題はなく、次回までの宿題を確認して早めに終了した。",
          "「{p}」の画面案を{n}さんとレビュー。ボタンの配置と文言を少し直すことになった。",
          "{c}の担当者から年度末の挨拶メール。返信は{n}さんがまとめて行う。",
          "{n}さんが健康診断のため午前休。急ぎの連絡はチャットで受けるとのこと。",
          "備品の棚卸し。モニターの台数が台帳と合わず、総務に確認を依頼した。",
          "{c}を訪問。先方の新しい受付システムを見学し、参考になる点をメモした。",
          "「{p}」のテスト計画を{n}さんが説明。観点の抜けがないか各自で確認する。"]


def build(split: str, seed: int = 0, fillers: int = 260, per_type: int = 6):
    """Return (records, cases). Each case lists accepted answers and forbidden stale ones."""
    rng = random.Random(f"{split}-{seed}")
    names, memo, ask = NAMES[split], MEMOS[split], QUESTIONS[split]
    projects, people = names["projects"], names["people"]
    start = date(2026, 1, 5)
    records, cases = [], []

    def wording(options) -> str:
        return options if isinstance(options, str) else rng.choice(options)

    def write(day: int, template, **values):
        template = wording(template)
        records.append({"date": (start + timedelta(days=day)).isoformat(), "text": template.format(**values)})

    def due():
        return f"{rng.randint(8, 12)}月{rng.randint(1, 28)}日"

    def different(make, *used):
        value = make()
        while value in used:
            value = make()
        return value

    def case(kind, question, accept, forbid=(), **values):
        cases.append({"id": f"{split}-{seed}-{len(cases):03d}", "kind": kind,
                      "question": wording(ask[question]).format(**values), "accept": accept, "forbid": list(forbid)})

    phones = rng.sample(range(1000, 9999), len(people))
    silent = people[-3:]  # nobody ever writes down their phone number
    base = {}
    for person, phone in zip(people, phones):
        if person not in silent:
            write(rng.randint(0, 200), memo["phone"], n=person, v=phone)
        old = rng.choice(names["cities"])
        base[person] = [old]
        write(rng.randint(0, 60), memo["base"], n=person, v=old)
        if rng.random() < .5:
            base[person].append(different(lambda: rng.choice(names["cities"]), old))
            write(rng.randint(80, 200), memo["base_change"], n=person, v=base[person][-1])
    for person in people:
        if person in silent:
            case("none", "none_phone", None, n=person)
    trips = {}
    for person in rng.sample(people, per_type):
        trips[person] = [rng.randint(8, 390) * 100 for _ in range(rng.randint(3, 6))]
        for amount in trips[person]:
            write(rng.randint(0, 210), memo["trip"], n=person, v=rng.choice(names["cities"]), a=amount)
        case("sum", "sum", [str(sum(trips[person]))], n=person)

    unbudgeted = projects[-3:]
    for i, (project, client) in enumerate(zip(projects, rng.sample(names["clients"], len(projects)))):
        lead = [rng.choice(people[:-3])]
        write(rng.randint(0, 20), memo["start"], p=project, c=client, n=lead[0])
        dues = [due()]
        write(rng.randint(21, 40), memo["due"], p=project, c=client, v=dues[0])
        for k in range(rng.randint(1, 2)):
            dues.append(different(due, *dues))
            write(rng.randint(60 + 50 * k, 100 + 50 * k), memo["due_change"], p=project, c=client,
                  o=dues[-2], v=dues[-1])
        idea = different(due, *dues)
        write(rng.randint(165, 210), memo["due_idea"], p=project, c=client, v=idea)
        if project in unbudgeted:
            case("none", "none_budget", None, p=project)
        else:
            old = rng.randint(3, 40) * 100
            new = different(lambda: rng.randint(3, 40) * 100, old)
            write(rng.randint(21, 50), memo["budget"], p=project, v=f"{old}万円")
            write(rng.randint(80, 200), memo["budget_change"], p=project, v=f"{new}万円")
            if i < 3:
                case("current", "current_budget", [f"{new}万円"], [f"{old}万円"], p=project)
        if rng.random() < .7:
            lead.append(different(lambda: rng.choice(people[:-3]), lead[0]))
            write(rng.randint(70, 200), memo["lead_change"], p=project, n=lead[-1])
        bugs = rng.sample(BUGS, rng.randint(2, 6))
        for bug in bugs:
            write(rng.randint(30, 210), memo["bug"], p=project, v=bug, n=rng.choice(people))
        if i < per_type:
            case("lookup", "lookup", [client], p=project)
            case("history", "history", [dues[0]], dues[1:] + [idea], p=project)
            case("count", "count", [str(len(bugs))], p=project)
            if i % 2:
                case("hop", "hop_phone", [str(phones[people.index(lead[-1])])], p=project)
            else:
                case("hop", "hop_base", [base[lead[-1]][-1]], base[lead[-1]][:-1], p=project)
        if i >= 3 and i < 3 + per_type - 3:
            case("current", "current_due", [dues[-1]], dues[:-1] + [idea], p=project)
    for _ in range(fillers):
        write(rng.randint(0, 210), rng.choice(FILLER), n=rng.choice(people), p=rng.choice(projects),
              c=rng.choice(names["clients"]))
    records.sort(key=lambda r: (r["date"], r["text"]))
    return records, cases
