from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

BASE_DIR = Path(__file__).resolve().parent
VENDOR_DIR = BASE_DIR / ".vendor"
LOCAL_PLAYWRIGHT_DIR = BASE_DIR / ".playwright"

if VENDOR_DIR.exists():
    sys.path.insert(0, str(VENDOR_DIR))
if LOCAL_PLAYWRIGHT_DIR.exists() and "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(LOCAL_PLAYWRIGHT_DIR)

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

try:
    from playwright.async_api import (
        BrowserContext,
        Page,
        TimeoutError as PlaywrightTimeoutError,
        async_playwright,
    )
except ImportError:
    BrowserContext = Any
    Page = Any
    PlaywrightTimeoutError = TimeoutError
    async_playwright = None


SCHOLAR_URL = "https://scholar.google.com/"
BLOCK_MARKERS = (
    "unusual traffic",
    "not a robot",
    "our systems have detected",
    "verify you're human",
    "sorry",
    "human verification",
)
CONSENT_LABELS = (
    "Accept all",
    "I agree",
    "Accept",
    "同意",
    "接受",
    "全部接受",
)


@dataclass(slots=True)
class ScholarResult:
    rank: int
    title: str | None
    article_url: str | None
    authors_and_venue: str | None
    snippet: str | None
    cited_by_url: str | None
    cited_by_count: int | None
    related_articles_url: str | None
    pdf_url: str | None


@dataclass(slots=True)
class ArticleContent:
    rank: int
    source_url: str
    final_url: str
    content_type: str | None
    title: str | None
    authors: list[str] = field(default_factory=list)
    abstract: str | None = None
    main_text: str | None = None
    notes: str | None = None


def normalize_text(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = re.sub(r"\s+", " ", value).strip()
    return cleaned or None


def absolute_url(url: str | None, base: str = SCHOLAR_URL) -> str | None:
    if not url:
        return None
    return urljoin(base, url)


def first_non_empty(values: list[str | None]) -> str | None:
    for value in values:
        normalized = normalize_text(value)
        if normalized:
            return normalized
    return None


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return slug[:80] or "query"


def ensure_dependencies() -> None:
    missing: list[str] = []
    if BeautifulSoup is None:
        missing.append("beautifulsoup4")
    if async_playwright is None:
        missing.append("playwright")
    if missing:
        package_list = ", ".join(missing)
        raise RuntimeError(
            f"Missing Python packages: {package_list}. "
            "Run `pip install -r requirements.txt` first."
        )


async def pause(min_ms: int = 600, max_ms: int = 1400) -> None:
    await asyncio.sleep(min_ms / 1000 + ((max_ms - min_ms) / 2000))


async def maybe_click_consent(page: Page) -> None:
    for label in CONSENT_LABELS:
        try:
            button = page.get_by_role("button", name=re.compile(re.escape(label), re.I))
            if await button.count():
                await button.first.click(timeout=1500)
                await page.wait_for_timeout(1000)
                return
        except PlaywrightTimeoutError:
            continue
        except Exception:
            continue


async def looks_like_block_page(page: Page) -> bool:
    try:
        current_url = page.url.lower()
        body_text = normalize_text(await page.locator("body").text_content()) or ""
    except Exception:
        return False

    lowered = f"{current_url} {body_text[:4000]}".lower()
    return any(marker in lowered for marker in BLOCK_MARKERS)


async def wait_for_manual_resolution(page: Page) -> None:
    if not await looks_like_block_page(page):
        return

    print(
        "Google Scholar triggered a verification page. "
        "Solve it in the opened browser, then press Enter here to continue."
    )
    await asyncio.to_thread(input)
    if await looks_like_block_page(page):
        raise RuntimeError("Verification page is still active after manual confirmation.")


async def get_first_text(page_or_locator: Any, selector: str) -> str | None:
    locator = page_or_locator.locator(selector)
    if await locator.count() == 0:
        return None
    return normalize_text(await locator.first.text_content())


async def get_first_attr(page_or_locator: Any, selector: str, attr: str) -> str | None:
    locator = page_or_locator.locator(selector)
    if await locator.count() == 0:
        return None
    return normalize_text(await locator.first.get_attribute(attr))


async def open_scholar_and_search(page: Page, query: str, timeout_ms: int) -> None:
    await page.goto(SCHOLAR_URL, wait_until="domcontentloaded", timeout=timeout_ms)
    await maybe_click_consent(page)
    await wait_for_manual_resolution(page)

    search_box = page.locator("input[name='q']")
    await search_box.wait_for(state="visible", timeout=timeout_ms)
    await search_box.click()
    await pause()
    await search_box.fill("")
    await search_box.type(query, delay=90)
    await pause(300, 900)
    await search_box.press("Enter")
    await page.wait_for_load_state("domcontentloaded")
    await maybe_click_consent(page)
    await wait_for_manual_resolution(page)
    await page.locator("div.gs_r.gs_or.gs_scl, div#gs_res_ccl_mid").first.wait_for(
        state="visible",
        timeout=timeout_ms,
    )


async def collect_search_results(page: Page, max_results: int) -> list[ScholarResult]:
    items = page.locator("div.gs_r.gs_or.gs_scl")
    count = min(await items.count(), max_results)
    results: list[ScholarResult] = []

    for index in range(count):
        item = items.nth(index)
        title = await get_first_text(item, "h3.gs_rt")
        article_url = absolute_url(await get_first_attr(item, "h3.gs_rt a", "href"))
        authors_and_venue = await get_first_text(item, "div.gs_a")
        snippet = await get_first_text(item, "div.gs_rs")
        pdf_url = absolute_url(await get_first_attr(item, "div.gs_or_ggsm a", "href"))

        cited_by_url = None
        cited_by_count = None
        related_articles_url = None
        footer_links = item.locator("div.gs_fl a")

        for footer_index in range(await footer_links.count()):
            link = footer_links.nth(footer_index)
            href = absolute_url(await link.get_attribute("href"))
            text = normalize_text(await link.text_content()) or ""
            href_lower = (href or "").lower()

            if "cites=" in href_lower and not cited_by_url:
                cited_by_url = href
                match = re.search(r"(\d+)", text)
                cited_by_count = int(match.group(1)) if match else None
            elif "related:" in href_lower and not related_articles_url:
                related_articles_url = href

        results.append(
            ScholarResult(
                rank=index + 1,
                title=title,
                article_url=article_url,
                authors_and_venue=authors_and_venue,
                snippet=snippet,
                cited_by_url=cited_by_url,
                cited_by_count=cited_by_count,
                related_articles_url=related_articles_url,
                pdf_url=pdf_url,
            )
        )

    return results


def extract_article_fields(html: str) -> tuple[str | None, list[str], str | None, str | None]:
    soup = BeautifulSoup(html, "html.parser")

    for tag in soup(
        [
            "script",
            "style",
            "noscript",
            "svg",
            "canvas",
            "header",
            "footer",
            "nav",
            "aside",
            "form",
        ]
    ):
        tag.decompose()

    title = first_non_empty(
        [
            soup.find("meta", attrs={"name": "citation_title"}) and soup.find(
                "meta", attrs={"name": "citation_title"}
            ).get("content"),
            soup.find("meta", property="og:title") and soup.find("meta", property="og:title").get(
                "content"
            ),
            soup.title.string if soup.title else None,
            soup.find("h1").get_text(" ", strip=True) if soup.find("h1") else None,
        ]
    )

    author_nodes = soup.find_all("meta", attrs={"name": "citation_author"})
    authors = [normalize_text(node.get("content")) for node in author_nodes]
    authors = [author for author in authors if author]

    abstract = first_non_empty(
        [
            soup.find("meta", attrs={"name": "citation_abstract"}) and soup.find(
                "meta", attrs={"name": "citation_abstract"}
            ).get("content"),
            soup.find("meta", attrs={"name": "description"}) and soup.find(
                "meta", attrs={"name": "description"}
            ).get("content"),
            soup.find("meta", property="og:description")
            and soup.find("meta", property="og:description").get("content"),
        ]
    )

    container = soup.find("article") or soup.find("main") or soup.body or soup
    paragraphs: list[str] = []

    for node in container.find_all(["p", "section", "div"], limit=120):
        text = normalize_text(node.get_text(" ", strip=True))
        if not text:
            continue
        if len(text) < 80:
            continue
        if text in paragraphs:
            continue
        paragraphs.append(text)
        if len(paragraphs) >= 20:
            break

    main_text = None
    if paragraphs:
        main_text = "\n\n".join(paragraphs)
        main_text = main_text[:12000]

    return title, authors, abstract, main_text


async def fetch_article_content(
    context: BrowserContext,
    rank: int,
    source_url: str,
    timeout_ms: int,
) -> ArticleContent:
    page = await context.new_page()
    final_url = source_url
    content_type = None

    try:
        response = await page.goto(source_url, wait_until="domcontentloaded", timeout=timeout_ms)
        await page.wait_for_timeout(1500)
        final_url = page.url
        content_type = response.headers.get("content-type") if response else None

        if content_type and "pdf" in content_type.lower():
            return ArticleContent(
                rank=rank,
                source_url=source_url,
                final_url=final_url,
                content_type=content_type,
                title=None,
                authors=[],
                abstract=None,
                main_text=None,
                notes="The target resolved to a PDF. This script currently extracts landing pages only.",
            )

        html = await page.content()
        title, authors, abstract, main_text = extract_article_fields(html)
        note = None
        if not abstract and not main_text:
            note = "The page loaded, but no stable abstract/body content was extracted."

        return ArticleContent(
            rank=rank,
            source_url=source_url,
            final_url=final_url,
            content_type=content_type,
            title=title,
            authors=authors,
            abstract=abstract,
            main_text=main_text,
            notes=note,
        )
    except PlaywrightTimeoutError:
        return ArticleContent(
            rank=rank,
            source_url=source_url,
            final_url=final_url,
            content_type=content_type,
            title=None,
            authors=[],
            abstract=None,
            main_text=None,
            notes="Timed out while opening the article page.",
        )
    except Exception as exc:
        return ArticleContent(
            rank=rank,
            source_url=source_url,
            final_url=final_url,
            content_type=content_type,
            title=None,
            authors=[],
            abstract=None,
            main_text=None,
            notes=f"Failed to extract article content: {exc}",
        )
    finally:
        await page.close()


async def run(query: str, max_results: int, fetch_top: int, headed: bool, output_dir: Path) -> Path:
    ensure_dependencies()
    output_dir.mkdir(parents=True, exist_ok=True)
    user_data_dir = output_dir / ".browser-profile"

    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            user_data_dir=str(user_data_dir),
            headless=not headed,
            locale="en-US",
            viewport={"width": 1440, "height": 960},
            ignore_https_errors=True,
            slow_mo=150 if headed else 0,
        )

        try:
            page = context.pages[0] if context.pages else await context.new_page()
            timeout_ms = 30000

            print(f"Searching Google Scholar for: {query}")
            await open_scholar_and_search(page, query, timeout_ms)
            results = await collect_search_results(page, max_results)

            if not results:
                raise RuntimeError("No Scholar search results were found.")

            print(f"Collected {len(results)} Scholar results.")

            article_targets: list[tuple[int, str]] = []
            for result in results:
                target = result.article_url or result.pdf_url
                if not target:
                    continue
                article_targets.append((result.rank, target))
                if len(article_targets) >= fetch_top:
                    break

            articles: list[ArticleContent] = []
            for rank, target in article_targets:
                print(f"Opening result #{rank}: {target}")
                article = await fetch_article_content(context, rank, target, timeout_ms)
                articles.append(article)

            payload = {
                "query": query,
                "scholar_url": SCHOLAR_URL,
                "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
                "results": [asdict(result) for result in results],
                "articles": [asdict(article) for article in articles],
            }

            output_path = output_dir / (
                f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{slugify(query)}.json"
            )
            output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Saved output to: {output_path}")
            return output_path
        finally:
            await context.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Use a real Chromium browser to search Google Scholar, then open article pages "
            "and extract basic content."
        )
    )
    parser.add_argument("query", help="Scholar search query")
    parser.add_argument(
        "--max-results",
        type=int,
        default=10,
        help="Maximum Scholar results to collect from the first page",
    )
    parser.add_argument(
        "--fetch-top",
        type=int,
        default=3,
        help="How many result links to open and extract",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run Chromium in headless mode. Default is headed for easier manual verification.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("outputs"),
        help="Directory used to store the JSON result file and persistent browser profile",
    )
    args = parser.parse_args()

    if args.max_results < 1:
        parser.error("--max-results must be at least 1")
    if args.fetch_top < 0:
        parser.error("--fetch-top must be 0 or greater")

    return args


def main() -> None:
    args = parse_args()
    asyncio.run(
        run(
            query=args.query,
            max_results=args.max_results,
            fetch_top=args.fetch_top,
            headed=not args.headless,
            output_dir=args.output_dir,
        )
    )


if __name__ == "__main__":
    main()
