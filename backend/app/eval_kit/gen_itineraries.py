#!/usr/bin/env python3
"""按日期生成一批"像真的"航班与旅客行程，供演示与压测使用。

为什么自己写而不是找现成服务：没有服务按日期生成中国境内的航班行程。
可用的只有公开底表（机场/航线/美国逐条记录），而这里要的是"每天一批、
可复现、能直接喂给 fake provider"的数据。

三个硬要求：

1. **同一天必须生成同一批数据。** 种子由日期算出，重跑逐字一致；否则压测
   基准随着数据飘，测出来的数字没有可比性。
2. **可以像真的，但必须能被认出是假的。** 输出的 flights 每条都进 fake
   provider，返回值带 source=simulated；生成的行程里也写明 ``_simulated``。
3. **压力和真实世界同形。** 延误概率、取消率、延误分钟的分位不靠拍脑袋，
   取自 BTS On-Time Performance 实测（见下 DELAY_BY_HOUR 等处注释）。

用法（在 backend 目录下）：

    python -m app.eval_kit.gen_itineraries --date 2027-01-05 --users 20
    python -m app.eval_kit.gen_itineraries --date 2027-01-05 --profile peak
    python -m app.eval_kit.gen_itineraries --date 2027-01-05 --profile disruption

输出默认写到 ``app/services/flight_data/fixtures/flights_generated.json``，
这个路径正是 ``FLIGHT_DATA_EXTRA_FIXTURE`` 的默认值，所以生成完直接生效，
手写的四个场景（含"查不到"的负样本）仍然保留、不会被覆盖。

四个 profile 的分工：

==================  ==========================================================
``normal``          实测分布，日常演示用
``peak``            延误概率 ×1.5，测"晚高峰一起问"时的压力
``disruption``      大面积延误：延误 ×3、取消 ×5，测兜底话术与降级
``stale``           数据源拉不到：输出空表，让查询全部走"查不到"分支
==================  ==========================================================
"""

from __future__ import annotations

import argparse
import json
import pathlib
import random
from dataclasses import dataclass
from datetime import date as date_cls

DEFAULT_OUT = pathlib.Path("app/services/flight_data/fixtures/flights_generated.json")

#: 本文件的数据契约版本。patch 脚本靠它判断是否需要改写。
DATA_CONTRACT = "gen-v2-bts-calibrated"


@dataclass(frozen=True)
class Profile:
    """一个场景档位：只调两个倍率，形状本身跟着实测曲线走。"""

    name: str
    note: str
    delay_scale: float = 1.0
    cancel_scale: float = 1.0
    empty: bool = False


PROFILES: dict[str, Profile] = {
    "normal": Profile("normal", "实测分布（默认）"),
    "peak": Profile("peak", "晚高峰压力：延误概率 ×1.5", delay_scale=1.5),
    "disruption": Profile(
        "disruption",
        "大面积延误：延误 ×3、取消 ×5",
        delay_scale=3.0,
        cancel_scale=5.0,
    ),
    "stale": Profile("stale", "数据源不可用：输出空表，走查不到分支", empty=True),
}

#: 真实航司代码 + 可能的航班号区间下界。号码本身是编的，代码是真的。
AIRLINES: list[tuple[str, int]] = [
    ("MU", 5000),
    ("CZ", 3000),
    ("CA", 1800),
    ("HU", 7000),
    ("3U", 8800),
    ("ZH", 9000),
    ("MF", 8300),
    ("HO", 1200),
    ("GS", 7800),
    ("SC", 4600),
]

#: 桂林两江（KWL）出发的真实常见航线 + 大致飞行时长（分钟）。
#: 用真实机场代码与合理时长，是为了让"几点起飞、飞多久、到哪个航站楼"看起来不荒谬。
ROUTES: list[tuple[str, str, int]] = [
    ("KWL", "PEK", 195),
    ("KWL", "PKX", 200),
    ("KWL", "PVG", 150),
    ("KWL", "SHA", 145),
    ("KWL", "CAN", 75),
    ("KWL", "SZX", 70),
    ("KWL", "CTU", 105),
    ("KWL", "TFU", 110),
    ("KWL", "CKG", 90),
    ("KWL", "XIY", 130),
    ("KWL", "HGH", 130),
    ("KWL", "NKG", 125),
    ("KWL", "WUH", 110),
    ("KWL", "TSN", 180),
    ("KWL", "TAO", 185),
    ("KWL", "XMN", 95),
    ("KWL", "KMG", 100),
    ("KWL", "HAK", 85),
    ("KWL", "CGO", 140),
]

#: 起飞小时的排班权重（架次多少）：早 6–9、晚 18–21 双峰，午后低谷。
#: 这一项仍是按中国支线机场的班期习惯估的——手上没有境内逐条公开数据可校准。
HOUR_WEIGHTS: dict[int, int] = {
    6: 8,
    7: 9,
    8: 8,
    9: 6,
    10: 4,
    11: 4,
    12: 4,
    13: 5,
    14: 5,
    15: 5,
    16: 6,
    17: 7,
    18: 9,
    19: 9,
    20: 8,
    21: 6,
    22: 3,
}

#: 按计划起飞小时的「延误 ≥15 分钟」概率（%），实测值。
#: 来源：BTS On-Time Performance 2025 年 1 月，539,747 架次，美国境内逐条记录。
#: 形状是逐小时单调爬升（早 7.8% → 晚 24.1%），原因是前序航班晚到会一路传导；
#: 这一条是结构性的，不是美国独有，所以借它来定"越晚越容易晚点"。
DELAY_BY_HOUR: dict[int, float] = {
    5: 8.5,
    6: 7.8,
    7: 9.7,
    8: 11.5,
    9: 14.1,
    10: 16.3,
    11: 17.7,
    12: 19.1,
    13: 19.6,
    14: 21.0,
    15: 21.6,
    16: 21.6,
    17: 21.7,
    18: 22.4,
    19: 23.3,
    20: 24.1,
    21: 23.5,
    22: 21.6,
    23: 16.3,
}

#: 按计划起飞小时的取消率（%），同一份实测数据。全天 3.02%，
#: 22 点最高 4.72%，凌晨最低——晚班一旦取消，旅客没有替代航班，代价最大。
CANCEL_BY_HOUR: dict[int, float] = {
    5: 4.32,
    6: 3.56,
    7: 3.03,
    8: 2.79,
    9: 2.62,
    10: 3.14,
    11: 2.45,
    12: 2.72,
    13: 2.46,
    14: 2.83,
    15: 2.51,
    16: 3.02,
    17: 2.87,
    18: 3.25,
    19: 3.40,
    20: 3.80,
    21: 3.66,
    22: 4.72,
    23: 1.83,
}

#: 已延误航班的延误分钟分布（区间下界, 区间上界, 权重）。
#: 同样由实测分位反推：>15min 17.61%、>30min 11.54%、>60min 6.17%、>120min 2.53%，
#: 逐段相减得到 34.5% / 30.5% / 20.7% / 14.4%。整体分位 P50=0、P75=6、
#: P90=37、P95=73、P99=203。
DELAY_BUCKETS: list[tuple[int, int, float]] = [
    (15, 29, 34.5),
    (30, 59, 30.5),
    (60, 119, 20.7),
    (120, 240, 14.4),
]

#: 未取消、未延误的那部分里，已实际起飞的比例（静态快照里"今天已飞走的"）。
DEPARTED_SHARE = 0.08

#: 概率上限，防止 disruption 档位把某小时压成 100%。
MAX_DELAY_PROB = 0.85
MAX_CANCEL_PROB = 0.50

CABINS: list[tuple[str, int]] = [("经济舱", 85), ("超级经济舱", 8), ("商务舱", 7)]
MEMBERSHIPS: list[tuple[str, int]] = [
    ("普通会员", 70),
    ("银卡", 15),
    ("金卡", 12),
    ("白金卡", 3),
]

QUESTION_TEMPLATES: list[str] = [
    "{fno} 今天几点起飞，有没有延误",
    "{fno} 在哪个航站楼、哪个登机口",
    "我坐 {fno}，{cabin}，托运行李能带多少公斤",
    "我坐 {fno}，有 {bags} 件行李一共 {weight} 公斤，超重要收多少钱",
    "{fno} 这班能托运宠物吗，要什么证明",
    "我坐 {fno}，{membership}，能进休息室吗",
    "{fno} 延误了的话能赔多少",
]


def _weighted_choice(rng: random.Random, pairs: list[tuple[object, float]]) -> object:
    population = [item for item, _ in pairs]
    weights = [weight for _, weight in pairs]
    return rng.choices(population, weights=weights, k=1)[0]


def _hhmm(minutes_from_midnight: int) -> str:
    hours, minutes = divmod(minutes_from_midnight, 60)
    return f"{hours % 24:02d}:{minutes:02d}"


def _prob(percent: float, scale: float, cap: float) -> float:
    return min(cap, max(0.0, percent / 100.0 * scale))


def _sample_delay(rng: random.Random) -> int:
    choices = [((low, high), weight) for low, high, weight in DELAY_BUCKETS]
    low, high = _weighted_choice(rng, choices)  # type: ignore[misc]
    return rng.randint(int(low), int(high))


def build_flights(
    rng: random.Random, day: date_cls, count: int, profile: Profile
) -> dict[str, dict]:
    """生成当天的航班表，字段与 fake provider 的 fixture 完全一致。"""
    flights: dict[str, dict] = {}
    if profile.empty:
        return flights

    hours = list(HOUR_WEIGHTS.items())
    attempts = 0
    max_attempts = count * 20
    while len(flights) < count and attempts < max_attempts:
        attempts += 1
        code, base = rng.choice(AIRLINES)
        number = f"{code}{base + rng.randint(0, 899)}"
        if number in flights:  # 号码撞了就换一个，绝不静默覆盖
            continue

        origin, destination, duration = rng.choice(ROUTES)
        hour = int(_weighted_choice(rng, hours))
        dep_minutes = hour * 60 + rng.choice([0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55])
        arr_minutes = dep_minutes + duration

        # 先按小时取真实的取消/延误概率，再落状态——顺序反了，概率就没意义。
        p_cancel = _prob(CANCEL_BY_HOUR.get(hour, 3.0), profile.cancel_scale, MAX_CANCEL_PROB)
        p_delay = _prob(DELAY_BY_HOUR.get(hour, 15.0), profile.delay_scale, MAX_DELAY_PROB)
        roll = rng.random()
        if roll < p_cancel:
            status = "cancelled"
        elif roll < p_cancel + p_delay:
            status = "delayed"
        elif rng.random() < DEPARTED_SHARE:
            status = "departed"
        else:
            status = "scheduled"

        record: dict[str, object] = {
            "date": day.isoformat(),
            "status": status,
            "dep_scheduled": _hhmm(dep_minutes),
            "arr_scheduled": _hhmm(arr_minutes),
            "origin": origin,
            "destination": destination,
        }

        if status != "cancelled":
            record["dep_terminal"] = rng.choice(["T1", "T2", "T3"])
            record["arr_terminal"] = rng.choice(["T1", "T2", "T3"])
            record["dep_gate"] = f"{rng.choice('ABCD')}{rng.randint(1, 32):02d}"

        if status == "delayed":
            delay = _sample_delay(rng)
            record["delay_minutes"] = delay
            record["dep_estimated"] = _hhmm(dep_minutes + delay)
            record["arr_estimated"] = _hhmm(arr_minutes + delay)
        elif status == "departed":
            actual = dep_minutes + rng.randint(-6, 30)
            record["dep_actual"] = _hhmm(actual)

        flights[number] = record
    return flights


def build_itineraries(rng: random.Random, flights: dict[str, dict], users: int) -> list[dict]:
    """生成旅客行程。每人一条航班 + 舱位 + 行李 + 会问的问题。"""
    if not flights:
        return []
    numbers = sorted(flights)
    itineraries: list[dict] = []
    for index in range(users):
        flight_number = rng.choice(numbers)
        cabin = _weighted_choice(rng, CABINS)
        membership = _weighted_choice(rng, MEMBERSHIPS)
        bags = rng.choice([0, 1, 1, 2, 2, 3])
        weight = bags * rng.randint(15, 28)
        picks = rng.sample(QUESTION_TEMPLATES, k=min(3, len(QUESTION_TEMPLATES)))
        questions = [
            template.format(
                fno=flight_number,
                cabin=cabin,
                bags=bags,
                weight=weight,
                membership=membership,
            )
            for template in picks
        ]
        itineraries.append(
            {
                "sim_user": f"load-{index + 1:03d}",
                "flight_number": flight_number,
                "cabin": cabin,
                "membership": membership,
                "bags": bags,
                "bag_weight_kg": weight,
                "questions": questions,
            }
        )
    return itineraries


def summarize(flights: dict[str, dict]) -> dict[str, float]:
    """把生成结果折算成可以和实测基线对比的四个率。"""
    total = len(flights)
    if not total:
        return {"total": 0.0, "cancel_rate": 0.0, "delay_rate": 0.0, "long_delay_rate": 0.0}
    cancelled = sum(1 for r in flights.values() if r["status"] == "cancelled")
    delayed = [int(r.get("delay_minutes", 0)) for r in flights.values() if r["status"] == "delayed"]
    long_delay = sum(1 for minutes in delayed if minutes >= 60)
    return {
        "total": float(total),
        "cancel_rate": 100.0 * cancelled / total,
        "delay_rate": 100.0 * len(delayed) / total,
        "long_delay_rate": 100.0 * long_delay / total,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="按日期生成可复现的模拟航班与行程")
    parser.add_argument("--date", default=date_cls.today().isoformat(), help="YYYY-MM-DD")
    parser.add_argument("--flights", type=int, default=24, help="当天航班条数")
    parser.add_argument("--users", type=int, default=20, help="生成多少条旅客行程")
    parser.add_argument("--seed", type=int, default=None, help="覆盖种子（默认由日期算出）")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出文件路径")
    parser.add_argument(
        "--profile",
        default="normal",
        choices=sorted(PROFILES),
        help="场景档位：normal / peak / disruption / stale",
    )
    args = parser.parse_args()

    day = date_cls.fromisoformat(args.date)
    # 种子只由日期决定：同一天重跑逐字一致，压测基准才不会自己漂。
    seed = args.seed if args.seed is not None else int(day.strftime("%Y%m%d"))
    rng = random.Random(seed)
    profile = PROFILES[args.profile]

    flights = build_flights(rng, day, args.flights, profile)
    itineraries = build_itineraries(rng, flights, args.users)

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "_note": "模拟数据，由 eval_kit/gen_itineraries.py 生成，不是真实航班。",
        "_simulated": True,
        "_date": day.isoformat(),
        "_seed": seed,
        "_profile": profile.name,
        "_profile_note": profile.note,
        "_data_contract": DATA_CONTRACT,
        "flights": flights,
        "itineraries": itineraries,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    hours = sorted({int(str(v["dep_scheduled"])[:2]) for v in flights.values()})
    statuses: dict[str, int] = {}
    for record in flights.values():
        key = str(record["status"])
        statuses[key] = statuses.get(key, 0) + 1
    stats = summarize(flights)

    print(f"[OK ] {out}  seed={seed}  日期={day.isoformat()}  profile={profile.name}")
    print(f"      {profile.note}")
    print(f"      航班 {len(flights)} 条，覆盖起飞小时 {hours}")
    print(f"      状态分布 {statuses}")
    print(
        f"      实测对照  取消 {stats['cancel_rate']:.2f}%（基线 3.02%）"
        f"  延误>=15min {stats['delay_rate']:.2f}%（基线 17.61%）"
        f"  延误>=60min {stats['long_delay_rate']:.2f}%（基线 6.17%）"
    )
    print(f"      旅客行程 {len(itineraries)} 条（每条带 3 个问题）")
    print("")
    print("下一步：FLIGHT_DATA_PROVIDER=fake 时这批数据自动生效；")
    print("       压测用同一个文件：python -m app.eval_kit.loadtest_ws --itineraries " + str(out))
    if profile.empty:
        print("       注意：stale 档位输出空表，查询会全部走「查不到」分支，别用它压测。")


if __name__ == "__main__":
    main()
