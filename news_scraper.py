import asyncio
import os
from typing import Any, Dict, List

from aiolimiter import AsyncLimiter
from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from utils import (
    NewsAPIError,
    NewsScraperError,
    build_news_urls,
    extract_articles_from_content,
    scrape_url_with_firecrawl,
    summarize_articles_to_script,
)

load_dotenv()

INTER_TOPIC_SLEEP = 3 
MAX_ARTICLES_PER_TOPIC = 20

SERVER_PARAMS = StdioServerParameters(
    command="npx",
    args=["-y", "firecrawl-mcp"],
    env={"FIRECRAWL_API_KEY": os.getenv("FIRECRAWL_API_KEY", "")},
)


class NewsScraper:
    """Production-grade async news scraper powered by Firecrawl MCP."""

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((NewsAPIError, NewsScraperError)),
        reraise=True,
    )
    async def scrape_news(self, topics: List[str]) -> Dict[str, Any]:
        """
        Scrape Google News and return broadcast-ready summaries for each topic.

        Args:
            topics: Search terms to scrape.

        Returns:
            ``{"news_analysis": {topic: summary_str, ...}}``
        """
        rate_limit = AsyncLimiter(5, 1)

        urls = build_news_urls(topics)
        news_results: Dict[str, str] = {}

        async with stdio_client(SERVER_PARAMS) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                for topic in topics:
                    async with rate_limit:
                        try:
                            scraped = await scrape_url_with_firecrawl(
                                session, urls[topic], topic
                            )
                            articles = await extract_articles_from_content(
                                scraped["content"], topic, MAX_ARTICLES_PER_TOPIC
                            )
                            news_results[topic] = await summarize_articles_to_script(
                                articles, topic
                            )
                        except Exception as exc:
                            news_results[topic] = f"Error processing '{topic}': {exc}"

                        await asyncio.sleep(INTER_TOPIC_SLEEP)

        return {"news_analysis": news_results}