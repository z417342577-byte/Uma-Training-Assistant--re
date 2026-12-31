from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from uma_assistant.catalog_bot import (  # noqa: E402
    DEFAULT_USER_AGENT,
    PURE_DB_SEARCH_URL,
    UTOOLS_RACE_URLS,
    UTOOLS_SKILLS_URL,
    UTOOLS_SUPPORTS_RANKINGS_URL,
    UTOOLS_SUPPORTS_URL,
    PoliteFetcher,
    build_catalog_package,
    build_race_definition_package,
    download_skill_icon_assets,
    download_support_card_assets,
    merge_utools_support_cards,
    parse_pure_db_factors,
    parse_utools_skills,
    parse_utools_races,
    parse_utools_support_cards,
    write_catalog_package,
    write_race_definition_package,
)
from uma_assistant.data.catalog import load_catalog_package  # noqa: E402
from uma_assistant.data.race_catalog import load_race_definition_package  # noqa: E402


def _default_version() -> str:
    return datetime.now(timezone.utc).strftime("%Y.%m.%d.1")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="抓取白色因子、技能、支援卡与三年赛程公开目录")
    parser.add_argument("--version", default=_default_version())
    parser.add_argument("--output", default="resources/catalog/base-catalog.json")
    parser.add_argument("--race-output", default="resources/catalog/race-definitions.json")
    parser.add_argument("--raw-dir", default="data/catalog-bot/raw")
    parser.add_argument("--image-dir", default="data/catalog-assets/support-cards")
    parser.add_argument("--skill-image-dir", default="data/catalog-assets/skill-icons")
    parser.add_argument("--index-output", default="data/shared/icon-index/support-catalog.json")
    parser.add_argument("--report", default="data/catalog-bot/last-run.json")
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
    parser.add_argument("--cache-hours", type=float, default=24.0)
    parser.add_argument("--request-delay", type=float, default=1.0)
    parser.add_argument("--image-delay", type=float, default=0.25)
    parser.add_argument("--image-workers", type=int, default=4)
    parser.add_argument("--refresh", action="store_true", help="忽略文本页面缓存并重新请求")
    parser.add_argument("--refresh-images", action="store_true", help="重新下载已存在的支援卡图片")
    parser.add_argument("--skip-images", action="store_true", help="只生成目录，不下载支援卡图片")
    parser.add_argument("--max-images", type=int, default=0)
    parser.add_argument("--max-skill-images", type=int, default=0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    raw_dir = Path(args.raw_dir)
    fetcher = PoliteFetcher(
        raw_dir,
        user_agent=args.user_agent,
        request_delay_seconds=args.request_delay,
        cache_max_age_hours=args.cache_hours,
        force=args.refresh,
    )
    skills_html, skills_record = fetcher.fetch_text(UTOOLS_SKILLS_URL, "utools-skills.html")
    supports_html, supports_record = fetcher.fetch_text(UTOOLS_SUPPORTS_URL, "utools-supports-all.html")
    support_rankings_html, support_rankings_record = fetcher.fetch_text(
        UTOOLS_SUPPORTS_RANKINGS_URL,
        "utools-supports-rankings.html",
    )
    factors_html, factors_record = fetcher.fetch_text(PURE_DB_SEARCH_URL, "pure-db-search.html")
    race_programs: dict[int, list[dict]] = {}
    race_snapshots = {}
    race_names = {1: "junior", 2: "classic", 3: "senior"}
    for career_year, url in UTOOLS_RACE_URLS.items():
        race_html, race_record = fetcher.fetch_text(
            url,
            f"utools-races-{race_names[career_year]}.html",
        )
        race_programs[career_year] = parse_utools_races(race_html)
        race_snapshots[career_year] = race_record

    skills = parse_utools_skills(skills_html)
    support_cards = merge_utools_support_cards(
        parse_utools_support_cards(supports_html),
        parse_utools_support_cards(support_rankings_html),
    )
    factor_groups = parse_pure_db_factors(factors_html)
    package, counts = build_catalog_package(
        version=args.version,
        skills=skills,
        support_cards=support_cards,
        factor_groups=factor_groups,
        snapshots={
            "skills": skills_record,
            "support_cards": supports_record,
            "white_factors": factors_record,
        },
        fetched_urls={
            "skills": UTOOLS_SKILLS_URL,
            "support_cards": UTOOLS_SUPPORTS_URL,
            "white_factors": PURE_DB_SEARCH_URL,
        },
    )
    output = write_catalog_package(Path(args.output), package)
    load_catalog_package(output)
    race_package, race_counts = build_race_definition_package(
        version=args.version,
        programs_by_year=race_programs,
        snapshots=race_snapshots,
        fetched_urls=UTOOLS_RACE_URLS,
    )
    race_output = write_race_definition_package(Path(args.race_output), race_package)
    load_race_definition_package(race_output)

    image_report: dict = {"skipped": True}
    skill_image_report: dict = {"skipped": True}
    if not args.skip_images:
        image_fetcher = PoliteFetcher(
            raw_dir,
            user_agent=args.user_agent,
            request_delay_seconds=args.image_delay,
            cache_max_age_hours=args.cache_hours,
            force=args.refresh_images,
        )
        image_report = download_support_card_assets(
            support_cards,
            image_fetcher,
            Path(args.image_dir),
            Path(args.index_output),
            max_images=args.max_images or None,
            workers=args.image_workers,
        )
        skill_image_report = download_skill_icon_assets(
            skills,
            image_fetcher,
            Path(args.skill_image_dir),
            max_images=args.max_skill_images or None,
            workers=args.image_workers,
        )

    report = {
        "schema": "uma.catalog.bot.run.v1",
        "ran_at": datetime.now(timezone.utc).isoformat(),
        "version": args.version,
        "output": str(output.resolve()),
        "race_output": str(race_output.resolve()),
        "counts": counts,
        "race_counts": race_counts,
        "snapshots": {
            "skills": asdict(skills_record),
            "support_cards": asdict(supports_record),
            "support_rankings": asdict(support_rankings_record),
            "white_factors": asdict(factors_record),
            "race_programs": {
                race_names[year]: asdict(record)
                for year, record in race_snapshots.items()
            },
        },
        "images": image_report,
        "skill_images": skill_image_report,
    }
    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "version": args.version,
        "output": str(output),
        "race_output": str(race_output),
        "counts": counts,
        "race_counts": race_counts,
        "images": {
            key: value
            for key, value in image_report.items()
            if key != "failed"
        },
        "skill_images": {
            key: value
            for key, value in skill_image_report.items()
            if key != "failed"
        },
        "image_failures": len(image_report.get("failed", [])) if isinstance(image_report, dict) else 0,
        "skill_image_failures": len(skill_image_report.get("failed", [])) if isinstance(skill_image_report, dict) else 0,
        "report": str(report_path),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if (
        (isinstance(image_report, dict) and image_report.get("failed"))
        or (isinstance(skill_image_report, dict) and skill_image_report.get("failed"))
    ):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
