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
    scrape_url_with_firecrawl,
    summarize_reddit_posts,
    build_reddit_search_urls,
    extract_reddit_posts_from_content,
)

load_dotenv()

INTER_TOPIC_SLEEP = 3        # seconds between topics
MAX_POSTS_PER_TOPIC = 10

SERVER_PARAMS = StdioServerParameters(
    command="npx",
    args=["-y", "firecrawl-mcp"],
    env={"FIRECRAWL_API_KEY": os.getenv("FIRECRAWL_API_KEY", "")},
)

class RedditScraper:
    """Production-grade async Reddit scraper powered by Firecrawl MCP."""

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((NewsAPIError, NewsScraperError)),
        reraise=True,
    )
    async def scrape_reddit(self, topics: List[str]) -> Dict[str, Any]:
        """
        Scrape Reddit and return sentiment summaries for each topic.

        Args:
            topics: Search terms to scrape.

        Returns:
            ``{"reddit_analysis": {topic: summary_str, ...}}``
        """
        rate_limit = AsyncLimiter(5, 1)

        urls = build_reddit_search_urls(topics)
        reddit_results: Dict[str, str] = {}

        async with stdio_client(SERVER_PARAMS) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                for topic in topics:
                    async with rate_limit:
                        try:
                            scraped = await scrape_url_with_firecrawl(
                                session, urls[topic], topic
                            )
                            posts = await extract_reddit_posts_from_content(
                                scraped["content"], topic, MAX_POSTS_PER_TOPIC
                            )
                            reddit_results[topic] = await summarize_reddit_posts(
                                posts, topic
                            )
                        except Exception as exc:
                            reddit_results[topic] = f"Error processing '{topic}': {exc}"

                        await asyncio.sleep(INTER_TOPIC_SLEEP)

        return {"reddit_analysis": reddit_results}