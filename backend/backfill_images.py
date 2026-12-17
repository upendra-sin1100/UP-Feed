"""One-off bounded-by-database-scan image backfill; prints counts only."""
from __future__ import annotations

from urllib.parse import urlsplit

from app.ingest import TABLE_NAME, _clean_image_url, _database_client, _fetch_og_image
from app.publishers import canonical_article_url, rss_image_map

BATCH_SIZE = 10


def backfill_images() -> dict[str, int]:
    client = _database_client()
    counts = {"scanned": 0, "filled": 0, "rss_filled": 0, "og_filled": 0, "missing": 0, "skipped_403": 0}
    cursor = None
    blocked_domains: set[str] = set()

    while True:
        query = (
            client.table(TABLE_NAME)
            .select("id,url,image_url,category")
            .is_("image_url", "null")
            .order("id")
        )
        if cursor is not None:
            query = query.gt("id", cursor)
        rows = query.limit(BATCH_SIZE).execute().data
        if not rows:
            break
        cursor = rows[-1].get("id")
        counts["scanned"] += len(rows)
        rss_images = rss_image_map({row.get("category") for row in rows if row.get("category")})

        for row in rows:
            url = row.get("url")
            image = _clean_image_url(rss_images.get(canonical_article_url(url))) if isinstance(url, str) else None
            source = "rss" if image else "og"
            if not image and isinstance(url, str):
                domain = (urlsplit(url).hostname or "").casefold().removeprefix("www.")
                if domain in blocked_domains:
                    counts["skipped_403"] += 1
                    continue
                image = _fetch_og_image(url, blocked_domains=blocked_domains)
                if not image and domain in blocked_domains:
                    counts["skipped_403"] += 1
                    continue
            image = _clean_image_url(image)
            if not image:
                counts["missing"] += 1
                continue
            client.table(TABLE_NAME).update({"image_url": image}).eq("id", row["id"]).execute()
            counts["filled"] += 1
            counts["rss_filled" if source == "rss" else "og_filled"] += 1

    return counts


if __name__ == "__main__":
    counts = backfill_images()
    print(
        "Image backfill complete: "
        f"scanned={counts['scanned']} filled={counts['filled']} "
        f"rss_filled={counts['rss_filled']} og_filled={counts['og_filled']} "
        f"missing={counts['missing']} skipped_403={counts['skipped_403']}"
    )
