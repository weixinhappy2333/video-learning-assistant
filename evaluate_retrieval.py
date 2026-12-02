"""Reproduce a small lexical versus hybrid retrieval comparison."""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from agent import search_subtitles
from models import Segment
from semantic_retrieval import HybridRetriever, MIN_SIMILARITY, MODEL_NAME
from video_import import VideoImportError, import_video

# Handwritten subtitles and gold labels for one simulated Python lesson.
TEXTS = {
    "venv": "虚拟环境为不同项目隔离依赖。例如项目 A 和项目 B 可以使用不同版本的同一个库。",
    "sql": "数据库事务保证一组操作同时提交或回滚，避免数据只写入一半。",
    "api": "API 接口接收用户输入，按字段校验请求后，把处理结果返回给调用者。",
    "queue": "消息队列把耗时任务交给后台工作进程。客户端提交后可以用任务编号查询状态。",
    "cache": "缓存保存最近查询的结果，重复读取时不必每次都访问数据库。",
    "git": "Git 分支把正在开发的改动与主分支隔开，验证之后可以合并。",
    "timeout": "网络请求超过规定时间后会停止等待。临时故障可重试一次，持续失败就返回错误提示。",
    "json": "JSON 是一种传输结构化数据的文本格式，Python 可以解析成字典或列表等类型。",
}
CASES = [
    ("原词", "虚拟环境有什么作用？", "venv"),
    ("原词", "数据库事务是什么？", "sql"),
    ("原词", "消息队列有什么作用？", "queue"),
    ("原词", "JSON 文本格式", "json"),
    ("改写", "不同项目的库版本怎么互不影响？", "venv"),
    ("改写", "写表的时候怎么保证要么都成功要么都撤销？", "sql"),
    ("改写", "任务很慢，怎么让提交的人先拿个号以后看进度？", "queue"),
    ("改写", "上次查出来的东西还在，怎么避免再查库？", "cache"),
    ("无答案", "火星地表温度是多少？", None),
    ("无答案", "虚拟环境能切换系统版本吗？", None),
    ("无答案", "怎么给数据库事务指定隔离级别？", None),
    ("无答案", "Python 字典怎样按值排序？", None),
]


def simulated_lesson():
    segments = [Segment(id=key, text=text, start_seconds=i * 12, end_seconds=(i + 1) * 12)
                for i, (key, text) in enumerate(TEXTS.items())]
    cases = [(f"sim-{i}", group, question, {expected} if expected else set())
             for i, (group, question, expected) in enumerate(CASES, 1)]
    yield "手写字幕（开发集）", segments, cases


def source_lessons(dataset):
    path = Path(__file__).parent / "evaluation" / f"{dataset}_questions.json"
    for lesson in json.loads(path.read_text(encoding="utf-8")):
        try:
            video = import_video(lesson["url"], "zh-cn")
        except VideoImportError as exc:
            raise SystemExit(f"{lesson['id']} 字幕导入失败（HTTP {exc.status}）{exc}") from exc
        by_id = {item.id: item for item in video.segments}
        cases = []
        for case in lesson["cases"]:
            targets = set()
            for segment_id, start, end in case["targets"]:
                segment = by_id.get(segment_id)
                if segment is None or (segment.start_seconds, segment.end_seconds) != (start, end):
                    raise SystemExit(f"{case['id']} 字幕时间戳和标注不一致，请核对来源后重跑。")
                targets.add(segment_id)
            cases.append((case["id"], case["group"], case["question"], targets))
        yield video.title, video.segments, cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=("simulated", "calibration", "course"), default="simulated")
    parser.add_argument("--cutoff", type=float, default=MIN_SIMILARITY)
    args = parser.parse_args()
    if not 0 <= args.cutoff <= 1:
        parser.error("--cutoff must be between 0 and 1")
    lessons = simulated_lesson() if args.dataset == "simulated" else source_lessons(args.dataset)
    scores = defaultdict(lambda: [0, 0, 0])
    print(f"Model: {MODEL_NAME}; semantic cutoff: {args.cutoff}; top_k: 3")
    for title, segments, cases in lessons:
        print(f"\n{title} ({len(segments)} 段)")
        hybrid = HybridRetriever(segments, search_subtitles, min_similarity=args.cutoff)
        for case_id, group, question, expected in cases:
            lexical = [item.id for item in search_subtitles(question, segments, 3)]
            combined = [item.id for item in hybrid.search(question, segments, 3)]
            if hybrid.strategy != "hybrid":
                raise SystemExit("Embedding model is unavailable. Run python semantic_retrieval.py first.")
            s = scores[group]
            s[0] += 1
            s[1] += bool(expected.intersection(lexical)) if expected else bool(lexical)
            s[2] += bool(expected.intersection(combined)) if expected else bool(combined)
            print(f"{case_id} | {group} | {question} | expected={sorted(expected)} | lexical={lexical} | hybrid={combined}")
    for group, (total, lexical, combined) in scores.items():
        metric = "返回候选" if group == "无答案" else "目标进前3"
        print(f"{group} {metric}: lexical={lexical}/{total}, hybrid={combined}/{total}")


if __name__ == "__main__":
    # Windows pipes can use a code page that cannot encode a lesson title.
    sys.stdout.reconfigure(errors="backslashreplace")
    main()
